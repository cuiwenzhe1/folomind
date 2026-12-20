"""Content-addressed PDF page, outline and selected Vision region indexes."""
from collections import Counter
from contextlib import ExitStack
from heapq import nsmallest
import json
from pathlib import Path

from . import contents_ocr, evidence, file_store, library_store as store
from . import ocr, outline, policy, render, standalone, text_index
from .file_store import check, FileIssue
from .wire import digest

DEFAULT_PAGES = 32
MAX_FILES = 4
MAX_BYTES = 64*policy.MIB
READ_ERRORS = (OSError,ValueError,RuntimeError,OverflowError,IndexError,TypeError,KeyError)


def versions():
    return {'pdf_text':str(text_index.TEXT_VERSION),'outline':str(outline.OUTLINE_VERSION),
            'ocr':ocr.engine_id(contents_ocr)}


def reason(exc):
    return exc.state if isinstance(exc,FileIssue) else evidence.category(exc)


def selected(db, row, rel):
    directory = store.online(row)
    store.local_path(directory,rel)
    doc = db.execute('SELECT * FROM docs WHERE name=? AND rel=?',(row['name'],rel)).fetchone()
    check(doc,'missing','目录中没有此文件，请先刷新')
    check(doc['state']=='local',doc['state'],'来源未就绪，请核实本地状态并刷新')
    return doc,store.verify(directory,doc)


class Uncached:
    # The library owns the payloads and their lifetimes, not the single-file LRU.
    def read(self, identity, compute):
        return compute(),False


def asset_key(src, layer, page, version, crop):
    return digest(repr((src.sha,src.kind,layer,page,version,crop)).encode())


def attach(db, doc, src, layer, page, version, compute, crop=None):
    key = asset_key(src,layer,page,version,crop)
    existing = db.execute('SELECT state FROM assets WHERE key=?',(key,)).fetchone()
    if not existing:
        state,body,recognition = compute()
        folded = text_index.fold(body) if layer=='pdf_text' else ''
        db.execute('INSERT INTO assets VALUES(?,?,?,?,?,?,?,?)',
                   (key,layer,page,version,state,body,folded,recognition))
    # Only supersede this document's old extraction of the same page or crop.
    db.execute("""DELETE FROM links WHERE name=? AND rel=? AND key IN (
        SELECT key FROM assets WHERE layer=? AND page=? AND version<>?
        AND (?=0 OR body=?))""",
        (doc['name'],doc['rel'],layer,page,version,crop is not None,json.dumps(crop)))
    db.execute('INSERT OR IGNORE INTO links VALUES(?,?,?)',(doc['name'],doc['rel'],key))
    return bool(existing),existing[0] if existing else state


def pdf_pages(db, doc, source, spec, tokens):
    check(not spec or (len(spec)<=256 and spec!='all'),'invalid','请指定页段')
    pages = (sorted(text_index.select_pages(spec,source.pages)) if spec is not None
             else range(1,min(DEFAULT_PAGES,source.pages)+1))
    check(len(pages)<=128,'invalid','每次最多指定 128 页')
    # A selected range must not cause extra reads at the front of the book.
    if spec is None:
        def directory():
            data = outline.read_directory(source.pdf,None)
            raw = outline.encode(data)
            check(len(raw)<=outline.MAX_CACHE,'too_large','目录过大')
            return 'indexed',raw.decode(),None
        attach(db,doc,source.src,'outline',0,tokens['outline'],directory)
    counts = Counter()
    reused = 0
    for page in pages:
        def extract(no=page):
            return (*source.extract_text(no),None)
        hit,state = attach(db,doc,source.src,'pdf_text',page,tokens['pdf_text'],extract)
        counts[state] += 1
        reused += hit
    return dict(state='indexed',selected=len(pages),reused=reused,coverage=dict(counts))


def recognize_target(db, doc, src, target, token, open_doc):
    # Images have exactly one page. Delay decoding until a cache miss.
    pages = open_doc().pages if src.kind=='pdf' else 1
    page = 1 if target.page is None and src.kind!='pdf' else target.page
    check(page and 1<=page<=pages,'invalid','请明确指定有效页码')
    crop = tuple(target.clip or ocr.FULL)

    def recognize():
        png = render.page_png(open_doc().sheet(page),1500,crop)
        key,boxes,_ = ocr.recognize(db,contents_ocr,token,png)
        return 'indexed' if boxes else 'no_text',json.dumps(crop),key

    reused,state = attach(db,doc,src,'ocr',page,token,recognize,crop)
    return dict(state=state,pages=pages,page=page,reused=reused,crop=crop)


def update(db, folder, row, rel, *, spec=None, target=None, expected=None):
    doc,path = selected(db,row,rel)
    known = (doc['stamp'],doc['sha']) if doc['sha'] else None
    tokens = versions()
    with file_store.local_source(path,None,expected,known=known) as src, ExitStack() as stack:
        check(json.dumps(src.stamp)==doc['stamp'],'changing','资料版本变化，请刷新')
        source = None

        def open_doc():
            nonlocal source
            if source is None:
                source = stack.enter_context(standalone.open_document(src,Uncached(),folder,0))
            return source

        if target is not None:
            info = recognize_target(db,doc,src,target,tokens['ocr'],open_doc)
        else:
            check(src.kind=='pdf','unsupported','图片请显式指定 OCR 区域')
            info = pdf_pages(db,doc,open_doc(),spec,tokens)
            info['pages'] = source.pages
        db.execute('UPDATE docs SET sha=?,pages=?,failure=NULL WHERE name=? AND rel=?',
                   (src.sha,info['pages'],row['name'],rel))
    store.online(row)
    return dict(info,file=rel,collection=row['name'],version=src.sha[:20])


