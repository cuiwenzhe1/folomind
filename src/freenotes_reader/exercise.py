"""Position-only practice navigation on explicitly selected native or scanned PDF pages."""
from collections import defaultdict
from contextlib import ExitStack
import re
import json
from struct import unpack

from . import contents_ocr, index_guard, ocr, dates, evidence, policy, regions, render, text_index
from .wire import require

CHAPTER = re.compile(r'^第([0-9]{1,3}|[一二三四五六七八九十]{1,3})章')
NUMBER = re.compile(r'^(?:第([0-9]{1,4})题|(?:例题?|习题)?([0-9]{1,4})(?:[、:)]|\.(?![0-9]))|[【(\[]([0-9]{1,4})[】)\]])')
ANSWER = re.compile(r'^(?:【|\[)?(?:参考答案|习题解答|答案|解析|解答|详解|题解|解题分析|答:|正确答案)')


SECTION = re.compile(r'^([1-9]\d{0,2})(?:\.\d{1,3}){1,3}(?![\d.])(?=[\u4e00-\u9fff])')
SOLUTION_TITLE = re.compile(r'^(?:本[章节]|课后|综合|选择题|单项选择题)?(?:习题|练习题?)?(?:参考)?(?:答案|解析|解答|题解)')


def chapter_no(s):
    if s.isdecimal():
        return int(s)
    digits = '零一二三四五六七八九'
    if len(s)==1 and s in digits:
        return digits.index(s)
    if re.fullmatch('[一二三四五六七八九]?十[一二三四五六七八九]?',s):
        left,_,right = s.partition('十')
        return 10*(digits.index(left) if left else 1)+digits.index(right)
    return None


def lines(page,width):
    if page.rotation or page.rect.is_empty:
        return 'unsupported',[]
    blocks = page.get_text('dict',flags=render.pdf.TEXTFLAGS_TEXT,sort=True)['blocks']
    rows,length = [],0
    for block in blocks:
        for line in block.get('lines',[]):
            text = ''.join(s['text'] for s in line['spans'])
            length += len(text)
            if len(rows)>=1024 or length>text_index.MAX_CHARS:
                return 'too_long',[]
            normalized = text_index.fold(text)
            bounds = regions.pdf_box(page,line['bbox'],width)
            if bounds and normalized.replace('\ufffd',''):
                rows.append((normalized,bounds,text))
    if rows and all(t.isdecimal() or box[3]<.12 or box[1]>.88 for t,box,_ in rows) and not any(
            NUMBER.match(t) for t,_,_ in rows):
        return 'sparse_text',rows
    return (None if rows else 'no_text'),rows


def scan_rows(boxes,width):
    """OCR boxes are relative to the background. Account for both page margins."""
    groups = []
    for x,y,r,b,text in sorted(boxes,key=lambda v:(v[1],v[0])):
        item = (x,y,r,b,text)
        if groups:
            last = groups[-1][0]
            if min(last[3],b)-max(last[1],y) >= .5*min(last[3]-last[1],b-y):
                groups[-1].append(item)
                continue
        groups.append([item])
    rows = []
    columns = False
    def project(v):
        return (render.PAD+width*v)/(width+2*render.PAD)

    for group in groups:
        runs = []
        for item in sorted(group):
            if not runs or item[0]-runs[-1][-1][2]>.15:
                runs.append([])
            runs[-1].append(item)
        for run in runs:
            x,y,r,b = regions.union(run)
            raw = ' '.join(o[4] for o in run)
            t = text_index.fold(raw)
            if len(runs)>1 and x>.4 and NUMBER.match(t):
                columns = True
            rows.append((t,(project(x),y,project(r),b),raw))
    return rows,columns


