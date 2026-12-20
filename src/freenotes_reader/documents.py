"""Common read operations. A native canvas keeps its own block coordinates."""
from dataclasses import dataclass
from functools import cached_property
from contextlib import ExitStack

from . import contents_ocr, demand, evidence, ocr, outline, render, sketch, text_index
from .wire import require


@dataclass(frozen=True)
class PageView:
    page: int
    width: int
    clip: tuple | None = None
    mark: str | None = None


@dataclass(frozen=True)
class Reference:
    id: str
    title: str
    format: str
    version: str


class Document:
    """Unsupported operations must never invent page numbers or pen dates."""
    features = frozenset()

    def capabilities(self):
        return {name:name in self.features and (name!="ocr" or contents_ocr.backend() is not None)
                for name in
                ('outline','text','page','annotations','ocr','pen_dates','blocks')}

    def fingerprint(self):
        raise NotImplementedError('来源没有可核对的版本')

    def inspect(self):
        raise NotImplementedError('无法检查资料')

    def outline(self, options):
        raise NotImplementedError('该格式不支持目录')

    def extract_text(self, page):
        return 'no_text',''

    def render_page(self, view):
        raise NotImplementedError('该格式不支持分页阅读')

    def annotations(self, page):
        raise NotImplementedError('该格式没有可独立核实的 PDF 批注层')

    def ocr(self, options):
        raise NotImplementedError('该格式不支持指定区域识别')


class NativeDocument(Document):
    """Adapt the existing verified native reads without rebinding the source."""
    features = {'outline','text','page','ocr','pen_dates'}

    def __init__(self, root, get_source, ident, request, cache):
        self.root, self.get_source, self.ident = root, get_source, ident
        self.request, self.cache = request,cache

    @cached_property
    def page_cache(self):
        return self.cache()

    def inspect(self, interval=None):
        args = self.request
        result = evidence.inspect(self.get_source(),self.ident,args.page,interval=interval,
                                  context=getattr(args,'context',False),expected=args.expect_version,
                                  offset=getattr(args,'offset',0),
                                  limit=getattr(args,'limit',5))
        if interval is None:
            result.update(format='frnote',capabilities=self.capabilities())
        return result

    def fingerprint(self):
        with evidence.local_book(self.get_source(),self.ident) as (book,_):
            return book.tokens['fileHash.dat'][:20]

    def outline(self, options):
        return outline.lookup(self.root,self.get_source(),self.ident,options)

    def extract_text(self, page):
        with evidence.local_book(self.get_source(),self.ident) as (book,_):
            row = next((r for i,r in enumerate(book.layout(),1) if i==page),None)
            require(row,'页码超出范围')
            _,_,p,w,h,_ = row
            bg,pn,_,_ = render.background(p,page,w,h,[],[])
            if not bg:
                return 'no_text',''
            with ExitStack() as stack:
                pdf = render.open_background(book,'PDFs/'+bg+'.pdf',stack,True)
                return text_index.extract(pdf,pn)

    def render_page(self, view):
        meta = {}
        path,warnings,days = demand.page(self.root,self.get_source(),self.ident,view.page,
            view.width,self.page_cache,view.clip,mark=view.mark,expected=self.request.expect_version,
            meta=meta,local_only=True)
        return dict(meta,path=str(path),warnings=warnings[:10],days=days)

    def ocr(self, options, *, budget):
        source = None if options.clear else self.get_source()
        return ocr.index(self.root,source,self.ident,options,budget)


class NativeBoard(Document):
    features = {'blocks','pen_dates'}

    def capabilities(self):
        return dict(super().capabilities(),block_text=True,region_map=True)

    def __init__(self, folder, options, cache):
        self.folder,self.options,self.cache = folder,options,cache

    def inspect(self):
        result = sketch.inspect(self.folder,self.options,self.cache)
        result['capabilities'] = self.capabilities()
        return result

    def fingerprint(self):
        return self.inspect()['version']

