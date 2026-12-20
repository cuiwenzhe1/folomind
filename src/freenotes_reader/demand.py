"""On-demand rendering. Call with the workspace lock held."""
from contextlib import contextmanager
import json
from pathlib import Path
import re
import stat
import tempfile
import time

from . import host
from . import images, policy, render
from .storage import atomic, read_member, MAX_DATA_BYTES
from .wire import digest, require, safe_id


def package(source, ident):
    require(source is not None, '按需读取需要 FREENOTES_SOURCE，可用 --saved 打开已有副本')
    path = source / (safe_id(ident.encode()) + '.frnote')
    require(not host.redirected(path) and path.is_dir(), '来源缺失或目录异常')
    if (path/'FNBlocks').is_dir() and not (path/'FNPages').is_dir():
        raise NotImplementedError('白板请使用 sketch 命令')
    require((path/'fileHash.dat').is_file(), '按需读取需等待校验清单')
    return path


def signature(book, no, include_pdf):
    """Check only dependencies of this page, including in-place edits."""
    names = set(book.tokens)
    names.update(ref.resource for ref in book.images[no])
    bg = book.pages[no-1][3]
    if include_pdf and bg:
        names.add(f'PDFs/{bg}.pdf')
    stamps = {}
    for name in sorted(names):
        if book.local_only:
            policy.require_local(book.path,name)
        path = book.path / name
        require(not any(host.redirected(p) for p in (book.path, path.parent, path.parent.parent)),
                '数据路径异常')
        st = path.lstat()
        require(stat.S_ISREG(st.st_mode), '数据文件异常')
        stamps[name] = (st.st_size, st.st_mtime_ns, host.change_ns(st,path), policy.placeholder(st))
    return stamps


@contextmanager
def opened(source, ident, no, include_pdf=True, *, local_only=False):
    folder = package(source, ident)
    book = render.Book(folder, local_only=local_only)
    require(not any(k.startswith('FNBlocks/') for k in book.hashes)
            or any(k.startswith('FNPages/') for k in book.hashes), '白板请使用 sketch 命令')
    book.model(page=no)
    before = signature(book, no, include_pdf)
    yield book, before
    after = signature(book, no, include_pdf)
    require(before==after,'读取时源文件有变化，请重试')
    book.check_local()
    if local_only:
        policy.require_local(folder,'fileHash.dat')
    require(book.manifest == read_member(folder, 'fileHash.dat', MAX_DATA_BYTES),
            '读取时源文件有变化，请重试')


@contextmanager
def page_images(root, source, ident, no, *, expected=None, local_only=False):
    """No PDF background or other pages are needed to inspect a screenshot."""
    with tempfile.TemporaryDirectory(dir=root, prefix='.read-') as directory:
        tmp = Path(directory)
        with opened(source, ident, no, False, local_only=local_only) as (book, _):
            version = book.tokens['fileHash.dat'][:20]
            require(not expected or expected==version, '来源版本变化，请重新定位')
            store = images.ImageStore(book, tmp)
            refs = book.images[no]
            warnings = list(book.pages[no-1][-1])
            warnings.extend(f'对象 {r.object} {w}' for r in refs for w in r.warnings)
            note = dict(pages=len(book.pages), images=store.records(refs), version=version,
                        state='unsupported' if book.incomplete else 'verified_local',
                        details=[dict(page=no, warnings=warnings)])
        yield note, tmp


