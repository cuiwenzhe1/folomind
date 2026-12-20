"""Geometric navigation only. Keep region numbers tied to a specific local view."""
import math
import re

from . import regions
from .sketch_images import placement_box
from .wire import digest, require


def frame(drawings, assets):
    boxes = [item[4] for _,item in drawings]
    if assets:
        boxes.extend(assets.boxes())
    if not boxes:
        return None
    x,y,r,b = regions.union(boxes)
    left,top = math.floor(x)-32,math.floor(y)-32
    return left,top,math.ceil(r)-left+32,math.ceil(b)-top+32


def relative(box, canvas):
    l,t,w,h = canvas
    x,y,r,b = box
    return (x-l)/w,(y-t)/h,(r-l)/w,(b-t)/h


def locate(items, assets, canvas):
    if not canvas:
        return []
    # Preserve each object's edges. Large strokes can connect otherwise
    # unrelated clusters; leave them visible without merging across the board.
    candidates = [('image',relative(placement_box(ref),canvas)) for _,_,ref in assets.refs]
    candidates.extend(('text',relative(placement_box(ref),canvas)) for _,_,ref,_ in assets.texts)
    contexts = [box for _,box in candidates]
    objects = len(candidates)
    marks = [relative(item[4],canvas) for _,item in items]
    small = [b for b in marks if b[2]-b[0]<.18 and b[3]-b[1]<.22]
    # Bound grid work even for dense canvases by grouping point centres.
    centres = [((x+r)/2,(y+b)/2)*2 for x,y,r,b in small]
    for _,members in regions.groups(centres):
        box = regions.union([small[i] for i in members])
        x,y,r,b = box
        # Include short nearby annotations even when they protrude beyond
        # the image. Never enlarge its labelled border or infer ownership.
        near = False
        for i in range(objects):
            a,t,c,d = candidates[i][1]
            if (x>=a-.065 and r<=c+.065 and y>=t-.04 and b<=d+.04 and
                    x<=c+.012 and r>=a-.012 and y<=d+.012 and b>=t-.012):
                contexts[i] = regions.union((contexts[i],box))
                near = True
            elif candidates[i][0]=='image':
                # A wider cluster can straddle the edge of a diagram. Retain
                # its separate label, but allow a bounded margin of context.
                overlap = max(0,min(c,r)-max(a,x))*max(0,min(d,b)-max(t,y))
                mx,my = .55*(c-a),.55*(d-t)
                if (overlap>.4*(r-x)*(b-y) and x>=a-mx and r<=c+mx
                        and y>=t-my and b<=d+my):
                    contexts[i] = regions.union((contexts[i],box))
        if not near:
            candidates.append(('ink',box))
            contexts.append(box)
    if not candidates and marks:
        candidates.append(('ink',regions.union(marks)))
        contexts.append(candidates[0][1])
    entries = sorted(zip(candidates,contexts),key=lambda v:(v[0][1][1],v[0][1][0],v[0][0]))
    return [dict(region=f'R{i:02}',kind=kind,bounds=regions.relative(box),
                 clip=regions.relative(context,.022,.032))
            for i,((kind,box),context) in enumerate(entries,1)]


def identify(stamp,assets,rows):
    return digest(repr((stamp,sorted(assets.stamps.items()),rows)).encode())[:20]


def choose(rows, name):
    match = next((r for r in rows if r['region']==name),None)
    require(match is not None,'区域编号无效，请重新查看 --overview')
    return match


def annotate(sheet, rows):
    w,h = sheet.rect.width,sheet.rect.height
    size = min(max(w,h)/112,w/4,h/2)
    color = (.02,.33,.54)
    occupied = []
    for row in rows:
        x,y,dx,dy = row['bounds']
        x,y,r,b = x*w,y*h,(x+dx)*w,(y+dy)*h
        sheet.draw_rect((x,y,r,b),color=color,width=size*.08)
        tw,th = size*2.45,size*1.33
        options = ((x,y-th),(x-tw,y),(r,y),(x,b),(r-tw,y-th),(r-tw,b),(x,y))
        for l,t in options:
            if 0<=l<=w-tw and 0<=t<=h-th and all(abs(l-u)>=tw or abs(t-v)>=th for u,v in occupied):
                break
        else:
            l,t = min(x,w-tw),min(y,h-th)
        occupied.append((l,t))
        sheet.draw_rect((l,t,l+tw,t+th),color=None,fill=color)
        sheet.insert_text((l+size*.12,t+size*1.03),row['region'],fontsize=size,
                          color=(1,1,1),fontname='hebo')


def excerpts(assets, query):
    """Bound each returned text segment; preserve line breaks and exact offsets."""
    if query is not None:
        require(0<len(query.strip())<=120,'关键词长度应为 1 到 120')
    rows = []
    for n,(_,xy,ref,body) in enumerate(assets.texts,1):
        info = dict(text_index=n,block=list(xy),box=list(placement_box(ref)),length=len(body))
        starts = range(0,len(body),400)
        if query is not None:
            match = re.search(re.escape(query),body,re.IGNORECASE)
            if not match:
                continue
            starts = [max(0,match.start()-100)]
        for start in starts:
            rows.append(dict(info,start=start,text=body[start:start+400]))
    return rows
