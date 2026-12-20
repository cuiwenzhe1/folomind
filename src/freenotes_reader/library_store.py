"""Opt-in source roots and metadata snapshots. Never follow links or note packages."""
from collections import Counter
import json
import os
from pathlib import Path
import re
import stat

from . import host
from . import evidence, file_store, policy, storage
from .file_store import check, FileIssue

MAX_ENTRIES = 50000
MODES = ('demand','priority','off')
FORMATS = ('.pdf','.png','.jpg','.jpeg')
SCHEMA = """
CREATE TABLE IF NOT EXISTS roots (
    name TEXT PRIMARY KEY, path TEXT UNIQUE, identity TEXT, mode TEXT, refreshed TEXT);
CREATE TABLE IF NOT EXISTS docs (
    name TEXT REFERENCES roots ON DELETE CASCADE, rel TEXT, stamp TEXT,
    state TEXT, sha TEXT, pages INTEGER, failure TEXT, PRIMARY KEY(name,rel));
CREATE TABLE IF NOT EXISTS results (
    key TEXT PRIMARY KEY, boxes TEXT NOT NULL, folded TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS assets (
    key TEXT PRIMARY KEY, layer TEXT, page INTEGER, version TEXT,
    state TEXT, body TEXT, folded TEXT, recognition TEXT REFERENCES results);
CREATE TABLE IF NOT EXISTS links (
    name TEXT, rel TEXT, key TEXT REFERENCES assets,
    PRIMARY KEY(name,rel,key),
    FOREIGN KEY(name,rel) REFERENCES docs ON DELETE CASCADE ON UPDATE CASCADE);
CREATE INDEX IF NOT EXISTS by_asset ON links(key);
CREATE INDEX IF NOT EXISTS by_page ON assets(layer,page,version);
CREATE INDEX IF NOT EXISTS by_recognition ON assets(recognition);
"""


def collect(db):
    db.execute('DELETE FROM assets WHERE NOT EXISTS (SELECT 1 FROM links WHERE links.key=assets.key)')
    db.execute('DELETE FROM results WHERE NOT EXISTS (SELECT 1 FROM assets WHERE recognition=results.key)')


def root_stat(path):
    st = policy.require_local(Path(path.anchor),path.relative_to(path.anchor).as_posix())
    check(stat.S_ISDIR(st.st_mode),'invalid','请选择本地目录')
    return st


def identity(st):
    return json.dumps((st.st_dev,st.st_ino))


def add(db, root, args):
    name = args.name
    check(re.fullmatch(r'[\w. -]{1,48}',name) and name.strip()==name and name not in ('notes','.','..'),
          'invalid','名称请使用汉字、字母、数字、空格、点、横线或下划线，notes 为保留名')
    path = file_store.canonical(args.path)
    check(not any(s.lower().endswith('.frnote') for s in path.parts)
          and not Path.home().is_relative_to(path),'invalid','请选择具体资料目录，避开工作区及笔记包')
    st = root_stat(path)
    check(not host.overlap(root,path) and not host.within(Path.home(),path),
          'invalid','资料目录与工作区重叠或范围过大')
    check(db.execute('SELECT count(*) FROM roots').fetchone()[0]<64,'too_large','最多登记 64 个目录')
    for key,directory,ident in db.execute('SELECT name,path,identity FROM roots'):
        check(key!=name and ident!=identity(st) and not host.overlap(path,directory),'invalid','名称重复或目录重叠')
    db.execute('INSERT INTO roots VALUES(?,?,?,?,NULL)',(name,str(path),identity(st),args.mode))
    return dict(state='added',name=name,mode=args.mode)


def sources(db):
    return {r['name']:r for r in db.execute('SELECT * FROM roots ORDER BY name')}


def online(row):
    check(row['mode']!='off','disabled','资料源已停用')
    path = Path(row['path'])
    try:
        st = root_stat(path)
    except OSError as exc:
        raise FileIssue('offline','来源离线或无法访问，已保留索引') from exc
    check(row['identity']==identity(st),'changing','所选目录已替换，未沿用旧索引')
    return path


def local_path(directory, rel):
    check(isinstance(rel,str) and rel and all(p not in ('','.','..') for p in rel.split('/'))
          and not Path(rel).is_absolute() and '\\' not in rel,'invalid','文件必须位于所选目录内')
    if host.WINDOWS:
        for part in rel.split('/'):
            host.windows_part(part)
    return directory/rel


def verify(directory, doc):
    path = local_path(directory,doc['rel'])
    stamp = file_store.path_signature(path)
    check(json.dumps(stamp)==doc['stamp'],'changing','文件已变化，请刷新来源后重新定位')
    return path


