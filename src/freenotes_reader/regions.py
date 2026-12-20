"""Locate surviving, dated ink in the same top-left coordinates as page --clip."""
from collections import Counter
from contextlib import ExitStack
from heapq import nsmallest
import math

from . import render
from .wire import require


def union(boxes):
    return (min(b[0] for b in boxes), min(b[1] for b in boxes),
            max(b[2] for b in boxes), max(b[3] for b in boxes))


def groups(boxes):
    """Merge nearby marks on a fixed grid, avoiding quadratic pair comparisons."""
    cells = {}
    visits = 0
    for i,(x,y,r,b) in enumerate(boxes):
        visits += (int(r*44)-int(x*44)+1) * (int(b*64)-int(y*64)+1)
        require(visits <= 500000, '笔画范围过大，请缩短区间')
        for u in range(int(x*44), int(r*44)+1):
            for v in range(int(y*64), int(b*64)+1):
                cells.setdefault((u,v), []).append(i)
    result = []
    while cells:
        pending = [next(iter(cells))]
        members = set()
        while pending:
            u,v = pending.pop()
            batch = cells.pop((u,v), None)
            if not batch:
                continue
            members.update(batch)
            pending.extend((u+i,v+j) for i in (-1,0,1) for j in (-1,0,1) if (u+i,v+j) in cells)
        result.append((union([boxes[i] for i in members]),members))
    return sorted(result, key=lambda pair:(pair[0][1],pair[0][0]))


def relative(box, dx=0, dy=0):
    x,y,r,b = box
    x,y = max(0,math.floor((x-dx)*10000)), max(0,math.floor((y-dy)*10000))
    r,b = min(10000,math.ceil((r+dx)*10000)), min(10000,math.ceil((b+dy)*10000))
    return [x/10000,y/10000,(r-x)/10000,(b-y)/10000]


def proximity(box, bounds):
    """Score relative to ink, using page fractions. No semantic assignment."""
    x,y,r,b = box
    l,t,right,bottom = bounds
    dx,dy = max(l-r,x-right),max(t-b,y-bottom)
    if dx<=0 and dy<=0:
        relation,gap = 'overlap',0
    elif dx<=0 and (0<y-bottom<=.12 or 0<t-b<=.04):
        relation = 'above' if bottom<y else 'below'
        gap = dy + (.025 if relation=='below' else 0)
    elif dy<=0 and 0<dx<=.06:
        relation = 'left' if right<x else 'right'
        gap = dx+.015
    else:
        return None
    area = (right-l)*(bottom-t)
    return (area>.45,gap,area),relation


def candidates(items, box, limit):
    def ranked():
        for bounds,info in items:
            hit = proximity(box,bounds)
            if hit:
                score,relation = hit
                yield score,dict(info,relation=relation,rect=relative(bounds))
    return [item for _,item in nsmallest(limit,ranked(),key=lambda pair:pair[0])]


def image_boxes(refs, width, height):
    for ref in refs:
        if ref.kind != 'image':
            continue
        a,bb,c,d,tx,ty = ref.pdf_matrix(render.PAD,height)
        # The PDF matrix uses bottom-left axes. Convert back to the page view.
        bounds = render.visible_box(((0,0),(0,1),(1,0),(1,1)),0,
                             (a,-bb,c,-d,tx,height-ty),width,height)
        if bounds:
            yield bounds,dict(object=ref.object)


def pdf_box(page,rect,width):
    """Top-left page fractions for the same non-proportional fit as compose_page."""
    rect = render.pdf.Rect(rect) & page.rect
    if rect.is_empty:
        return None
    sx = width/page.rect.width
    return ((render.PAD+rect.x0*sx)/(width+2*render.PAD),rect.y0/page.rect.height,
            (render.PAD+rect.x1*sx)/(width+2*render.PAD),rect.y1/page.rect.height)


