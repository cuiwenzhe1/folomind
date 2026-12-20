"""Android Freenotes OneDrive package reader. All inputs are read-only."""
import hashlib, io, json, math, mmap, os, statistics, struct
from datetime import datetime, timezone, timedelta
from pathlib import Path
from contextlib import ExitStack

# Local checkout only. Never reuse the installed reader's production state.
ROOT=Path(__file__).resolve().parents[2]/'.local'
import pymupdf as pdf
from reportlab.pdfgen.canvas import Canvas

from . import host
from . import images, policy
from .eraser import surviving_runs
from .storage import atomic, open_member, read_member, MAX_DATA_BYTES, MAX_IMAGE_BYTES, MAX_PDF_BYTES
from .wire import F, L, fields, qxor, qxor_blocks, safe_id, digest, require, utf8

from . import __version__ as VERSION
INK_VERSION='1.4.0.1'
RENDER_VERSION=2
DATE_VERSION=3
MAX_ERASE_COMPARISONS=5_000_000
MAX_PAGES=20_000
MAX_STROKES=100_000
MAX_MANIFEST_ENTRIES=100_000
MAX_POINTS=1_000_000
PAD=26
TZ=timezone(timedelta(hours=8))


def render_key():
    return RENDER_VERSION, INK_VERSION, DATE_VERSION, PAD


def bounded_fields(data, key, limit, message):
    count = 0
    for k,value in fields(data):
        if k==key:
            count += 1
            require(count<=limit,message)
            yield value


def limit_for(name):
    if name.startswith(('Images/', 'Objects/Images/')):
        return MAX_IMAGE_BYTES
    return MAX_PDF_BYTES if name.endswith('.pdf') else MAX_DATA_BYTES


def background(p, no, w, h, refs, incomplete):
    bg=None;pn=0;fill=None;notice=[]
    if 4 in p:
        r=F(p[4]);bg=safe_id(r[2]);pn=r.get(3,0)
    elif 5 in p:
        t=F(p[5])
        if 4 in t and 3 in F(t[4]):
            r=F(F(t[4])[3]);bg=safe_id(r[2]);pn=r.get(3,0)
        elif 4 in t and 2 in F(t[4]):
            refs.append(images.background(F(t[4])[2], no, w, h))
        elif 5 in t and 5 in F(t[5]):
            bg=safe_id(F(t[5])[5])
        elif 3 in t:
            builtin=F(t[3]);fill=builtin.get(3,0xffffffff)
            if builtin.get(1):notice.append('内置纸张纹理简化')
        else:
            notice.append('模板未识别，仅还原前景')
            incomplete.append((no,notice[-1]))
    else:
        notice.append('无可用底图，仅还原前景')
        incomplete.append((no,notice[-1]))
    return bg, pn, fill, notice


