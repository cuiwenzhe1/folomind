"""Optional local-only whiteboard objects. Never enumerate the image directory."""
from dataclasses import replace
import math

from . import images, render
from .wire import F, digest, require, safe_id, unknown_fields


def placement_box(ref):
    a,b,c,d,x,y = ref.pdf_matrix(0,0)
    return render.visible_box(((0,0),(1,0),(1,1),(0,1)),0,
                              (a,-b,c,-d,x,-y),None,None)


def text_object(obj, key, check):
    """Observed text payload 6/6/1. Formatting runs are not body fragments."""
    require(len(obj[6])<=256*1024,'文本对象过大')
    check(F(obj[6]),{6},'文本内容')
    parts = []
    for run in render.bounded_fields(obj[6],6,128,'文本段数超限'):
        check(F(run),{1},'文本段')
        for data in render.bounded_fields(run,1,128,'文本片段过多'):
            require(isinstance(data,bytes),'文本编码未知')
            parts.append(data.decode('utf-8'))
    body = ''.join(parts)
    require(body and len(body)<=65536,'正文为空或过长')
    rect,matrix,frame,transform = images.object_geometry(obj)
    check(frame,{1,2},'文本框')
    check(F(frame[1]),{1,2},'文本位置')
    check(F(frame[2]),{1,2},'文本尺寸')
    check(transform,{1,2,3,4,5,6},'文本变换')
    ref = images.Placement(1,key,'',rect,matrix,kind='text')
    return ref,body


def draw_text(sheet, ref, body, left, top):
    # Small plain-text previews only. The exact UTF-8 text remains accessible.
    x,y,w,h = ref.rect
    rect = render.pdf.Rect(x-left,y-top,x-left+w,y-top+h)
    lines = body.replace('\u200b','').splitlines() or ['']
    size = min(h/(1.7*len(lines)), w/(max(map(len,lines))+1), 128)
    if size >= 0.5:
        for scale in (1,.7):
            if sheet.insert_textbox(rect,'\n'.join(lines),fontsize=size*scale,
                                    fontname='china-s',color=(.1,.16,.2)) >= 0:
                return


