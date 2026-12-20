"""Explicit File Provider reads. Never called by search, indexing or scheduled sync."""
import stat

from . import dates, demand, evidence, host, policy, render, sketch, text_index
from .storage import open_member
from .wire import require, safe_id


def local_windows_path(st):
    if host.WINDOWS:
        require(not host.redirect_stat(st),'拒绝重解析点，请选择普通本地副本')
        if host.placeholder(st) and not (host.cloud_file(st) and stat.S_ISREG(st.st_mode)):
            raise policy.CloudOnly('请先下载目录或不支持的占位文件')


class Request:
    def __init__(self, folder, max_mib, dry_run):
        self.folder = folder
        self.limit = max_mib*policy.MIB
        self.dry_run = dry_run
        self.requested = 0
        self.files = 0

    def stage(self, names, stage, *, max_total=None):
        """Preflight the whole stage before opening its first placeholder."""
        pending = {}
        total = 0
        for name in sorted(set(names)):
            size,cloud = self.metadata(name)
            total += size
            require(max_total is None or total<=max_total,'所选资源过大，请用 --block 缩小范围')
            if cloud:
                pending[name] = size
        size = sum(pending.values())
        if not size:
            return None
        if self.dry_run or self.requested+size>self.limit:
            return dict(state='budget_exceeded' if self.requested+size>self.limit else 'preview',
                        stage=stage,needed_bytes=size,needed_files=len(pending),
                        partial_estimate=stage!='assets')
        for name,length in pending.items():
            self.take(name,length)
        return None

    def metadata(self,name):
        path = self.folder
        root = host.source_stat(path)
        local_windows_path(root)
        require(stat.S_ISDIR(root.st_mode),'来源目录异常')
        cloud = policy.placeholder(root)
        for part in name.split('/'):
            require(part not in ('','.','..') and '\\' not in part,'资源路径异常')
            if host.WINDOWS:
                host.windows_part(part)
            path = path/part
            st = host.source_stat(path)
            local_windows_path(st)
            require(not stat.S_ISLNK(st.st_mode),'资源路径异常')
            cloud |= policy.placeholder(st)
        require(stat.S_ISREG(st.st_mode) and 0<st.st_size<=render.limit_for(name),
                '资源类型或大小异常')
        if host.WINDOWS and host.cloud_file(st):
            from . import win_io
            cloud = win_io.probe(path,st.st_size)
        return st.st_size,cloud

    def take(self,name,length):
        require(self.requested+length<=self.limit,'超出总预算')
        # Only the normal bounded read can request materialization. No provider
        # preferences, pinning flags, credentials or original bytes are changed.
        self.requested += length
        self.files += 1
        if host.WINDOWS:
            from . import win_io
            win_io.hydrate(self.folder/name,length)
        with open_member(self.folder,name,length) as (stream,actual):
            require(actual==length,'读取时资源大小变化')
            remaining = actual
            while remaining:
                block = stream.read(min(remaining,256*1024))
                require(block,'读取时资源变化')
                remaining -= len(block)
        policy.require_local(self.folder,name)


def prepare(request, source, ident, no, ink_only, expected):
    blocked = request.stage(dates.CORE,'layout')
    if blocked:
        return blocked
    with evidence.local_book(source,ident) as (book,_):
        version = book.tokens['fileHash.dat'][:20]
        require(not expected or expected==version,'来源版本变化，请重新定位')
        layout = list(book.layout())
        ink_pages = [n for n,entry in enumerate(layout,1) if entry[-1]]
        info = dict(version=version,pages=len(layout),ink_pages=ink_pages[:10],
                    ink_page_count=len(ink_pages))
        if no is None:
            return dict(info,state='verified_local',scope='layout')
        require(1<=no<=len(layout),'页码超出范围')
        info['page'] = no
        layer = layout[no-1][-1]
        if layer:
            require(layer in book.hashes,'缺少校验信息，笔画层待同步')
            blocked = request.stage([layer],'ink')
            if blocked:
                return dict(info,**blocked)
        if ink_only:
            p,w,h = layout[no-1][2:5]
            detail = (dates.summary(book.get(layer),p[1],w,h,book.offset)
                      if layer else render.InkStats().detail())
            return dict(info,state='verified_local',scope='ink',**detail)
        book.model(page=no)
        if book.incomplete:
            raise NotImplementedError(book.incomplete[0][1])
        assets = {ref.resource for ref in book.images[no]}
        bg = book.pages[no-1][3]
        if bg:
            assets.add('PDFs/'+bg+'.pdf')
        require(assets<=book.hashes.keys(),'缺少校验信息，页面资源待同步')
        blocked = request.stage(assets,'assets')
        if blocked:
            return dict(info,**blocked)
        if request.dry_run:
            return dict(info,state='local_available',scope='asset_metadata',needed_bytes=0,needed_files=0)
        evidence.verify_assets(book,no)
        return dict(info,state='verified_local',scope='page_checksums')


