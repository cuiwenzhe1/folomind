"""Explicit, local PDF page indexing. Searches never open a note or PDF."""
from collections import Counter, defaultdict
from contextlib import closing, ExitStack
import heapq
import json
import re
import sqlite3
from typing import NamedTuple
import unicodedata

from . import dates, demand, evidence, index_guard, policy, render
from .wire import digest, require

NAME = 'text.sqlite3'
MAX_BYTES = 64 * policy.MIB
MAX_CHARS = 32768
TEXT_VERSION = 1
SCHEMA_VERSION = 2
IMAGE, INK, UNKNOWN = 1, 2, 4
SCHEMA = """
CREATE TABLE IF NOT EXISTS books (
    book TEXT PRIMARY KEY, stamp TEXT NOT NULL, version TEXT NOT NULL, pages INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS pages (
    book TEXT REFERENCES books ON DELETE CASCADE, page INTEGER, signature TEXT, state TEXT,
    pdf TEXT, pdfstamp TEXT, layer TEXT, penstamp TEXT, penhash BLOB, days TEXT, issue TEXT,
    body TEXT, folded TEXT, PRIMARY KEY(book,page));
"""
ERRORS = dates.INVALID + (RuntimeError,)


def select_pages(spec, count):
    if spec == 'all':
        return set(range(1, count+1))
    if spec is None:
        return set(range(1, min(64, count)+1))
    result = set()
    for segment in spec.split(','):
        require(re.fullmatch(r'[0-9]+(-[0-9]+)?', segment), '页码示例 1,3-6')
        ends = list(map(int, segment.split('-')))
        require(1 <= ends[0] <= ends[-1] <= count, '页码超出范围')
        result.update(range(ends[0],ends[-1]+1))
    return result


def bounded_pages(spec, count, limit):
    require(0<len(spec)<=256 and spec!='all','请指定明确页段')
    pages = sorted(select_pages(spec,count))
    require(1<=len(pages)<=limit,f'每次限 1 到 {limit} 页')
    return pages


def fold(text):
    return ''.join(unicodedata.normalize('NFKC', text).casefold().split())


def extract(pdf, pn):
    if pdf.needs_pass or not isinstance(pn,int) or not 0 <= pn < len(pdf):
        return 'unsupported', ''
    text = ' '.join(pdf[pn].get_text('text', sort=True, flags=render.pdf.TEXTFLAGS_TEXT).split())
    if len(text) > MAX_CHARS:
        return 'too_long', ''
    if not text.replace('\ufffd', '').strip():
        return 'no_text', ''
    return 'indexed', text


def stamp(folder, name):
    if not name:
        return ''
    require(re.fullmatch(r'(PDFs/[a-zA-Z0-9_-]{1,100}\.pdf|FNPages/[a-zA-Z0-9_-]{1,100}\.dat)',name),
            '索引成员路径异常')
    try:
        policy.require_local(folder, name)
        return digest(repr(dates.local_file(folder/name)).encode())
    except (ValueError, OSError, policy.CloudOnly) as exc:
        return evidence.category(exc)


class PageSource(NamedTuple):
    signature: str
    pdf_name: str
    pdf_page: int
    layer: str
    default: str
    page_id: bytes
    visual: int


def descriptor(book, no, info, stamps):
    raw, _, p, w, h, layer = info
    issues, refs = [], []
    try:
        bg, pn, _, _ = render.background(p,no,w,h,refs,issues)
    except ERRORS:
        bg, pn = None, 0
        issues.append('unsupported')
    name = 'PDFs/'+bg+'.pdf' if bg else ''
    if name not in stamps:
        stamps[name] = stamp(book.path, name)
    key = digest(repr((TEXT_VERSION, digest(raw), book.hashes.get(name), stamps[name])).encode())
    return PageSource(key,name,pn,layer or '', 'unsupported' if issues else 'no_text',p[1],
                      UNKNOWN if issues else IMAGE if refs else 0)


def extract_pending(db, ident, book, pending):
    # Verify and map each background once per request. Only extract selected pages.
    extracted = 0
    for name, subset in pending.items():
        with ExitStack() as stack:
            try:
                pdf = render.open_background(book,name,stack,True)
            except ERRORS as exc:
                reason = evidence.category(exc)
                if reason == 'changing':
                    raise
                if reason == 'unverified' and name in book.verified_backgrounds:
                    reason = 'unsupported'
                db.execute("UPDATE pages SET state=? WHERE book=? AND pdf=? AND state='pending'",
                           (reason,ident,name))
                continue
            for no, pn in subset:
                try:
                    state, body = extract(pdf,pn)
                except ERRORS:
                    state, body = 'unsupported', ''
                db.execute('UPDATE pages SET state=?,body=?,folded=? WHERE book=? AND page=?',
                           (state,body,fold(body),ident,no))
                extracted += 1
    return extracted


