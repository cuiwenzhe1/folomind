"""Bounded, local-only source checks. No claims about the tablet or remote queue."""
from contextlib import contextmanager, ExitStack
from datetime import datetime
from pathlib import Path
import errno
import time

from . import dates, demand, policy, regions, render, trial
from .wire import require


def now():
    return datetime.now(render.TZ).isoformat(timespec='seconds')


def category(error):
    cause = error
    messages = []
    while cause:
        messages.append(str(cause))
        if isinstance(cause, policy.CloudOnly):
            return 'cloud_only'
        if isinstance(cause, trial.SourceOffline):
            return 'offline'
        if isinstance(cause, FileNotFoundError):
            return 'missing'
        if isinstance(cause, NotImplementedError):
            return 'unsupported'
        if isinstance(cause,OSError) and (isinstance(cause,TimeoutError) or
                                         cause.errno in (errno.ENETDOWN,errno.ENETUNREACH,errno.ENOTCONN)):
            return 'offline'
        if isinstance(cause,OSError) and cause.errno==errno.EDEADLK:
            return 'cloud_only'
        if isinstance(cause, BlockingIOError) or getattr(cause, 'winerror', None) in (32,33):
            return 'changing'
        cause = cause.__cause__
    text = ' '.join(messages)
    if any(t in text for t in ('容量','超预算','可用空间过低')):
        return 'capacity'
    if '离线' in text or 'FREENOTES_SOURCE' in text:
        return 'offline'
    if '来源缺失' in text or '等待校验清单' in text or '清单中缺少图片' in text:
        return 'missing'
    if any(t in text for t in ('变化','同步校验','尚未通过','笔记版本不一致','缺少校验信息')):
        return 'changing'
    if any(t in text for t in ('不支持','未识别','底图页码','底图需要密码')):
        return 'unsupported'
    return 'unverified'


def run(function, retries):
    require(0 <= retries <= 3, '重试次数应为 0 至 3')
    for attempt in range(retries+1):
        try:
            data = function()
            break
        except (ValueError,OSError,RuntimeError,KeyError,TypeError,IndexError,AttributeError,OverflowError) as exc:
            state = category(exc)
            if attempt < retries and state in ('changing','missing'):
                time.sleep(.25 * (2**attempt))
                continue
            data = dict(state=state, warning=str(exc).replace('\n',' ')[:120])
            break
    return dict(data, checked=now(), attempts=attempt+1, tablet_latest='unknown')


def stamp(folder, names):
    return {k: dates.local_file(folder / k) for k in names}


@contextmanager
def local_book(source, ident):
    folder = demand.package(source, ident)
    policy.require_local(folder, 'fileHash.dat')
    before = stamp(folder, dates.CORE)
    book = render.Book(folder, local_only=True)
    if any(k.startswith('FNBlocks/') for k in book.hashes) and not any(
            k.startswith('FNPages/') for k in book.hashes):
        raise NotImplementedError('白板请使用 sketch 命令')
    yield book, before
    book.check_local()
    require(before == stamp(folder, dates.CORE), '检查时源文件变化，请重试')


def verify_assets(book, no):
    before = demand.signature(book,no,True)
    for ref in book.images[no]:
        book.get(ref.resource)
    bg,pn = book.pages[no-1][3:5]
    if bg:
        with ExitStack() as stack:
            pdf = render.open_background(book, 'PDFs/'+bg+'.pdf', stack, True)
            require(not pdf.needs_pass and 0<=pn<len(pdf), '底图页码或密码异常')
    require(before==demand.signature(book,no,True),'核对页面时资源变化')


