"""Manual multi-source catalog. Searches never discover files or run extraction."""
from collections import Counter
from datetime import date
from itertools import islice, zip_longest
from pathlib import Path
import sqlite3

from . import host
from . import dates, evidence, file_store, library_store as store, library_index as index, policy, text_index
from .file_store import check, FileIssue


def register(sub):
    library = sub.add_parser('library',help='管理选定目录，联合查找 PDF、图片和试用笔记')
    commands = library.add_subparsers(dest='action',required=True)
    tasks = {}
    for action,help_text in (
        ('add','仅登记资料目录'),('mode','调整使用策略'),('status','查看目录及占用'),
        ('list','列出上次刷新发现的文件'),('refresh','手动刷新一个目录'),('index','提取一个 PDF 的指定页或前 32 页'),
        ('ocr','明确识别一张图片或一页 PDF'),('locate','核实并返回本机路径'),
        ('search','只查已有索引和标题'),('clear','预览或清空来源索引，保留目录'),
        ('remove','预览或移除来源及其索引')):
        p = tasks[action] = commands.add_parser(action,help=help_text)
        if action not in ('status','search'):
            p.add_argument('name')
        if action in ('index','ocr','locate'):
            p.add_argument('file',help='相对所选目录的文件名')
            p.add_argument('--expect-version')
        if action in ('remove','clear'):
            p.add_argument('--apply',action='store_true',help='实际执行，默认仅预览')
        if action in ('search','status','list'):
            p.add_argument('--offset',type=int,default=0)
            p.add_argument('--limit',type=int,default=5)
    tasks['add'].add_argument('path',type=Path)
    tasks['add'].add_argument('--mode',choices=store.MODES,default='demand')
    tasks['mode'].add_argument('mode',choices=store.MODES)
    tasks['index'].add_argument('--pages',help='例如 5,7-12，最多 128 页')
    tasks['ocr'].add_argument('--page',type=int)
    tasks['ocr'].add_argument('--clip',type=float,nargs=4,metavar=('X','Y','W','H'))
    find = tasks['search']
    find.add_argument('text',nargs='?',default='')
    find.add_argument('--source',action='append',help='可重复指定来源，notes 表示试用笔记')
    find.add_argument('--day',type=date.fromisoformat,help='只查笔记的可见笔画日期')


def search(db, root, args, sources, native):
    use_notes = (root/'trial.json').exists()
    names = list(dict.fromkeys(args.source or (
        [k for k,v in sources.items() if v['mode']!='off']+(['notes'] if use_notes else []))))
    check(all(k in sources or k=='notes' for k in names),'invalid','未知来源')
    terms = text_index.terms_for(args.text) if args.text or not args.day else []
    tokens = index.versions()
    cap = args.offset+args.limit
    groups,coverage,gaps = [],Counter(),{}
    total = 0
    notes = None
    for name in names:
        try:
            if name=='notes':
                check(use_notes,'unconfigured','尚未绑定试用笔记')
                notes,items,size = native(args)
                if notes.get('index_errors'):
                    gaps[name] = 'index_error'
                groups.extend(items)
                total += size
            elif args.day:
                coverage['sources_without_pen_dates'] += 1
            else:
                rows,size = index.ranked(db,sources[name],terms,coverage,tokens,cap)
                total += size
                groups.append(rows)
                if not sources[name]['refreshed']:
                    gaps[name] = 'not_refreshed'
        except index.READ_ERRORS as exc:
            gaps[name] = index.reason(exc)
    # Merge by turn so a large textbook cannot bury a second source.
    ordered = (hit for group in zip_longest(*groups) for hit in group if hit is not None)
    result = dict(state='match' if total else 'unavailable' if not names or gaps or
                  (args.day and not notes) else 'no_match',count=total,
                  matches=list(islice(ordered,args.offset,cap)),coverage=dict(coverage))
    if total>cap:
        result['next_offset'] = cap
    if gaps:
        result['gaps'] = gaps
    if notes is not None:
        result['notes'] = notes
    if args.day:
        result['day'] = args.day.isoformat()
        incomplete = (not notes or gaps or notes.get('catalog_partial') or any(
            notes.get(key) in ('partial_match','incomplete') for key in ('date_state','body_date_state')))
        result['date_state'] = dates.coverage_state(total,incomplete)
    return result


