"""Compare three candidate selectors over identical indexed, synthetic pages."""
from contextlib import closing
from hashlib import sha256
from itertools import chain, islice, zip_longest
import json
from pathlib import Path
from random import Random
import sqlite3
import statistics
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from unittest.mock import patch

from benchmark_files import generated
from benchmark_search import CASES, invoke, tree
from freenotes_reader import text_index
from image_fixtures import package
from test_dates import stroke
from test_retrieval import textbook


def grams(text):
    return {text[i:i+2] for i in range(len(text)-1)}


def select(db, method, terms):
    # Each candidate filter must be a superset. Final substring verification
    # rejects separated bigrams, and checks short terms unsupported by FTS.
    where = ' AND '.join('instr(body,?)>0' for _ in terms)
    prefix,params = '',[]
    if method=='bigram':
        keys = sorted(set().union(*(grams(t) for t in terms)))
        if keys:
            marks = ','.join('?' for _ in keys)
            prefix = (f'id IN (SELECT doc FROM pairs WHERE gram IN ({marks}) '
                      'GROUP BY doc HAVING count(*)=?) AND ')
            params = [*keys,len(keys)]
    elif method=='fts5':
        phrases = ['"'+t.replace('"','""')+'"' for t in terms if len(t)>=3]
        if phrases:
            prefix = 'id IN (SELECT rowid FROM tri WHERE tri MATCH ?) AND '
            params = [' AND '.join(phrases)]
    rows = db.execute('SELECT id FROM pages WHERE '+prefix+where,(*params,*terms))
    return tuple(sorted(row[0] for row in rows)),bool(prefix)


def targets(i):
    return {('教材',CASES[i][2]),('课件',len(CASES)-i),('notes',i+1)}


def top5(pages, ids, terms):
    groups = {name:[] for name in ('教材','课件','notes')}
    for doc in ids:
        name,no,text = pages[doc]
        groups[name].append((text_index.relevance(text,terms),no,name))
    rows = zip_longest(*(sorted(g) for g in groups.values()))
    hits = filter(None,chain.from_iterable(rows))
    return [(name,no) for _,no,name in islice(hits,5)]


def experiment(db, pages, method, reference):
    def size():
        return db.execute('PRAGMA page_count').fetchone()[0]*db.execute('PRAGMA page_size').fetchone()[0]
    db.execute('CREATE TABLE pages(id INTEGER PRIMARY KEY,body TEXT)')
    db.executemany('INSERT INTO pages VALUES (?,?)',((i,row[2]) for i,row in enumerate(pages)))
    db.commit()
    base = size()
    started = perf_counter_ns()
    if method=='bigram':
        db.execute('CREATE TABLE pairs(gram TEXT, doc INTEGER, PRIMARY KEY(gram,doc)) WITHOUT ROWID')
        db.executemany('INSERT INTO pairs VALUES (?,?)',
                       ((g,i) for i,row in enumerate(pages) for g in sorted(grams(row[2]))))
    elif method=='fts5':
        try:
            db.execute("CREATE VIRTUAL TABLE tri USING fts5(body,content='',tokenize='trigram')")
        except sqlite3.OperationalError as exc:
            if 'no such module' in str(exc) or 'no such tokenizer' in str(exc):
                return dict(state='unavailable')
            raise
        db.execute('INSERT INTO tri(rowid,body) SELECT id,body FROM pages')
    db.commit()
    build_ms = (perf_counter_ns()-started)/1e6
    times,used,complete = [],0,0
    for i,(query,_,_) in enumerate(CASES):
        terms = text_index.terms_for(query)
        ids,filtered = select(db,method,terms)
        used += filtered
        assert ids==reference.setdefault(i,ids)
        complete += targets(i).issubset(top5(pages,ids,terms))
        for _ in range(25):
            started = perf_counter_ns()
            select(db,method,terms)
            times.append((perf_counter_ns()-started)/1000)
    assert complete==len(CASES)
    return dict(all_sources_top5=complete,filtered_queries=used,base_bytes=base,
                extra_bytes=size()-base,build_ms=round(build_ms,3),
                select_median_us=round(statistics.median(times),2))


