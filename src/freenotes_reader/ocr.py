"""Explicit OCR of one printed source. Searches never run a recognizer."""
from collections import Counter
from contextlib import contextmanager, closing, ExitStack
import json
from pathlib import Path
import sqlite3

from . import contents_ocr, dates, demand, evidence, images, index_guard, policy, regions, render, text_index
from .wire import digest, require, safe_id

NAME = 'ocr.sqlite3'
PIPELINE = 1
FULL = (0.,0.,1.,1.)
SCHEMA = """
CREATE TABLE IF NOT EXISTS results (
    key TEXT PRIMARY KEY, boxes TEXT NOT NULL, folded TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS locations (
    book TEXT, page INTEGER, target TEXT, crop TEXT,
    version TEXT NOT NULL, engine TEXT NOT NULL, members TEXT NOT NULL, stamp TEXT NOT NULL,
    mapping TEXT NOT NULL, proof TEXT NOT NULL, key TEXT NOT NULL REFERENCES results,
    PRIMARY KEY(book,page,target,crop));
CREATE INDEX IF NOT EXISTS by_content ON locations(key);
"""


def engine_id(engine):
    return digest(repr((PIPELINE,render.RENDER_VERSION,render.PAD,engine.engine_key())).encode())


def signature(folder, names, book=None):
    # Use metadata only for repeated queries, including changes in place.
    for name in names:
        require(not Path(name).is_absolute(),'识别记录的资源路径异常')
        policy.require_local(folder,name)
    stats = evidence.stamp(folder,names)
    stamp = digest(repr(stats).encode())
    if book is None:
        return stamp
    # Only renew locations after a verified manifest refresh. Require identical
    # document order, layout, asset and (for screenshots) placement layer.
    extra = [(name,stats[name],book.hashes.get(name)) for name in names if name not in dates.CORE]
    proof = digest(repr((book.tokens['document.dat'],book.tokens['layout.dat'],extra)).encode())
    return stamp,proof


def renew(db, ident, book, version):
    rows = db.execute('SELECT rowid,members,proof FROM locations WHERE book=? AND version!=?',
                      (ident,version)).fetchall()
    for rowid,names,previous in rows:
        try:
            stamp,proof = signature(book.path,json.loads(names),book)
        except (OSError,ValueError,policy.CloudOnly):
            continue
        if proof==previous:
            db.execute('UPDATE locations SET stamp=?,version=? WHERE rowid=?',(stamp,version,rowid))


def target(book, no, obj):
    """Map a single source to the page. Never require unrelated images or PDF layers."""
    if obj:
        book.model(page=no)
        _,w,h,*_ = book.pages[no-1]
        ref = next((r for r in book.images[no] if r.object==obj and r.kind=='image'),None)
        require(ref is not None,'未找到指定的截图对象，请核对 images')
        return ref.resource,None,(w,h,ref.pdf_matrix(render.PAD,h)),list(ref.warnings)
    page = next((row for i,row in enumerate(book.layout(),1) if i==no),None)
    require(page,'页码超出范围')
    _,_,p,w,h,_ = page
    refs = []
    bg,pn,_,_ = render.background(p,no,w,h,refs,[])
    if bg:
        return 'PDFs/'+bg+'.pdf',pn,(w,h,(w,0,0,h,render.PAD,0)),[]
    require(refs,'此页没有可识别的扫描底图')
    ref = refs[0]
    return ref.resource,None,(w,h,ref.pdf_matrix(render.PAD,h)),list(ref.warnings)


def raster(book, name, pn, clip):
    if pn is not None:
        with ExitStack() as stack:
            pdf = render.open_background(book,name,stack,True)
            require(not pdf.needs_pass and 0<=pn<len(pdf),'底图页码或密码异常')
            return render.page_png(pdf[pn],1500,clip)
    fmt = images.FORMATS[Path(name).suffix[1:].lower()]
    data = book.get(name)
    try:
        (w,h),orientation,data = images.decode(data,fmt)
    except images.Image.DecompressionBombError as exc:
        raise ValueError('图片像素尺寸超限') from exc
    if orientation>=5:
        w,h = h,w
    with render.pdf.open() as pdf:
        page = pdf.new_page(width=w,height=h)
        page.insert_image(page.rect,stream=data)
        return render.page_png(page,1500,clip)