def snapshot(directory, expected):
    """Take a bounded, descriptor-relative listing. Abort on incomplete subtrees."""
    files,counts = {},Counter()

    def visit(folder, fd, prefix, depth):
        check(depth<=32,'too_large','目录过深，请选择更小的资料目录')
        before = host.directory_stat(fd)
        if not depth:
            check(identity(before)==expected,'changing','来源目录发生变化')
        start = file_store.signature(before,folder)
        with os.scandir(fd) as items:
            for entry in items:
                counts['entries'] += 1
                check(counts['entries']<=MAX_ENTRIES,'too_large','目录条目过多，请缩小范围')
                name = entry.name
                if name.startswith('.') or name.lower().endswith('.frnote') or '\\' in name:
                    continue
                st = host.entry_stat(entry)
                path = folder/name
                if stat.S_ISLNK(st.st_mode) or getattr(st,'st_reparse_tag',0) in (0xa0000003,0xa000000c):
                    counts['skipped_links'] += 1
                    continue
                if host.redirect_stat(st):
                    raise FileIssue('invalid','拒绝未知重解析点')
                rel = prefix+name
                if stat.S_ISDIR(st.st_mode):
                    file_store.signature(st,path)
                    with host.directory(path,fd) as child:
                        visit(path, child, rel+'/',depth+1)
                elif stat.S_ISREG(st.st_mode) and name.lower().endswith(FORMATS):
                    maximum = storage.MAX_PDF_BYTES if name.lower().endswith('.pdf') else storage.MAX_IMAGE_BYTES
                    stamp = ((st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,None)
                             if policy.placeholder(st) else host.stamp(st,path))
                    state = ('cloud_only' if policy.placeholder(st) else 'incomplete' if not st.st_size
                             else 'too_large' if st.st_size>maximum else 'local')
                    files[rel] = (json.dumps(stamp),state)
                    counts[state] += 1
        check(start==file_store.signature(host.directory_stat(fd),folder),
              'changing','扫描期间目录发生变化，保留上次记录')

    with host.directory(directory) as fd:
        visit(directory,fd,'',0)
    return files,counts


def refresh(db, row):
    name = row['name']
    files,stats = snapshot(online(row),row['identity'])
    online(row)
    old = {r['rel']:r for r in db.execute('SELECT * FROM docs WHERE name=?',(name,))}
    removed = old.keys()-files.keys()
    identities = Counter(tuple(json.loads(old[r]['stamp'])[:2]) for r in removed)
    result = dict(added=0,changed=0,moved=0,deleted=len(removed),unchanged=0,
                  files=len(files),cloud_only=stats['cloud_only'],too_large=stats['too_large'],
                  incomplete=stats['incomplete'])
    if stats['skipped_links']:
        result['skipped_links'] = stats['skipped_links']
    for rel in removed:
        db.execute('DELETE FROM docs WHERE name=? AND rel=?',(name,rel))
    for rel,(stamp,state) in files.items():
        if rel in old:
            if stamp==old[rel]['stamp'] and state==old[rel]['state']:
                result['unchanged'] += 1
                continue
            result['changed'] += 1
        else:
            inode = tuple(json.loads(stamp)[:2])
            if identities[inode]:
                identities[inode] -= 1
                result['moved'] += 1
                result['deleted'] -= 1
            else:
                result['added'] += 1
        db.execute('INSERT OR REPLACE INTO docs VALUES(?,?,?,?,NULL,NULL,NULL)',(name,rel,stamp,state))
    db.execute('UPDATE roots SET refreshed=? WHERE name=?',(evidence.now(),name))
    return result


def sizes(db):
    """Compute reference counts without modifying data, including shared OCR."""
    sql = """
        WITH sizes(name,key,bytes) AS (
          SELECT l.name,a.key,length(CAST(a.body AS BLOB))+length(CAST(a.folded AS BLOB))
          FROM links l JOIN assets a USING(key)
          UNION
          SELECT l.name,'ocr:'||r.key,length(CAST(r.boxes AS BLOB))+length(CAST(r.folded AS BLOB))
          FROM links l JOIN assets a USING(key) JOIN results r ON a.recognition=r.key
        ), owners AS (SELECT key,count(*) AS copies FROM sizes GROUP BY key)
        SELECT name,sum(bytes) payload_bytes,
               sum(CASE WHEN copies=1 THEN bytes ELSE 0 END) exclusive_bytes,
               sum(CASE WHEN copies>1 THEN bytes ELSE 0 END) shared_bytes
        FROM sizes JOIN owners USING(key) GROUP BY name"""
    values = {name:dict(payload_bytes=0,exclusive_bytes=0,shared_bytes=0) for name in sources(db)}
    for row in db.execute(sql):
        values[row[0]] = dict(payload_bytes=row[1],exclusive_bytes=row[2],shared_bytes=row[3])
    return values


def clear(db, args):
    result = sizes(db)[args.name]
    if args.apply:
        if args.action=='remove':
            db.execute('DELETE FROM roots WHERE name=?',(args.name,))
        else:
            db.execute('DELETE FROM links WHERE name=?',(args.name,))
            db.execute('UPDATE docs SET sha=NULL,pages=NULL,failure=NULL WHERE name=?',(args.name,))
        collect(db)
    return dict(result,state='applied' if args.apply else 'preview')
