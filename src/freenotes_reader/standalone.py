"""Local PDF and single-image adapters. Coordinates refer to the displayed page."""
from contextlib import contextmanager, ExitStack
from dataclasses import asdict
from datetime import datetime
import math
import re

from . import demand, images, outline, regions, render, text_index
from .documents import Document, Reference
from .file_store import check, FileIssue
from .wire import digest


def annotation_date(raw):
    """Keep the PDF precision and offset. Never infer the time zone or pen date."""
    if not raw:
        return None
    match = re.fullmatch(r"(?:D:)?(\d{4}(?:\d\d){0,5})(Z|[+-]\d\d'?\d\d'?)?",raw)
    if not match:
        return None
    digits,zone = match.groups()
    parts = [int(digits[i:i+2]) for i in range(4,len(digits),2)]
    try:
        datetime(int(digits[:4]),*(parts+[1,1,0,0,0][len(parts):]))
    except ValueError:
        return None
    if zone and zone!='Z':
        offset = zone[1:].replace("'","")
        if int(offset[:2])>23 or int(offset[2:])>59:
            return None
    return raw


def annotation_info(annot, page, no):
    info = annot.info
    item = dict(page=no,type=annot.type[1],source='pdf_annotation',date_scope='annotation',
                created=annotation_date(info.get('creationDate')),
                modified=annotation_date(info.get('modDate')))
    if info.get('content'):
        item['snippet'] = ' '.join(info['content'].split())[:120]
    # PyMuPDF reports unrotated annotation coordinates even on rotated pages.
    rect = (annot.rect * page.rotation_matrix) & page.rect
    if rect.is_empty or rect.is_infinite:
        item['issue'] = 'unmapped'
    else:
        w,h = page.rect.width,page.rect.height
        box = (rect.x0/w,rect.y0/h,rect.x1/w,rect.y1/h)
        item.update(region=regions.relative(box),clip=regions.context_clip(box,[]))
    return item


class LocalDocument(Document):
    features = {'page','ocr'}

    def __init__(self, src, pdf, entries, cache):
        self.src,self.pdf,self.entries,self.cache = src,pdf,entries,cache
        self.pages = len(pdf)
        self.ref = Reference(src.ident,src.path.name[:180],src.kind,self.fingerprint())

    def fingerprint(self):
        return self.src.sha[:20]

    def info(self):
        return dict(asdict(self.ref),pages=self.pages)

    def inspect(self):
        return dict(state='verified_local',capabilities=self.capabilities(),bytes=self.src.stamp[2],
                    scope='file',**self.info())

    def sheet(self, no):
        check(no and 1<=no<=self.pages,'invalid','页码超出范围')
        page = self.pdf[no-1]
        check(all(math.isfinite(v) and 0<v<=50000 for v in (page.rect.width,page.rect.height)),
              'too_large','页面尺寸超限')
        return page

    def render_page(self, view):
        key = digest(repr(('file',self.src.sha,render.RENDER_VERSION,view)).encode())
        cached = self.cache.get(key)
        if not cached:
            page = self.sheet(view.page)
            png = render.page_png(page,view.width,view.clip)
            self.src.verify()
            cached = self.cache.put(key,png,[],[],page=view.page,width=view.width,
                                    clip=view.clip,version=self.ref.version)
        return dict(state='verified_local',page=view.page,clip=view.clip,width=view.width,
                    rotation=self.pdf[view.page-1].rotation,path=str(cached[0]))

    def ocr(self, options):
        return self.recognition.recognize(self,options)


class PdfDocument(LocalDocument):
    features = LocalDocument.features | {'outline','text','annotations'}

    def extract_text(self, page):
        key = ('text',text_index.TEXT_VERSION,self.src.sha,page)
        return self.entries.read(key,lambda:text_index.extract(self.pdf,page-1))[0]

    def outline(self, options):
        front = None
        if options.front:
            check(len(options.front)<=100 and options.front!='all','invalid','请指定目录页范围')
            front = sorted(text_index.select_pages(options.front,self.pages))
            check(len(front)<=outline.MAX_FRONT,'invalid','最多指定 16 页目录')
        key = ('outline',outline.OUTLINE_VERSION,self.src.sha,front)
        data,reused = self.entries.read(key,lambda:outline.read_directory(self.pdf,front))
        data['pdf_pages'] = self.pages
        mapping = {n:[n] for n in range(1,self.pages+1)}
        result = outline.select(data,mapping,options)
        state = 'ready' if data['rows'] else 'no_outline'
        if data.get('scanned') and data['scanned']==data.get('no_text'):
            state = 'no_text'
        return dict(result,state=state,source=data['source'],entries=len(data['rows']),
                    skipped=data['skipped'],reused=reused,scanned=data.get('scanned',0))

    def annotations(self, page):
        sheet = self.sheet(page)
        for i,annot in enumerate(sheet.annots(),1):
            check(i<=10000,'too_large','单页批注过多')
            yield annotation_info(annot,sheet,page)


class ImageDocument(LocalDocument):
    def __init__(self, src, pdf, entries, cache):
        self.src,self.loaded,self._data = src,False,None
        key = ('image',render.RENDER_VERSION,src.sha,src.kind)
        (w,h),self.orientation = entries.read(key,self._decode)[0]
        if self.orientation>=5:
            w,h = h,w
        pdf.new_page(width=w,height=h)
        super().__init__(src,pdf,entries,cache)

    def _decode(self):
        src = self.src
        try:
            src.stream.seek(0)
            raw = src.stream.read(src.stamp[2]+1)
            size,orientation,self._data = images.decode(raw,src.kind.upper())
            return size,orientation
        except images.Image.DecompressionBombError as exc:
            raise FileIssue('too_large','图像像素尺寸超限') from exc
        except (ValueError,OSError,SyntaxError) as exc:
            if '超限' in str(exc):
                raise FileIssue('too_large','图像像素尺寸超限') from exc
            if '动态' in str(exc):
                raise FileIssue('unsupported','不支持动态图片') from exc
            raise FileIssue('damaged','图像损坏或格式与扩展名不符') from exc

    def sheet(self, no):
        page = super().sheet(no)
        if not self.loaded:
            if self._data is None:
                self._decode()
            page.insert_image(page.rect,stream=self._data)
            self.loaded,self._data = True,None
        return page

    def inspect(self):
        rect = self.pdf[0].rect
        return dict(super().inspect(),pixels=[int(rect.width),int(rect.height)],orientation=self.orientation)


@contextmanager
def open_document(src, entries, root, budget):
    cache = demand.PageCache(root,budget)
    if src.kind!='pdf':
        with render.pdf.open() as pdf:
            yield ImageDocument(src,pdf,entries,cache)
        return
    stream = src.stream
    check(b'%PDF-' in stream.read(1024),'damaged','PDF 文件头无效')
    stream.seek(max(0,src.stamp[2]-4096))
    check(b'%%EOF' in stream.read(4096),'incomplete','未找到 PDF 结束标记，文件可能未到齐')
    stream.seek(0)
    with ExitStack() as stack:
        try:
            pdf = render.open_pdf_stream(stream,src.stamp[2],stack)
        except (RuntimeError,ValueError,render.pdf.FileDataError) as exc:
            raise FileIssue('damaged','PDF 无法打开') from exc
        check(not pdf.needs_pass,'locked','PDF 需要密码')
        check(pdf.is_pdf and not pdf.is_repaired and len(pdf)>0,'damaged','PDF 已损坏或需修复')
        check(len(pdf)<=render.MAX_PAGES,'too_large','PDF 页数超限')
        yield PdfDocument(src,pdf,entries,cache)