def migrate(db):
    require(db.execute('PRAGMA user_version').fetchone()[0]<=SCHEMA_VERSION,'正文索引版本过新')
    db.executescript('BEGIN IMMEDIATE;'+SCHEMA)
    columns = {r[1] for r in db.execute('PRAGMA table_info(pages)')}
    for definition in ('visual INTEGER','geometry TEXT','extract_version INTEGER DEFAULT 1','rules TEXT'):
        if definition.split()[0] not in columns:
            db.execute('ALTER TABLE pages ADD COLUMN '+definition)
    db.execute('PRAGMA user_version='+str(SCHEMA_VERSION))


def date_rules():
    return f'{render.DATE_VERSION}/{render.INK_VERSION}'


def update(db, ident, book, snapshot, spec, *, ink_only=False):
    version = book.tokens['fileHash.dat'][:20]
    pdf_stamps = {}
    layout = list(book.layout())
    chosen = select_pages(spec,len(layout))
    geometry = digest(repr((book.offset,book.tokens['layout.dat'])).encode())
    db.row_factory = sqlite3.Row
    previous = {row['page']:row for row in db.execute(
        'SELECT page,signature,state,penstamp,days,issue,penhash,geometry,rules FROM pages WHERE book=?',(ident,))}
    readable = {i for i,old in previous.items() if old['state']=='indexed'}
    if ink_only:
        # Never extend the text index or read a background during ink recall.
        # An existing PDF must still match its original page mapping and stamp.
        key = digest(repr(snapshot).encode())
        require(db.execute('SELECT 1 FROM books WHERE book=? AND version=? AND stamp=?',
                           (ident,version,key)).fetchone(), '正文索引版本过期')
        chosen &= {i for i,old in previous.items() if old['state'] in ('indexed','no_text','too_long')}
        previous = {i:previous[i] for i in chosen}
        if not chosen:
            return dict(state='not_indexed')
    pages = {i:descriptor(book,i,layout[i-1],pdf_stamps) for i in chosen.union(previous) if i<=len(layout)}
    if ink_only:
        require(all(i in pages and pages[i].signature==old['signature']
                    for i,old in previous.items()), '正文页面来源已变化')
    db.execute('''INSERT INTO books VALUES(?,?,?,?) ON CONFLICT(book) DO UPDATE SET
                  stamp=excluded.stamp,version=excluded.version,pages=excluded.pages''',
               (ident,digest(repr(snapshot).encode()),version,len(layout)))
    removed = 0
    for no, old in list(previous.items()):
        if no not in pages or old['signature'] != pages[no].signature:
            db.execute('DELETE FROM pages WHERE book=? AND page=?',(ident,no))
            del previous[no]
            removed += 1
        elif no not in chosen and (book.hashes.get(pages[no].layer) != old['penhash']
                                   or old['geometry']!=geometry or old['rules']!=date_rules()):
            # The manifest can arrive before the new layer. Keep verified PDF
            # text but invalidate that page's dates until explicitly refreshed.
            db.execute("UPDATE pages SET days='[]',issue='stale',penstamp=NULL,visual=NULL WHERE book=? AND page=?",
                       (ident,no))
    pending = defaultdict(list)
    reused = 0
    pen_stamps = {}
    for no in sorted(chosen):
        key,name,pn,layer,default,page_id,visual = pages[no]
        ps = pen_stamps[layer] = stamp(book.path,layer)
        old = previous.get(no)
        ph = book.hashes.get(layer)
        unchanged = (old and ps == old['penstamp'] and ph == old['penhash']
                     and old['geometry']==geometry and old['rules']==date_rules()
                     and old['issue'] in (None,'undated'))
        if old and old['state'] in ('indexed','no_text','too_long'):
            reused += 1
            if unchanged:
                continue
        else:
            state = default
            if name:
                state = 'pending' if len(pdf_stamps[name])==64 else pdf_stamps[name]
            db.execute('''INSERT OR REPLACE INTO pages
                (book,page,signature,state,pdf,pdfstamp,layer,body,folded,extract_version)
                VALUES (?,?,?,?,?,?,?,'','',?)''',
                (ident,no,key,state,name,pdf_stamps[name],layer,TEXT_VERSION))
            if state == 'pending':
                pending[name].append((no,pn))
        info = {}
        if layer:
            w,h = layout[no-1][3:5]
            info = (dates.parse_layer(book,layer,(page_id,w,h),dates.local_file(book.path/layer),images=True)
                    if len(ps)==64 else {'date_issue':ps})
        issue = info.get('date_issue')
        if info.get('image'):
            visual |= IMAGE
        if info.get('strokes'):
            visual |= INK
        if info.get('unknown') or issue not in (None,'undated'):
            visual |= UNKNOWN
        db.execute('''UPDATE pages SET penstamp=?,days=?,issue=?,penhash=?,visual=?,geometry=?,rules=?
                      WHERE book=? AND page=?''',
                   (ps,json.dumps(info.get('days',[])),issue,ph,visual,geometry,date_rules(),ident,no))
    extracted = extract_pending(db,ident,book,pending)
    for name,before in {**pdf_stamps,**pen_stamps}.items():
        require(before == stamp(book.path,name),'索引期间来源变化')
    for page,state in db.execute("SELECT page,state FROM pages WHERE book=? AND state NOT IN ('indexed','no_text')",
                                 (ident,)):
        if page in readable:
            db.rollback()
            return dict(state=state,page=page,retained_previous=True,warning='本次更新不完整，保留上次正文索引')
    states = dict(db.execute('SELECT state,count(*) FROM pages WHERE book=? GROUP BY state',(ident,)))
    issues = dict(db.execute('SELECT issue,count(*) FROM pages WHERE book=? AND issue IS NOT NULL GROUP BY issue',(ident,)))
    return dict(state='ready',version=version,pages=len(layout),selected=len(chosen),extracted=extracted,
                reused=reused,removed=removed,coverage=states,unindexed_pages=len(layout)-sum(states.values()),
                date_gaps=issues)