def prepare_sketch(request, selection, expected, *, whole=False, images=False):
    # The local manifest is the authority for every requested path.
    book = render.Book(request.folder,local_only=True)
    version = book.tokens['fileHash.dat'][:20]
    require(not expected or expected==version,'来源版本变化，请重新定位')
    blocks,_ = sketch.layout(book)
    if selection or whole:
        coords,names = sketch.selected_files(book,blocks,selection)
    else:
        names = {'layerInfo.dat'} & book.hashes.keys()
    require(names,'所选范围没有可取回的文件')
    info = dict(format='sketch',scope='block_ink' if selection or whole else 'layers',
                version=version,selected_files=len(names))
    book.check_local()
    blocked = request.stage(names,'sketch',max_total=sketch.MAX_BYTES)
    if blocked:
        return {**info,**blocked,'partial_estimate':images}
    if not request.dry_run:
        for name in names:
            book.get(name)
            book.cache.pop(name,None)
    book.check_local()
    if images:
        pending = prepare_objects(request,book,coords,blocks,info)
        if pending:
            return {**info,**pending}
    if request.dry_run:
        return dict(info,state='local_available',needed_bytes=0,needed_files=0)
    return dict(info,state='verified_local')


def prepare_objects(request,book,coords,blocks,info):
    """Read visible object indexes first. Only their validated references can be fetched."""
    from .sketch_images import Objects
    info['scope'] = 'block_assets'
    states = {k:sketch.file_state(book,k) for k in ('layerInfo.dat',) if k in book.hashes}
    order = sketch.layer_order(book,states,set())
    require(order is not None,'缺少白板图层配置，无法确认可见对象')
    objects = set()
    for xy in coords:
        for layer,cid in blocks[xy][1].items():
            name = f'FNBlocksObject/{cid}.dat'
            if name in book.hashes:
                require(layer in order,'对象图层未知')
                if order[layer] is not None:
                    objects.add(name)
    info['selected_objects'] = len(objects)
    book.check_local()
    blocked = request.stage(objects,'objects',max_total=16*policy.MIB)
    if blocked:
        return blocked
    assets = Objects(None)
    assets.load(book,coords,blocks,order,sketch.file_state)
    info.update(selected_images=len(assets.resources),text_objects=len(assets.texts))
    require(not assets.incomplete_refs,'对象索引未完整解析，无法确定所需图片')
    # An unknown object or text format must not produce a clean bill of health.
    if assets.warnings:
        info['warnings'] = sorted(assets.warnings)[:5]
    blocked = request.stage(assets.resources,'assets',max_total=render.images.MAX_BOOK_BYTES)
    if blocked:
        return blocked
    if not request.dry_run:
        for name in assets.resources:
            book.get(name)
    book.check_local()
    if assets.text_gaps:
        return dict(state='partial')
    return None


def verify_selected(book,layout,pages,args):
    """Explicitly selected pages outside the priority index remain on demand."""
    hits,issues = [],{}
    for no in pages:
        _,_,page,w,h,layer = layout[no-1]
        if not layer:
            continue
        info = dates.summary(book.get(layer),page[1],w,h,book.offset)
        book.cache.pop(layer,None)
        if info['date_issue']:
            issues[no] = info['date_issue']
        if args.day and any(str(args.day)<=day<=str(args.until or args.day) for day in info['days']):
            hits.append(no)
    result = dict(scope='selection',incomplete_pages=len(issues))
    if args.day:
        result.update(date_state=dates.coverage_state(hits,issues),pages=dates.ranges(hits),
                      day=str(args.day),until=str(args.until or args.day),hit_pages_total=len(hits))
    return result


