"""Normalize text/OCR index errors, keeping corrupt bytes for explicit recovery."""
from functools import wraps
import sqlite3
import stat
import tempfile
from pathlib import Path

from . import host
from .wire import require


def quarantine(root, name):
    # Called only under the workspace write lock, after closing the connection.
    path = root/name
    st = path.lstat()
    require(stat.S_ISREG(st.st_mode) and st.st_nlink==1 and not host.redirected(path)
            and not host.placeholder(st),'索引路径异常，未隔离')
    for suffix in ('-journal','-wal','-shm'):
        item = root/(name+suffix)
        require(not host.redirected(item) and not item.exists(),'仍有 SQLite 附属文件，未隔离')
    folder = root/'quarantine'
    folder.mkdir(mode=0o700,exist_ok=True)
    with host.directory(folder):
        dest = Path(tempfile.mkdtemp(dir=folder))/name
        require(host.stamp(st,path)==host.stamp(path.lstat(),path),'索引变化，未隔离')
        host.replace(path,dest)
    return dest.relative_to(root).as_posix()


def failure(exc, *, clear=False, root=None, name=None):
    code = (getattr(exc,'sqlite_errorcode',0) or 0) & 255
    if code in (sqlite3.SQLITE_NOTADB,sqlite3.SQLITE_CORRUPT):
        if clear:
            backup = quarantine(root,name)
            return dict(state='cleared',scope='database',quarantined=True,backup=backup,
                        warning='损坏的整库已隔离，所有受影响的笔记需按需重建该类索引')
        return dict(state='corrupt_index',warning='索引损坏。显式 --clear 会隔离此类整库，随后需按书重建')
    if code in (sqlite3.SQLITE_BUSY,sqlite3.SQLITE_LOCKED) or 'database is locked' in str(exc):
        return dict(state='busy',warning='索引被占用，请稍后重试')
    if code==sqlite3.SQLITE_FULL:
        return dict(state='capacity',warning='索引超过容量，请检查剩余空间、清理或调整容量')
    return dict(state='index_error',warning='索引不可用，请检查索引和磁盘状态')


def guard_query(query):
    @wraps(query)
    def run(*args,**kwargs):
        try:
            return query(*args,**kwargs)
        except sqlite3.Error as exc:
            result = failure(exc)
            return dict(result,count=0,matches=[],books={},coverage={result['state']:1},
                        date_state='incomplete',tablet_latest='unknown')
    return run
