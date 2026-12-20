"""Local pen-date index for priority books read on demand. No page rendering."""
from collections import Counter
from contextlib import closing
import sqlite3
from datetime import datetime
import stat

from . import host
from . import changes, policy, render, sketch
from .wire import digest, require

NAME = 'dates.sqlite3'
SCHEMA_VERSION = 2
CORE = ('fileHash.dat', 'document.dat', 'metadata.dat', 'layout.dat')
INVALID = (ValueError, AttributeError, TypeError, KeyError, IndexError, OverflowError, OSError)
SCHEMA = """
CREATE TABLE IF NOT EXISTS books (
    book TEXT PRIMARY KEY, stamp TEXT NOT NULL, pages INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS layers (
    book TEXT NOT NULL REFERENCES books ON DELETE CASCADE,
    page INTEGER NOT NULL, signature TEXT NOT NULL, strokes INTEGER NOT NULL,
    issue TEXT, PRIMARY KEY(book,page));
CREATE TABLE IF NOT EXISTS days (
    book TEXT NOT NULL, page INTEGER NOT NULL, day TEXT NOT NULL,
    PRIMARY KEY(book,page,day),
    FOREIGN KEY(book,page) REFERENCES layers ON DELETE CASCADE);
CREATE INDEX IF NOT EXISTS by_day ON days(day,book,page);
"""


def connect(root, *, write=False, name=NAME):
    path = root / name
    for suffix in ('', '-journal', '-wal', '-shm'):
        item = root / (name + suffix)
        require(not host.redirected(item) and (not item.exists() or item.is_file()),
                '索引路径异常')
    mode = 'rwc' if write else 'ro'
    db = sqlite3.connect(path.resolve().as_uri() + '?mode=' + mode, uri=True, timeout=2)
    try:
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('PRAGMA trusted_schema=OFF')
    except sqlite3.Error:
        db.close()
        raise
    return db


def local_file(path):
    st = path.lstat()
    require(stat.S_ISREG(st.st_mode), '笔记成员文件异常')
    if policy.placeholder(st):
        raise policy.CloudOnly()
    return host.stamp(st,path)


def snapshot(folder, sizes=None):
    """Fingerprint metadata and pen layers only. Never follow a link or open assets."""
    require(not host.redirected(folder) and folder.is_dir(), '笔记目录异常')
    if policy.placeholder(folder.lstat()):
        raise policy.CloudOnly()
    info = {name: local_file(folder / name) for name in CORE}
    directory = folder / 'FNPages'
    require(not host.redirected(directory), '页面目录异常')
    if directory.exists():
        if policy.placeholder(directory.lstat()):
            raise policy.CloudOnly()
        for file in sorted(directory.glob('*.dat')):
            try:
                info['FNPages/' + file.name] = local_file(file)
            except policy.CloudOnly:
                name = 'FNPages/' + file.name
                info[name] = 'cloud_only'
                if sizes is not None:
                    sizes[name] = file.lstat().st_size
    return info


def summary(raw, page_id, w, h, offsets):
    stats = render.InkStats()
    for _ in render.visible_ink(raw,page_id,w,h,offsets,stats):
        pass
    return stats.detail()


def parse_layer(book, layer, page, state, *, images=False):
    page_id,w,h = page
    if state is None:
        return {'date_issue':'missing'}
    if state == 'cloud_only':
        return {'date_issue':state}
    try:
        if local_file(book.path / layer) != state:
            return {'date_issue':'changed'}
        raw = book.get(layer)
        info = summary(raw,page_id,w,h,book.offset)
        if images:
            objects = 0
            for k,value in render.fields(raw):
                if k==4:
                    objects += 1
                    require(objects<=render.images.MAX_PLACEMENTS,'图片对象数量超限')
                    ref,warning = render.images.parse_object(value,0,0,page_id,book.offset)
                    if ref:
                        info['image'] = True
                    if warning:
                        info['unknown'] = True
                elif k not in (1,2,3):
                    info['unknown'] = True
        return info
    except policy.CloudOnly:
        return {'date_issue':'cloud_only'}
    except FileNotFoundError:
        return {'date_issue':'missing'}
    except INVALID:
        return {'date_issue':'unverified'}
    finally:
        book.cache.pop(layer, None)