def batch(request,source,ident,args,indexed):
    """One local manifest, one complete preflight, no layout or asset recall."""
    with evidence.local_book(source,ident) as (book,snapshot):
        version = book.tokens['fileHash.dat'][:20]
        require(not args.expect_version or args.expect_version==version,'来源版本变化，请重新定位')
        layout = list(book.layout())
        try:
            pages = text_index.bounded_pages(args.pages,len(layout),64)
        except ValueError as exc:
            return dict(state='invalid',warning=str(exc))
        layers = {}
        for no in pages:
            layer = layout[no-1][-1]
            if layer:
                require(layer in book.hashes,'缺少校验信息，笔画层待同步')
                layers.setdefault(layer,[]).append(no)
        pending = {}
        for name,numbers in layers.items():
            try:
                size,cloud = request.metadata(name)
            except (ValueError,OSError,RuntimeError) as exc:
                return dict(state=evidence.category(exc),scope='ink',failed_pages=dates.ranges(numbers),
                            needed_bytes=None,partial_estimate=True)
            if cloud:
                pending[name] = size
        needed = sum(pending.values())
        info = dict(scope='ink',version=version,pages=dates.ranges(pages),
                    selected_pages=len(pages),needed_bytes=needed,needed_files=len(pending),
                    local_files=len(layers)-len(pending),empty_pages=len(pages)-sum(map(len,layers.values())))
        if needed>request.limit:
            return dict(info,state='budget_exceeded')
        if request.dry_run:
            return dict(info,state='preview' if pending else 'local_available')
        def check_version():
            require(snapshot==evidence.stamp(book.path,dates.CORE),'读取时来源变化，请重新定位')
        queue = list(pending)
        for index,name in enumerate(queue):
            size = pending[name]
            check_version()
            try:
                actual,cloud = request.metadata(name)
                require(actual==size,'读取时资源大小变化')
                if cloud:
                    request.take(name,size)
            except (ValueError,OSError,RuntimeError) as exc:
                check_version()
                remaining = [p for key in queue[index:] for p in layers[key]]
                return dict(info,state=evidence.category(exc),failed_pages=dates.ranges(layers[name]),
                            retry_pages=dates.ranges(remaining))
        check_version()
        if not indexed:
            checked = verify_selected(book,layout,pages,args)
            return dict(info,state='partial' if checked['incomplete_pages'] else 'verified_local',recheck=checked)
        return dict(info,state='local_available')


def fetch(get_source, ident, args, *, indexed=False):
    require(1<=args.max_mib<=512,'读取上限应在 1 到 512 MiB 之间')
    if args.pages is not None:
        if (not args.ink_only or args.images or not args.trial or
                (not args.dry_run and not args.expect_version) or
                (args.max_bytes is not None and not 0<=args.max_bytes<=512*policy.MIB) or
                (args.until and (not args.day or args.until<args.day))):
            return dict(state='invalid',warning='批量需 trial、--ink-only、有效范围，取回需 --expect-version')
    else:
        require(args.max_bytes is None and not args.day and not args.until,'批量参数需要 --pages')
    require(not args.ink_only or args.page is not None or args.pages is not None,'--ink-only 需要指定页码')
    require(not args.images or args.block or args.sketch,'--images 需要 --block 或 --sketch')
    request = Request(None,args.max_mib,args.dry_run)
    if args.max_bytes is not None:
        request.limit = min(request.limit,args.max_bytes)

    def retrieve():
        source = get_source()
        if args.block or args.layers or args.sketch:
            request.folder = source / (safe_id(ident.encode())+'.frnote')
            return prepare_sketch(request,args.block,args.expect_version,whole=args.sketch,images=args.images)
        request.folder = demand.package(source,ident)
        if args.pages is not None:
            return batch(request,source,ident,args,indexed)
        return prepare(request,source,ident,args.page,args.ink_only,args.expect_version)

    # Do not retry network reads: every retry would spend the budget again.
    result = evidence.run(retrieve,0)
    result.update(requested_files=request.files,requested_bytes=request.requested,
                  max_bytes=request.limit,dry_run=args.dry_run)
    return result