class Book:
    local_only = False

    def __init__(self,path, *, local_only=False):
        self.local_only = local_only
        self.local_stamps = {}
        self.path=path;self.hashes={};self.cache={};self.tokens={}
        self.verified_backgrounds = set()
        self.manifest=self.get('fileHash.dat',False)
        prefix='/'+path.name+'/'
        for b in bounded_fields(self.manifest,1,MAX_MANIFEST_ENTRIES,'校验清单条目过多'):
            a = F(b)
            name = utf8(a[1])
            require(isinstance(a[2],bytes),'清单摘要字段类型异常')
            require(name.startswith(prefix),'索引所属的笔记与目录不匹配')
            member=name[len(prefix):]
            require(member not in self.hashes,'清单路径重复')
            self.hashes[member]=a[2]
        require(self.hashes,'校验清单为空')
    def get(self,name,verify=True):
        if name in self.cache:return self.cache[name]
        if verify:
            require(name in self.hashes,'缺少校验信息 '+name[:50])
        if self.local_only:
            self.local_stamps[name] = self.local_stamp(name)
        raw=read_member(self.path,name,limit_for(name))
        if verify:
            require(qxor(raw)==self.hashes[name],'尚未通过同步校验 '+name[:50])
        self.tokens[name]=digest(raw)
        if name.endswith('.dat'):self.cache[name]=raw
        return raw
    def local_stamp(self, name):
        st = policy.require_local(self.path,name)
        return host.stamp(st,self.path/name)

    def check_local(self):
        if self.local_only:
            for name,before in self.local_stamps.items():
                require(before == self.local_stamp(name),'读取时来源变化，请重试')

    def layout(self):
        """Verify the shared page order and dimensions without opening any layer."""
        doc=F(self.get('document.dat'));meta=F(self.get('metadata.dat'))
        layout=F(self.get('layout.dat'))
        require(doc[2]==meta[1]==layout[1]==self.path.stem.encode(),'笔记版本不一致')
        self.name=utf8(meta.get(3,b'')).strip() or '未命名笔记'
        self.edited=day(F(meta.get(8,b'')).get(1))
        self.pages=[];self.offset={};y=0
        desc=list(bounded_fields(doc[4],1,MAX_PAGES,'页面数量超限'))
        sizes=list(bounded_fields(self.get('layout.dat'),3,MAX_PAGES,'页面数量超限'))
        require(len(desc)==len(sizes)>0,'页面数量不一致')
        for raw, sz in zip(desc, sizes):
            p=F(raw);l=F(sz)
            require(p[1]==l[5] and p[1] not in self.offset,'页面顺序或编号冲突')
            w,h=map(F(l[1]).get,(1,2))
            require(0<w<40000 and 0<h<40000,'非常规画布尺寸')
            self.offset[p[1]]=y;y+=h
            layer = 'FNPages/'+safe_id(p[6])+'.dat' if p.get(6) else None
            yield raw, sz, p, w, h, layer

    def model(self, page=None):
        self.images = {}
        self.incomplete = []
        self.page_seeds = []
        for no, (raw, sz, p, w, h, layer) in enumerate(self.layout(), 1):
            self.page_seeds.append((digest(raw), digest(sz)))
            self.images[no] = []
            if page is not None and no != page:
                # Cross-page anchors need the layout, not neighbours' layers.
                self.pages.append((p,w,h,None,0,None,None,[]))
                continue
            bg, pn, fill, notice = background(p, no, w, h, self.images[no], self.incomplete)
            if layer:
                try:
                    self.get(layer)
                except policy.CloudOnly:
                    raise
                except (OSError, ValueError) as exc:
                    raise images.PageIssue(no, '页面数据缺失或校验失败') from exc
            self.pages.append((p,w,h,bg,pn,fill,layer,notice))
        require(page is None or 1 <= page <= len(self.pages), '页码超出范围')
        self._parse_layers()
        used={a[6] for a in self.pages if a[6]}
        extra=[k for k in self.hashes if k.startswith('FNPages/') and k.endswith('.dat') and k not in used]
        self.special=[]
        if page is None and extra:self.special.append('存在未被当前文档引用的页面数据')
        if any(k.startswith('FNPagesObject/') or
               (k.startswith('Objects/') and not k.startswith('Objects/Images/'))
               for k in self.hashes):
            self.special.append('含未识别的额外对象，请核对原件')
        return self

    def _parse_layers(self):
        # Anchors can point forward. Wait for the complete layout, then hash
        # only stroke inputs and their relative offsets for the ink cache.
        self.ink_keys = {}
        for no, (p, w, h, _, _, _, layer, notice) in enumerate(self.pages, 1):
            if not layer:
                continue
            raw = self.get(layer)
            require(F(raw)[2] == p[1], f'第 {no} 页笔迹与页面不匹配')
            refs = self.images[no]
            keys = {ref.object for ref in refs}
            ink = hashlib.sha256(repr((INK_VERSION, DATE_VERSION, PAD, p[1], w, h)).encode())
            ordinal = 0
            for k, value in fields(raw):
                if k == 4:
                    ordinal += 1
                    if ordinal > images.MAX_PLACEMENTS:
                        raise images.PageIssue(no, '图片对象数量超限')
                    ref, warning = images.parse_object(value, no, ordinal, p[1], self.offset)
                    if warning:
                        notice.append(warning)
                        self.incomplete.append((no, warning))
                        continue
                    if ref.object in keys:
                        raise images.PageIssue(no, f'对象 {ref.object} 重复')
                    keys.add(ref.object)
                    refs.append(ref)
                elif k == 3:
                    stroke = F(value)
                    anchor = F(stroke[2]).get(2) if 2 in stroke else None
                    dy = self.offset.get(anchor, 0) - self.offset[p[1]]
                    ink.update(repr((len(value), dy)).encode())
                    ink.update(value)
                elif k not in (1, 2):
                    warning = f'未识别的页面对象 (字段 {k})'
                    if warning not in notice:
                        notice.append(warning)
                        self.incomplete.append((no, warning))
            self.ink_keys[no] = ink.hexdigest()