def refresh(db, folder, row):
    result = store.refresh(db,row)
    spent = attempts = indexed = deferred = 0
    errors = Counter()
    tokens = versions()
    if row['mode']=='priority':
        pending = db.execute("""SELECT rel,stamp FROM docs d WHERE name=? AND state='local'
            AND lower(rel) LIKE '%.pdf' AND (sha IS NULL OR
            NOT EXISTS (SELECT 1 FROM links l JOIN assets a USING(key)
              WHERE l.name=d.name AND l.rel=d.rel AND layer='outline' AND version=?)
            OR (SELECT count(*) FROM links l JOIN assets a USING(key)
              WHERE l.name=d.name AND l.rel=d.rel AND layer='pdf_text' AND version=?
              AND page<=?) < min(pages,?)) ORDER BY failure IS NOT NULL,rel""",
            (row['name'],tokens['outline'],tokens['pdf_text'],DEFAULT_PAGES,DEFAULT_PAGES)).fetchall()
        for item in pending:
            size = json.loads(item['stamp'])[2]
            if attempts>=MAX_FILES or spent+size>MAX_BYTES:
                deferred += 1
                continue
            spent += size
            attempts += 1
            db.execute('SAVEPOINT pdf')
            try:
                update(db,folder,row,item['rel'])
                indexed += 1
            except READ_ERRORS as exc:
                db.execute('ROLLBACK TO pdf')
                cause = reason(exc)
                errors[cause] += 1
                db.execute('UPDATE docs SET failure=? WHERE name=? AND rel=?',
                           (cause,row['name'],item['rel']))
            db.execute('RELEASE pdf')
    store.online(row)
    store.collect(db)
    return dict(result,state='partial' if errors or deferred or result['cloud_only']
                or result['too_large'] or result['incomplete'] else 'ready',
                indexed=indexed,deferred=deferred,errors=dict(errors))


def outline_hits(data, terms):
    parents = []
    for level,label,number,front in data['rows']:
        while parents and parents[-1][0]>=level:
            parents.pop()
        path = ' / '.join([s for _,s in parents[-3:]]+[label])
        parents.append((level,label))
        if all(t in text_index.fold(path) for t in terms) and any(t in text_index.fold(label) for t in terms):
            item = dict(source='outline',snippet=path[-160:])
            if front:
                item.update(page=front,printed=number,issue='offset_unknown')
            else:
                item.update(page=number)
            yield item


def ranked(db, row, terms, counts, tokens, cap):
    """Prefer adjacent terms and repeated mentions before using document order."""
    total = 0
    def candidates():
        nonlocal total
        for hit in matches(db,row,terms,counts,tokens):
            text = hit.pop('_body',None) or hit.get('snippet') or hit['file']
            normal = text_index.fold(text)
            rank = text_index.relevance(normal,terms)
            total += 1
            yield rank,hit
    rows = nsmallest(cap,candidates(),key=lambda pair:pair[0])
    for _,hit in rows:
        key = hit.pop('_key',None)
        if key:
            body, = db.execute('SELECT body FROM assets WHERE key=?',(key,)).fetchone()
            hit['snippet'] = text_index.snippet(body,terms)
    return [hit for _,hit in rows],total


def matches(db, row, terms, counts, tokens):
    directory = store.online(row)
    name = row['name']
    for doc in db.execute('SELECT * FROM docs WHERE name=? ORDER BY rel',(name,)):
        rel = doc['rel']
        ref = dict(collection=name,file=rel)
        if doc['state']!='local':
            counts[doc['state']] += 1
            continue
        try:
            store.verify(directory,doc)
        except READ_ERRORS as exc:
            counts[reason(exc)] += 1
            continue
        counts['files'] += 1
        if doc['sha']:
            ref.update(version=doc['sha'][:20])
        if all(t in text_index.fold(rel) for t in terms):
            yield dict(ref,source='title')
        if doc['failure']:
            counts['failed_files'] += 1
        if not doc['sha']:
            counts['unindexed_files'] += 1
            continue
        seen = 0
        where = ' AND '.join('instr(coalesce(r.folded,a.folded),?)>0' for _ in terms)
        sql = f"""SELECT a.key,a.page,a.layer,a.version,a.state,
                       CASE WHEN a.layer='outline' OR {where} THEN a.body END AS body,
                       CASE WHEN {where} THEN r.boxes END AS boxes
                  FROM links l JOIN assets a USING(key) LEFT JOIN results r ON a.recognition=r.key
                  WHERE l.name=? AND l.rel=? ORDER BY a.page,a.layer,a.key"""
        for a in db.execute(sql,(*terms,*terms,name,rel)):
            kind = a['layer']
            if a['version']!=tokens[kind]:
                counts['stale'] += 1
                continue
            if kind=='outline':
                for item in outline_hits(json.loads(a['body']),terms):
                    yield dict(ref,**item)
                continue
            if kind=='ocr':
                counts['ocr_regions'] += 1
                if a['boxes']:
                    boxes,crop = json.loads(a['boxes']),json.loads(a['body'])
                    region,snippet = ocr.matched_region(boxes,crop,terms)
                    yield dict(ref,source=kind,page=a['page'],region=region,snippet=snippet,
                               clip=ocr.context(boxes,crop,region))
                continue
            seen += 1
            counts[a['state']] += 1
            if a['state']=='indexed' and a['body']:
                yield dict(ref,source=kind,page=a['page'],_key=a['key'],_body=a['body'])
        if Path(rel).suffix.lower()=='.pdf':
            counts['unindexed_pages'] += doc['pages']-seen