def attach_context(book, no, rows):
    """Read only the requested page's native text, never images or OCR."""
    if not rows:
        return 'no_regions'
    _,width,_,bg,pn = book.pages[no-1][:5]
    if not bg:
        return 'no_pdf'
    name = 'PDFs/'+bg+'.pdf'
    before = book.local_stamp(name)
    with ExitStack() as stack:
        pdf = render.open_background(book,name,stack,True)
        if pdf.needs_pass or not 0<=pn<len(pdf):
            return 'unsupported'
        page = pdf[pn]
        if page.rotation or page.rect.is_empty:
            return 'unsupported'
        blocks = page.get_text('blocks',flags=render.pdf.TEXTFLAGS_TEXT)
        if len(blocks)>1024 or sum(len(block[4]) for block in blocks)>32768:
            return 'too_long'
        items = []
        for x,y,r,b,text,_,kind in blocks:
            text = ' '.join(text.split())
            if kind or not text.replace('\ufffd','').strip():
                continue
            bounds = pdf_box(page,(x,y,r,b),width)
            if not bounds:
                continue
            items.append((bounds,dict(snippet=text[:80])))
    require(before==book.local_stamp(name),'底图读取时来源变化')
    for row in rows:
        x,y,w,h = row['bounds']
        box = (x,y,x+w,y+h)
        matches = candidates(items,box,2)
        if matches:
            row['nearby_text'] = matches
            row['clip'] = context_clip(box,matches+row.get('nearby_images',[]),margin=.075)
    return 'available' if items else 'no_text'


def context_clip(box, candidates, *, margin=.085):
    # Preserve nearby question figures when they fit. A full-page background
    # should not turn a small ink crop into a full-resolution page.
    context = box
    for candidate in candidates:
        x,y,w,h = candidate['rect']
        expanded = union((context,(x,y,x+w,y+h)))
        if expanded[2]-expanded[0] <= .85 and expanded[3]-expanded[1] <= .55:
            context = expanded
        else:
            candidate['check_full_page'] = True
    x,y,r,b = context
    dx,dy = (.14,margin) if candidates else (.055,.07)
    return relative(context, max(dx,(.30-r+x)/2), max(dy,(.16-b+y)/2))


def locate(book, no, start, end, offset=0, limit=5):
    require(start and end and start<=end, '请指定有效的笔画日期或范围')
    require(offset>=0 and 1<=limit<=20,'区域每批 1 到 20 项')
    p,w,h,_,_,_,layer,notice = book.pages[no-1]
    width = w + 2*render.PAD
    warnings = set(notice + book.special)
    warnings.update(w for ref in book.images[no] for w in ref.warnings)
    boxes, stroke_days, counts = [], [], Counter()
    stats = render.InkStats()
    if layer:
        for *_,box,day in render.visible_ink(book.get(layer),p[1],w,h,book.offset,stats):
            if day and start<=day<=end:
                boxes.append(box)
                stroke_days.append(day)
                counts[day] += 1
                require(len(boxes)<=20000, '指定日期笔画过多，请缩短区间')
    warnings.update(stats.warnings)
    undated,unresolved = stats.undated,stats.unresolved
    if undated:
        warnings.add('存在无法核实日期的笔画，已排除')
    if unresolved:
        warnings.add('部分笔画位置无法核实，已排除')
    clusters = groups(boxes)
    results = []
    images = list(image_boxes(book.images[no],width,h)) if offset<len(clusters) else []
    for i,(box,members) in enumerate(clusters[offset:offset+limit], offset+1):
        figures = candidates(images,box,3)
        item = dict(region=i, strokes=len(members), bounds=relative(box), clip=context_clip(box,figures))
        if start!=end:
            item['days'] = sorted({stroke_days[j] for j in members})
        if figures:
            item['nearby_images'] = figures
        results.append(item)
    result = dict(day=start, until=end, scope='surviving_ink', hits=dict(counts), undated=undated,
                  unresolved=unresolved, count=len(clusters), regions=results, warnings=sorted(warnings)[:8])
    if offset+limit<len(clusters):
        result['next_offset'] = offset+limit
    return result
