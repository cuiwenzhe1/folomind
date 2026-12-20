"""Read one explicitly selected local source, with private, bounded caches."""
from contextlib import closing, contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import time

from . import host
from . import dates, policy, storage
from .wire import digest


class FileIssue(ValueError):
    def __init__(self, state, message):
        super().__init__(message)
        self.state = state


def check(ok, state, message):
    if not ok:
        raise FileIssue(state,message)


def canonical(path):
    path = Path(os.path.abspath(host.local_path(path.expanduser())))
    # macOS exposes its temporary directories through /var and /tmp.
    if sys.platform=='darwin' and path.parts[1:2] in (('tmp',),('var',)):
        path = Path('/private').joinpath(*path.parts[1:])
    host.local_path(path)
    check(path.name,'invalid','请指定文件')
    return path


def signature(st, path=None, *, fd=None):
    if policy.placeholder(st):
        raise policy.CloudOnly('文件尚未下载')
    return host.stamp(st,path,fd=fd)


def path_signature(path):
    st = policy.require_local(Path(path.anchor),path.relative_to(path.anchor).as_posix())
    check(stat.S_ISREG(st.st_mode),'invalid','请选择普通文件')
    return signature(st,path)


@dataclass
class Source:
    path: Path
    stream: object
    stamp: tuple
    kind: str
    ident: str
    sha: str

    def verify(self):
        try:
            stable = self.stamp==signature(os.fstat(self.stream.fileno()),fd=self.stream.fileno())==path_signature(self.path)
        except (OSError,ValueError):
            stable = False
        check(stable,'changing','读取期间来源发生变化，请重新选择文件')


def content_digest(stream, size):
    value = hashlib.sha256()
    for pos in range(0,size,policy.MIB):
        length = min(size-pos,policy.MIB)
        block = stream.read(length)
        check(len(block)==length,'changing','计算摘要时文件大小变化')
        value.update(block)
    stream.seek(0)
    return value.hexdigest()


@contextmanager
def local_source(path, db, expected=None, *, known=None):
    path = canonical(path)
    ext = path.suffix.lower()
    if ext in ('.part','.download','.crdownload','.tmp'):
        raise FileIssue('incomplete','文件可能仍在下载')
    kind = {'.pdf':'pdf','.png':'png','.jpg':'jpeg','.jpeg':'jpeg'}.get(ext)
    check(kind,'unsupported','仅支持 PDF、PNG 和 JPEG 文件')
    stamp = path_signature(path)
    size = stamp[2]
    maximum = storage.MAX_PDF_BYTES if kind=='pdf' else storage.MAX_IMAGE_BYTES
    check(size>0,'incomplete','文件为空或尚未到齐')
    check(size<=maximum,'too_large','文件大小超限')
    ident = digest(os.fsencode(path))
    root = Path(path.anchor)
    with storage.open_member(root,path.relative_to(root).as_posix(),maximum) as (stream,_):
        check(signature(os.fstat(stream.fileno()),fd=stream.fileno())==stamp,'changing','打开文件时来源变化')
        saved = (db.execute('SELECT stamp,sha FROM sources WHERE id=?',(ident,)).fetchone()
                 if db is not None else known)
        token = json.dumps(stamp)
        if saved and saved[0]==token:
            sha = saved[1]
        else:
            sha = content_digest(stream,size)
        src = Source(path,stream,stamp,kind,ident,sha)
        check(not expected or expected==sha[:20],'changing','文件版本已变化，请重新定位')
        src.verify()
        try:
            yield src
        finally:
            src.verify()
        if db is not None and (not saved or saved[0]!=token):
            db.execute('INSERT OR REPLACE INTO sources VALUES(?,?,?)',(ident,token,sha))
            db.execute('DELETE FROM sources WHERE rowid IN (SELECT rowid FROM sources '
                       'ORDER BY rowid DESC LIMIT -1 OFFSET 4096)')


@contextmanager
def database(root, name, budget, schema):
    with closing(dates.connect(root,name=name,write=True)) as db, db:
        pages = budget//db.execute('PRAGMA page_size').fetchone()[0]
        check(pages>0 and db.execute(f'PRAGMA max_page_count={pages}').fetchone()[0]<=pages,
              'capacity','文件缓存超过预算，请清理或调整容量')
        db.executescript('BEGIN IMMEDIATE;'+schema)
        yield db


CATALOG = """
CREATE TABLE IF NOT EXISTS sources (id TEXT PRIMARY KEY, stamp TEXT, sha TEXT);
CREATE TABLE IF NOT EXISTS entries (key TEXT PRIMARY KEY, payload BLOB, used INTEGER);
"""


class Entries:
    """Cache native page text and navigation by content. Never persist the query."""
    def __init__(self, db, budget):
        self.db = db
        self.remaining = budget//2 - db.execute(
            'SELECT coalesce(sum(length(payload)+256),0) FROM entries').fetchone()[0]

    def read(self, identity, compute):
        key = digest(repr(identity).encode())
        row = self.db.execute('SELECT payload FROM entries WHERE key=?',(key,)).fetchone()
        if row:
            self.db.execute('UPDATE entries SET used=? WHERE key=?',(time.time_ns(),key))
            return json.loads(row[0]),True
        value = compute()
        raw = json.dumps(value,ensure_ascii=False,separators=(',',':')).encode()
        cost = len(raw)+256
        if self.remaining<cost:
            for old,length in self.db.execute('SELECT key,length(payload) FROM entries '
                                              'ORDER BY used LIMIT 128').fetchall():
                self.db.execute('DELETE FROM entries WHERE key=?',(old,))
                self.remaining += length+256
                if self.remaining>=cost:
                    break
        if self.remaining>=cost:
            self.db.execute('INSERT INTO entries VALUES(?,?,?)',(key,raw,time.time_ns()))
            self.remaining -= cost
        return value,False