def compare(pages):
    methods,reference = {},{}
    for method in ('substring','bigram','fts5'):
        with closing(sqlite3.connect(':memory:')) as db:
            methods[method] = experiment(db,pages,method,reference)
    return methods


def run(base):
    root = base/'dev'
    book,slides,notes = (base/name for name in ('教材','课件','笔记'))
    for folder in (book,slides,notes):
        folder.mkdir()
    generated(book)
    lines = [s for _,s,_ in CASES]
    (slides/'lecture.pdf').write_bytes(textbook(['讲义 '+s for s in reversed(lines)]))
    package(notes,[stroke(n+1,0) for n in range(len(lines))],
            {'PDFs/base.pdf':textbook(['练习 '+s for s in lines])},
            templates={n+1:n for n in range(len(lines))})
    tree(notes,[('fixture','课程','综合练习')])

    def inputs():
        return {p:sha256(p.read_bytes()).digest() for folder in (book,slides,notes)
                for p in folder.rglob('*') if p.is_file()}
    original = inputs()
    def call(*args):
        return invoke(root,*args)[0]
    call('policy','priority')
    call('trial','setup',str(notes))
    call('trial','search','--day','2026-01-02')
    call('trial','index','fixture','--all')
    for folder,filename,ranges in [(book,'textbook.pdf',['1-90','91-180']),(slides,'lecture.pdf',['1-12'])]:
        call('library','add',folder.name,str(folder))
        call('library','refresh',folder.name)
        for span in ranges:
            call('library','index',folder.name,filename,'--pages',span)
    times,sizes,hits,dated = [],[],0,0
    with patch.object(text_index,'extract',side_effect=AssertionError('unexpected extraction')):
        for i,(query,_,_) in enumerate(CASES):
            result,size,ms = invoke(root,'library','search',query)
            assert len(result['matches'])<=5
            hits += len(targets(i) & {(r['collection'],r['page']) for r in result['matches']})
            times.append(ms)
            sizes.append(size)
            day = call('library','search',query,'--day','2026-01-02')
            assert day['coverage']['sources_without_pen_dates']==2
            dated += any(r['collection']=='notes' and r['page']==i+1 for r in day['matches'])
    assert hits==3*len(CASES) and dated==len(CASES)
    assert inputs()==original and not any(root.rglob('*.png')) and not any(root.rglob('*.pdf'))
    with closing(sqlite3.connect(root/'library/catalog.sqlite3')) as db:
        pages = list(db.execute("""SELECT name,page,folded FROM links JOIN assets USING(key)
            WHERE layer='pdf_text' AND state='indexed' ORDER BY name,page"""))
    with closing(sqlite3.connect(root/text_index.NAME)) as db:
        pages.extend(db.execute("SELECT 'notes',page,folded FROM pages WHERE state='indexed' ORDER BY page"))
    assert len(pages)==203
    # Stress the same targets with deterministic filler. This measures scan
    # cost, not relevance on real textbooks or natural language compression.
    rng = Random(408)
    def filler():
        return ''.join(chr(0x6000+rng.randrange(512)) for _ in range(400))
    stress = [(name,no,filler()+s+filler()) for name,no,s in pages]
    return dict(sqlite=sqlite3.sqlite_version,pages=len(pages),queries=len(CASES),
                targets_top5=hits,dated_top5=dated,mean_bytes=round(statistics.mean(sizes)),
                median_ms=round(statistics.median(times),2),images=0,unchanged=True,methods=compare(pages),
                padded_800=compare(stress))


if __name__=='__main__':
    with TemporaryDirectory() as tmp:
        print(json.dumps(run(Path(tmp).resolve())))
