"""Bounded reads from a package and atomic writes to the private workspace."""
import os
import stat
import tempfile
from contextlib import contextmanager
from pathlib import Path

from . import host
from .wire import require

MAX_IMAGE_BYTES = 32 * 1024**2
MAX_DATA_BYTES = 64 * 1024**2
MAX_PDF_BYTES = 512 * 1024**2


def _stream(root, parts):
    if host.WINDOWS:
        from . import win_io
        for part in parts:
            host.windows_part(part)
        return win_io.stream(root.joinpath(*parts))
    flags = os.O_RDONLY | os.O_NOFOLLOW
    fd = os.open(root, flags | os.O_DIRECTORY)
    try:
        for part in parts[:-1]:
            child = os.open(part, flags | os.O_DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = child
        return os.fdopen(os.open(parts[-1], flags | os.O_NONBLOCK, dir_fd=fd), 'rb')
    finally:
        os.close(fd)


@contextmanager
def open_member(root, name, limit):
    parts = name.split('/')
    require(all(p not in ('', '.', '..') and '\\' not in p for p in parts), '文件路径越界')
    with _stream(root, parts) as f:
        st = os.fstat(f.fileno())
        require(stat.S_ISREG(st.st_mode) and 0 < st.st_size <= limit, '文件类型或大小异常')
        yield f, st.st_size


def read_member(root, name, limit):
    with open_member(root, name, limit) as (f, size):
        data = f.read(size + 1)
        require(len(data) == size, '读取时文件大小变化')
        return data


def atomic(path, data):
    path.parent.mkdir(exist_ok=True, parents=True)
    f = tempfile.NamedTemporaryFile(dir=path.parent, prefix='.fn-', delete=False)
    try:
        with f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        host.replace(f.name, path)
    finally:
        Path(f.name).unlink(missing_ok=True)