def migrate(db):
    # The transaction also covers the visibility rebuild and observation updates.
    version = db.execute('PRAGMA user_version').fetchone()[0]
    require(version<=SCHEMA_VERSION,'日期索引版本过新')
    db.executescript('BEGIN IMMEDIATE;'+SCHEMA+changes.SCHEMA)
    columns = {r[1] for r in db.execute('PRAGMA table_info(layers)')}
    for name in ('visible_strokes','visible_undated'):
        if name not in columns:
            db.execute(f'ALTER TABLE layers ADD COLUMN {name} INTEGER')
    if version != SCHEMA_VERSION:
        db.execute('PRAGMA user_version='+str(SCHEMA_VERSION))


def index_book(db, folder, stats, row, checked, previous=None):
    ident = folder.stem
    sizes = {}
    before = snapshot(folder,sizes)
    row['manifest_time'] = datetime.fromtimestamp(before['fileHash.dat'][3]/1e9,
                                                   render.TZ).isoformat(timespec='seconds')
    stamp = digest(repr((render.DATE_VERSION, render.INK_VERSION, folder, before, sizes)).encode())
    old = db.execute('SELECT stamp,pages FROM books WHERE book=?', (ident,)).fetchone()
    if (old and old[0]==stamp and previous and previous.get('date_stamp')==stamp
            and previous.get('ink_version') and db.execute(
            'SELECT 1 FROM baselines WHERE book=?',(ident,)).fetchone()):
        row.update(ink_version=previous['ink_version'],ink_bytes=previous.get('ink_bytes'))
        changes.observe(db,ident,row,checked)
        stats['unchanged'] += 1
        return stamp, old[1]

    book = render.Book(folder,local_only=True)
    if (any(k.startswith('FNBlocks/') for k in book.hashes)
            and not any(k.startswith('FNPages/') for k in book.hashes)):
        raise NotImplementedError()
    existing = {n:(key,count,issue) for n,key,count,issue in db.execute(
        'SELECT page,signature,strokes,issue FROM layers WHERE book=?',(ident,))}
    db.execute('INSERT OR IGNORE INTO books VALUES (?, ?, 0)', (ident, stamp))
    pages = 0
    records = []
    complete = True
    layout = list(book.layout())
    row['ink_version'] = book.tokens['fileHash.dat'][:20]
    pending = {layer for *_,layer in layout if layer in sizes}
    row['ink_bytes'] = (sum(sizes[name] for name in pending) if all(
        name in book.hashes and 0<sizes[name]<=render.limit_for(name) for name in pending) else None)
    positions = digest(repr(book.offset).encode())
    for pages, (raw, size, page, w, h, layer) in enumerate(layout, 1):
        if not layer:
            records.append(changes.page_record(page,raw,size,None,book.hashes,0))
            continue
        state = before.get(layer)
        key = digest(repr((render.DATE_VERSION,render.INK_VERSION,positions,page[1],w,h,
                           layer,state,book.hashes.get(layer))).encode())
        prior = existing.pop(pages,None)
        if prior and prior[0]==key:
            stats['reused_layers'] += 1
            _,strokes,issue = prior
        else:
            info = parse_layer(book,layer,(page[1],w,h),state)
            strokes,days,issue = info.get('raw_strokes',0),info.get('days',[]),info['date_issue']
            db.execute('INSERT OR REPLACE INTO layers VALUES (?,?,?,?,?,?,?)',
                       (ident,pages,key,strokes,issue,info.get('strokes',0),info.get('visible_undated',0)))
            db.executemany('INSERT INTO days VALUES (?,?,?)', ((ident, pages, d) for d in days))
            stats['updated_layers'] += 1
        if issue in (None,'undated'):
            records.append(changes.page_record(page,raw,size,layer,book.hashes,strokes))
        else:
            complete = False
    db.executemany('DELETE FROM layers WHERE book=? AND page=?', ((ident, n) for n in existing))
    after = {}
    require(before == snapshot(folder,after) and sizes==after, '建立索引时文件变化')
    if complete:
        changes.observe(db,ident,row,checked,version=book.tokens['fileHash.dat'][:20],pages=records)
    db.execute('UPDATE books SET stamp=?,pages=? WHERE book=?', (stamp, pages, ident))
    return stamp, pages


def update_row(db, folder, stats, row, checked, previous):
    stamp,pages = index_book(db,folder,stats,row,checked,previous)
    row.update(date_stamp=stamp,page_count=pages)
    row['latest_ink_day'] = db.execute('SELECT MAX(day) FROM days WHERE book=?',(folder.stem,)).fetchone()[0]
    row.pop('date_error',None)
    row.pop('date_issues',None)
    issues = list(db.execute('SELECT page,issue FROM layers WHERE book=? '
                             'AND issue IS NOT NULL ORDER BY page',(folder.stem,)))
    if issues:
        row['date_issues'] = issues


