"""Compact textbook directory. Map PDF destinations through the current notebook layout."""
from collections import defaultdict
from contextlib import ExitStack
import json
import re
import unicodedata

from . import host
from . import contents_ocr, evidence, policy, render, text_index
from .storage import atomic, read_member
from .wire import digest, require, safe_id

OUTLINE_VERSION = 1
OCR_VERSION = 1
MAX_CACHE = 4 * policy.MIB
MAX_ENTRIES = 10000
MAX_FRONT = 16
# Match dot leaders, or a final page number separated by whitespace on a contents page.
LINE = re.compile(r'^(.{1,240}?)([.·…．•]{2,}|\s+)([0-9]{1,5})$')


def page_map(book, at):
    sources = defaultdict(lambda: defaultdict(list))
    chosen = None
    for no, (_,_,page,w,h,_) in enumerate(book.layout(),1):
        bg,pn,_,_ = render.background(page,no,w,h,[],[])
        if bg:
            require(isinstance(pn,int) and pn>=0,'底图页码异常')
            name = 'PDFs/'+bg+'.pdf'
            sources[name][pn+1].append(no)
            if at==no:
                chosen = name
    if at is not None:
        require(chosen,'指定页没有 PDF 底图')
    elif sources:
        # Never touch unrelated one-page templates. Resolve ties explicitly.
        largest = max(map(len,sources.values()))
        candidates = [k for k,v in sources.items() if len(v)==largest]
        require(len(candidates)==1,'多个底图大小相同，请用 --at 指定教材中的笔记页')
        chosen = candidates[0]
    return chosen,sources.get(chosen,{}),len(sources)


def title(raw):
    return ' '.join(str(raw).split())[:240]


def contents(lines, front_page):
    """Printed page numbers are not PDF destinations until an offset is verified."""
    clean = [unicodedata.normalize('NFKC',s).strip() for s in lines]
    heading = any(text_index.fold(t) in ('目录','contents','tableofcontents') for t in clean)
    found = []
    for line in clean:
        hit = LINE.fullmatch(line)
        if not hit:
            continue
        label,separator,number = hit.groups()
        leaders = bool(re.search(r'[.…·．•]{2,}\s*$',label+separator))
        label = title(label.rstrip(' .…·．•'))
        if not label or not int(number):
            continue
        if not (heading or leaders):
            continue
        level = 1 if re.match(r'第.{1,9}(?:章|篇|部分)',label) else 2
        found.append([level,label,int(number),front_page])
    return found if heading or len(found)>=2 else []


def read_directory(pdf, front, ocr=False):
    require(not pdf.needs_pass,'底图需要密码')
    skipped = 0
    if front is None:
        toc = pdf.get_toc(simple=True)
        require(len(toc)<=MAX_ENTRIES,'书签过多')
        rows = []
        for level,raw,no in toc:
            label = title(raw)
            if not label or not (1<=level<=64 and 1<=no<=len(pdf)):
                skipped += 1
                continue
            rows.append([level,label,no,None])
        if rows:
            return dict(source='bookmark',rows=rows,skipped=skipped)
    selected = range(1,min(len(pdf),12)+1) if front is None else front
    require(len(selected)<=MAX_FRONT and max(selected)<=len(pdf),'目录范围越界或超过 16 页')
    rows,empty = [],0
    for no in selected:
        if ocr:
            lines = contents_ocr.recognize(pdf[no-1])
        else:
            text = pdf[no-1].get_text('text',sort=True,flags=render.pdf.TEXTFLAGS_TEXT)
            require(len(text)<=text_index.MAX_CHARS,'目录页文字过长')
            lines = text.splitlines()
        if not any(t.strip() for t in lines):
            empty += 1
            continue
        rows.extend(contents(lines,no))
        require(len(rows)<=MAX_ENTRIES,'目录条目过多')
    return dict(source='contents_ocr' if ocr else 'contents_text',rows=rows,skipped=skipped,scanned=len(selected),no_text=empty)


def cache_path(root, ident, front):
    cache = root/'outline-cache'
    suffix = '.front' if front else ''
    path = cache/(safe_id(ident.encode())+suffix+'.json')
    require(not host.redirected(cache) and not host.redirected(path)
            and (not path.exists() or path.is_file()),'目录缓存路径异常')
    return path


def clear(root, ident, args):
    require(not (args.text or args.front or args.ocr or args.at is not None or args.depth
                 or args.page_offset is not None or args.expect_version or args.offset),
            '清理目录缓存时不能同时查询或指定来源版本')
    paths = [cache_path(root,ident,manual) for manual in (False,True)]
    sizes = {path:path.stat().st_size for path in paths if path.exists()}
    for path in sizes:
        path.unlink()
    return dict(state='cleared',files=len(sizes),bytes=sum(sizes.values()))


