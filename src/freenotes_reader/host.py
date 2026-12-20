"""Operating system boundaries for local files, workspaces and locks."""
from contextlib import contextmanager
import errno
import os
from pathlib import Path
import re
import stat
import time

from .wire import require

WINDOWS = os.name == 'nt'


class CloudOnly(RuntimeError):
    """Opening the file could recall non-local data."""


def cloud_tag(tag):
    # IO_REPARSE_TAG_CLOUD and CLOUD_1 .. CLOUD_F only. Never name surrogates.
    return (tag & ~0xf000) == 0x9000001a


def cloud_file(st):
    return reparse(st) and cloud_tag(getattr(st,'st_reparse_tag',0))


def redirect_stat(st):
    return reparse(st) and not cloud_file(st)


def placeholder(st):
    # macOS SF_DATALESS and Windows OFFLINE / RECALL_ON_OPEN / RECALL_ON_DATA_ACCESS.
    return bool(getattr(st, 'st_flags', 0) & 0x40000000 or
                getattr(st, 'st_file_attributes', 0) & (0x1000 | 0x40000 | 0x400000))


def reparse(st):
    return bool(getattr(st, 'st_file_attributes', 0) & 0x400)


def source_stat(path):
    st = path.lstat()
    if os.name=='nt' and not st.st_reparse_tag and st.st_file_attributes & (0x400|0x1000|0x40000|0x400000):
        from . import win_io
        return win_io.source_stat(path,st)
    return st


def redirected(path):
    if not WINDOWS:
        return path.is_symlink()
    try:
        return redirect_stat(source_stat(path))
    except FileNotFoundError:
        return False


def windows_part(name):
    require(name and not name.endswith((' ', '.')) and
            not re.search(r'[\x00-\x1f\\/:*?"<>|]', name) and
            not re.fullmatch(r'CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9¹²³]',
                             name.split('.')[0].rstrip(), re.I), 'Windows 路径含保留名称或非法字符')


def local_path(path):
    """Avoid network/device roots, drive-relative paths and alternate streams."""
    path = Path(path)
    if WINDOWS:
        require(not path.drive or (re.fullmatch('[A-Za-z]:',path.drive) and path.root),
                '请选择本地盘符下的文件')
        for part in path.parts[1 if path.anchor else 0:]:
            windows_part(part)
    return path


def source_folder(path):
    """Check a Windows selection before resolving any ancestor junctions."""
    path = local_path(path)
    if WINDOWS:
        from . import win_io
        with win_io.directories(path):
            return path.resolve(strict=True)
    return path


def within(path, parent):
    """Check both lexical nesting and directory aliases on case-insensitive volumes."""
    path, parent = Path(path), Path(parent)
    if path.is_relative_to(parent):
        return True
    try:
        target = parent.lstat()
    except FileNotFoundError:
        return False
    for item in (path,*path.parents):
        try:
            st = item.lstat()
        except FileNotFoundError:
            continue
        if st.st_ino and os.path.samestat(st,target):
            return True
    return False


def overlap(a,b):
    return within(a,b) or within(b,a)


def memory_bytes():
    if hasattr(os,'sysconf'):
        return os.sysconf('SC_PHYS_PAGES') * os.sysconf('SC_PAGE_SIZE')
    if WINDOWS:
        from . import win_io
        return win_io.physical_memory()
    return 0


def change_ns(st, path=None, *, fd=None):
    if not WINDOWS:
        return st.st_ctime_ns
    from . import win_io
    return win_io.change_ns(path, fd, stat.S_ISDIR(st.st_mode))


def stamp(st, path=None, *, fd=None):
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, change_ns(st, path, fd=fd)


def lock_file(path):
    if WINDOWS:
        from . import win_io
        return win_io.lock_file(path)
    return os.fdopen(os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), 'r+b')


def try_lock(stream):
    """Nonblocking. Closing the stream releases the OS lock on either system."""
    if WINDOWS:
        import msvcrt
        os.lseek(stream.fileno(), 0, os.SEEK_SET)
        try:
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            if exc.errno in (errno.EACCES, errno.EDEADLK, errno.EAGAIN):
                raise BlockingIOError('资源正在使用') from exc
            raise
    else:
        import fcntl
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)


def replace(src, dst):
    for attempt in range(3):
        try:
            os.replace(src, dst)
            return
        except PermissionError as exc:
            if getattr(exc,'winerror',None) not in (5,32,33) or attempt == 2:
                raise
            time.sleep(.05 * (attempt+1))


@contextmanager
def directory(path, parent=None):
    """Pin a directory while enumerating. No traversal through redirects."""
    if WINDOWS:
        from . import win_io
        with win_io.directories(path, leaf_only=parent is not None):
            yield path
        return
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    if parent is not None:
        fd = os.open(path.name, flags, dir_fd=parent)
    else:
        fd = os.open(path.anchor, flags)
    try:
        if parent is None:
            for part in path.parts[1:]:
                child = os.open(part, flags, dir_fd=fd)
                os.close(fd)
                fd = child
                if placeholder(os.fstat(fd)):
                    raise CloudOnly('目录尚未下载')
        yield fd
    finally:
        os.close(fd)


def directory_stat(handle):
    return handle.lstat() if WINDOWS else os.fstat(handle)


def entry_stat(entry):
    # Windows DirEntry.stat() may report zero for st_dev / st_ino.
    return source_stat(Path(entry.path)) if WINDOWS else entry.stat(follow_symlinks=False)
