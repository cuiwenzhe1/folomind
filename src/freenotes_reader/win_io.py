"""Windows local NTFS handles. Imported only on Windows."""
from contextlib import contextmanager, ExitStack
import ctypes as ct
from ctypes import wintypes as wt
import msvcrt
from functools import lru_cache
import os

from . import host
from .wire import require

kernel = ct.WinDLL('kernel32', use_last_error=True)
create = kernel.CreateFileW
create.argtypes = (wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.LPVOID, wt.DWORD, wt.DWORD, wt.HANDLE)
create.restype = wt.HANDLE
close = kernel.CloseHandle
close.argtypes = (wt.HANDLE,)
close.restype = wt.BOOL
query = kernel.GetFileInformationByHandleEx
query.argtypes = (wt.HANDLE, ct.c_int, wt.LPVOID, wt.DWORD)
query.restype = wt.BOOL


class BasicInfo(ct.Structure):
    _fields_ = [('created', ct.c_int64), ('accessed', ct.c_int64), ('written', ct.c_int64),
                ('changed', ct.c_int64), ('attributes', wt.DWORD)]


def info(handle):
    value = BasicInfo()
    if not query(handle, 0, ct.byref(value), ct.sizeof(value)):
        raise ct.WinError(ct.get_last_error())
    return value


# Never follow a reparse point or recall remote file data. Keep parent handles
# open without FILE_SHARE_DELETE until the final handle has been validated.
READ_ATTRIBUTES = 0x80
GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
SAFE_FLAGS = 0x00200000 | 0x00100000 | 0x02000000
OPEN_EXISTING, OPEN_ALWAYS = 3, 4


@lru_cache(maxsize=1)
def cloud_api():
    try:
        dll = ct.WinDLL('cldapi.dll',winmode=0x800)  # LOAD_LIBRARY_SEARCH_SYSTEM32
        state = dll.CfGetPlaceholderStateFromAttributeTag
        state.argtypes = (wt.DWORD,wt.DWORD)
        state.restype = wt.DWORD
        recall = dll.CfHydratePlaceholder
        recall.argtypes = (wt.HANDLE,ct.c_int64,ct.c_int64,wt.DWORD,wt.LPVOID)
        recall.restype = wt.LONG
        return state,recall
    except (OSError,AttributeError):
        return None


class AttributeTag(ct.Structure):
    _fields_ = [('attrs',wt.DWORD),('tag',wt.DWORD)]


@lru_cache(maxsize=1)
def placeholder_mode():
    if os.name != 'nt':
        return None
    try:
        change = ct.WinDLL('ntdll.dll',winmode=0x800).RtlSetThreadPlaceholderCompatibilityMode
    except (OSError,AttributeError):
        return None
    change.argtypes = (ct.c_byte,)
    change.restype = ct.c_byte
    return change


def attribute_tag(h):
    # Windows can disguise Cloud Files for Python. Expose only for this query.
    entry = AttributeTag()
    change = placeholder_mode()
    previous = change(2) if change else None
    if change and previous < 0:
        raise host.CloudOnly('无法预检云文件属性')
    try:
        if not query(h,9,ct.byref(entry),ct.sizeof(entry)):
            raise ct.WinError(ct.get_last_error())
    finally:
        if change:
            change(previous)
    return entry


def source_stat(path, st):
    # CPython may also report a zero tag for a non-name-surrogate reparse point.
    h = open_handle(path,directory=bool(st.st_file_attributes & 0x10),probe_only=True)
    try:
        entry = attribute_tag(h)
    finally:
        close(h)
    fields = {k:getattr(st,k) for k in dir(st) if k.startswith('st_')}
    fields.update(st_file_attributes=entry.attrs,st_reparse_tag=entry.tag)
    return os.stat_result(st,fields)


def cloud_status(h, *, writable=False):
    entry = attribute_tag(h)
    attrs = entry.attrs
    offline = bool(attrs & (0x1000 | 0x40000 | 0x400000))
    if not attrs & 0x400:
        if offline:
            raise host.CloudOnly('不支持此占位模式，请先下载')
        return False
    require(not writable and host.cloud_tag(entry.tag),'拒绝未知重解析点或重定向写入')
    api = cloud_api()
    if not api:
        raise host.CloudOnly('本机没有可用的云文件接口')
    state = api[0](attrs,entry.tag)
    require(state!=0xffffffff and state & 1,'无法确认 Windows 云文件类型')
    return offline or bool(state & 0x30)