def load(root, book, name, front, ocr):
    path = cache_path(root,book.path.stem,front)
    policy.require_local(book.path,name)
    before = text_index.stamp(book.path,name)
    require(name in book.hashes and len(before)==64,'缺少底图校验信息')
    # A change to ink alone leaves the expensive, verified PDF extraction reusable.
    engine = (OCR_VERSION,contents_ocr.engine_key()) if ocr else None
    key = digest(repr((OUTLINE_VERSION,name,book.hashes[name],before,front,engine)).encode())
    if path.exists():
        try:
            saved = json.loads(read_member(path.parent,path.name,MAX_CACHE))
            if saved['key']==key:
                payload = saved['data']
                if saved['sha']==digest(encode(payload)):
                    return payload,True,None
        except (KeyError,ValueError,TypeError):
            pass
    with ExitStack() as stack:
        pdf = render.open_background(book,name,stack,True)
        data = read_directory(pdf,front,ocr)
        data['pdf_pages'] = len(pdf)
    require(before==text_index.stamp(book.path,name),'目录读取时底图变化')
    blob = encode(dict(key=key,data=data,sha=digest(encode(data))))
    require(len(blob)<=MAX_CACHE,'目录缓存超过容量')
    return data,False,(path,blob)


def encode(value):
    return json.dumps(value,ensure_ascii=False,separators=(',',':')).encode()


def select(data, mapping, args):
    terms = text_index.terms_for(args.text) if args.text.strip() else []
    parents,results = [],[]
    gaps = defaultdict(int)
    for order,(level,label,number,front) in enumerate(data['rows']):
        while parents and parents[-1][0]>=level:
            parents.pop()
        parent = ' / '.join(t for _,t in parents[-3:])[:200]
        parents.append((level,label))
        if args.depth and level>args.depth:
            continue
        own = text_index.fold(label)
        path = text_index.fold(parent)+own
        if not all(t in path for t in terms):
            continue
        # Avoid returning every descendant of a chapter whose title alone matched.
        if terms and not any(t in own for t in terms):
            continue
        item = dict(section=label,level=level)
        if parent:
            item['parent'] = parent
        if front:
            item.update(printed=number,contents_pdf_page=front)
            if len(mapping.get(front,[]))==1:
                item['contents_page'] = mapping[front][0]
            number = None if args.page_offset is None else number+args.page_offset
        if number is None:
            item['issue'] = 'offset_unknown'
        elif not 1<=number<=data['pdf_pages'] or number not in mapping:
            item['issue'] = 'unmapped'
        elif len(mapping[number])!=1:
            item.update(issue='ambiguous',pdf_page=number,candidates=mapping[number][:5])
        else:
            item.update(pdf_page=number,page=mapping[number][0])
        if 'issue' in item:
            gaps[item['issue']] += 1
        rank = (not all(t in own for t in terms),level,order) if terms else (order,)
        results.append((rank,item))
    result = policy.batch([item for _,item in sorted(results)],args.offset,args.limit)
    if gaps:
        result['mapping_gaps'] = dict(gaps)
    return result


def lookup(root, source, ident, args):
    front = None
    require(args.offset>=0 and 1<=args.limit<=50,'偏移量应非负，每批 1 到 50 条')
    require(not args.ocr or args.front, '目录 OCR 需要用 --front 明确指定 1 至 4 页')
    if args.front:
        require(args.front!='all' and len(args.front)<=100,'请指定目录页码')
        front = sorted(text_index.select_pages(args.front,100000))
        require(not args.ocr or len(front)<=4,'目录 OCR 每次最多 4 页')
        require(0<len(front)<=MAX_FRONT,'最多读取 16 个指定的 PDF 目录页')
    pending = None
    with evidence.local_book(source,ident) as (book,_):
        version = book.tokens['fileHash.dat'][:20]
        require(not args.expect_version or args.expect_version==version,'来源版本变化，请重新定位')
        name,mapping,total = page_map(book,args.at)
        if not name:
            return dict(state='no_pdf',version=version,count=0,matches=[])
        data,reused,pending = load(root,book,name,front,args.ocr)
        result = select(data,mapping,args)
        state = 'ready' if data['rows'] else 'no_outline'
        if not data['rows'] and data.get('scanned')==data.get('no_text'):
            state = 'no_text'
        result.update(state=state,version=version,reused=reused,entries=len(data['rows']),
                      pdf_sources=total,mapped_pages=len(mapping))
        result.update({k:v for k,v in data.items() if k!='rows'})
        if args.ocr:
            result['warning'] = '印刷目录识别仅用于定位，章节和页码须查看原图核实'
        if args.page_offset is not None and data['source']!='bookmark':
            result['page_offset'] = args.page_offset
    if pending:
        atomic(*pending)
    return result