class DraftBook(Book):
    """No cloud manifest. Require all referenced components, then read twice."""
    def __init__(self,path, *, local_only=False):
        self.local_only=local_only
        self.local_stamps={}
        self.verified_backgrounds=set()
        require(not (path/'fileHash.dat').exists(),'已有校验清单，请等待正式转换')
        self.path=path;self.hashes={};self.cache={};self.tokens={}
    def get(self,name,verify=True):
        return super().get(name,verify=False)
    def recheck(self):
        for name,expected in self.tokens.items():
            if self.local_only:
                policy.require_local(self.path,name)
            require(digest(read_member(self.path,name,limit_for(name)))==expected,'文件正在同步，暂缓预览')
        require(not (self.path/'fileHash.dat').exists(),'已收到校验清单，等待正式转换')

def day(t):
    if isinstance(t,(float,int)) and 946684800<t<4102444800:
        return datetime.fromtimestamp(t,TZ).date().isoformat()

def points(obj):
    out=[]
    for pt in bounded_fields(obj[4],2,MAX_POINTS,'采样点过多'):
        a=F(pt);pos=F(a[1]);size=F(a.get(3,b''))
        x,y,w=pos.get(1,0.),pos.get(2,0.),size.get(1,1.7)
        require(all(math.isfinite(i) and abs(i)<1e6 for i in (x,y,w)),'笔迹坐标错误')
        out.append((x,y,max(.1,min(w,600))))
    return out


def stroke_geometry(stroke, typ, notes):
    """Prefer an explicit two-endpoint line over its unsnapped input samples."""
    data = F(stroke[4])
    pts = points(stroke)
    if 4 in data:
        shape = F(data[4])
        coords = shape.get(2, b'')
        size = shape.get(3)
        if (shape.get(1) == 1001 and isinstance(coords, bytes) and len(coords) == 32
                and not shape.get(5) and isinstance(size, (float, int)) and 0 < size <= 600):
            x, y, u, v = struct.unpack('<4d', coords)
            require(all(math.isfinite(q) and abs(q) < 1e6 for q in (x, y, u, v)), '直线坐标错误')
            pts = [(x, y, size), (u, v, size)]
        else:
            notes.add('未识别的几何笔迹，按原采样点近似')
    if not pts:
        return [], 0
    size = statistics.median(p[2] for p in pts)
    # Native outlines for this encoding match a radius with two units of
    # padding. Do not apply this inference to older or unknown stroke formats.
    if data.get(6) == 3 and typ in (0, 1, 2) and 2 < size <= 300:
        return pts, max(.1, 2 * (size - 2))
    return pts, size * (.83 if typ != 2 else 1)


def strokes(raw, pageid, notes):
    """Share the exact same stroke and timestamp rules with the date index."""
    require(F(raw)[2] == pageid, '笔迹与页面不匹配')
    for v in bounded_fields(raw,3,MAX_STROKES,'单页笔画过多'):
        if 2 not in F(v):
            notes.add('有未识别的页面对象');continue
        a=F(F(v)[2])
        if 1 not in a:notes.add('有未识别的笔迹对象');continue
        s=F(a[1])
        if not all(i in s for i in [2,3,4]):notes.add('缺少笔画属性');continue
        yield a, s, day(F(F(s[4]).get(3,b'')).get(1))