def recheck(root, folder, row, version, checked):
    """One priority book, already under workspace lock. Never prune other books."""
    updated = row.copy()
    with closing(connect(root,write=True)) as db, db:
        migrate(db)
        update_row(db,folder,Counter(),updated,checked,row)
        require(updated['ink_version']==version,'来源版本变化，请重新定位')
    return updated


def ranges(pages):
    spans = []
    for p in sorted(set(pages)):
        if spans and spans[-1][1]+1==p:
            spans[-1][1] = p
        else:
            spans.append([p,p])
    return ','.join(str(a) if a==b else f'{a}-{b}' for a,b in spans)


def gap_summary(ident,issues,catalog):
    # Never mix unknown dates with files that can actually be requested.
    reason = 'cloud_only' if any(r=='cloud_only' for _,r in issues) else issues[0][1]
    pages = [n for n,r in issues if r==reason]
    gap = dict(id=ident,reason=reason,count=len(pages),pages=ranges(pages[:64]),estimated_bytes=None)
    if len(pages)>64:
        gap['more'] = len(pages)-64
    if reason=='cloud_only' and catalog.get('ink_version'):
        gap.update(version=catalog['ink_version'],next='preview_ink')
        if len(pages)<=64:
            gap['estimated_bytes'] = catalog.get('ink_bytes') or None
    else:
        gap['next'] = 'inspect'
    return gap


def coverage_state(hits, incomplete):
    if incomplete:
        return 'partial_match' if hits else 'incomplete'
    return 'match' if hits else 'no_match'


def refresh(root, source, rows, *, checked, known, track_full=False, previous=None):
    selected = {k: r for k, r in rows.items()
                if r['mode'] == 'priority' and (r['action'] == 'demand' or track_full)}
    if not selected and not (root / NAME).exists():
        return {}
    stats = Counter(books=len(selected), indexed=0, unchanged=0, updated_layers=0,
                    reused_layers=0, partial=0, unavailable=0)
    with closing(connect(root, write=True)) as db, db:
        migrate(db)
        for (key,) in db.execute('SELECT book FROM books').fetchall():
            if key not in selected and rows.get(key,{}).get('reason')!='unknown_folder':
                db.execute('DELETE FROM books WHERE book=?', (key,))
        for ident, row in selected.items():
            if known is not None and ident not in known:
                changes.record(db,ident,checked,None,'book_discovered',{})
            folder = source / (ident + '.frnote')
            try:
                if row['reason'] == 'sketch':
                    prior = (previous or {}).get(ident,{}).get('sketch')
                    info,_ = sketch.scan(folder, previous=prior)
                    row['sketch'] = info
                    stats['indexed'] += 1
                    stats['unchanged'] += int(info is prior)
                    stats['partial'] += int(info['ink_state']=='partial')
                    db.execute('DELETE FROM books WHERE book=?',(ident,))
                    continue
                if row['reason'] == 'unsupported':
                    raise NotImplementedError()
                update_row(db,folder,stats,row,checked,(previous or {}).get(ident))
            except NotImplementedError:
                error = 'unsupported'
            except policy.CloudOnly:
                error = 'cloud_only'
            except FileNotFoundError:
                error = 'missing'
            except INVALID:
                error = 'unverified'
            else:
                stats['indexed'] += 1
                stats['partial'] += int(bool(row.get('date_issues')))
                continue
            db.execute('DELETE FROM books WHERE book=?', (ident,))
            row['date_error'] = error
            stats['unavailable'] += 1
        changes.prune(db,rows,checked)
    return dict(stats)


def lookup(root, start, end, only=None):
    """Read one consistent snapshot. The caller matches stamps to its catalog."""
    if not (root / NAME).is_file():
        return {}
    with closing(connect(root)) as db:
        db.execute('BEGIN')
        if db.execute('PRAGMA user_version').fetchone()[0]!=SCHEMA_VERSION:
            return {}
        args = (only,) if only else ()
        books = 'SELECT book,stamp FROM books'+(' WHERE book=?' if only else '')
        result = {key: (stamp, {}) for key, stamp in db.execute(books,args)}
        sql = """SELECT d.book,d.page,d.day,l.visible_strokes,l.visible_undated FROM days d
                 JOIN layers l USING(book,page) WHERE d.day BETWEEN ? AND ?"""
        sql += (' AND d.book=?' if only else '')+' ORDER BY d.book,d.page,d.day'
        for key, no, day, count, undated in db.execute(sql, (start, end,*args)):
            result[key][1].setdefault(no, dict(page=no, strokes=count, visible_undated=undated, days=[]))['days'].append(day)
        return result
