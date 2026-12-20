"""Unbound file commands. No notebook setup, discovery, sync or usage logging."""
from collections import Counter
from contextlib import ExitStack
import errno
from pathlib import Path
import sqlite3

from . import host
from . import evidence, file_ocr, file_store, policy, standalone, text_index
from .documents import PageView
from .file_store import check, FileIssue


def register(sub):
    parser = sub.add_parser('file',help='只读打开单份本地 PDF、PNG 或 JPEG，无需绑定')
    actions = parser.add_subparsers(dest='action',required=True)
    info = actions.add_parser('inspect',help='检查格式、页数、版本和可用能力')
    toc = actions.add_parser('outline',help='按 PDF 书签或前置文字目录查找章节')
    find = actions.add_parser('search',help='限页检索原生文字或已选 OCR 区域')
    preview = actions.add_parser('page',help='输出带批注的整页或局部 PNG')
    notes = actions.add_parser('annotations',help='列出指定页 PDF 批注、位置及批注时间')
    read = actions.add_parser('ocr',help='用本机 OCR 识别选定页面或区域')
    for p in (info,toc,find,preview,notes,read):
        p.add_argument('path',type=Path)
        p.add_argument('--expect-version',help='仅接受给定的内容版本')
    for p in (toc,find,notes,read):
        p.add_argument('--offset',type=int,default=0)
        p.add_argument('--limit',type=int,default=5)
    toc.add_argument('text',nargs='?',default='')
    toc.add_argument('--front',help='明确指定目录页范围，跳过书签')
    toc.add_argument('--depth',type=int,choices=range(1,13))
    toc.add_argument('--page-offset',type=int,help='已核对的 PDF 页序减印刷页码')
    find.add_argument('text')
    find.add_argument('--pages',help='页码或范围，如 1,4-8。默认前 32 页')
    find.add_argument('--ocr',action='store_true',help='只检索已识别区域，不启动 OCR')
    preview.add_argument('page',type=int,nargs='?',default=1)
    preview.add_argument('--width',type=int,default=1200)
    notes.add_argument('--page',type=int,required=True)
    read.add_argument('--page',type=int,help='PDF 必填，图片默认为 1')
    for p in (read,preview):
        p.add_argument('--clip',type=float,nargs=4,metavar=('X','Y','W','H'),
                       help='以显示方向左上角为原点，使用 0 到 1 的比例')


def search(doc, args):
    terms = text_index.terms_for(args.text)
    if args.pages is None:
        chosen = range(1,min(32,doc.pages)+1)
    else:
        check(args.pages!='all' and len(args.pages)<=256,'invalid','请指定明确的页码范围')
        chosen = sorted(text_index.select_pages(args.pages,doc.pages))
    coverage = Counter()
    matches = []
    for page in chosen:
        if args.ocr:
            state,items = doc.recognition.matches(doc.src.sha,page,terms)
            matches.extend(((False,0,page),item) for item in items)
        else:
            state,body = doc.extract_text(page)
            if state=='indexed':
                normalized = text_index.fold(body)
                if all(t in normalized for t in terms):
                    rank = (*text_index.relevance(normalized,terms),page)
                    hit = dict(page=page,source='pdf_text',snippet=text_index.snippet(body,terms))
                    matches.append((rank,hit))
        coverage[state] += 1
    matches.sort(key=lambda found:found[0])
    result = policy.batch([item for _,item in matches],args.offset,args.limit)
    if matches:
        state = 'match'
    elif coverage['indexed']:
        state = 'no_match'
    elif coverage['no_text']==len(chosen):
        state = 'no_text'
    else:
        state = 'unavailable'
    result.update(state=state,scope='selected_regions' if args.ocr else 'pdf_text',
                  coverage=dict(coverage),searched_pages=len(chosen),
                  unsearched_pages=doc.pages-len(chosen),selection=args.pages or f'1-{len(chosen)}')
    if not args.pages and len(chosen)<doc.pages:
        result['next_page'] = len(chosen)+1
    return result


