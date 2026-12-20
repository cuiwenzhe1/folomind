"""Local observations, separate from pen timestamps. Called within the date index transaction."""
from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta
import json

from . import policy
from .wire import digest

SCHEMA = """
CREATE TABLE IF NOT EXISTS baselines (
    book TEXT PRIMARY KEY, version TEXT NOT NULL, observed TEXT NOT NULL,
    pages TEXT NOT NULL, title_hash TEXT NOT NULL, folder_hash TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS observations (
    seq INTEGER PRIMARY KEY, book TEXT NOT NULL, observed TEXT NOT NULL,
    kind TEXT NOT NULL, version TEXT, detail TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS observations_by_book ON observations(book,observed);
"""
MAX_EVENTS = 4000
KEEP_DAYS = 14


def page_record(page, raw, size, layer, hashes, count):
    # Hash IDs independently of the ordinal. A page can move without being rewritten.
    return [digest(page[1])[:24],digest(raw+size)[:24],
            digest(hashes[layer])[:24] if layer else '',count]


def compare(old, current):
    """Compare only complete, verified layouts. Shifts caused by inserts are not moves."""
    previous = {row[0]:(no,*row[1:]) for no,row in enumerate(old,1)}
    present = {row[0] for row in current}
    ranks = {key:i for i,key in enumerate(k for k in previous if k in present)}
    rank = 0
    for page,(key,layout,layer,strokes) in enumerate(current,1):
        if key not in previous:
            yield 'page_added',dict(page=page,strokes=strokes)
            continue
        no,prior_layout,prior_layer,prior = previous[key]
        moved = ranks[key]!=rank
        rank += 1
        info = dict(page=page)
        if no!=page:
            info['previous_page'] = no
        if moved:
            info['reordered'] = True
        if prior!=strokes:
            info.update(before=prior,strokes=strokes,delta=strokes-prior)
            kind = 'ink_cleared' if not strokes else 'ink_reduced' if strokes<prior else 'ink_increased'
        elif prior_layer!=layer:
            kind = 'layer_changed'
            info.update(strokes=strokes)
        elif prior_layout!=layout:
            kind = 'layout_changed'
        elif moved:
            kind = 'page_reordered'
        else:
            continue
        yield kind,info
    for key,(no,_,_,strokes) in previous.items():
        if key not in present:
            yield 'page_removed',dict(previous_page=no,before=strokes)


def record(db, ident, time, version, kind, detail):
    db.execute('INSERT INTO observations(book,observed,kind,version,detail) VALUES(?,?,?,?,?)',
               (ident,time,kind,version,json.dumps(detail,separators=(',',':'))))


def observe(db, ident, row, time, *, version=None, pages=None):
    old = db.execute('SELECT version,pages,title_hash,folder_hash,observed FROM baselines WHERE book=?',
                     (ident,)).fetchone()
    title,folder = (digest(row.get(k,'').encode()) for k in ('title','folder'))
    if old:
        version = version or old[0]
        if title!=old[2]:
            record(db,ident,time,version,'book_renamed',{})
        if folder!=old[3]:
            record(db,ident,time,version,'book_moved',{})
        if pages is None:
            if (title,folder)!=old[2:4]:
                db.execute('UPDATE baselines SET title_hash=?,folder_hash=? WHERE book=?',
                           (title,folder,ident))
            return
        changed = False
        for kind,detail in compare(json.loads(old[1]),pages):
            changed = True
            record(db,ident,time,version,kind,detail)
        if not changed and version!=old[0] and (title,folder)==old[2:4]:
            record(db,ident,time,version,'manifest_changed',{})
    if pages is not None:
        db.execute('INSERT OR REPLACE INTO baselines VALUES(?,?,?,?,?,?)',
                   (ident,version,old[4] if old else time,json.dumps(pages,separators=(',',':')),title,folder))


def prune(db, rows, checked):
    first = (datetime.fromisoformat(checked).date()-timedelta(days=KEEP_DAYS-1)).isoformat()
    db.execute('DELETE FROM observations WHERE observed<?',(first,))
    db.execute('DELETE FROM observations WHERE seq <= (SELECT seq FROM observations '
               'ORDER BY seq DESC LIMIT 1 OFFSET ?)',(MAX_EVENTS,))
    for ident,observed in db.execute('SELECT book,observed FROM baselines').fetchall():
        if (ident in rows and rows[ident]['reason']!='unknown_folder' and rows[ident]['mode']!='priority') or (ident not in rows and observed<first):
            db.execute('DELETE FROM baselines WHERE book=?',(ident,))
            db.execute('DELETE FROM observations WHERE book=?',(ident,))


def lookup(root, rows, catalog, start, end, offset, limit, *, details=False):
    from . import dates
    if not (root/dates.NAME).is_file():
        return dict(count=0,matches=[],state='not_initialized')

    gaps,totals = {},Counter()
    coverage = []
    matches = []
    with closing(dates.connect(root)) as db:
        db.execute('BEGIN')
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='baselines'").fetchone():
            return dict(count=0,matches=[],state='not_initialized')
        current = {ident:(version,started) for ident,version,started in db.execute(
            'SELECT book,version,observed FROM baselines') if ident in rows}
        for ident,row in rows.items():
            info = catalog.get(ident,{})
            issues = [(page,issue) for page,issue in info.get('date_issues',()) if issue!='undated']
            if info.get('date_error'):
                gaps[ident] = info['date_error']
            elif issues:
                gaps[ident] = 'partial'
            elif not info:
                gaps[ident] = 'missing'
            elif ident not in current or not info.get('date_stamp'):
                gaps[ident] = 'not_tracked'
            if details:
                entry = dict(id=ident,title=row['title'][:120],folder=row['folder'][:120],
                             state=gaps.get(ident,'tracked'))
                if ident in current:
                    entry['baseline'] = current[ident][1]
                if issues:
                    entry.update(incomplete_pages=len(issues),page_issues=issues[:5])
                coverage.append(entry)
        sql = '''SELECT book,observed,kind,version,detail FROM observations
                 WHERE observed>=? AND observed<? ORDER BY observed DESC,seq DESC'''
        for ident,observed,kind,version,payload in db.execute(sql,(start or '',(end or '9999-12-31')+'Z')):
            if ident not in rows:
                continue
            row = rows[ident]
            totals[kind] += 1
            item = dict(id=ident,title=row['title'][:120],folder=row['folder'][:120],
                        change=kind,observed=observed,**json.loads(payload))
            if version:
                item['version'] = version
                if ident not in current or version!=current[ident][0]:
                    item['historical'] = True
                if ident in gaps:
                    item['current_unverified'] = True
            matches.append(item)
    result = policy.batch(matches,offset,limit)
    if start:
        result.update(day=start,until=end)
    result.update(basis='local_observation',counts=dict(totals),tracking_gaps=dict(Counter(gaps.values())),
                  tracked=len(current),window_days=KEEP_DAYS)
    if details:
        coverage.sort(key=lambda item:(item['state']=='tracked',item['folder'],item['title'],item['id']))
        result['tracking'] = policy.batch(coverage,offset,limit)
    if current:
        started = [t for _,t in current.values()]
        result['first_baseline'] = min(started)
        if min(started)!=max(started):
            result['last_baseline'] = max(started)
    return result