def visible_box(points, radius, transform, page_width, height):
    a,b,c,d,x,y = transform
    require(all(math.isfinite(v) and abs(v) < 1e7 for v in transform)
            and abs(a*d-b*c) > 1e-10, '无法核实笔迹变换')
    rx, ry = radius*math.hypot(a,c), radius*math.hypot(b,d)
    left = top = math.inf
    right = bottom = -math.inf
    for u,v in points:
        px, py = a*u+c*v+x, b*u+d*v+y
        left, top = min(left,px-rx), min(top,py-ry)
        right, bottom = max(right,px+rx), max(bottom,py+ry)
    if page_width is None:
        return left, top, right, bottom
    left, top = max(0,left), max(0,top)
    right, bottom = min(right,page_width), min(bottom,height)
    if right <= left or bottom <= top:
        return None
    return left/page_width, top/height, right/page_width, bottom/height


class InkStats:
    """Original records are for change tracking. Dates refer to drawable strokes."""
    def __init__(self):
        self.raw = self.visible = self.undated = self.unresolved = 0
        self.days = set()
        self.warnings = set()
        self.comparisons = self.points = self.output_points = 0

    @property
    def issue(self):
        if self.unresolved or self.warnings - {'有空笔画'}:
            return 'unverified'
        return 'undated' if self.undated else None

    def detail(self):
        return dict(strokes=self.visible, raw_strokes=self.raw, days=sorted(self.days),
                    visible_undated=self.undated, date_issue=self.issue,
                    warnings=sorted(self.warnings))


def visible_ink(raw, page_id, w, h, offsets, stats):
    """Yield pen, transform, width, surviving runs, clipped bounds and reliable day."""
    records = strokes(raw,page_id,stats.warnings)
    yield from drawable_ink(records, stats, (page_id, w, h, offsets))


def drawable_ink(records, stats, page=None):
    """Shared visibility rules. A sketch uses absolute bounds with no page padding."""
    for anchor,stroke,day in records:
        stats.raw += 1
        require(stats.raw <= MAX_STROKES, '笔画过多')
        pen = F(stroke[2])
        if not (pen.get(2,255) & 255):
            continue
        typ = pen.get(1,0)
        if typ == 101:
            stats.warnings.add('独立橡皮轨迹未合成')
            continue
        warnings = set()
        if typ not in (0,1,2):
            warnings.add('部分笔型近似')
        pts,width = stroke_geometry(stroke,typ,warnings)
        if not pts:
            stats.warnings.update(warnings)
            stats.warnings.add('有空笔画')
            continue
        stats.points += len(pts)
        require(stats.points<=MAX_POINTS,'采样点过多')
        erase = []
        for obj in bounded_fields(anchor[1],5,MAX_STROKES,'擦除轨迹过多'):
            marks = points(F(obj))
            stats.points += len(marks)
            require(stats.points<=MAX_POINTS,'采样点过多')
            stats.comparisons += len(pts)*len(marks)
            require(stats.comparisons <= MAX_ERASE_COMPARISONS,'擦除轨迹过多')
            if marks:
                erase.append(marks)
        runs = surviving_runs(pts, erase, limit=MAX_POINTS-stats.output_points)
        stats.output_points += sum(map(len,runs))
        if not runs:
            continue
        m = F(stroke[3])
        a,b,c,d,x,y = (m.get(i,0) for i in range(1,7))
        try:
            w = h = None
            if page is not None:
                page_id,w,h,offsets = page
                y += offsets[anchor[2]] - offsets[page_id]
                x += PAD
                w += 2*PAD
            matrix = (a,b,c,d,x,y)
            bounds = [box for run in runs
                      if (box := visible_box(run,width/2,matrix,w,h))]
        except (KeyError,ValueError,TypeError,OverflowError):
            stats.warnings.add('无法核实笔迹位置')
            stats.unresolved += 1
            continue
        if not bounds:
            continue
        box = (min(t[0] for t in bounds),min(t[1] for t in bounds),
               max(t[2] for t in bounds),max(t[3] for t in bounds))
        stats.visible += 1
        if warnings:
            stats.warnings.update(warnings)
            stats.unresolved += 1
            day = None
        elif day:
            stats.days.add(day)
        else:
            stats.undated += 1
        yield pen,matrix,width,runs,box,day