class PageCache:
    """A bounded LRU for disposable PNGs. Never evict user exports or PDFs."""
    def __init__(self, root, budget):
        self.root = root / 'page-cache'
        self.index = self.root / 'index.json'
        self.budget = budget
        require(not host.redirected(self.root) and not host.redirected(self.index), '页图缓存路径异常')
        self.entries = json.loads(self.index.read_bytes()) if self.index.exists() else {}
        self.journal = self.root/'pending.json'
        require(not host.redirected(self.journal),'页图待确认记录路径异常')
        if self.journal.exists():
            pending = json.loads(read_member(self.root,self.journal.name,MAX_DATA_BYTES))
            key,entry = pending['key'],pending['entry']
            path = self.path(key)
            if path.exists():
                require(not host.redirected(path),'页图待确认路径异常')
                if (path.lstat().st_size==entry['bytes'] and
                        digest(read_member(self.root,path.name,MAX_DATA_BYTES))==entry['sha']):
                    self.entries[key] = entry
                    self.save()
            # A different file stays untouched and is never adopted.
            self.journal.unlink()

    def path(self, key):
        require(re.fullmatch('[a-f0-9]{64}', key), '页图索引异常')
        return self.root / (key + '.png')

    def verified(self, key):
        path = self.path(key)
        if not path.exists() or host.redirected(path):
            return False
        st = path.lstat()
        meta = self.entries[key]
        return (stat.S_ISREG(st.st_mode) and st.st_size == meta['bytes'] <= MAX_DATA_BYTES
                and digest(read_member(self.root, path.name, MAX_DATA_BYTES)) == meta['sha'])

    def save(self):
        atomic(self.index, json.dumps(self.entries, ensure_ascii=False).encode())

    def trim(self, extra=0):
        total = sum(item['bytes'] for item in self.entries.values())
        for key in sorted(self.entries, key=lambda k: self.entries[k]['time']):
            if total + extra <= self.budget:
                break
            if self.verified(key):
                self.path(key).unlink()
            # Disown files changed outside Reader, never unlink them.
            total -= self.entries.pop(key)['bytes']

    def get(self, key):
        if key not in self.entries:
            return None
        if self.entries[key]['bytes'] > self.budget or not self.verified(key):
            return None
        entry = self.entries[key]
        entry['time'] = time.time_ns()
        self.trim()
        self.save()
        return self.path(key), entry['warnings'], entry['days']

    def previous(self, ident, no):
        candidates = sorted(self.entries, key=lambda k:self.entries[k].get('created',0), reverse=True)
        for key in candidates:
            entry = self.entries[key]
            if (entry.get('id') == ident and entry.get('page') == no and not entry.get('clip')
                    and not entry.get('highlight') and not entry.get('incomplete') and self.verified(key)):
                return dict(path=str(self.path(key)), **entry)
        return None

    def put(self, key, png, warnings, days, **metadata):
        require(len(png) <= self.budget, '单页超过页图预算，请调小 --width 或增大 cache_mib')
        path = self.path(key)
        require(not host.redirected(path), '缓存路径异常')
        if path.exists() and key not in self.entries:
            # Old, unjournaled caches cannot prove ownership. Serve an exact
            # re-render but do not register this file for automatic deletion.
            st = path.lstat()
            if (stat.S_ISREG(st.st_mode) and st.st_size==len(png)<=MAX_DATA_BYTES
                    and read_member(self.root,path.name,MAX_DATA_BYTES)==png):
                return path,[*warnings,'相同页图未登记，保留原文件'],days
            raise ValueError('页图缓存有外部改动，已保留，请检查 page-cache')
        require(not path.exists() or self.verified(key),
                '页图缓存有外部改动，已保留，请检查 page-cache')
        self.entries.pop(key, None)
        self.trim(len(png))
        entry = dict(sha=digest(png), bytes=len(png), warnings=warnings,
                     days=days, time=time.time_ns(), created=time.time_ns(), **metadata)
        atomic(self.journal,json.dumps(dict(key=key,entry=entry),ensure_ascii=False).encode())
        atomic(path, png)
        self.entries[key] = entry
        self.save()
        self.journal.unlink()
        return path, warnings, days


def page(root, source, ident, no, width, cache, clip=None, *, mark=None, expected=None, meta=None, local_only=False):
    with opened(source, ident, no, local_only=local_only) as (book, stamp):
        version = book.tokens['fileHash.dat'][:20]
        require(not expected or version == expected, '来源版本变化，请重新定位')
        if local_only and book.incomplete:
            raise NotImplementedError(f'第 {no} 页未完整支持，' + book.incomplete[0][1])
        if meta is not None:
            meta.update(version=version, pages=len(book.pages), state='verified_local')
        def key():
            inputs = (render.render_key(), book.path, book.tokens['fileHash.dat'], no, width, clip, mark, stamp)
            return digest(repr(inputs).encode())
        cached = cache.get(key())
        if meta is not None:
            meta['cache_hit'] = bool(cached)
        if cached:
            return cached
        with tempfile.TemporaryDirectory(dir=root, prefix='.read-') as tmp:
            rendered = render.render_one(book, no, width, Path(tmp), clip, mark)
    return cache.put(key(), *rendered, id=ident, page=no, clip=clip, width=width,
                     version=version, highlight=mark, incomplete=bool(book.incomplete))