class Objects:
    def __init__(self, directory):
        self.directory = directory
        self.refs = []
        self.resources = set()
        self.texts = []
        self.text_chars = 0
        self.text_gaps = 0
        self.expected = 0
        self.incomplete_refs = False
        self.seen = {}
        self.stamps = {}
        self.warnings = set()
        self.gaps = 0
        self.gap_blocks = set()
        self.files = 0

    def load(self, book, coords, blocks, order, file_state):
        self.book = book
        self.known_visibility = order is not None
        self.file_state = file_state
        self.store = images.ImageStore(book,self.directory) if self.directory else None
        budget = 0
        for xy in sorted(coords):
            bid,layers = blocks[xy]
            for layer,cid in layers.items():
                name = f'FNBlocksObject/{cid}.dat'
                if name not in book.hashes:
                    continue
                if (order is None and layer) or (order is not None and layer not in order):
                    self.gaps += 1
                    self.gap_blocks.add(xy)
                    self.incomplete_refs = True
                    continue
                rank = 0 if order is None else order[layer]
                if rank is None:
                    continue
                self.expected += 1
                state = self.stamps[name] = file_state(book,name)
                if isinstance(state,str):
                    self.gaps += 1
                    self.gap_blocks.add(xy)
                    self.incomplete_refs = True
                    self.warnings.add(f'块 {xy} 对象文件不可用 ({state})')
                    continue
                budget += state[2]
                require(budget<=16*1024**2,'白板对象数据过大，请用 --block 缩小范围')
                raw = book.get(name)
                book.cache.pop(name,None)
                self.files += 1
                head = F(raw)
                require(head.get(1)==cid.encode() and head.get(2)==bid,
                        f'块 {xy} 对象内容编号冲突')
                if unknown_fields(head,{1,2,3},f'块 {xy} 对象文件',self.warnings):
                    self.incomplete_refs = True
                    self.gap_blocks.add(xy)
                for entry in render.bounded_fields(raw,3,images.MAX_PLACEMENTS,'块内对象数量超限'):
                    previous = self.gaps
                    self.add(xy,entry,bid,layer,rank,file_state)
                    if self.gaps != previous:
                        self.gap_blocks.add(xy)
        self.refs.sort(key=lambda item:item[:2])
        self.verify()

    def add(self, xy, entry, bid, layer, rank, file_state):
        pair = F(entry)
        key = safe_id(pair[1])
        indexed = F(pair[2])
        def check(data,allowed,part):
            if unknown_fields(data,allowed,f'块 {xy} 对象 {key} {part}',self.warnings):
                self.incomplete_refs = True
                self.gap_blocks.add(xy)
        check(pair,{1,2},'条目')
        check(indexed,{1,2,3},'索引')
        require(indexed.get(2)==bid and indexed.get(3,b'')==layer.encode(),
                f'块 {xy} 对象归属冲突')
        signature = digest(indexed[1])
        identity = layer,key
        if identity in self.seen:
            require(self.seen[identity]==signature,f'块 {xy} 跨块对象冲突')
            return
        require(len(self.seen)<images.MAX_PLACEMENTS,'白板对象数量超限')
        self.seen[identity] = signature
        obj = F(indexed[1])
        require(obj[1]==pair[1],f'块 {xy} 对象编号不一致')
        text = 6 in obj and 7 not in obj
        check(obj,{1,2,3,4,5,6 if text else 7,8,9,11},'属性')
        if text:
            if not self.known_visibility:
                self.gaps += 1
                self.text_gaps += 1
                self.warnings.add(f'块 {xy} 可见性未知，未读取文本')
                return
            try:
                ref,body = text_object(obj,key,check)
            except (ValueError,KeyError,TypeError):
                self.gaps += 1
                self.text_gaps += 1
                self.warnings.add(f'块 {xy} 文本对象格式或位置无法确认')
                return
            self.text_chars += len(body)
            require(self.text_chars<=524288,'白板文本过多，请用 --block 缩小范围')
            self.texts.append((rank,xy,ref,body))
            if self.store:
                self.warnings.add('文本为简化预览，原文请用 --text 核对')
            if not previewable(ref,body):
                self.warnings.add(f'块 {xy} 文本仅提取，未绘制')
            return
        ref,warning = images.parse_object(entry,1,len(self.seen),bid,{bid:0})
        if warning:
            self.gaps += 1
            self.incomplete_refs = True
            self.warnings.add(f'块 {xy} {warning}')
            return
        require(ref.resource in self.book.hashes,f'块 {xy} 图片缺少校验信息')
        self.resources.add(ref.resource)
        if ref.resource not in self.stamps:
            self.stamps[ref.resource] = file_state(self.book,ref.resource)
        state = self.stamps[ref.resource]
        if isinstance(state,str):
            self.gaps += 1
            self.warnings.add(f'块 {xy} 图片不可用 ({state})')
            return
        self.warnings.update(ref.warnings)
        time = F(indexed[1]).get(11,0)
        require(math.isfinite(time),'对象顺序异常')
        self.refs.append((rank,time,ref))

    def verify(self):
        self.book.check_local()
        require(all(self.file_state(self.book,k)==v for k,v in self.stamps.items()),
                '对象或图片读取时发生变化')

    def boxes(self):
        for _,_,ref in self.refs:
            yield placement_box(ref)
        for _,_,ref,_ in self.texts:
            yield placement_box(ref)

    def resolve(self, canvas, clip):
        # Metadata determines the map before any pixel decoding. Do not read
        # unrelated full-resolution image data when zooming into one area.
        left,top,w,h = canvas
        x,y,dx,dy = clip or (0,0,1,1)
        for _,_,ref in self.refs:
            l,t,r,b = placement_box(ref)
            if r>=left+x*w and b>=top+y*h and l<=left+(x+dx)*w and t<=top+(y+dy)*h:
                self.store.resolve(ref)

    def draw(self, sheet, rank, left, top):
        for z,_,ref in self.refs:
            if z==rank and ref.resource in self.store.by_path:
                self.store.draw(sheet,replace(ref,offset_y=-top),-left)
        for z,_,ref,body in self.texts:
            if z==rank and previewable(ref,body):
                draw_text(sheet,ref,body,left,top)


def previewable(ref, body):
    return ref.matrix==images.IDENTITY and len(body)<=2048 and not any(
        ord(c)<32 and c not in '\t\r\n' for c in body)