def paint_ink(c, items, mark=None):
    for pen,matrix,width,runs,_,day in items:
        if mark and day!=mark:
            continue
        color=pen.get(2,255)
        c.saveState()
        c.transform(*matrix)
        c.setStrokeColorRGB(*[((color>>k)&255)/255 for k in (24,16,8)],alpha=(color&255)/255)
        if mark:
            c.setStrokeColorRGB(.95, .06, .44, alpha=.78)
            width += 1
        c.setLineCap(1)
        c.setLineJoin(1)
        c.setLineWidth(width)
        path=c.beginPath()
        for run in runs:
            x,y=run[0]
            path.moveTo(x,y)
            path.lineTo(x+.001,y)
            for x,y in run[1:]:
                path.lineTo(x,y)
        c.drawPath(path)
        c.restoreState()


def ink_layer(raw,pageid,w,h,offset,mark=None):
    buf=io.BytesIO()
    c=Canvas(buf,pagesize=(w+2*PAD,h),invariant=1)
    c.translate(0,h)
    c.scale(1,-1)
    stats=InkStats()
    items=visible_ink(raw,pageid,w,h,offset,stats)
    paint_ink(c,sorted(items,key=lambda x:x[0].get(1,0)!=2),mark)
    require('无法核实笔迹位置' not in stats.warnings, '无法核实笔迹位置')
    c.showPage()
    c.save()
    return buf.getvalue(),stats.detail()


def open_pdf_stream(stream, size, stack, fallback=None):
    """Keep the verified handle, mapping and memoryview alive until MuPDF closes."""
    try:
        mapped = mmap.mmap(stream.fileno(), size, access=mmap.ACCESS_READ)
    except (OSError, ValueError):
        if fallback is None:
            stream.seek(0)
            data = stream.read(size + 1)
            require(len(data) == size, '读取时文件大小变化')
        else:
            data = fallback()
        return stack.enter_context(pdf.open(stream=data, filetype='pdf'))
    stack.enter_context(mapped)
    view = stack.enter_context(memoryview(mapped))
    return stack.enter_context(pdf.open(stream=view, filetype='pdf'))


def open_background(book, name, stack, single):
    # A textbook may be hundreds of MiB. Validate in aligned blocks, then
    # let MuPDF seek within the same read-only file rather than a byte copy.
    if single:
        require(name in book.hashes, '缺少底图校验信息')
        if book.local_only:
            policy.require_local(book.path, name)
        f, size = stack.enter_context(open_member(book.path, name, MAX_PDF_BYTES))
        block = 160 * 8192
        chunks = (f.read(min(block, size - pos)) for pos in range(0, size, block))
        require(qxor_blocks(chunks, size) == book.hashes[name], 'PDF 底图未通过同步校验')
        require(os.fstat(f.fileno()).st_size == size, '校验时底图大小变化')
        book.verified_backgrounds.add(name)
        return open_pdf_stream(f, size, stack, lambda: book.get(name))
    return stack.enter_context(pdf.open(stream=book.get(name), filetype='pdf'))


def draw_background_source(book, bg, notice, backgrounds, stack, only=None):
    src = open_background(book, 'PDFs/' + bg + '.pdf', stack, only is not None)
    require(not src.needs_pass, '底图需要密码')
    if only is not None:
        require(0 <= only < len(src), '底图页码越界')
        if not (src[only].first_annot or src[only].first_widget):
            backgrounds[bg] = src
            return only
        single = stack.enter_context(pdf.open())
        single.insert_pdf(src, from_page=only, to_page=only, links=False)
        src = single
    # Bake annotations on an in-memory copy. show_pdf_page skips live ones.
    if any(pg.first_annot or pg.first_widget for pg in src):
        try:
            src.bake(annots=True, widgets=True)
        except Exception:
            notice.append('底图批注需核对')
    backgrounds[bg] = src
    return 0