def inspect(source, ident, no=None, *, interval=None, offset=0, limit=5, expected=None, context=False):
    with local_book(source, ident) as (book, snapshot):
        version = book.tokens['fileHash.dat'][:20]
        require(not expected or version==expected, '来源版本变化，请重新定位')
        report = dict(version=version, state='verified_local', scope='layout',
                      manifest_time=datetime.fromtimestamp(snapshot['fileHash.dat'][3]/1e9,
                                                           render.TZ).isoformat(timespec='seconds'))
        if no is None:
            report['pages'] = sum(1 for _ in book.layout())
            return report
        book.model(page=no)
        report.update(page=no, pages=len(book.pages))
        if interval:
            report.update(regions.locate(book, no, *interval, offset, limit))
            if context:
                try:
                    report['pdf_context'] = regions.attach_context(book,no,report['regions'])
                except (OSError,ValueError,RuntimeError) as exc:
                    # Optional background unavailable. Keep verified ink evidence.
                    report['pdf_context'] = category(exc)
        else:
            verify_assets(book, no)
            report['scope'] = 'page_checksums'
            warnings = book.pages[no-1][-1] + book.special
            warnings.extend(w for ref in book.images[no] for w in ref.warnings)
            report['warnings'] = list(dict.fromkeys(warnings))[:10]
            layer = book.pages[no-1][6]
            if layer:
                p,w,h = book.pages[no-1][:3]
                detail = dates.summary(book.get(layer),p[1],w,h,book.offset)
                report['warnings'].extend(detail.pop('warnings'))
                report.update(detail)
        if book.incomplete:
            report['state'] = 'unsupported'
        return report


def png_pixels(path):
    from PIL import Image
    with Image.open(path) as image:
        return image.width * image.height


def batch_regions(root, source, ident, args, interval, cache):
    """One locked selection, one version. Missing layers never mean zero strokes."""
    from .text_index import bounded_pages
    import math
    start, end = interval
    require(not args.highlight or (args.preview and start==end),'高亮预览需指定单日')
    require(0<=args.max_pixels<=4000000,'总像素上限为 4000000')
    require(not args.context and not args.offset,'文字上下文及区域翻页请指定单页')
    rows = []
    count = pixels = reused = 0
    width = 360
    with local_book(source,ident) as (book,_):
        version = book.tokens['fileHash.dat'][:20]
        require(not args.expect_version or args.expect_version==version,'来源版本变化，请重新定位')
        layout = list(book.layout())
        selected = bounded_pages(args.pages,len(layout),16)
        for no in selected:
            *_,w,h,layer = layout[no-1]
            row = dict(page=no)
            rows.append(row)
            try:
                if layer:
                    book.get(layer)
                book.model(page=no)
                data = regions.locate(book,no,start,end,limit=1)
                row.update(matching=sum(data['hits'].values()),count=data['count'])
                if data['regions']:
                    row['clip'] = data['regions'][0]['clip']
                if book.incomplete:
                    row['state'] = 'unsupported'
                for key in ('warnings','unresolved','undated'):
                    if data[key]:
                        row[key] = data[key]
            except (OSError,ValueError,RuntimeError,KeyError,IndexError,TypeError) as exc:
                row['state'] = category(exc)
                continue
            finally:
                book.cache.pop(layer,None)
            if not args.preview or count>=args.preview or (args.highlight and not row['matching']):
                continue
            # Conservative preflight even for a very tall page. Confirm actual size too.
            height = min(3600, math.ceil(width*h/(w+2*render.PAD)))
            if pixels+(width+1)*(height+1)>args.max_pixels:
                row['preview_state'] = 'budget_exceeded'
                continue
            meta = {}
            try:
                path, warnings, _ = demand.page(root,source,ident,no,width,cache,
                    mark=start if args.highlight else None,expected=version,meta=meta,local_only=True)
                size = png_pixels(path)
                if pixels+size>args.max_pixels:
                    row['preview_state'] = 'budget_exceeded'
                    continue
                row['path'] = str(path)
                if warnings:
                    row['warnings'] = list(dict.fromkeys(row.get('warnings',[])+warnings))[:8]
                count += 1
                pixels += size
                reused += int(meta['cache_hit'])
            except (OSError,ValueError,RuntimeError,KeyError,IndexError,TypeError) as exc:
                if category(exc)=='changing':
                    raise
                row['preview_state'] = category(exc)
        require(all(Path(row['path']).is_file() for row in rows if 'path' in row),
                '页图缓存容量不足，请减少预览页数')
    partial = any(any(k in row for k in ('state','undated','unresolved','preview_state')) for row in rows)
    return dict(state='partial' if partial else 'verified_local',version=version,day=start,until=end,
                pages=rows,images=count,pixels=pixels,reused_images=reused)