def read_scan(db,book,ident,name,no,sheet,width,height,version,stats):
    mapping = (width,height,(width,0,0,height,render.PAD,0))
    def rasterize():
        png = render.page_png(sheet,1500,ocr.FULL)
        w,h = unpack('>II',png[16:24])
        stats['ocr_pixels'] += w*h
        return png
    boxes,reused = ocr.cached_boxes(db,book,sorted(set(dates.CORE)|{name}),
        (ident,no,'',json.dumps(ocr.FULL)),version,mapping,contents_ocr,
        ocr.engine_id(contents_ocr),rasterize)
    stats['ocr_pages'] += 1
    stats['ocr_reused'] += int(reused)
    rows,columns = scan_rows(boxes,width)
    if columns:
        return 'columns',[]
    if len(boxes)>=500 or any(len(b[4])>=240 for b in boxes):
        return 'ocr_truncated',[]
    if not rows or all(t.isdecimal() for t,_,_ in rows):
        return 'ocr_no_text',[]
    return None,rows


def scan(pages,args):
    """Carry a heading only across adjacent pages of the same PDF and layout."""
    results = []
    previous = chapter = section_id = tail = None
    answers = False
    unknown = set()
    for no,name,pn,rows in pages:
        if previous!=(no-1,name,pn-1):
            chapter = section_id = tail = None
            answers = False
        previous = no,name,pn
        active = None
        leading = []
        for i,(line,box,raw) in enumerate(rows):
            heading = CHAPTER.match(line)
            section = SECTION.match(line)
            prefix = heading or section
            rest = line[prefix.end():] if prefix else line
            answer = ANSWER.match(rest) or SOLUTION_TITLE.match(rest)
            practice = rest.startswith(('课后习题','随堂练习','本章习题','本节习题','练习题','习题')) and not answer
            if prefix or answer or practice:
                active = tail = None
                if prefix:
                    next_chapter = chapter_no(prefix[1])
                    # Textbooks repeat the chapter in a running header every other page.
                    # Carry the mode only across an already verified contiguous section.
                    repeated = (heading and next_chapter is not None and next_chapter==chapter
                                and i<3 and box[1]<.1)
                    if not repeated:
                        section_id = section[0] if section else None
                        answers = False
                    chapter = next_chapter
                if answer or practice:
                    answers = bool(answer)
                elif prefix and '答案' in rest:
                    answers = True
                continue
            marker = NUMBER.match(line)
            if marker:
                active = None
                if int(next(g for g in marker.groups() if g))!=args.number:
                    continue
                if args.chapter and chapter is None:
                    unknown.add(no)
                if args.chapter and args.chapter!=chapter:
                    continue
                solution = answers or bool(ANSWER.match(line[marker.end():]))
                if solution!=args.answers:
                    continue
                if not args.answers and re.fullmatch(r'[a-h]{1,4}[。.]?',line[marker.end():]):
                    # A bare answer code may start the selected range before a heading.
                    continue
                active = dict(page=no,chapter=chapter,boxes=[box])
                if section_id:
                    active['section'] = section_id
                # Never pass through source text in practice mode.
                if args.answers:
                    active['snippet'] = ' '.join(raw.split())[:72]
                results.append(active)
            elif active and box[1]-active['boxes'][-1][3]<.09:
                active['boxes'].append(box)
            elif i==len(leading) and box[1]<.30:
                leading.append(box)
            else:
                active = None
        if tail and leading:
            tail['continuation'] = dict(page=no,clip=regions.relative(regions.union(leading),.01,.005))
        tail = active if active and active['boxes'][-1][3]>.70 else None
    for row in results:
        row['clip'] = regions.relative(regions.union(row.pop('boxes')),.01,.005)
    return results,unknown


def nearby_ink(book,layout,rows,day):
    # Only the requested, displayed question candidates. Never load screenshots.
    cache = {}
    for hit in rows:
        for row in (hit,hit.get('continuation')):
            if not row:
                continue
            n = row['page']
            if n not in cache:
                _,_,page,w,h,layer = layout[n-1]
                def read():
                    stats = render.InkStats()
                    boxes = []
                    if layer:
                        for *_,box,stamp in render.visible_ink(book.get(layer),page[1],w,h,book.offset,stats):
                            if stamp==day:
                                require(len(boxes)<20000,'笔迹范围过大')
                                boxes.append(box)
                    groups = [(box,dict(strokes=len(ids))) for box,ids in regions.groups(boxes)]
                    return dict(state=stats.issue or 'verified_local',groups=groups)
                cache[n] = evidence.run(read,0)
                book.cache.pop(layer,None)
            data = cache[n]
            row['ink_state'] = data['state']
            x,y,w,h = row['clip']
            found = regions.candidates(data.get('groups',[]),(x,y,x+w,y+h),3)
            if found:
                row['nearby_ink'] = found