def draw_background(sheet, bg, pn, rect, fill, notice, backgrounds):
    if not bg:
        if fill:
            rgb = tuple(((fill >> j) & 255) / 255 for j in (24, 16, 8))
            sheet.draw_rect(rect, color=None, fill=rgb)
        return
    src = backgrounds[bg]
    require(0 <= pn < len(src), '底图页码越界')
    if src[pn].rotation:
        notice.append('旋转底图需比对')
    if src[pn].first_annot:
        notice.append('原 PDF 附注需与原件核对')
    if src[pn].get_contents():
        sheet.show_pdf_page(rect, src, pn, keep_proportion=False)


def draw_ink(sheet, book, no, cache):
    p, w, h, _, _, _, layer, _ = book.pages[no - 1]
    key = book.ink_keys[no]
    ink, extra = cache / (key + '.pdf'), cache / (key + '.json')
    cached = True
    try:
        detail = json.loads(extra.read_text())
        data = ink.read_bytes()
        require(digest(data) == detail['check'], '缓存校验失败')
    except (OSError, ValueError, KeyError, TypeError):
        data, detail = ink_layer(book.get(layer), p[1], w, h, book.offset)
        detail['check'] = digest(data)
        atomic(ink, data)
        atomic(extra, json.dumps(detail).encode())
        cached = False
    if detail['strokes']:
        with pdf.open(stream=data, filetype='pdf') as overlay:
            sheet.show_pdf_page(sheet.rect, overlay, 0, keep_proportion=False)
    return detail, cached


def compose_page(doc, book, no, pn, store, backgrounds, cache, notice):
    """Use identical placement, ink and layer order for full and on-demand reads."""
    _, w, h, bg, _, fill, layer, _ = book.pages[no - 1]
    refs = book.images[no]
    cached = False
    sheet = doc.new_page(width=w + 2*PAD, height=h)
    rect = pdf.Rect(PAD, 0, w + PAD, h)
    draw_background(sheet, bg, pn, rect, fill, notice, backgrounds)
    for ref in refs:
        try:
            store.draw(sheet, ref, PAD)
        except Exception as exc:
            raise images.PageIssue(no, f'对象 {ref.object} 嵌入失败') from exc
    detail = InkStats().detail()
    if layer:
        detail, cached = draw_ink(sheet, book, no, cache)
    return sheet, detail, cached


def page_png(sheet, width, clip=None):
    area = sheet.rect
    if clip is not None:
        x, y, w, h = clip
        require(0 <= x < 1 and 0 <= y < 1 and 0 < w <= 1 and 0 < h <= 1
                and x+w <= 1+1e-9 and y+h <= 1+1e-9, '局部区域超出整页范围')
        area = pdf.Rect(x*area.width, y*area.height, (x+w)*area.width, (y+h)*area.height)
        require(min(area.width, area.height) >= 1, '局部区域太小')
    # Clip in MuPDF before rasterization. Bound the long edge and zoom even
    # when the requested region is a tiny fraction of a large page.
    scale = min(max(width, 300) / area.width, 3600 / max(area.width, area.height), 16)
    return sheet.get_pixmap(matrix=pdf.Matrix(scale, scale), clip=area).tobytes('png')


def render_one(book, no, width, cache, clip=None, mark=None):
    _, _, _, bg, pn, _, _, notes = book.pages[no - 1]
    notice = list(notes)
    store = images.ImageStore(book, cache)
    refs = book.images[no]
    store.records(refs)
    notice.extend(f'对象 {ref.object} {msg}' for ref in refs for msg in ref.warnings)
    backgrounds = {}
    with ExitStack() as stack:
        doc = stack.enter_context(pdf.open())
        if bg:
            pn = draw_background_source(book, bg, notice, backgrounds, stack, only=pn)
        sheet, detail, _ = compose_page(doc, book, no, pn, store, backgrounds, cache, notice)
        if mark:
            p, w, h, _, _, _, layer, _ = book.pages[no - 1]
            require(layer and mark in detail['days'], '本页无该日可验证的笔画时间')
            data, _ = ink_layer(book.get(layer), p[1], w, h, book.offset, mark)
            with pdf.open(stream=data, filetype='pdf') as overlay:
                sheet.show_pdf_page(sheet.rect, overlay, 0, keep_proportion=False)
            notice.append('辅助高亮图，标记指定日期的现存笔画，原色请看普通页图')
        return page_png(sheet, width, clip), sorted(set(notice + detail['warnings'])), detail['days']