def open_handle(path, access=READ_ATTRIBUTES, *, directory=False, create_lock=False, probe_only=False):
    path = host.local_path(path.absolute())
    h = create(str(path), access, 3, None, OPEN_ALWAYS if create_lock else OPEN_EXISTING,
               SAFE_FLAGS, None)
    if h == wt.HANDLE(-1).value:
        raise ct.WinError(ct.get_last_error())
    try:
        attrs = info(h).attributes
        if cloud_status(h,writable=create_lock) and not probe_only:
            raise host.CloudOnly('资源未完整下载')
        require(bool(attrs & 0x10) == directory, '成员类型异常')
        return h
    except BaseException:
        close(h)
        raise


@contextmanager
def directories(path, leaf_only=False):
    path = host.local_path(path.absolute())
    drive_type = kernel.GetDriveTypeW
    drive_type.argtypes = (wt.LPCWSTR,)
    drive_type.restype = wt.UINT
    kind = drive_type(path.anchor)
    if kind == 1:  # DRIVE_NO_ROOT_DIR
        raise FileNotFoundError('本地磁盘未连接')
    require(kind in (2,3,6), '请选择已连接的本地磁盘')
    with ExitStack() as stack:
        parts = [path] if leaf_only else [*reversed(path.parents), path]
        for part in parts:
            if part.name:
                stack.callback(close, open_handle(part, directory=True))
        yield


@contextmanager
def cloud_handle(path, size):
    with directories(path.parent):
        h = open_handle(path,probe_only=True)
        try:
            actual = ct.c_int64()
            get_size = kernel.GetFileSizeEx
            get_size.argtypes = (wt.HANDLE,ct.POINTER(ct.c_int64))
            get_size.restype = wt.BOOL
            if not get_size(h,ct.byref(actual)):
                raise ct.WinError(ct.get_last_error())
            require(actual.value==size,'云文件大小变化')
            yield h
        finally:
            close(h)


def probe(path, size):
    with cloud_handle(path,size) as h:
        return cloud_status(h)


def hydrate(path, size):
    # Called only by an explicit budgeted fetch. Pin ancestors and target,
    # request the checked range, never change pinning or the sync root.
    with cloud_handle(path,size) as h:
        if not cloud_status(h):
            return
        result = cloud_api()[1](h,0,size,0,None)
        if result<0 or cloud_status(h):
            raise host.CloudOnly('云文件尚未完整取回，请核对客户端后重新预检')


def stream(path, write=False):
    with directories(path.parent):
        if not write:
            # Metadata-only probe before requesting data access. Revalidate
            # attributes on the read handle in case the provider changed state.
            close(open_handle(path))
        h = open_handle(path, GENERIC_READ | (GENERIC_WRITE if write else 0), create_lock=write)
        try:
            fd = msvcrt.open_osfhandle(h, os.O_BINARY | (os.O_RDWR if write else os.O_RDONLY))
        except BaseException:
            close(h)
            raise
        return os.fdopen(fd, 'r+b' if write else 'rb')


def lock_file(path):
    return stream(path, write=True)


def change_ns(path, fd, directory):
    # st_ctime on Windows represents creation time. Use NTFS ChangeTime.
    if fd is not None:
        return info(msvcrt.get_osfhandle(fd)).changed * 100
    h = open_handle(path, directory=directory)
    try:
        return info(h).changed * 100
    finally:
        close(h)


class MemoryStatus(ct.Structure):
    _fields_ = [('length', wt.DWORD), ('load', wt.DWORD), ('total', ct.c_uint64),
                ('remaining', ct.c_uint64 * 6)]


def physical_memory():
    value = MemoryStatus()
    value.length = ct.sizeof(value)
    if not kernel.GlobalMemoryStatusEx(ct.byref(value)):
        raise ct.WinError(ct.get_last_error())
    return value.total
