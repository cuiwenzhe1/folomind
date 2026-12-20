"""Read local, manifest-verified sketch ink in sparse, signed grid coordinates."""
from collections import Counter
import io
import math
import stat
import tempfile
from pathlib import Path

from . import host
from . import policy, render, sketch_images, sketch_map
from .sketch_copies import sample_variant
from .wire import F, digest, require, safe_id, unknown_fields

SKETCH_VERSION = 6
MAX_BLOCKS = 20000
MAX_LAYERS = 128
MAX_FILES = 4096
MAX_BYTES = 48 * policy.MIB
MAX_SPAN = 50000


def signed(value):
    require(isinstance(value,int) and (0<=value<2**32 or 2**64-2**31<=value<2**64),
            '分块坐标无效')
    return ((value+2**31) % 2**32)-2**31


def layout(book, warnings=None):
    doc = F(book.get('document.dat'))
    meta = F(book.get('metadata.dat'))
    require(doc[2]==meta[1]==book.path.stem.encode(),'笔记版本不一致')
    if doc.get(3)!=1 or meta.get(2)!=1 or 5 not in doc or 4 in doc:
        raise NotImplementedError('文档格式与分块索引不一致')
    blocks, ids, names = {}, set(), set()
    for raw in render.bounded_fields(doc[5],1,MAX_BLOCKS,'分块数量超限'):
        block = F(raw)
        key = safe_id(block[1])
        pos = F(block.get(2,b''))
        xy = signed(pos.get(1,0)),signed(pos.get(2,0))
        require(key not in ids and xy not in blocks, f'块 {xy} 编号或坐标重复')
        unknown_fields(block,{1,2,3,4},f'块 {xy}',warnings)
        unknown_fields(pos,{1,2},f'块 {xy} 坐标',warnings)
        ids.add(key)
        layers = {}
        if block.get(3):
            layers[''] = safe_id(block[3])
        for pair in render.bounded_fields(raw,4,MAX_LAYERS,'图层数量超限'):
            entry = F(pair)
            unknown_fields(entry,{1,2},f'块 {xy} 图层映射',warnings)
            layer = safe_id(entry[1])
            require(layer not in layers, f'块 {xy} 图层重复')
            layers[layer] = safe_id(entry[2])
        for value in layers.values():
            name = f'FNBlocks/{value}.dat'
            require(name not in names, f'块 {xy} 内容编号重复')
            require(name in book.hashes,f'块 {xy} 缺少校验信息')
            names.add(name)
            require(len(names)<=MAX_FILES, '分块文件数量超限')
        blocks[xy] = (block[1],layers)
    return blocks,names


def file_state(book, name):
    try:
        st = policy.require_local(book.path,name)
    except policy.CloudOnly:
        return 'cloud_only'
    except FileNotFoundError:
        return 'missing'
    require(stat.S_ISREG(st.st_mode) and 0<st.st_size<=render.limit_for(name),'分块成员文件异常')
    return host.stamp(st,book.path/name)


def layer_order(book, states, warnings):
    name = 'layerInfo.dat'
    if name not in states or isinstance(states[name],str):
        warnings.add('图层配置不可用，仅按主层预览，无法核实可见性')
        return None
    raw = book.get(name)
    info = F(raw)
    require(2 in info,'图层配置缺少主层')
    main = F(info[2])
    unknown_fields(info,{1,2,3},name,warnings)
    unknown_fields(main,{1,2,3,4},name+' 主层',warnings)
    require(main.get(3,0) in (0,1),'主层可见性异常')
    order = {'':main.get(4,0) if main.get(3,0) else None}
    for item in render.bounded_fields(raw,3,MAX_LAYERS,'图层数量超限'):
        layer = F(item)
        key = safe_id(layer[1])
        unknown_fields(layer,{1,2,3,4,5,6},name+' 图层 '+key,warnings)
        require(key not in order,'图层编号重复')
        require(layer.get(5,0) in (0,1),'图层可见性异常')
        order[key] = layer.get(6,0) if layer.get(5,0) else None
    require(all(v is None or isinstance(v,int) for v in order.values()),'图层顺序异常')
    return order