def dispatch(doc, args):
    if args.action=='inspect':
        return doc.inspect()
    if args.action=='page':
        check(300<=args.width<=3600,'invalid','页图宽度应为 300 至 3600')
        return doc.render_page(PageView(args.page,args.width,args.clip))
    if args.action=='search':
        return search(doc,args)
    if args.action=='outline':
        return doc.outline(args)
    if args.action=='annotations':
        result = policy.batch(list(doc.annotations(args.page)),args.offset,args.limit)
        return dict(result,state='ready',page=args.page,scope='pdf_annotations')
    if args.action=='ocr':
        return doc.ocr(args)
    raise ValueError('未知文件操作')


def process(args, root, limits):
    # The source exits first, so its final verification can roll back both databases.
    with ExitStack() as stack:
        text_budget = limits['text_mib']*policy.MIB
        db = stack.enter_context(file_store.database(root,'text.sqlite3',text_budget,file_store.CATALOG))
        recognition = None
        if args.action=='ocr' or getattr(args,'ocr',False):
            db_ocr = stack.enter_context(file_store.database(root,'ocr.sqlite3',
                                           limits['ocr_mib']*policy.MIB,file_ocr.SCHEMA))
            recognition = file_ocr.Recognitions(db_ocr)
        src = stack.enter_context(file_store.local_source(args.path,db,args.expect_version))
        doc = stack.enter_context(standalone.open_document(src,file_store.Entries(db,text_budget),
                                                           root,limits['cache_mib']*policy.MIB))
        doc.recognition = recognition
        if args.action=='ocr' and args.page is None:
            check(src.kind!='pdf','invalid','识别 PDF 请指定 --page')
            args.page = 1
        return {**doc.info(),**dispatch(doc,args)}


def run(args, root, workspace):
    """Keep file errors structured. Do not leak input paths or arbitrary parser messages."""
    folder = root/'files'
    try:
        check(not host.redirected(folder) and not host.redirected((folder/'poll.lock')),
              'invalid','独立文件缓存目录异常')
        check(not host.within(file_store.canonical(args.path).parent,root.resolve()),
              'invalid','请使用缓存目录外的原始文件')
        if hasattr(args,'limit'):
            check(args.offset>=0 and 1<=args.limit<=50,'invalid','每批 1 至 50 项，偏移量应非负')
        if getattr(args,'clip',None):
            x,y,w,h = args.clip
            check(0<=x<1 and 0<=y<1 and 0<w<=1 and 0<h<=1 and x+w<=1+1e-9 and y+h<=1+1e-9,
                  'invalid','局部区域超出页面')
        with workspace(folder):
            result = process(args,folder,policy.resources(root,policy.load(root)))
    except FileIssue as exc:
        result = dict(state=exc.state,warning=str(exc))
    except policy.CloudOnly:
        result = dict(state='cloud_only',warning='来源尚未下载，未请求取回')
    except NotImplementedError as exc:
        result = dict(state='unsupported',warning=str(exc)[:120])
    except OSError as exc:
        state = evidence.category(exc)
        if exc.errno==errno.ENOSPC:
            state='capacity'
        result = dict(state=state,warning='无法读取来源或缓存，请检查本机文件状态和可用空间')
    except sqlite3.Error as exc:
        state = 'capacity' if getattr(exc,'sqlite_errorcode',None)==sqlite3.SQLITE_FULL else 'cache_error'
        result = dict(state=state,warning='独立文件缓存写入失败或容量不足')
    except ValueError as exc:
        result = dict(state='busy' if '另一进程' in str(exc) else 'invalid',warning=str(exc)[:120])
    except (RuntimeError,IndexError,OverflowError,TypeError):
        result = dict(state='unverified',warning='文件解析或本地识别未完成，请核对原件')
    return dict(result,checked=evidence.now())

