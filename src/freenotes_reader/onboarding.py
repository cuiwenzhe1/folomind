"""Explicit first-use choices. No cloud discovery or ambient account binding."""
from collections import Counter
from pathlib import Path
import subprocess
import re
import sys

from . import demand, host, policy, reader, trial
from .wire import require, safe_id


def register(sub):
    sub.add_parser('demo', help='生成离线模拟笔记网页')
    init = sub.add_parser('init', help='选择单份文件、资料目录或自由笔记')
    init.add_argument('kind', nargs='?', choices=('file','library','notes'))
    init.add_argument('source', nargs='?', type=Path)
    init.add_argument('--offset',type=int,default=0,help='笔记预览起点')
    init.add_argument('--name', help='资料库名称')
    group = init.add_mutually_exclusive_group()
    group.add_argument('--folder',action='append',help='优先目录，可重复')
    group.add_argument('--id',help='优先笔记编号')


def coverage(root):
    rows = list(reader.registry(reader.read(root/'state.json',{'notes':{}}),policy.load(root)))
    reasons = Counter(r['reason'] for _,r in rows)
    return dict(visible=len(rows),library_registered=(root/'library'/'catalog.sqlite3').is_file(),
                priority=sum(r['mode']=='priority' for _,r in rows),
                reasons=dict(reasons),bound=(root/'trial.json').exists(),
                next='trial search --recent 3' if rows else 'init')


def cache_preview(root, clear):
    cache = demand.PageCache(root,0)
    keys = [k for k in cache.entries if cache.verified(k)]
    size = sum(cache.entries[k]['bytes'] for k in keys)
    skipped = len(cache.entries)-len(keys)
    if clear and keys:
        for key in keys:
            cache.path(key).unlink()
            del cache.entries[key]
        cache.save()
    untracked = sum(1 for path in cache.root.glob('*.png')
                    if re.fullmatch(r'[0-9a-f]{64}',path.stem) and path.stem not in cache.entries)
    return dict(scope='page-cache',pages=len(keys),bytes=size,skipped=skipped,
                untracked=untracked,applied=clear)


def start(args, root):
    if args.cmd=='demo':
        from .doctor import DIAGNOSTICS
        script = DIAGNOSTICS/'examples'/'first_read.py'
        require(script.is_file(),'请在完整源码目录中运行演示')
        subprocess.run([sys.executable,'-IsB','-X','utf8',str(script)],check=True)
        return
    if args.kind is None:
        reader.compact(dict(file='init file "讲义.pdf"',library='init library "资料目录" --name 课件',
                            notes='init notes "笔记根目录" 预览，再加 --folder 或 --id 建日期索引'))
        return
    require(args.source is not None,'请指定本机路径')
    require(not args.name or args.kind=='library','--name 仅用于资料库')
    require(args.kind=='notes' or not (args.folder or args.id),'--folder 和 --id 仅用于笔记')
    if args.kind!='notes':
        path = str(args.source.expanduser())
        if args.kind=='file':
            reader.main(['file','inspect',path])
        else:
            require(args.name,'请指定 --name')
            reader.main(['library','add',args.name,path])
        return
    source = host.source_folder(args.source.expanduser())
    require(source.is_dir() and not host.redirected(source),'请选择实际的笔记目录')
    source = source.resolve()
    with reader.workspace(root):
        reader.check_source(root,source,reader.read(root/'state.json',{}))
        titles = {}
        paths = reader.folder_names(source,titles)
        ids = sorted(p.stem for p in source.iterdir() if p.suffix=='.frnote'
                     and not host.redirected(p) and p.is_dir())
        require(ids,'目录中没有可用笔记包')
        if not args.folder and args.id is None:
            require(args.offset>=0,'偏移量应非负')
            page = policy.batch(ids,args.offset,12)
            page['matches'] = [dict(id=i,title=titles.get(i),folder=paths.get(i)) for i in page['matches']]
            reader.compact(dict(state='preview',next='--folder 或 --id',**page))
            return
        if args.id is not None:
            safe_id(args.id.encode())
            require(args.id in ids,'请选择存在的笔记编号')
        for folder in args.folder or []:
            require(folder and all(p not in ('','.','..') for p in folder.split('/'))
                    and any(paths.get(i)==folder or paths.get(i,'').startswith(folder+'/') for i in ids),
                    '未匹配到所选目录')
        config = policy.load(root)
        trial.setup(root,source)
        if config is None:
            policy.configure(root,'demand')
        policy.configure(root,'priority',args.folder,args.id)
    report = reader.sync(root,source,immediate=True,dates_only=True)
    stats = report.get('dates',{})
    incomplete = (not report.get('dates_only') or report.get('errors') or report.get('unmapped')
                  or stats.get('partial') or stats.get('unavailable'))
    reader.compact(dict(state='incomplete' if incomplete else 'checked',
                        coverage=coverage(root),report=reader.brief(report),
                        hint='日期仅覆盖已校验的留存笔迹。正文需另用 trial index 选页。'))