def refresh_dates(root, source, ident, spec, version, limit_bytes):
    if not (root/NAME).exists():
        return None
    try:
        with closing(dates.connect(root,name=NAME)) as db:
            if not db.execute('SELECT 1 FROM books WHERE book=?',(ident,)).fetchone():
                return None
        result = index(root,source,ident,spec,limit_bytes=limit_bytes,ink_version=version)
        return result['state']
    except (sqlite3.Error, *ERRORS):
        return 'stale'


def index(root, source, ident, spec, *, clear=False, limit_bytes=MAX_BYTES, ink_version=None):
    try:
        with closing(dates.connect(root,write=True,name=NAME)) as db, db:
            size = db.execute('PRAGMA page_size').fetchone()[0]
            if not clear:
                require(limit_bytes >= size, '可用空间过低，暂停正文索引')
                limit = limit_bytes//size
                actual = db.execute(f'PRAGMA max_page_count={limit}').fetchone()[0]
                require(actual<=limit,'正文索引已超预算，请先清理或提高 --text-mib')
            migrate(db)
            if clear:
                db.execute('DELETE FROM books WHERE book=?',(ident,))
                db.commit()
                db.execute('VACUUM')
                return dict(state='cleared')
            with evidence.local_book(source,ident) as (book,snapshot):
                if ink_version is not None:
                    require(ink_version==book.tokens['fileHash.dat'][:20],'来源版本变化')
                return update(db,ident,book,snapshot,spec,ink_only=ink_version is not None)
    except sqlite3.Error as exc:
        return index_guard.failure(exc,root=root,name=NAME,clear=clear)


def closest(normal, terms):
    """One offset per term. Prefer a phrase, else the shortest covering span."""
    start = normal.find(''.join(terms))
    if start >= 0:
        found = []
        for term in terms:
            found.append(start)
            start += len(term)
        return found
    # One cursor per term. Advancing the leftmost occurrence is the only
    # way to shorten the window. Include overlapping occurrences.
    queue = [(normal.find(t),i) for i,t in enumerate(terms)]
    heapq.heapify(queue)
    require(queue[0][0]>=0,'片段未包含全部关键词')
    end = max(pos+len(terms[i]) for pos,i in queue)
    best = len(normal)+1
    while True:
        pos,i = queue[0]
        if end-pos < best:
            best = end-pos
            found = [p for p,_ in sorted(queue,key=lambda pair:pair[1])]
        nxt = normal.find(terms[i],pos+1)
        if nxt<0:
            return found
        end = max(end,nxt+len(terms[i]))
        heapq.heapreplace(queue,(nxt,i))


def relevance(normal, terms):
    """Rank already matched pages. Outline/OCR excerpts may be truncated."""
    frequency = sum(normal.count(t) for t in terms)
    if ''.join(terms) in normal:
        return (0,0,-frequency)
    if not all(t in normal for t in terms):
        return (2,0,-frequency)
    positions = closest(normal,terms)
    span = max(p+len(t) for p,t in zip(positions,terms))-min(positions)
    return (1,span,-frequency)


def snippet(body, terms, *, pos=None):
    # Locate a hit without lowercasing the original excerpt or returning the page.
    if pos is None:
        pos = min(closest(fold(body),terms))
    for i,ch in enumerate(body):
        pos -= len(fold(ch))
        if pos < 0:
            break
    start = max(0,i-22)
    return ('…' if start else '') + body[start:start+80] + ('…' if len(body)>start+80 else '')