def indexed(raw, block_id, content_id, layer, xy, warnings):
    head = F(raw)
    require(head.get(1)==content_id.encode() and head.get(2)==block_id,
            f'块 {xy} 内容与块编号不一致')
    require(head.get(4,b'')==layer.encode(),f'块 {xy} 图层编号不一致')
    unknown_fields(head,{1,2,3,4,5},f'块 {xy}',warnings)
    if 5 in head:
        warnings.add(f'块 {xy} 未渲染字体文本')
    local = set()
    for entry in render.bounded_fields(raw,3,render.MAX_STROKES,'分块笔画过多'):
        item = F(entry)
        idx = F(item[2])
        unknown_fields(item,{1,2},f'块 {xy} 笔画条目',warnings)
        unknown_fields(idx,{1,2,3},f'块 {xy} 笔画索引',warnings)
        require(idx.get(2)==block_id and idx.get(3,b'')==layer.encode(),
                f'块 {xy} 笔画归属冲突')
        key = safe_id(item[1])
        stroke = F(idx[1])
        require(stroke.get(1)==item[1] and key not in local,f'块 {xy} 笔画编号冲突')
        local.add(key)
        require(all(k in stroke for k in (2,3,4)),f'块 {xy} 笔画属性缺失')
        payload = F(stroke[4])
        label = f'块 {xy} 笔画 {key}'
        unknown_fields(stroke,{1,2,3,4,5},label,warnings)
        unknown_fields(payload,{1,2,3,4,6},label+' 内容',warnings)
        unknown_fields(F(stroke[3]),{1,2,3,4,5,6},label+' 变换',warnings)
        date = render.day(F(payload.get(3,b'')).get(1))
        yield key,idx,stroke,date


def selected_files(book, blocks, selection):
    coords = set(map(tuple,selection)) if selection else set(blocks)
    require(coords<=blocks.keys(),'所选坐标不在白板索引中')
    names = {f'FNBlocks/{cid}.dat' for xy in coords for cid in blocks[xy][1].values()}
    if 'layerInfo.dat' in book.hashes:
        names.add('layerInfo.dat')
    return coords,names