@index_guard.guard_query
def lookup(source,ident,args,*,root=None,budget=None):
    require(1<=args.number<=9999 and (args.chapter is None or 1<=args.chapter<=999),'章号或题号越界')
    require(0<=args.offset and 1<=args.limit<=10,'每批最多 10 项')
    gaps = defaultdict(list)
    pages = []
    scanned = set()
    stats = dict(ocr_pages=0,ocr_reused=0,ocr_pixels=0)
    with ExitStack() as batch, evidence.local_book(source,ident) as (book,_):
        version = book.tokens['fileHash.dat'][:20]
        require(not args.expect_version or version==args.expect_version,'来源版本变化，请重新定位')
        layout = list(book.layout())
        chosen = text_index.bounded_pages(args.pages,len(layout),32)
        selected_ocr = set()
        db = None
        if args.ocr_pages is not None:
            require(args.expect_version,'扫描查题请先核对 --expect-version')
            selected_ocr = set(text_index.bounded_pages(args.ocr_pages,len(layout),12))
            require(selected_ocr.issubset(chosen),'OCR 页码必须在 --pages 内')
        sources = defaultdict(list)
        for no in chosen:
            _,_,p,w,h,_ = layout[no-1]
            try:
                bg,pn,_,_ = render.background(p,no,w,h,[],[])
            except dates.INVALID:
                gaps['unsupported'].append(no)
                continue
            if bg:
                sources['PDFs/'+bg+'.pdf'].append((no,pn,w))
            else:
                gaps['no_pdf'].append(no)
        for name,selected in sources.items():
            try:
                book.local_stamps[name] = book.local_stamp(name)
            except (policy.CloudOnly,FileNotFoundError) as exc:
                if len(sources)==1:
                    raise
                gaps[evidence.category(exc)].extend(no for no,_,_ in selected)
                continue
            with ExitStack() as stack:
                pdf = render.open_background(book,name,stack,True)
                for no,pn,width in selected:
                    if pdf.needs_pass or not isinstance(pn,int) or not 0<=pn<len(pdf):
                        gaps['unsupported'].append(no)
                        continue
                    sheet = pdf[pn]
                    reason,rows = lines(sheet,width)
                    if no in selected_ocr and reason in ('sparse_text','no_text'):
                        if db is None:
                            db = batch.enter_context(ocr.store(root,budget))
                        try:
                            reason,rows = read_scan(db,book,ident,name,no,sheet,width,
                                                    layout[no-1][4],version,stats)
                        except NotImplementedError:
                            reason = 'ocr_unavailable'
                        except RuntimeError:
                            reason = 'ocr_error'
                        if not reason:
                            scanned.add(no)
                    if reason:
                        gaps[reason].append(no)
                    else:
                        pages.append((no,name,pn,rows))
        matches,unknown = scan(sorted(pages),args)
        for match in matches:
            match['source'] = 'scan_ocr' if match['page'] in scanned else 'pdf_text'
            if match['page'] in scanned:
                match.pop('snippet',None)
        if unknown:
            gaps['chapter_unknown'].extend(unknown)
        result = policy.batch(matches,args.offset,args.limit)
        if args.ink_day:
            result['ink_day'] = str(args.ink_day)
            nearby_ink(book,layout,result['matches'],str(args.ink_day))
    result.update(state=dates.coverage_state(matches,gaps),number=args.number,
                  scope='answers' if args.answers else 'practice',version=version,
                  selected=len(chosen),text_pages=len(pages)-len(scanned),ambiguous=len(matches)>1)
    if selected_ocr:
        result.update(stats)
    if gaps.get('no_text') or gaps.get('sparse_text'):
        result['next'] = 'select_ocr_pages'
    if gaps:
        result['gaps'] = {key:dates.ranges(values) for key,values in gaps.items()}
    return result