def build(book, dest, cache, previous=None, old=None):
    """Use the verified previous PDF itself as the cache of composed pages."""
    old = old or {}
    page_keys, info, records = [], [], []
    new_layers = reused = reused_pages = 0
    known = old.get('images', ()) if old.get('render_version') == RENDER_VERSION else ()
    store = images.ImageStore(book, cache, known)
    old_details = {x['page']: x for x in old.get('details', [])}
    previous_keys = old.get('page_keys', [])
    with ExitStack() as stack:
        doc = stack.enter_context(pdf.open())
        prior = stack.enter_context(pdf.open(previous)) if previous and previous_keys else None
        backgrounds = {}
        for no, (_, w, h, bg, pn, fill, layer, notes) in enumerate(book.pages, 1):
            notice = list(notes)
            refs = book.images[no]
            items = store.records(refs)
            records.extend(items)
            for ref in refs:
                notice.extend(f'对象 {ref.object} {msg}' for msg in ref.warnings)
            # References include the page-relative anchor shift and display order.
            background = 'PDFs/' + bg + '.pdf' if bg else None
            if bg and bg not in backgrounds:
                try:
                    draw_background_source(book, bg, notice, backgrounds, stack)
                except policy.CloudOnly:
                    raise
                except Exception as exc:
                    raise images.PageIssue(no, 'PDF 底图缺失、无法打开或未通过校验') from exc
            key = digest(repr((render_key(), book.page_seeds[no - 1],
                               book.tokens.get(background), book.tokens.get(layer),
                               book.ink_keys.get(no), items)).encode())
            page_keys.append(key)
            if prior is not None and no <= len(previous_keys) and previous_keys[no - 1] == key:
                doc.insert_pdf(prior, from_page=no-1, to_page=no-1, links=False,
                               annots=False, widgets=False, final=False)
                if no in old_details:
                    info.append(old_details[no])
                reused_pages += 1
                reused += int(bool(layer))
                continue
            _, detail, cached = compose_page(doc, book, no, pn, store, backgrounds, cache, notice)
            if layer:
                reused += int(cached)
                new_layers += int(not cached)
            if layer or notice or refs:
                row = dict(page=no, strokes=detail['strokes'], days=detail['days'],
                           raw_strokes=detail['raw_strokes'], visible_undated=detail['visible_undated'],
                           date_issue=detail['date_issue'],
                           warnings=sorted(set(notice + detail['warnings'])))
                if refs:
                    row['images'] = len(refs)
                info.append(row)
        doc.set_metadata({'title': book.name, 'creator': 'Local Freenotes Reader ' + VERSION})
        doc.save(str(dest), garbage=2, deflate=True)
    with pdf.open(dest) as check:
        require(len(check) == len(book.pages), '导出页数不一致')
        for page in check:
            if (page.number in (0, len(check)-1) or book.pages[page.number][6]
                    or book.images[page.number+1]):
                page.get_pixmap(matrix=pdf.Matrix(.08, .08))
    result = dict(title=book.name, pages=len(book.pages), details=info, edited=book.edited,
                  warnings=book.special, new_layers=new_layers, reused_layers=reused,
                  new_pages=len(book.pages)-reused_pages, reused_pages=reused_pages,
                  renderer=VERSION, render_version=RENDER_VERSION, date_version=DATE_VERSION, page_keys=page_keys, images=records, incomplete=book.incomplete)
    return result, set(book.ink_keys.values())