def scan(folder, *, selection=None, expected=None, previous=None, keep=False, assets=None, skip_conflicts=False):
    """Never materialize a placeholder. Cache only a summary bound to all source stamps."""
    book = render.Book(folder,local_only=True)
    version = book.tokens['fileHash.dat'][:20]
    require(not expected or expected==version,'来源版本变化，请重新定位')
    warnings, object_warnings = set(), set()
    blocks,all_names = layout(book,warnings)
    coords,names = selected_files(book,blocks,selection)

    def snapshot():
        return {name:file_state(book,name) for name in sorted(names)}
    before = snapshot()
    stamp = digest(repr((SKETCH_VERSION,skip_conflicts,render.render_key(),folder,book.tokens,before)).encode())

    def verify():
        book.check_local()
        require(before==snapshot(),'分块读取时来源变化，请重试')
    if previous and previous.get('stamp')==stamp and not keep:
        verify()
        return previous, []
    order = layer_order(book,before,warnings)
    counts = Counter()
    stats = render.InkStats()
    seen = {}
    variants = {}
    conflicts = set()
    drawings = []
    rows = []
    used = 0
    objects = sum(k.startswith('FNBlocksObject/') for k in book.hashes)
    if assets is not None:
        assets.load(book,coords,blocks,order,file_state)
        object_warnings.update(assets.warnings)
        if any(k.startswith('FNBlocksObject/') and k.replace('FNBlocksObject/','FNBlocks/',1)
               not in all_names for k in book.hashes):
            assets.incomplete_refs = True
            object_warnings.add('有独立对象文件无法匹配分块索引')
    elif objects:
        object_warnings.add('存在独立对象文件，预览不包含图片和文本对象')
    if any(k.startswith('FNBlocks/') and k not in all_names for k in book.hashes):
        warnings.add('清单含索引未引用的分块文件')
    for xy in sorted(coords,key=lambda k:(k[1],k[0])):
        block_id,layers = blocks[xy]
        if not layers:
            continue
        keys = []
        gaps = Counter()
        loaded = 0
        for layer,cid in layers.items():
            name = f'FNBlocks/{cid}.dat'
            if (order is None and layer) or (order is not None and layer not in order):
                gaps['unknown_layer'] += 1
                continue
            rank = 0 if order is None else order[layer]
            if rank is None:
                counts['hidden'] += 1
                continue
            state = before[name]
            if isinstance(state,str):
                gaps[state] += 1
                continue
            used += state[2]
            require(used<=MAX_BYTES,'分块数据过大，请用 --block 缩小范围')
            raw = book.get(name)
            book.cache.pop(name,None)
            loaded += 1
            for key,idx,_,date in indexed(raw,block_id,cid,layer,xy,warnings):
                identity = layer,key
                keys.append(identity)
                counts['records'] += 1
                require(counts['records']<=render.MAX_STROKES,'白板笔画过多，请用 --block 缩小范围')
                data = idx[1]
                if identity not in seen:
                    seen[identity] = data,date,rank,xy
                    continue
                old,_,_,origin = seen[identity]
                counts['duplicates'] += 1
                if old == data or variants.get(identity) == data or identity in conflicts:
                    continue
                if identity not in variants and sample_variant(old,data):
                    variants[identity] = data
                    continue
                require(skip_conflicts,f'块 {origin} 与 {xy} 同层同编号笔画内容冲突，请单独选择块或用 --skip-conflicts')
                conflicts.add(identity)
        counts.update(gaps)
        counts['loaded'] += loaded
        rows.append(dict(block=list(xy),files=len(layers),loaded=loaded,keys=keys,gaps=dict(gaps)))

    # Resolve all copies before painting or indexing. A late conflict must
    # remove the first occurrence too, including dates on every affected block.
    visible = {}
    for identity,(data,date,rank,_) in seen.items():
        if identity in conflicts:
            continue
        item = next(render.drawable_ink([({1:data},F(data),date)],stats),None)
        if item:
            visible[identity] = item[-1]
            if keep:
                drawings.append((rank,item))
    for row in rows:
        keys = row.pop('keys')
        row.update(strokes=sum(k in visible for k in keys),
                   days=sorted({visible[k] for k in keys if visible.get(k)}))
        skipped = sum(k in conflicts for k in keys)
        if skipped:
            row['gaps']['conflicts'] = skipped
    verify()
    if variants.keys()-conflicts:
        warnings.add('已合并仅采样点附加字段不同的副本，原生效果待核对')
    if conflicts:
        warnings.add('同编号笔画内容冲突，已排除全部相关副本及日期')
    if stats.undated:
        warnings.add('部分可见笔画没有可靠日期')
    warnings.update(stats.warnings)
    if counts['unknown_layer']:
        warnings.add('有图层未能匹配，仅显示已知图层')
    gaps = {k:counts[k] for k in ('missing','cloud_only','unknown_layer') if counts[k]}
    if conflicts:
        gaps['conflicts'] = len(conflicts)
    report = dict(format='sketch',unique_ids=len(seen),sample_variants=len(variants.keys()-conflicts),
                  scope='ink',version=version,stamp=stamp,
                  ink_state='partial' if gaps or warnings else 'verified_local',
                  state='partial' if gaps or warnings or object_warnings else 'verified_local',
                  blocks=len(blocks),content_files=len(all_names),objects=objects,
                  selected_files=sum(r['files'] for r in rows),loaded_files=counts['loaded'],
                  hidden_files=counts['hidden'],visibility='unknown' if order is None or counts['unknown_layer'] else 'known',
                  records=counts['records'],duplicates=counts['duplicates'],strokes=stats.visible,
                  undated=stats.undated,days=sorted(stats.days),gaps=gaps,rows=rows,
                  warnings=sorted(warnings | object_warnings)[:10])
    if assets is not None:
        report.update(scope='ink_images' if assets.store else 'ink_object_metadata',
                      images=len(assets.refs),object_files=assets.files,
                      selected_objects=assets.expected,text_objects=len(assets.texts),
                      image_files=len(assets.resources),references_partial=assets.incomplete_refs,
                      asset_gaps=dict(Counter(v for v in assets.stamps.values() if isinstance(v,str))),
                      object_gaps=assets.gaps)
        if assets.gaps or assets.incomplete_refs:
            report['state'] = 'partial'
    return report,drawings


def raster(drawings, width, clip, mark, assets=None, labels=None):
    left,top,w,h = sketch_map.frame(drawings,assets)
    require(max(w,h)<=MAX_SPAN, '画布跨度过大，请用 --block 选择相邻块')
    # One common translation preserves cross-block geometry even with negative indices.
    layers = {}
    for rank,item in drawings:
        layers.setdefault(rank,[]).append(item)
    if assets:
        for rank,_,_,_ in assets.texts:
            layers.setdefault(rank,[])
        for rank,_,_ in assets.refs:
            layers.setdefault(rank,[])
    with render.pdf.open() as doc:
        sheet = doc.new_page(width=w,height=h)
        for rank,items in sorted(layers.items()):
            if assets:
                assets.draw(sheet,rank,left,top)
            if not items:
                continue
            buf = io.BytesIO()
            canvas = render.Canvas(buf,pagesize=(w,h),invariant=1)
            canvas.translate(-left,h+top)
            canvas.scale(1,-1)
            items.sort(key=lambda item:item[0].get(1,0)!=2)
            render.paint_ink(canvas,items)
            if mark:
                render.paint_ink(canvas,items,mark)
            canvas.showPage()
            canvas.save()
            with render.pdf.open(stream=buf.getvalue(),filetype='pdf') as ink:
                sheet.show_pdf_page(sheet.rect,ink,0,keep_proportion=False)
        if labels:
            sketch_map.annotate(sheet,labels)
        return render.page_png(sheet,width,clip)


