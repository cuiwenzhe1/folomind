"""Small shared primitives for the observed Freenotes wire format."""
import base64
import hashlib
import os
import re
import struct


def require(cond, msg):
    if not cond:
        raise ValueError(msg)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def unknown_fields(obj, allowed, location, warnings):
    extra = obj.keys() - allowed
    if extra and warnings is not None and len(warnings)<128:
        warnings.add(f'{location} 未识别字段 ' + ','.join(map(str,sorted(extra)[:8])))
    return bool(extra)


def utf8(value):
    require(isinstance(value,bytes),'文本字段应为字节串')
    return value.decode('utf-8')


def safe_id(raw):
    require(isinstance(raw, bytes) and re.fullmatch(rb'[A-Za-z0-9_-]{1,100}', raw),
            '无效的笔记对象编号')
    value = raw.decode('ascii')
    if os.name == 'nt':
        from .host import windows_part
        windows_part(value)
    return value


def var(b, i):
    n = 0
    for j in range(10):
        require(i < len(b), '文件截断')
        c = b[i]
        i += 1
        n |= (c & 127) << (7 * j)
        if c < 128:
            return n, i
    raise ValueError('字段长度不合法')


def fields(b, *, encoded=False):
    require(isinstance(b, bytes), '字段不是字节串')
    i = 0
    while i < len(b):
        start = i
        k, i = var(b, i)
        t, f = k & 7, k >> 3
        require(0 < f < 2**29, '字段编号不合法')
        if t == 0:
            v, i = var(b, i)
        elif t == 2:
            length, i = var(b, i)
            require(i + length <= len(b), '文件截断')
            v = b[i:i + length]
            i += length
        elif t in (1, 5):
            width = 8 if t == 1 else 4
            require(i + width <= len(b), '文件截断')
            v = struct.unpack_from('<d' if t == 1 else '<f', b, i)[0]
            i += width
        else:
            raise ValueError('未支持的字段类型')
        yield (k, v, b[start:i]) if encoded else (f, v)


def F(b):
    return dict(fields(b))


def L(b, k):
    return [v for n, v in fields(b) if n == k]


def qxor_blocks(chunks, size):
    """OneDrive QuickXorHash. Every non-final chunk must end on a 160-byte boundary."""
    x = 0
    consumed = 0
    for data in chunks:
        require(consumed % 160 == 0, '校验分块未对齐')
        consumed += len(data)
        for i in range(0, len(data), 160):
            x ^= int.from_bytes(data[i:i + 160], 'little')
    require(consumed == size, '读取时文件大小变化')
    y = size << 96
    for i, c in enumerate(x.to_bytes(160, 'little')):
        y ^= c << ((11 * i) % 160)
    return base64.b64encode(((y ^ (y >> 160)) % 2**160).to_bytes(20, 'little'))


def qxor(data):
    return qxor_blocks((data,), len(data))