def dispatch(db, folder, args, native):
    action = args.action
    sources = store.sources(db)
    if action=='add':
        return store.add(db,folder.parent,args)
    if action in ('status','search','list'):
        check(0<=args.offset<=50000 and 1<=args.limit<=50,'invalid','请检查分页范围')
    if action in ('status','search'):
        if action=='search':
            return search(db,folder.parent,args,sources,native)
        rows = []
        sizes = store.sizes(db)
        for name,row in sources.items():
            files,linked = db.execute('SELECT count(*),count(sha) FROM docs WHERE name=?',(name,)).fetchone()
            rows.append(dict(name=name,mode=row['mode'],refreshed=row['refreshed'],
                             files=files,indexed_files=linked,**sizes[name]))
        return dict(policy.batch(rows,args.offset,args.limit),state='ready',
                    database_bytes=db.execute('PRAGMA page_count').fetchone()[0]*
                                   db.execute('PRAGMA page_size').fetchone()[0])
    check(args.name in sources,'invalid','未登记此来源')
    row = sources[args.name]
    if action=='list':
        check(row['mode']!='off','disabled','资料源已停用')
        count = db.execute('SELECT count(*) FROM docs WHERE name=?',(args.name,)).fetchone()[0]
        items = db.execute("""SELECT rel AS file,coalesce(failure,state) AS state,
            substr(sha,1,20) AS version,pages FROM docs WHERE name=? ORDER BY rel LIMIT ? OFFSET ?""",
            (args.name,args.limit,args.offset))
        result = dict(state='snapshot',refreshed=row['refreshed'],count=count,
                      matches=[dict(item) for item in items])
        if args.offset+args.limit<count:
            result['next_offset'] = args.offset+args.limit
        return result
    if action=='mode':
        db.execute('UPDATE roots SET mode=? WHERE name=?',(args.mode,args.name))
        return dict(state='ready',name=args.name,mode=args.mode)
    if action in ('clear','remove'):
        return store.clear(db,args)
    if action=='refresh':
        return index.refresh(db,folder,row)
    if host.WINDOWS and action in ('locate','index','ocr'):
        # Keep catalog keys portable. Validate every component after splitting.
        args.file = args.file.replace('\\','/')
    if action=='locate':
        doc,path = index.selected(db,row,args.file)
        version = doc['sha'] and doc['sha'][:20]
        check(not args.expect_version or args.expect_version==version,'changing','文件版本已变化')
        return dict(state='local',path=str(path),version=version)
    if action=='ocr' and args.clip:
        x,y,w,h = args.clip
        check(0<=x<1 and 0<=y<1 and 0<w<=1 and 0<h<=1 and x+w<=1+1e-9 and y+h<=1+1e-9,
              'invalid','识别范围超出页面')
    result = index.update(db,folder,row,args.file,spec=getattr(args,'pages',None),
                          target=args if action=='ocr' else None,expected=args.expect_version)
    store.collect(db)
    return result


def run(args, root, workspace, native):
    folder = root/'library'
    try:
        check(not host.redirected(folder) and not host.redirected((folder/'poll.lock')),
              'invalid','资料库路径异常')
        limits = policy.resources(root,policy.load(root))
        budget = (limits['text_mib']+limits['ocr_mib'])*policy.MIB
        catalog = folder/'catalog.sqlite3'
        if args.action in ('status','list','clear','remove','search','locate','mode') and catalog.is_file():
            # Shrinking a policy limit must not prevent preview or cleanup.
            budget = max(budget,catalog.lstat().st_size)
        with workspace(folder),file_store.database(folder,catalog.name,budget,store.SCHEMA) as db:
            db.row_factory = sqlite3.Row
            result = dispatch(db,folder,args,native)
    except FileIssue as exc:
        result = dict(state=exc.state,warning=str(exc))
    except sqlite3.Error as exc:
        state = 'capacity' if getattr(exc,'sqlite_errorcode',None)==sqlite3.SQLITE_FULL else 'cache_error'
        result = dict(state=state,warning='资料库不可用或容量不足，未完成操作')
    except index.READ_ERRORS as exc:
        state = ('busy' if '另一进程' in str(exc) else 'invalid' if isinstance(exc,ValueError)
                 else evidence.category(exc))
        result = dict(state=state,warning='操作未完成，请核对参数、目录状态和本机可用空间')
    return dict(result,checked=evidence.now())