def inspect(folder, args, cache=None):
    if getattr(args,'cmd',None)=='sketch':
        metadata = args.preflight or args.text or args.find is not None or args.regions
        mapping = args.overview or args.region is not None or args.regions
        require(not args.expect_map or mapping,'--expect-map 需要区域或全景模式')
        require(not mapping or not args.clip,'区域模式不能另选 --clip')
        if metadata:
            require(not args.render and not args.images,'元数据模式不支持 --render 或 --images')
            require(args.regions or not args.day,'文本和资源检查不按笔画日期过滤')
            return preview(folder,args,cache,sketch_images.Objects(None))
    if getattr(args,'images',False):
        require(args.render,'--images 需要 --render')
        with tempfile.TemporaryDirectory(dir=cache.root.parent,prefix='.sketch-') as tmp:
            return preview(folder,args,cache,sketch_images.Objects(Path(tmp)))
    return preview(folder,args,cache,None)


def preview(folder, args, cache, assets):
    draw = getattr(args,'render',False)
    require(draw or not (getattr(args,'clip',None) or getattr(args,'mark_day',None)),
            '局部预览和高亮需要 --render')
    mapping = getattr(args,'regions',False) or getattr(args,'overview',False) or getattr(args,'region',None) is not None
    result,items = scan(folder,selection=getattr(args,'block',None),
                        expected=args.expect_version,keep=draw or mapping,assets=assets,
                        skip_conflicts=getattr(args,'skip_conflicts',False))
    stamp = result.pop('stamp')
    rows = result.pop('rows')
    if getattr(args,'day',None):
        start,end = args.day.isoformat(),(args.until or args.day).isoformat()
        rows = [row for row in rows if any(start<=d<=end for d in row['days'])]
        items = [(rank,item) for rank,item in items if item[-1] and start<=item[-1]<=end]
        result.update(day=start,until=end)
        if assets and (assets.refs or assets.texts):
            result['warnings'].append('日期筛选仅适用于笔画，图片与文字保留作上下文')
        if draw:
            result['matched_strokes'] = len(items)
    labels = None
    clip = getattr(args,'clip',None)
    if mapping:
        locations = sketch_map.locate(items,assets,sketch_map.frame(items,assets))
        fingerprint = sketch_map.identify((stamp,args.day,args.until),assets,locations)
        require(not args.expect_map or args.expect_map==fingerprint,'区域图变化，请重新查看 --overview')
        result.update(map_id=fingerprint,region_count=len(locations))
        rows = locations
        if args.region is not None:
            chosen = sketch_map.choose(locations,args.region)
            rows = [chosen]
            clip = chosen['clip']
        elif args.overview:
            labels = locations[:80]
            result['labels'] = len(labels)
    elif getattr(args,'text',False) or getattr(args,'find',None) is not None:
        rows = sketch_map.excerpts(assets,args.find)
        result['scope'] = 'native_text'
    elif getattr(args,'preflight',False):
        for row in rows:
            if tuple(row['block']) in assets.gap_blocks:
                row['asset_gap'] = True
        rows = [row for row in rows if row['gaps'] or row.get('asset_gap')]
        result['image_checks'] = 'metadata_only'
    result.update(policy.batch(rows,getattr(args,'offset',0),getattr(args,'limit',5)))
    if draw:
        if not items and not (assets and (assets.refs or assets.texts)):
            result['warnings'].append('所选范围内没有可绘制的本地笔迹')
            return result
        require(not args.mark_day or any(item[-1]==args.mark_day for _,item in items),
                '该范围无指定日期笔迹')
        object_stamp = assets.stamps if assets else None
        key = digest(repr(('sketch',stamp,object_stamp,args.block,args.width,clip,args.mark_day,args.overview,
                           args.day,args.until)).encode())
        hit = cache.get(key)
        if assets:
            result.update(cache_hit=bool(hit),decoded_images=0,
                          image_checks='cache' if hit else ('clip' if clip else 'selected'))
        if hit and assets:
            assets.verify()
        if not hit:
            if assets:
                assets.resolve(sketch_map.frame(items,assets),clip)
                result['decoded_images'] = len(assets.store.by_path)
            png = raster(items,args.width,clip,args.mark_day,assets,labels)
            # Avoid publishing a new image if the provider changed an input during rendering.
            current,_ = scan(folder,selection=args.block,expected=result['version'],
                             previous={'stamp':stamp},skip_conflicts=args.skip_conflicts)
            require(current['stamp']==stamp,'渲染期间分块变化，请重试')
            if assets:
                assets.verify()
            hit = cache.put(key,png,result['warnings'],result['days'],kind='sketch')
        result['path'] = str(hit[0])
    return result