def recognize(db, engine, token, png):
    key = digest((token+digest(png)).encode())
    row = db.execute('SELECT boxes FROM results WHERE key=?',(key,)).fetchone()
    if row:
        return key,json.loads(row[0]),True
    raw = engine.recognize_png(png)
    require(len(raw)<=500,'识别结果过多')
    boxes = []
    for x,y,h,text,w in raw:
        require(isinstance(text,str) and len(text)<=240 and 0<w<=1.01 and 0<h<=1.01
                and -.01<=x<=1-w+.01 and -.01<=y<=1-h+.01,'识别内容或位置异常')
        if text.strip():
            boxes.append([max(x,0),max(1-y-h,0),min(1,x+w),min(1,1-y),text.strip()])
    folded = text_index.fold(' '.join(box[4] for box in boxes))
    db.execute('INSERT INTO results VALUES(?,?,?)',(key,json.dumps(boxes,ensure_ascii=False),folded))
    return key,boxes,False


def collect(db):
    db.execute('DELETE FROM results WHERE NOT EXISTS (SELECT 1 FROM locations WHERE locations.key=results.key)')


def cached_boxes(db,book,names,location,version,mapping,engine,token,rasterize):
    before,proof = signature(book.path,names,book)
    row = db.execute("""SELECT boxes FROM locations JOIN results USING(key)
                    WHERE book=? AND page=? AND target=? AND crop=? AND engine=? AND stamp=?
                      AND version=? AND proof=?""",
                     (*location,token,before,version,proof)).fetchone()
    if row:
        boxes,reused = json.loads(row[0]),True
    else:
        png = rasterize()
        key,boxes,reused = recognize(db,engine,token,png)
        require(signature(book.path,names)==before,'识别时来源变化')
        db.execute('INSERT OR REPLACE INTO locations VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                   (*location,version,token,json.dumps(names),before,json.dumps(mapping),proof,key))
        collect(db)
    return boxes,reused


def update(db, source, ident, args, engine):
    no,obj = args.page,args.image
    require(no and no>0 and (args.scan or obj),'请指定 --page 和 --image 对象或 --scan')
    if obj:
        safe_id(obj.encode())
    clip = tuple(args.clip or FULL)
    x,y,w,h = clip
    require(0<=x<1 and 0<=y<1 and 0<w<=1 and 0<h<=1 and x+w<=1+1e-9 and y+h<=1+1e-9,
            '识别区域超出原图')
    token = engine_id(engine)
    location = (ident,no,obj or '',json.dumps(clip))
    with evidence.local_book(source,ident) as (book,_):
        version = book.tokens['fileHash.dat'][:20]
        require(not args.expect_version or version==args.expect_version,'来源版本变化，请重新定位')
        name,pn,mapping,warnings = target(book,no,obj)
        names = sorted(set(book.tokens)|{name})
        renew(db,ident,book,version)
        boxes,reused = cached_boxes(db,book,names,location,version,mapping,engine,token,
                                    lambda:raster(book,name,pn,clip))
    if len(boxes)>=500 or any(len(b[4])==240 for b in boxes):
        warnings.append('识别结果可能被截断')
    return dict(state='ready' if boxes else 'no_text',version=version,page=no,
                source='screenshot_ocr' if obj else 'scan_ocr',object=obj,crop=clip,
                lines=len(boxes),reused=reused,warnings=warnings)


@contextmanager
def store(root,limit_bytes):
    with closing(dates.connect(root,write=True,name=NAME)) as db,db:
        if limit_bytes is not None:
            limit = limit_bytes//db.execute('PRAGMA page_size').fetchone()[0]
            require(limit>0 and db.execute(f'PRAGMA max_page_count={limit}').fetchone()[0]<=limit,
                    'OCR 索引容量不足，请清理或调整 --ocr-mib')
        db.executescript('BEGIN IMMEDIATE;'+SCHEMA)
        yield db


def index(root, source, ident, args, limit_bytes, *, engine=contents_ocr):
    if args.clear:
        require(not args.page and not args.clip and not args.expect_version,'清理不能指定页、区域或版本')
        if not (root/NAME).exists():
            return dict(state='cleared',removed=0)
    try:
        with store(root,None if args.clear else limit_bytes) as db:
            if args.clear:
                removed = db.execute('DELETE FROM locations WHERE book=?',(ident,)).rowcount
                collect(db)
                db.commit()
                db.execute('VACUUM')
                return dict(state='cleared',removed=removed)
            return update(db,source,ident,args,engine)
    except sqlite3.Error as exc:
        return index_guard.failure(exc,root=root,name=NAME,clear=args.clear)


def matched_region(boxes, crop, terms):
    # Locate the matching lines relative to the original, before page projection.
    body = ' '.join(b[4] for b in boxes)
    normal = text_index.fold(body)
    positions = [(p,p+len(t)) for p,t in zip(text_index.closest(normal,terms),terms)]
    offset,selected = 0,[]
    for box in boxes:
        end = offset+len(text_index.fold(box[4]))
        if any(offset<r and end>l for l,r in positions):
            selected.append(box)
        offset = end
    l,t,r,b = regions.union(selected or boxes)
    x,y,w,h = crop
    l,t,r,b = x+l*w,y+t*h,x+r*w,y+b*h
    region = [round(v,5) for v in (l,t,r-l,b-t)]
    return region, text_index.snippet(body,terms,pos=min(l for l,_ in positions))


def excerpt(boxes, crop, mapping, terms):
    region,snippet = matched_region(boxes,crop,terms)
    width,height,(a,b0,c,d,tx,ty) = mapping
    def project(l,t,r,b):
        return render.visible_box(((l,1-t),(l,1-b),(r,1-t),(r,1-b)),0,
                                  (a,-b0,c,-d,tx,height-ty),width+2*render.PAD,height)
    return dict(snippet=snippet,region=region,page_clip=context(boxes,crop,region,project))


def context(boxes,crop,region,project=lambda *box:box):
    l,t,rw,rh = region
    x,y,w,h = crop
    bounds = project(l,t,l+rw,t+rh)
    # Include nearby lines that would be cut by the default context margin.
    if bounds:
        left,top,right,bottom = bounds
        for u,v,s,f,_ in boxes:
            other = project(x+u*w,y+v*h,x+s*w,y+f*h)
            if other and other[1]<=bottom+.07 and other[3]>=top-.07 and (
                    other[0]<=right+.055 and other[2]>=left-.055):
                bounds = regions.union((bounds,other))
    return regions.context_clip(bounds,[]) if bounds else None


@index_guard.guard_query
def query(root, source, rows, text, offset, limit, *, cached=False, engine=contents_ocr):
    terms = text_index.terms_for(text)
    token = engine_id(engine)
    hits,coverage,books = [],Counter(),Counter()
    with ExitStack() as stack:
        db = None
        if (root/NAME).exists():
            db = stack.enter_context(closing(dates.connect(root,name=NAME)))
            db.execute('BEGIN')
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='locations'").fetchone():
                db = None
        where = ' AND '.join('instr(folded,?)>0' for _ in terms)
        sql = f"""SELECT page,target,crop,version,engine,members,stamp,mapping,key,folded!='',{where}
                  FROM locations JOIN results USING(key) WHERE book=? ORDER BY page,target,crop"""
        for ident,row in rows.items():
            indexed = False
            for no,obj,crop,version,stored,names,before,mapping,key,readable,found in (
                    db.execute(sql,(*terms,ident)) if db else ()):
                indexed = True
                if stored!=token:
                    coverage['stale']+=1
                    continue
                if not cached:
                    try:
                        folder = demand.package(source,ident)
                        if signature(folder,json.loads(names))!=before:
                            coverage['stale']+=1
                            continue
                    except (OSError,ValueError,policy.CloudOnly,NotImplementedError) as exc:
                        coverage[evidence.category(exc)]+=1
                        continue
                coverage['indexed' if readable else 'no_text']+=1
                if found:
                    hit = dict(id=ident,title=row['title'][:120],folder=row['folder'][:120],
                               page=no,version=version,source='screenshot_ocr' if obj else 'scan_ocr')
                    if obj:
                        hit['object']=obj
                    if offset<=len(hits)<offset+limit:
                        boxes, = db.execute('SELECT boxes FROM results WHERE key=?',(key,)).fetchone()
                        hit.update(excerpt(json.loads(boxes),json.loads(crop),json.loads(mapping),terms))
                    hits.append(hit)
            books['selected' if indexed else 'not_indexed']+=1
    result = policy.batch(hits,offset,limit)
    result.update(state='match' if hits else 'no_match' if coverage['indexed'] else 'unavailable',
                  scope='selected_regions',coverage=dict(coverage),books=dict(books),
                  checked=evidence.now(),tablet_latest='unknown')
    return result