def terms_for(text):
    terms = list(dict.fromkeys(map(fold,text.split())))
    require(0<len(terms)<=8 and all(terms) and len(text)<=160,'请输入 1 到 8 个关键词，合计不超过 160 字')
    return terms


@index_guard.guard_query
def query(root, source, rows, text, start, end, offset, limit, *, cached=False, details=False):
    terms = terms_for(text)
    books, coverage, issues = Counter(),Counter(),Counter()
    matches, review = [], []
    layers = dict(pdf_text=0,images=0,ink=0,unknown=0)
    where = ' AND '.join('instr(folded,?)>0' for _ in terms)
    with ExitStack() as stack:
        db = None
        if (root/NAME).exists():
            db = stack.enter_context(closing(dates.connect(root,name=NAME)))
            db.execute('BEGIN')
            extra = ('visual,rules,extract_version' if db.execute('PRAGMA user_version').fetchone()[0]==SCHEMA_VERSION
                     else 'NULL,NULL,1')
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='books'").fetchone():
                db = None
        for ident,row in rows.items():
            if row['reason']=='sketch':
                books['unsupported'] += 1
                continue
            info = db and db.execute('SELECT stamp,version,pages FROM books WHERE book=?',(ident,)).fetchone()
            if not info:
                reason = row['reason']
                books[reason if reason in ('unsupported','cloud_only','missing') else 'not_indexed'] += 1
                continue
            before,version,count = info
            if not cached:
                try:
                    folder = demand.package(source,ident)
                    policy.require_local(folder,'fileHash.dat')
                    if before != digest(repr(evidence.stamp(folder,dates.CORE)).encode()):
                        books['stale'] += 1
                        continue
                except (OSError,ValueError,policy.CloudOnly,NotImplementedError) as exc:
                    books[evidence.category(exc)] += 1
                    continue
            books['available'] += 1
            stamps, allowed = {}, {}
            seen = 0
            for no,state,name,ps,layer,ls,days,issue,visual,rules,extractor in db.execute(
                    'SELECT page,state,pdf,pdfstamp,layer,penstamp,days,issue,'+extra+
                    ' FROM pages WHERE book=? ORDER BY page',(ident,)):
                seen += 1
                if not cached:
                    if name not in stamps:
                        stamps[name] = stamp(folder,name)
                    if stamps[name] != ps:
                        state = stamps[name] if 0<len(stamps[name])<64 else 'stale'
                if extractor!=TEXT_VERSION:
                    state='stale'
                coverage[state] += 1
                outdated = rules!=date_rules() or (not cached and layer and stamp(folder,layer)!=ls)
                if outdated or visual is None:
                    visual = UNKNOWN
                if state not in ('indexed','no_text'):
                    visual |= UNKNOWN
                for flag,kind in ((IMAGE,'images'),(INK,'ink'),(UNKNOWN,'unknown')):
                    if visual & flag:
                        layers[kind] += 1
                if details and (visual or state!='indexed'):
                    review.append(dict(id=ident,page=no,state=state,
                                       images=bool(visual & IMAGE),ink=bool(visual & INK),
                                       unknown=bool(visual & UNKNOWN)))
                if state != 'indexed':
                    continue
                layers['pdf_text'] += 1
                hits = []
                if start:
                    if outdated:
                        issues['stale'] += 1
                        continue
                    if issue:
                        issues[issue] += 1
                    hits = [d for d in json.loads(days) if start<=d<=end]
                    if not hits:
                        continue
                allowed[no] = hits
            if count>seen:
                coverage['not_indexed'] += count-seen
            if not allowed:
                continue
            for no,normal in db.execute(
                    "SELECT page,folded FROM pages WHERE book=? AND state='indexed' AND "+where,
                    (ident,*terms)):
                if no not in allowed:
                    continue
                rank = (*relevance(normal,terms),ident,no)
                item = dict(id=ident,title=row['title'][:120],folder=row['folder'][:120],page=no,
                            version=version,source='pdf_text')
                if start:
                    item['days'] = allowed[no]
                matches.append((rank,item))
        result = policy.batch([v for _,v in sorted(matches)],offset,limit)
        for hit in result['matches']:
            body, = db.execute('SELECT body FROM pages WHERE book=? AND page=?',
                               (hit['id'],hit['page'])).fetchone()
            hit['snippet'] = snippet(body,terms)
    result.update(state='match' if matches else 'no_match' if coverage['indexed'] else 'unavailable',
                  books=dict(books),coverage=dict(coverage),checked=evidence.now(),tablet_latest='unknown')
    result['layers'] = layers
    if details:
        result['review'] = policy.batch(review,offset,limit)
    if start:
        partial = (issues or sum(books.values())>books['available'] or
                   sum(coverage.values())>coverage['indexed'])
        result.update(day=start,until=end,date_gaps=dict(issues),
                      date_state=dates.coverage_state(matches,partial or not books['available']))
    return result
