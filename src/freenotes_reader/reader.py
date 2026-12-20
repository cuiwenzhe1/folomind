"""Local, read-only notebook and standalone file commands."""
import argparse, shutil, sys, os, re, time, json, tempfile, hashlib
from pathlib import Path
from datetime import datetime, date, timedelta
from collections import Counter
from contextlib import contextmanager
from . import host
from .wire import utf8
from . import documents, file_cli, library, ocr, fetch, policy, demand, render, dates, trial, evidence, text_index, outline, changes as activity
from .render import ROOT, VERSION, Book, DraftBook, F, L, TZ, atomic, build, digest, require, safe_id, pdf
from .images import FORMATS, PageIssue, original_name
from .storage import MAX_DATA_BYTES, MAX_IMAGE_BYTES, read_member

def now():return datetime.now(TZ).isoformat(timespec='seconds')
def today():return datetime.now(TZ).date()
def read(path,default):
    try:return json.loads(path.read_bytes())
    except FileNotFoundError:return default
def write(path,data):
    atomic(path,json.dumps(data,ensure_ascii=False,sort_keys=True).encode())
def checkfile(path):
    with path.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
def problem(exc):
    return (type(exc).__name__+' '+str(exc).replace('\n',' '))[:180]
def discover():
    # This checkout never auto-discovers a personal cloud account.
    raw = os.environ.get("FREENOTES_SOURCE")
    if not raw:
        return None
    source = host.source_folder(Path(raw).expanduser())
    require(source.is_dir() and not host.redirected(source), "请指定实际的笔记源目录")
    return source.resolve()

def folder_names(source,titles=None,identities=None):
    tree=source/'foldertree.frdata'
    require(not host.redirected(tree),'索引路径异常')
    if not tree.exists():
        return {}
    policy.require_local(source,tree.name)
    data=read_member(source,tree.name,MAX_DATA_BYTES)
    folders, resolved, items = {}, {}, {}
    for entry in render.bounded_fields(data,2,50000,'目录条目过多'):
        folder=F(entry)
        require(folder[1] and folder[1] not in folders,'目录编号无效或重复')
        folders[folder[1]]=folder

    def resolve_path(key,depth=0):
        if not key:
            return ''
        if key not in folders:
            return None
        require(depth<64,'目录循环或层级过深')
        if key not in resolved:
            folder=folders[key]
            parent=resolve_path(folder.get(2),depth+1)
            name=utf8(folder.get(4,b''))[:180]
            resolved[key] = None if parent is None else (parent+'/' if parent else '')+name
        return resolved[key]

    for entry in render.bounded_fields(data,3,100000,'笔记条目过多'):
        note=F(entry)
        path=resolve_path(note.get(2))
        if path is None:
            continue  # Do not mistake an unresolved ancestor for a move to the root.
        identifier=utf8(note[1])
        require(identifier not in items,'目录中笔记编号重复')
        items[identifier]=path
        if titles is not None:
            titles[identifier]=utf8(note.get(4,b''))[:220]
    if identities is not None:
        for key in folders:
            path=resolve_path(key)
            if len(key)>=16 and path is not None:
                identities[digest(key)] = path
    return items

def index_hits(text,source=None):
    # Only look up explicit keywords. Do not persist the rest of the account index.
    source=source or discover()
    if source is None:return []
    titles={};paths=folder_names(source,titles)
    visible={p.stem for p in source.iterdir() if p.suffix=='.frnote' and p.is_dir()}
    return [{'title':title,'folder':paths[key],'id':key}
            for key,title in titles.items() if key not in visible and
            text.casefold() in (paths[key]+'/'+title+' '+key).casefold()]

def statkey(path):
    st=path.stat()
    return [st.st_size,st.st_mtime_ns,host.change_ns(st,path)]
def fingerprint(d, check_cloud=False, *, placeholders=None):
    require(d.is_dir() and not host.redirected(d),'同步目录不可用')
    parts=[render.render_key(),str(d)]
    if check_cloud and policy.placeholder(d.lstat()):
        raise policy.CloudOnly()
    require(not host.redirected(d/'Objects'), '数据子目录异常')
    for group in ('','FNPages','PDFs','Images','Objects/Images'):
        folder=d/group
        require(not host.redirected(folder),'数据子目录异常')
        if not folder.exists():continue
        if check_cloud and policy.placeholder(folder.lstat()):
            raise policy.CloudOnly()
        for file in sorted(folder.iterdir()):
            if group=='' and file.name not in ('fileHash.dat','document.dat','layout.dat','metadata.dat'):continue
            if group.endswith('Images'):
                if file.suffix[1:].lower() not in FORMATS:continue
                if host.redirected(file):
                    # Never follow it. A referenced link is rejected with its
                    # page and object by read_member during conversion.
                    parts.append((group,file.name,'link'))
                    continue
            elif file.suffix not in ('.pdf','.dat'):continue
            require(not host.redirected(file),'数据路径异常')
            # macOS changes ctime as CloudStorage materializes a placeholder.
            # Use the content manifest and original modification time instead.
            st = file.stat()
            parts.append((group,file.name,st.st_size,st.st_mtime_ns))
            if host.WINDOWS and not policy.placeholder(st):
                parts.append(host.change_ns(st, file))
            if check_cloud and policy.placeholder(st):
                parts.append('placeholder')
                if placeholders is not None:
                    placeholders.add((group,file.name))
            if file.name=='fileHash.dat':
                if check_cloud:
                    policy.require_local(d,file.name)
                parts.append(digest(read_member(d,file.name,MAX_DATA_BYTES)))
    return digest(repr(parts).encode())

def safe_title(title):
    if host.WINDOWS:
        title = re.sub(r'[<>"|?*]', '_', title)
        try:
            host.windows_part(title.strip(' .')[:48])
        except ValueError:
            title = '_' + title
    return re.sub(r'[/\\:\x00-\x1f\x7f]','_',title).strip(' .')[:48] or '未命名笔记'

def image_stamp(folder, cache, items):
    """Detect local cache loss or same-size source edits even with preserved mtime."""
    if not items:
        return None
    root = cache / 'originals'
    require(not any(host.redirected(p) for p in (cache.parent, cache, root)), '原图缓存路径异常')
    stats = []
    for resource in sorted({r['resource'] for r in items}):
        require(re.fullmatch(r'(?:Objects/)?Images/[A-Za-z0-9_-]{1,100}\.[A-Za-z]{3,4}', resource),
                '原图资源路径异常')
        stats.append((resource, statkey(folder / resource)))
    for name in sorted({original_name(r) for r in items}):
        stats.append((name, statkey(root / name)))
    return digest(repr(stats).encode())


def images_current(folder, root, old):
    try:
        stamp = image_stamp(folder, root / 'cache' / folder.stem, old.get('images', []))
        return stamp == old.get('image_stamp')
    except OSError:
        return False


def pending_pdf(root, ident):
    folder = root/'pdf-pending'
    path = folder/(safe_id(ident.encode())+'.json')
    require(not host.redirected(folder) and not host.redirected(path),'待确认副本记录路径异常')
    return path


def recover_pdf(root, source, ident, db):
    """Under poll.lock, reconcile one interrupted install before any new conversion."""
    journal = pending_pdf(root,ident)
    if not journal.exists():
        return False
    record = json.loads(read_member(journal.parent,journal.name,MAX_DATA_BYTES))
    require(record['source']==digest(str(source).encode()),'待确认副本来源不同，已保留现场')
    info = record['new']
    name = info['file']
    require(Path(name).name==name and name.endswith('.pdf'),'待确认副本文件名异常')
    if host.WINDOWS:
        host.windows_part(name)
    dest = location(root/'阅读副本',info)
    require(not host.redirected(dest.parent) and not host.redirected(dest),'待确认副本路径异常')
    bucket = db['drafts' if info['draft'] else 'notes']
    old = bucket.get(ident,{})
    require(old.get('sha256') in (record['old'],info['sha256']),'副本状态版本冲突，已保留现场')
    if dest.exists():
        before = statkey(dest)
        sha = checkfile(dest)
        require(before==statkey(dest),'核对期间副本变化')
        if sha==info['sha256']:
            info['local'] = before
            bucket[ident] = info
            if not info['draft']:
                db['drafts'].pop(ident,None)
            db['pending'].pop(ident,None)
            write(root/'state.json',db)
            journal.unlink()
            return True
        require(sha==record['old'],'本地 PDF 已有改动，保留并等待检查')
    # Rename/link never completed. The original target or absence is intact.
    journal.unlink()
    return False


def convert(path,old,root,stamp,origin,draft_mode=False,local_only=False,*,folder_name=''):
    ident=path.stem
    book=(DraftBook if draft_mode else Book)(path,local_only=local_only).model()
    if local_only:
        policy.check_assets(book)
    target=root/'阅读副本'
    if draft_mode:
        target=target/'待核对'
        require(not host.redirected(target),'预览目录异常')
        target.mkdir(exist_ok=True)
        book.special.append('缺少自由笔记校验清单，内容完整性待核对')
    prefix='[未校验] ' if draft_mode else ''
    name=old.get('file') or prefix+f'{safe_title(book.name)} [{ident[:8]}].pdf'
    require(Path(name).name==name and name.endswith('.pdf'),'输出文件名无效')
    if host.WINDOWS:
        host.windows_part(name)
    dest=target/name
    require(not host.redirected(dest),'目标是链接，停止替换')
    previous=statkey(dest) if dest.exists() else None
    if previous:
        require(old.get('sha256')==checkfile(dest),'本地 PDF 已有改动，保留并等待检查')
    for page,message in book.incomplete:
        if old and [page,message] not in old.get('incomplete',[]):
            raise PageIssue(page,message+'，保留原副本')
    cache=root/'cache'/ident
    require(not host.redirected(cache.parent) and not host.redirected(cache),'缓存路径异常')
    with tempfile.TemporaryDirectory(dir=root,prefix='.build-') as tmp:
        tmp=Path(tmp);draft=tmp/'out.pdf'
        info,kept=build(book,draft,cache,dest if previous else None,old)
        if not draft_mode:
            info['manifest_time'] = datetime.fromtimestamp((path/'fileHash.dat').lstat().st_mtime,
                                                            TZ).isoformat(timespec='seconds')
            info['ink_version'] = book.tokens['fileHash.dat'][:20]
        if draft_mode:book.recheck()
        require(stamp==fingerprint(path,local_only),'同步时源文件变化，稍后重试')
        book.check_local()
        info['image_stamp']=image_stamp(path,cache,info['images'])
        sha=checkfile(draft)
        info.update(draft=draft_mode,file=name,sha256=sha,stamp=stamp,when=now(),origin=origin,
                    folder=folder_name)
        journal = pending_pdf(root,ident)
        require(not journal.exists(),'有待确认的副本写入记录')
        pending = dict(old=old.get('sha256'),new=info,source=digest(str(path.parent).encode()))
        encoded = json.dumps(pending,ensure_ascii=False).encode()
        require(len(encoded)<=MAX_DATA_BYTES,'副本记录过大')
        atomic(journal,encoded)
        if previous:
            require(statkey(dest)==previous,'生成时目标文件变化')
            archive=root/'previous'/(prefix+ident+'.pdf')
            require(not host.redirected(archive.parent) and not host.redirected(archive),'历史副本路径异常')
            archive.parent.mkdir(exist_ok=True)
            shutil.copyfile(dest,tmp/'prev.pdf')
            require(checkfile(tmp/'prev.pdf')==old['sha256'],'备份期间目标文件变化')
            host.replace(tmp/'prev.pdf',archive)
            require(statkey(dest)==previous,'生成时目标文件变化')
            host.replace(draft,dest)
        else:
            os.link(draft,dest)
            draft.unlink()
    info['local']=statkey(dest)
    if cache.is_dir():
        for p in cache.iterdir():
            if p.stem not in kept and re.fullmatch('[a-f0-9]{64}',p.stem) and p.suffix in ('.json','.pdf'):
                try:p.unlink()
                except OSError:pass
    return info

def location(target,n):
    return (target/'待核对' if n.get('draft') else target)/n['file']

def planned(root, folders, paths, titles, db, config):
    limits = policy.resources(root, config)
    rows = policy.plan(folders, paths, titles, all_notes(db), config,
                       policy.history(root), limits, today())
    return rows, limits


def check_source(root, source, db):
    require(not host.overlap(root.resolve(),source),
            '输入与输出必须分开')
    require(db.get('source_key', digest(str(source).encode())) == digest(str(source).encode()),
            '来源与工作目录不匹配，请使用独立检出目录')


def prepare_lookup(rows, notes, source, root):
    """Use only current saved copies or live pages, without converting books."""
    target = root / '阅读副本'
    for ident, row in rows.items():
        if row['action'] != 'full':
            continue
        # A query never creates a PDF. Keep using an existing verified
        # copy only while it matches this source.
        old = notes.get(ident)
        folder = source / (ident + '.frnote')
        if old:
            try:
                dest = location(target, old)
                if (not policy.placeholder((folder/'fileHash.dat').lstat())
                        and old['stamp'] == fingerprint(folder, row['mode'] != 'full')
                        and not host.redirected(dest) and statkey(dest) == old['local']
                        and images_current(folder, root, old)):
                    continue
            except (ValueError, OSError, KeyError, policy.CloudOnly):
                pass
        row.update(action='demand', reason='dates_only')


def sync(root=ROOT,source=None,immediate=False,snapshot=False,dates_only=False,track_full=False):
    source = source or discover()
    if source is not None:
        require(not host.overlap(root.resolve(),source.resolve()), '输入与输出必须分开')
    require(not host.redirected(root), '开发目录不能是链接')
    root.mkdir(exist_ok=True,parents=True)
    with host.lock_file(root/'poll.lock') as lock:
        try:host.try_lock(lock)
        except BlockingIOError:return {'status':'正在由另一进程更新，稍后复查'}
        target=root/'阅读副本'
        require(not host.redirected(target),'本地输出目录异常')
        target.mkdir(exist_ok=True)
        state=root/'state.json'
        db=read(state,{'notes':{},'pending':{}})
        notes=db['notes'];pending=db['pending'];drafts=db.setdefault('drafts',{})
        config=policy.load(root)
        require(not dates_only or config is not None, '日期刷新需要先设置转换策略')
        require(config is not None or 'catalog' not in db,
                '选择策略文件缺失，已暂停同步。请用 policy 恢复设置')
        origin='网页快照' if snapshot else 'local'
        report=dict(checked=now(),version=VERSION,available=len(notes),updated=0,unchanged=0,
                    waiting=0,errors={},missing=[],layers=0,reused=0,origin=origin,
                    new_pages=0,reused_pages=0,warnings={})
        prior_status = read(root/'status.json',{})
        report['last_success'] = prior_status.get('last_success')
        if 'last_success' not in prior_status and prior_status.get('found') and not prior_status.get('errors'):
            report['last_success'] = prior_status.get('checked')
        def finish(status, *, preserve=False):
            if report.get('index_state') == 'ready' and not report['errors']:
                report['last_success'] = report['checked']
            report.update(status=status,available=len(notes),unverified=len(drafts),finished=now())
            if not preserve:
                write(state,db)
            write(root/'status.json',report)
            return report
        try:
            if not source:return finish('请通过 FREENOTES_SOURCE 指定本地笔记目录')
            require(source.is_dir() and not host.redirected(source),'笔记目录异常')
            source=source.resolve()
            check_source(root,source,db)
            report['source']=str(source)
            folders=sorted(p for p in source.iterdir() if p.suffix=='.frnote')
            report['found']=len(folders)
        except Exception as exc:
            report['errors']['source']=problem(exc)
            return finish('本机源目录不可用，保留现有副本')
        if not folders:return finish('目录已挂载，等待 .frnote 笔记')
        try:
            titles, identities = {}, {}
            tree=source/'foldertree.frdata'
            report['index_state']='ready'
            if not tree.exists() and not host.redirected(tree):
                report['index_state']='missing'
                if config and config.get('folders'):
                    raise FileNotFoundError('目录索引未到齐')
                report['warnings']['index']='缺少目录索引，目录和标题可能不完整'
                paths={}
            else:
                paths=folder_names(source,titles,identities)
                require(paths or not (config and config.get('folders')), '目录索引为空，保留上次索引')
            if paths:
                report['index_entries']=len(paths)
                report['index_only']=len(set(paths)-{f.stem for f in folders})
        except Exception as exc:
            report['index_state'] = ('missing' if isinstance(exc,FileNotFoundError) else
                                     'cloud_only' if isinstance(exc,policy.CloudOnly) else 'corrupt')
            report['errors']['index']=problem(exc);paths={}
            if config is not None:
                return finish('目录索引不可用，保留上次索引和副本',preserve=True)
        blocked = set()
        journal_dir = root/'pdf-pending'
        require(not host.redirected(journal_dir),'待确认副本目录异常')
        if journal_dir.is_dir():
            for journal in journal_dir.glob('*.json'):
                ident = journal.stem
                try:
                    if recover_pdf(root, source, ident, db):
                        report['recovered'] = report.get('recovered',0)+1
                except (ValueError,OSError,KeyError,TypeError) as exc:
                    report['errors'][ident] = problem(exc)
                    blocked.add(ident)
        if config is not None:
            known = set(db['catalog']).union(db.get('unmapped_ids',())) if 'catalog' in db else None
            config, changes = policy.resolve(config, db, paths, identities)
            if changes:
                report['folder_changes'] = changes
            rows,limits=planned(root,folders,paths,titles,db,config)
            db['unmapped_ids'] = [k for k,r in rows.items() if r['reason']=='unknown_folder']
            report['unmapped'] = len(db['unmapped_ids'])
            if report['unmapped']:
                report['index_state']='partial'
            if dates_only:
                report['dates_only'] = True
                prepare_lookup(rows, notes, source, root)
            report['selection']=policy.counts(rows)
            report['limits']=limits
            db['source_key']=digest(str(source).encode())
            previous_catalog = db.get('catalog',{})
            db['catalog']={k:r for k,r in rows.items() if r['action']!='skip'}
            # A known priority title can outlive its local package. Report its
            # absence even if no PDF was ever saved.
            for ident in paths.keys() - rows.keys():
                folder = paths[ident]
                if (policy.match(config,ident,folder) == 'priority' and ident not in notes
                        and re.fullmatch(r'[A-Za-z0-9_-]{1,100}', ident)):
                    db['catalog'][ident] = dict(title=titles.get(ident) or ident, folder=folder,
                        mode='priority', action='demand', reason='missing', date_error='missing')
            db['excluded']=[k for k,r in rows.items() if r['action']=='skip']
            deferred = db.setdefault('deferred', {})
            for key in list(deferred):
                if key not in rows or rows[key]['action'] != 'full':
                    deferred.pop(key)
        else:
            db.pop('catalog',None)
            db.pop('excluded',None)
        visible={p.stem for p in folders}
        if not snapshot:
            report['missing']=sorted((set(notes)|set(drafts)|set(db.get('catalog',{})))-visible)
            for key in list(pending):
                if key not in visible:pending.pop(key)
        for folder in (() if dates_only else folders):
            ident=folder.stem;old=notes.get(ident,{})
            if ident in blocked:
                continue
            stamp=None
            try:
                safe_id(ident.encode())
                if snapshot and old.get('origin')=='local':continue
                if config is not None and rows[ident]['action']!='full':
                    pending.pop(ident,None)
                    continue
                if old and ident in paths:old['folder']=paths[ident]
                automatic = config is not None and rows[ident]['mode']!='full'
                placeholders=set()
                stamp=fingerprint(folder,automatic,placeholders=placeholders)
                if automatic and deferred.get(ident)==stamp:
                    raise policy.CloudOnly()
                if config is not None:
                    deferred.pop(ident,None)
                draft_mode=not (folder/'fileHash.dat').exists()
                if draft_mode:
                    report['errors'][ident]='等待自由笔记校验清单 fileHash.dat，未纳入正式版'
                    if old:continue
                    old=drafts.get(ident,{})
                if stamp==old.get('stamp') and images_current(folder,root,old):
                    dest=location(target,old)
                    if dest.is_file() and not host.redirected(dest):
                        if statkey(dest)!=old['local']:
                            require(checkfile(dest)==old['sha256'],'本地 PDF 已有改动，保留并等待检查')
                            old['local']=statkey(dest)
                        if old.get('incomplete'):
                            report['warnings'][ident]=[dict(page=p,warning=w) for p,w in old['incomplete']]
                        report['unchanged']+=1;pending.pop(ident,None);continue
                if not immediate or draft_mode:
                    prior=pending.get(ident,{})
                    if prior.get('stamp')!=stamp:
                        pending[ident]=dict(stamp=stamp,time=time.time())
                        report['waiting']+=1;continue
                    if time.time()-prior['time']<(90 if draft_mode else 15):
                        report['waiting']+=1;continue
                info=convert(folder,old,root,stamp,origin,draft_mode,automatic,
                             folder_name=paths.get(ident,old.get('folder','')))
                if config is not None:
                    db['catalog'][ident]['title']=info['title']
                if draft_mode:
                    drafts[ident]=info
                else:
                    notes[ident]=info
                    prior=drafts.pop(ident,None)
                    if prior:
                        preview=location(target,prior)
                        if preview.is_file() and not host.redirected(preview) and checkfile(preview)==prior['sha256']:
                            saved=root/'superseded';saved.mkdir(exist_ok=True)
                            host.replace(preview,saved/(ident+'.pdf'))
                pending.pop(ident,None)
                report['updated']+=1;report['layers']+=info['new_layers'];report['reused']+=info['reused_layers']
                report['new_pages']+=info['new_pages'];report['reused_pages']+=info['reused_pages']
                if info['incomplete']:
                    report['warnings'][ident]=[dict(page=p,warning=w) for p,w in info['incomplete']]
                write(state,db)
                pending_pdf(root,ident).unlink()
            except policy.CloudOnly:
                if stamp is not None and placeholders:
                    deferred[ident]=stamp
                rows[ident].update(action='demand',reason='cloud_only')
                pending.pop(ident,None)
            except PageIssue as exc:
                report['errors'][ident]=problem(exc)
                report['warnings'][ident]=[dict(page=exc.page,warning=exc.warning)]
            except Exception as exc:
                report['errors'][ident]=problem(exc)
        if config is not None:
            report['selection']=policy.counts(rows)
            report['cloud_only']=sum(row['reason']=='cloud_only' for row in rows.values())
            report['dates'] = dates.refresh(root,source,rows,checked=report['checked'],
                                            known=known,track_full=track_full,previous=previous_catalog)
        gaps = report.get('dates', {})
        return finish('有待核对项' if report['errors'] or report['missing'] or report['warnings']
                      or report.get('unmapped') or gaps.get('unavailable') or gaps.get('partial') else
                      '等待云端占位资源，保留现有副本' if report.get('cloud_only') else
                      '等待文件稳定' if report['waiting'] else '网页样本已转换' if snapshot else '本机同步目录检查完成')

def all_notes(db):
    return {**db.get('drafts',{}),**db['notes']}

def select(db,text='',start=None,end=None):
    for ident,n in all_notes(db).items():
        if text.casefold() not in (n.get('folder','')+'/'+n['title']+' '+ident).casefold():continue
        pages=[p for p in n['details'] if not start or (n.get('date_version')==render.DATE_VERSION and any(start<=d<=end for d in p['days']))]
        if start and not pages:continue
        yield ident,n,pages

def image_report(root, ident, note, page, *, extract=None, details=False, offset=0, cache=None):
    """Return just one page. Originals stay available even with the source offline."""
    require(1 <= page <= note['pages'], '页码超出范围')
    require('images' in note, '副本尚无图片索引，请先同步')
    require(offset >= 0, '偏移量不能为负')
    items = [r for r in note['images'] if r['page'] == page]
    warnings = next((r['warnings'] for r in note['details'] if r['page'] == page), [])
    report = dict(id=ident, page=page, count=len(items), warnings=warnings)
    if len(warnings) > 10 and not details:
        report.update(warnings=warnings[:10], warning_count=len(warnings))
    if extract is not None:
        matches = [r for r in items if r['object'] == extract]
        require(len(matches) == 1, '此页没有该图片对象')
        item = matches[0]
        src = original_name(item)
        ext = Path(item['resource']).suffix.lower()
        cache = cache or root / 'cache' / safe_id(ident.encode())
        require(not host.redirected(cache.parent), '原图缓存路径异常')
        data = read_member(cache, f'originals/{src}', MAX_IMAGE_BYTES)
        require(digest(data) == item['sha256'], '原图缓存校验失败')
        path = root / 'preview' / f'{ident}-p{page}-{safe_id(extract.encode())}{ext}'
        require(not host.redirected(path.parent), '原图输出目录异常')
        atomic(path, data)
        report.update(object=extract, path=str(path), pixels=item['pixels'])
        return report
    batch = items[offset:offset+10]
    if offset + len(batch) < len(items):
        report['next_offset'] = offset + len(batch)
    report['images'] = batch if details else [
        dict(object=r['object'], kind=r['kind'], pixels=r['pixels'],
             rect=[round(v, 2) for v in r['rect']]) for r in batch]
    return report


def compact(data):
    line = json.dumps(data,ensure_ascii=False,separators=(',',':'))
    print(line)
    return len(line.encode()) + 1


def brief(data):
    keys = ('coverage','tablet_latest','running_version','last_task_version','status','checked','last_success','index_state','version','found','available','selection','cloud_only','updated',
            'waiting','unchanged','recovered','new_pages','reused_pages','dates','dates_only','unmapped','folder_changes')
    result = {k:data[k] for k in keys if k in data}
    result.update({k:len(data.get(k, ())) for k in ('errors','warnings','missing')})
    return result


class WorkspaceBusy(ValueError):
    pass


@contextmanager
def workspace(root):
    root.mkdir(exist_ok=True, parents=True)
    with host.lock_file(root/'poll.lock') as lock:
        try:
            host.try_lock(lock)
        except BlockingIOError as exc:
            raise WorkspaceBusy('正在由另一进程更新，稍后重试') from exc
        yield


def registry(db, config):
    config = policy.effective(config, db)
    saved = all_notes(db)
    excluded = set(db.get('excluded', []))
    for ident, item in {**saved, **db.get('catalog', {})}.items():
        folder = item.get('folder', '')
        mode = policy.match(config, ident, folder)
        if ident in excluded or mode == 'skip':
            continue
        action = item.get('action', 'full')
        if mode == 'demand':
            action = 'demand'
        yield ident, dict(title=item['title'], folder=folder, action=action, mode=mode,
                          reason=item.get('reason', 'saved'))


def search(db, config, last, text, start, end, offset, limit, details=False,
           folder=None, *, root=None, priority=False, only=None, summary=False):
    saved = all_notes(db)
    query = text.strip().casefold()
    matches = []
    gaps = Counter()
    partial = Counter()
    scope_books = 0
    hit_total = block_total = partial_boards = 0
    page_gaps = []
    gap_books = 0
    incomplete = bool(last.get('unmapped') or last.get('index_state') in ('missing','corrupt','cloud_only')
                      or set(last.get('errors',{})).intersection(('source','index')))
    index = dates.lookup(root, start, end, only) if start and root else {}
    for ident, row in registry(db, config):
        if only and ident!=only:
            continue
        if priority and row['mode'] != 'priority':
            continue
        if folder and not (row['folder']==folder or row['folder'].startswith(folder+'/')):
            continue
        title = row['title'].casefold()
        if query not in (row['folder'].casefold()+'/'+title+' '+ident.casefold()):
            continue
        note = saved.get(ident)
        live = row['action']=='demand' or not note
        flags = []
        catalog = db.get('catalog', {}).get(ident, {}) if row['mode']=='priority' else {}
        hits = []
        issues = catalog.get('date_issues', [])
        board = catalog.get('sketch')
        if start:
            scope_books += 1
            if scope_books==1 and not summary:
                meta = catalog if live else note
                latest = meta.get('latest_ink_day')
                if board:
                    latest = max((d for b in board['rows'] for d in b['days']),default=None)
                elif not live and note.get('date_version')==render.DATE_VERSION:
                    latest = max((d for p in note['details'] for d in p['days']),default=None)
                stamp = meta.get('manifest_time')
                date_source = dict(manifest_time=stamp, latest_ink_day=latest,
                                   manifest_before_range=stamp[:10]<start if stamp else None,
                                   version=board['version'] if board else meta.get('ink_version'),
                                   basis='local_index' if live else 'saved')
            if not live and (ident in last.get('missing',[]) or ident in last.get('errors',{})
                             or ident in db['pending'] or note.get('draft') or note.get('incomplete')):
                incomplete = True
            if board:
                partial_boards += int(board.get('ink_state',board['state'])=='partial')
                hits = []
                for block in board['rows']:
                    days = [d for d in block['days'] if start<=d<=end]
                    if days:
                        hits.append(dict(block,days=days))
            elif live:
                stamp, layers = index.get(ident, (None, {}))
                if not stamp or stamp != catalog.get('date_stamp'):
                    reason = 'index_missing' if catalog.get('date_stamp') else 'not_indexed'
                    gaps[catalog.get('date_error', reason)] += 1
                    continue
                partial.update(reason for _, reason in issues)
                hits = list(layers.values())
            else:
                if note.get('date_version')!=render.DATE_VERSION:
                    gaps['legacy_dates'] += 1
                    continue
                issues = [(p['page'],p['date_issue']) for p in note['details'] if p.get('date_issue')]
                partial.update(reason for _, reason in issues)
                for page in note['details']:
                    days = [d for d in page['days'] if start <= d <= end]
                    if days:
                        hits.append(dict(page=page['page'],days=days,strokes=page['strokes'],
                                         visible_undated=page['visible_undated']))
            if issues and not board:
                gap_books += 1
                if len(page_gaps)<3:
                    page_gaps.append(dates.gap_summary(ident,issues,catalog if live else {}))
            if not hits:
                continue
            if board:
                block_total += len(hits)
            else:
                hits.sort(key=lambda p: p['page'])
                hit_total += len(hits)
        if ident in db['pending'] or ident in last.get('errors',{}):
            flags.append('更新待核对')
        if ident in last.get('missing',[]) or any(k in last.get('errors',{}) for k in ('source','index')):
            flags.append('来源待核对')
        if note and not live and note.get('draft'):
            flags.append('未校验')
        if note and not live and note.get('incomplete'):
            flags.append('部分支持')
        if issues or catalog.get('date_error'):
            flags.append('笔画日期未完整覆盖')
        item = dict(id=ident, title=row['title'], folder=row['folder'], mode=row['action'])
        if query or start:
            item['source'] = [name for name in ('title','folder','id') if query and query in item[name].casefold()]
            if query and not item['source']:
                item['source'].append('path')
            if start:
                item['source'].append('pen_date')
        if not details and not summary:
            for key in ('title','folder'):
                if len(item[key])>120:
                    item[key]=item[key][:119]+'…'
        if row['reason']=='sketch' or board:
            item['format'] = 'sketch'
            if board:
                item.update(version=board['version'],state=board['state'],
                            loaded_files=board['loaded_files'],content_files=board['content_files'],
                            visibility=board['visibility'])
                if start:
                    item['preview_state'] = board['state']
                    item['state'] = board.get('ink_state',board['state'])
                if item['state']=='partial':
                    flags.append('白板仅部分覆盖，请用 sketch 查看缺口')
        if row['reason'] in ('unsupported','cloud_only','estimate_failed'):
            item['reason'] = row['reason']
        if flags:
            item['warnings'] = flags
        if not live:
            item['pages'] = note['pages']
        elif 'page_count' in catalog:
            item['pages'] = catalog['page_count']
        if start:
            item['hit_count'] = len(hits)
            if board:
                item['hit_blocks'] = [r['block'] for r in (hits if details else hits[:5])]
            else:
                item['hit_pages'] = [p['page'] for p in (hits if details else hits[:5])]
            if details:
                item['hit_details'] = hits
        if details:
            item.update(reason=row['reason'], saved=bool(note))
            if issues:
                item['date_issues'] = issues
            if 'date_error' in catalog:
                item['date_error'] = catalog['date_error']
            if note:
                item['saved_at'] = note['when']
                item['saved_warnings'] = note['warnings']
        rank = (title!=query, not title.startswith(query), query not in title,
                row['action']!='full', title, ident)
        matches.append((rank,item))
    if summary:
        groups = {}
        for _,item in matches:
            group = groups.setdefault(item['folder'],dict(folder=item['folder'],books=0,pages=0))
            group['books'] += 1
            if 'hit_blocks' in item:
                group['blocks'] = group.get('blocks',0)+item['hit_count']
            else:
                group['pages'] += item['hit_count']
        result = policy.batch(sorted(groups.values(),key=lambda r:(-r['pages'],-r.get('blocks',0),r['folder'])),offset,limit)
        result.update(hit_books_total=len(matches),incomplete_pages=sum(partial.values()))
    else:
        result = policy.batch([item for _,item in sorted(matches)], offset, limit)
    if last.get('folder_changes'):
        result['folder_changes'] = last['folder_changes']
    if last.get('unmapped'):
        result['unmapped'] = last['unmapped']
    if start:
        state = dates.coverage_state(matches,incomplete or partial or gaps or partial_boards)
        result.update(day=start, until=end, hit_pages_total=hit_total,date_state=state,
                      scope_books=scope_books)
        if scope_books==1 and not summary:
            result['date_source'] = date_source
            if not matches and date_source['manifest_before_range']:
                result['source_warning'] = '本地清单早于查询起日，无法确认平板上传状态'
        elif not scope_books:
            result['scope_warning'] = '未匹配可查笔记，请核对标题、目录及策略'
        if state in ('incomplete','partial_match'):
            result['date_warning'] = '日期覆盖不足，未读页日期未知，不能据此判断未书写'
            if page_gaps and not summary:
                result['page_gaps'] = page_gaps
                if gap_books>len(page_gaps):
                    result['more_gap_books'] = gap_books-len(page_gaps)
            else:
                result['next'] = 'search_without_summary' if summary else 'check_catalog'
        if block_total or partial_boards:
            result.update(hit_blocks_total=block_total,partial_sketches=partial_boards)
        if gaps:
            result.update(date_unindexed=sum(gaps.values()), date_gaps=dict(gaps))
            if gaps.get('not_indexed'):
                result['hint'] = '用 init notes 选择优先目录或笔记，建立日期索引'
        if partial:
            result['partial_pages'] = dict(partial)
    return result


def dry_plan(args, root, db, config):
    source = trial.source(root) if args.trial else discover()
    require(source is not None, '请指定 FREENOTES_SOURCE')
    check_source(root,source,db)
    titles, identities = {}, {}
    paths = folder_names(source,titles,identities)
    config, changes = policy.resolve(config,db,paths,identities)
    folders = sorted(p for p in source.iterdir() if p.suffix=='.frnote')
    rows, limits = planned(root,folders,paths,titles,db,config)
    result = policy.describe(rows,limits,args.text,args.folders,args.offset,args.limit)
    if changes:
        result['folder_changes'] = changes
    if not config:
        result['policy'] = '兼容模式，默认全量转换'
    return result


def identify(db, config, prefix):
    choices = [(key,row) for key,row in registry(db,config) if key.startswith(prefix)]
    exact = [item for item in choices if item[0]==prefix]
    choices = exact or choices
    require(prefix and len(choices)==1, '请使用 search 结果中唯一的笔记编号')
    ident, row = choices[0]
    safe_id(ident.encode())
    return ident, row


def bound_source(args,root,db):
    source = trial.source(root) if args.trial else discover()
    require(source is not None, '请设置 FREENOTES_SOURCE 或使用试用入口')
    check_source(root,source,db)
    return source


def page_cache(root,config):
    return demand.PageCache(root,policy.resources(root,config)['cache_mib']*policy.MIB)


def recheck_ink(root,db,config,last,ident,args,source,data):
    """Refresh just the selected title while still holding the workspace lock."""
    catalog = db['catalog']
    updated = dates.recheck(root,demand.package(source,ident),catalog[ident],
                            data['version'],now())
    catalog[ident] = updated
    write(root/'state.json',db)
    selected = set(text_index.bounded_pages(args.pages,updated['page_count'],64))
    problems = [(p,r) for p,r in updated.get('date_issues',[]) if p in selected]
    if data['state']=='local_available':
        data['state'] = 'partial' if problems else 'verified_local'
    retry = [p for p,r in problems if r=='cloud_only']
    data.pop('retry_pages',None)
    if retry:
        data['retry_pages'] = dates.ranges(retry)
    if problems:
        data['selected_issues'] = dict(Counter(r for _,r in problems))
    if args.day:
        check = search(db,config,last,'',args.day.isoformat(),
                       (args.until or args.day).isoformat(),0,1,details=True,root=root,only=ident)
        data['recheck'] = {key:value for key,value in check.items() if key!='matches'}
        if check['matches']:
            hits = check['matches'][0]['hit_pages']
            data['recheck']['pages'] = dates.ranges(hits[:64])
            if len(hits)>64:
                data['recheck']['more'] = len(hits)-64
    else:
        data['recheck'] = dict(incomplete_pages=len(updated.get('date_issues',[])))
    data['recheck']['scope'] = 'book'
    return data


def fetch_ink_or_assets(root,db,config,last,ident,row,args):
    def source():
        return bound_source(args,root,db)
    indexed = (row['mode']=='priority' and row['action']=='demand'
               and ident in db.get('catalog',{}))
    data = fetch.fetch(source,ident,args,indexed=indexed)
    if (indexed and args.pages is not None and not args.dry_run and 'version' in data
            and data['state'] not in ('budget_exceeded','changing')):
        result = evidence.run(lambda:recheck_ink(root,db,config,last,ident,args,source(),data),0)
        if 'recheck' not in result:
            result['next'] = 'search_again'
        data.update(result)
    if (not args.dry_run and data.get('version') and (args.pages or args.page)
            and (data['state'] in ('verified_local','partial','local_available')
                 or (data.get('retry_pages') and data.get('requested_files')))
            and not args.block):
        budget = policy.resources(root,config)['text_mib'] * policy.MIB
        state = text_index.refresh_dates(root,source(),ident,args.pages or str(args.page),data['version'],budget)
        if state:
            data['text_dates'] = state
            if state!='ready':
                data['next'] = 'reindex_selected_pages'
    return data


def access(args, root, db, config, last, counters):
    if args.cmd=='ocr' and args.clear:
        # Exact IDs also allow offline deletion of no-longer-visible books.
        ident = safe_id(args.id.encode())
        ref = dict(id=ident)
    else:
        ident, row = identify(db,config,args.id)
        ref = dict(id=ident, title=row['title'], folder=row['folder'])
    note = all_notes(db).get(ident)
    native = documents.NativeDocument(root,lambda:bound_source(args,root,db),ident,args,
                                      lambda:page_cache(root,config))
    def report(data):
        counters['output_bytes'] = compact(dict(ref, **data))
        counters['state_'+data['state']] = 1
        counters['retries'] = data.get('attempts',1)-1
    if args.cmd=='ocr':
        def recognize_target():
            budget = policy.resources(root,config)['ocr_mib']*policy.MIB
            return native.ocr(args,budget=budget)
        report(evidence.run(recognize_target,args.retries))
        return
    if args.cmd=='sketch' or (args.cmd=='inspect' and args.page is None and row['reason']=='sketch'):
        def inspect_sketch():
            source = bound_source(args,root,db)
            folder = source / (ident+'.frnote')
            cache = page_cache(root,config) if getattr(args,'render',False) else None
            return documents.NativeBoard(folder,args,cache).inspect()
        report(evidence.run(inspect_sketch,args.retries))
        return
    if args.cmd=='exercise':
        from . import exercise
        budget = policy.resources(root,config)['ocr_mib'] * policy.MIB
        data = evidence.run(lambda:exercise.lookup(bound_source(args,root,db),ident,args,
                                                    root=root,budget=budget),args.retries)
        for key in ('ocr_reused','ocr_pages','ocr_pixels'):
            counters[key] = data.get(key,0)
        report(data)
        return
    if args.cmd=='fetch':
        report(fetch_ink_or_assets(root,db,config,last,ident,row,args))
        return
    if args.cmd=='outline':
        def locate_chapters():
            if args.clear:
                return outline.clear(root,ident,args)
            return native.outline(args)
        report(evidence.run(locate_chapters,args.retries))
        return
    if args.cmd=='index':
        def build_index():
            source = None if args.clear else bound_source(args,root,db)
            require(args.pages not in ('all','clear'), '请使用 --all 或 --clear')
            budget = policy.resources(root,config)['text_mib'] * policy.MIB
            return text_index.index(root,source,ident,'all' if args.all else args.pages,
                                    clear=args.clear,limit_bytes=budget)
        report(evidence.run(build_index,1))
        return
    if args.cmd in ('inspect','regions'):
        interval = (args.day.isoformat(), (args.until or args.day).isoformat()) if args.cmd=='regions' else None
        if args.cmd=='regions' and args.pages:
            data = evidence.run(lambda:evidence.batch_regions(root,bound_source(args,root,db),ident,
                                  args,interval,native.page_cache if args.preview else None),args.retries)
            for key in ('images','pixels','reused_images'):
                counters[key] = data.get(key,0)
            report(data)
            return
        if args.cmd=='regions':
            require(not (args.preview or args.highlight),'批量预览请指定 --pages')
        def probe():
            return native.inspect(interval)
        data = evidence.run(probe,args.retries)
        data['saved'] = bool(note)
        if args.page and data['state'] != 'verified_local':
            previous = page_cache(root,config).previous(ident,args.page)
            if previous:
                data['previous_version'] = previous['version']
        report(data)
        return
    if args.cmd=='page' and args.previous:
        require(not (args.saved or args.clip or args.mark_day or args.expect_version), '历史页只支持上次完整页图')
        item = page_cache(root,config).previous(ident,args.number)
        require(item,'没有可用的历史整页缓存')
        report(dict(page=args.number,state='historical',path=item['path'],version=item['version'],
                     checked=now(),tablet_latest='unknown',days=item['days'],warnings=item['warnings'][:8],
                     rendered=datetime.fromtimestamp(item['created']/1e9,TZ).isoformat(timespec='seconds')))
        return
    require(not (args.saved and args.expect_version),'历史副本不支持当前版本锁定')
    live = not args.saved and (row['action']=='demand' or not note or args.expect_version or
                               (args.cmd=='page' and (args.mark_day or args.json)))
    if not live:
        require(note is not None,'没有已保存的完整副本')
    warnings = []
    if args.saved:
        warnings.append('按要求读取已保存版本，可能早于来源')
    if not live:
        if (ident in db['pending'] or ident in last.get('errors',{}) or 'source' in last.get('errors',{})
                or ident in last.get('missing',[])):
            warnings.append('来源待核对，显示上次保存的副本')
        if note.get('draft'):
            warnings.append('未校验预览')
    if args.cmd=='images':
        kwargs = dict(extract=args.extract,details=args.details,offset=args.offset)
        if live:
            def load_images():
                src = bound_source(args,root,db)
                with demand.page_images(root,src,ident,args.page,expected=args.expect_version,
                                        local_only=True) as (item,tmp):
                    data = image_report(root,ident,item,args.page,cache=tmp,**kwargs)
                    return dict(data,version=item['version'],state=item['state'])
            if args.trial or args.expect_version:
                result = evidence.run(load_images,args.retries)
            else:
                result = load_images()
        else:
            result = image_report(root,ident,note,args.page,**kwargs)
            result.update(state='historical',saved_at=note['when'],version=note['sha256'][:20],
                          checked=now(),tablet_latest='unknown')
        result['warnings'] = [*result.get('warnings',[]), *warnings]
        if config and args.extract and result.get('path'):
            policy.visit(root,ident,today())
        report(result)
        return
    no = args.number
    width = max(300, min(3600, args.width))
    cache = native.page_cache if config or live else None
    meta = dict(ref, page=no, width=width, clip=args.clip, highlight=args.mark_day)
    if live:
        def load_page():
            return native.render_page(documents.PageView(no,width,args.clip,args.mark_day))
        if args.json:
            data = evidence.run(load_page,args.retries)
            if 'path' in data:
                if config:
                    policy.visit(root,ident,today())
                counters.update(images=1,pixels=evidence.png_pixels(data['path']),
                                reused_images=int(data.get('cache_hit',False)))
            else:
                previous = cache.previous(ident,no)
                if previous:
                    data['previous_version'] = previous['version']
            report(dict(meta,**data))
            return
        try:
            data = load_page()
        except policy.CloudOnly as exc:
            raise policy.CloudOnly('本页资源尚未下载，请先用 fetch --dry-run 核对范围与预算') from exc
        dest = data['path']
        warnings.extend(data['warnings'])
    else:
        require(not args.mark_day and not args.expect_version,'历史副本不支持当前笔画高亮或版本锁定')
        file = location(root/'阅读副本',note)
        require(not host.redirected(file) and checkfile(file)==note['sha256'],'副本缺失或校验失败')
        require(1<=no<=note['pages'],'页码超出范围')
        issues = next((p['warnings'] for p in note['details'] if p['page']==no),[])
        warnings.extend(issues)
        key = digest(repr((render.render_key(),ident,note['sha256'],no,width,args.clip)).encode())
        cached = cache and cache.get(key)
        if cached:
            dest = cached[0]
        else:
            with pdf.open(file) as doc:
                png = render.page_png(doc[no-1],width,args.clip)
            if cache:
                dest = cache.put(key,png,issues,[])[0]
            else:
                suffix = '-clip' if args.clip is not None else ''
                dest = root/'preview'/f'{args.id}-p{no}{suffix}.png'
                require(not host.redirected(dest.parent),'预览目录异常')
                atomic(dest,png)
    if config:
        policy.visit(root,ident,today())
    if args.json:
        compact(dict(meta,path=str(dest),checked=now(),saved_at=note['when'],version=note['sha256'][:20],
                     state='historical',tablet_latest='unknown',warnings=warnings[:10]))
    else:
        for message in warnings[:10]:
            print(message,file=sys.stderr)
        print(dest)


def library_notes(args):
    """Read trial indexes under the native lock, without a sync or usage event."""
    with workspace(ROOT):
        src = trial.source(ROOT)
        config = policy.load(ROOT)
        require(config is not None,'缺少试用策略')
        db = read(ROOT/'state.json',{'notes':{},'pending':{}})
        check_source(ROOT,src,db)
        last = read(ROOT/'status.json',{})
        rows = dict(registry(db,config))
        day = args.day and args.day.isoformat()
        info = dict(catalog_checked=last.get('checked'),books=len(rows),tablet_latest='unknown',
                    scope='existing_indexes')
        if last.get('unmapped') or last.get('errors') or last.get('missing'):
            info['catalog_partial'] = True
        groups,total = [],0
        for kind in (['catalog','body'] if day else ['catalog','body','ocr']):
            if not args.text and kind!='catalog':
                continue
            group = []
            batch = min(50,args.offset+args.limit)
            for offset in range(0,args.offset+args.limit,batch):
                if kind=='catalog':
                    part = search(db,config,last,args.text,day,day,offset,batch,root=ROOT)
                    for hit in part['matches']:
                        hit['source'] = 'pen_date' if day else 'title_or_folder'
                    for field in ('date_gaps','partial_pages','partial_sketches','date_state','page_gaps','date_warning'):
                        if field in part:
                            info[field] = part[field]
                elif kind=='body':
                    part = text_index.query(ROOT,src,rows,args.text,day,day,offset,batch)
                    info['body'] = part['coverage']
                    if day:
                        info['body_date_state'] = part['date_state']
                    info['books_index'] = part['books']
                else:
                    part = ocr.query(ROOT,src,rows,args.text,offset,batch)
                    info['ocr_regions'] = part['coverage']
                if part.get('state') in ('corrupt_index','busy','capacity','index_error'):
                    info.setdefault('index_errors',{})[kind] = part['state']
                group.extend(dict(hit,collection='notes') for hit in part['matches'])
                if not part.get('next_offset'):
                    break
            total += part['count']
            groups.append(group)
        return info,groups,total


def arguments(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    is_trial = argv[:1] == ['trial']
    parser=argparse.ArgumentParser(prog='reader trial' if is_trial else 'reader',
        epilog=None if is_trial else '本机自检 reader doctor --self-test，独立试用 reader trial --help')
    sub=parser.add_subparsers(dest='cmd',required=True)
    if not is_trial:
        from . import onboarding
        onboarding.register(sub)
        file_cli.register(sub)
        library.register(sub)
    if is_trial:
        setup = sub.add_parser('setup', help='绑定本工作区的本地笔记源')
        setup.add_argument('source', type=Path)
        sub.add_parser('stats', help='查看最近 14 天的本机试用统计')
    s=sub.add_parser('sync',help='按本地策略刷新目录和完整副本')
    s.add_argument('--now',action='store_true',help='立即检查，仍校验源文件')
    status=sub.add_parser('status',help='查看最近一次检查')
    for p in (status,s):
        p.add_argument('--brief',action='store_true',help='仅打印状态和计数')
    ls=sub.add_parser('list',help='列出已有副本及详细页信息')
    search_parser=sub.add_parser('search',help='检索标题、目录、编号，默认 5 项')
    search_parser.add_argument('--details',action='store_true')
    output = search_parser.add_mutually_exclusive_group()
    output.add_argument('--summary',action='store_true',help='按目录汇总命中笔记和页数，需指定日期')
    output.add_argument('--changes',action='store_true',help='检查优先笔记的变化，按本机发现日期筛选')
    output.add_argument('--ocr',action='store_true',help='仅查询显式识别过的印刷区域，不触发识别')
    output.add_argument('--body',action='store_true',help='仅搜已建索引的 PDF 文字，空格分隔的词须同时命中')
    search_parser.add_argument('--id',help='限制到唯一的笔记编号或前缀')
    fetch_parser = sub.add_parser('fetch',help='仅让同步客户端读取选中笔记的占位资源')
    fetch_parser.add_argument('id')
    fetching = fetch_parser.add_mutually_exclusive_group()
    fetching.add_argument('--page',type=int,help='仅获取此页，默认仅取布局')
    fetching.add_argument('--pages',help='指定单本笔迹页段，如 1-3,8，最多 64 页')
    fetch_parser.add_argument('--max-bytes',type=int,help='批量笔迹精确字节上限，同时受 --max-mib 限制')
    fetch_parser.add_argument('--day',type=date.fromisoformat,help='批量后复查笔画日期')
    fetch_parser.add_argument('--until',type=date.fromisoformat)
    fetching.add_argument('--block',type=int,nargs=2,action='append',metavar=('X','Y'),
                          help='指定白板网格，仅读取所选块的笔迹与图层配置，可重复')
    fetching.add_argument('--sketch',action='store_true',help='选中此白板全部笔迹块')
    fetch_parser.add_argument('--images',action='store_true',help='追加可见层对象及其引用图片，按阶段共用预算')
    fetching.add_argument('--layers',action='store_true',help='仅取白板图层配置')
    fetch_parser.add_argument('--ink-only',action='store_true',help='仅读取所选页的笔画层')
    fetch_parser.add_argument('--dry-run',action='store_true',help='预估下一批占位文件，不下载')
    fetch_parser.add_argument('--max-mib',type=int,default=8,help='本次占位资源总量上限，默认 8 MiB')
    fetch_parser.add_argument('--expect-version')
    toc = sub.add_parser('outline',help='优先通过教材书签或前置目录定位笔记页')
    toc.add_argument('id')
    toc.add_argument('text',nargs='?',default='')
    toc.add_argument('--clear',action='store_true',help='仅清理这一本的目录缓存，包括手动指定的目录页')
    toc.add_argument('--at',type=int,help='选择笔记该页所在的 PDF 底图')
    toc.add_argument('--depth',type=int,choices=range(1,13),help='最多显示到第几级')
    toc.add_argument('--front',help='指定 PDF 目录页范围，如 3-6，跳过书签')
    toc.add_argument('--ocr',action='store_true',help='对 --front 指定的 1 至 4 页做本地目录识别')
    toc.add_argument('--page-offset',type=int,help='已核对的 PDF 页码减印刷页码，仅用于文字目录')
    toc.add_argument('--offset',type=int,default=0)
    toc.add_argument('--limit',type=int,default=5)
    exercise = sub.add_parser('exercise',help='在指定笔记页段查题号，默认不返回答案正文')
    exercise.add_argument('id')
    exercise.add_argument('number',type=int)
    exercise.add_argument('--pages',required=True,help='指定 1 到 32 页，如 10-12,98-99')
    exercise.add_argument('--chapter',type=int,help='限定明确的章号')
    exercise.add_argument('--ocr-pages',help='仅对选中范围内最多 12 个本地扫描页识别，需锁定版本')
    exercise.add_argument('--ink-day',type=date.fromisoformat,help='另列邻近的指定日留存笔画位置')
    exercise.add_argument('--answers',action='store_true',help='仅看解析候选，显式允许返回答案片段')
    exercise.add_argument('--limit',type=int,default=5)
    exercise.add_argument('--offset',type=int,default=0)
    printed = sub.add_parser('ocr',help='在本机识别单页指定的截图或扫描底图')
    printed.add_argument('id')
    printed.add_argument('--page',type=int,help='笔记页码')
    printed.add_argument('--clip',type=float,nargs=4,metavar=('X','Y','W','H'),help='相对原图或底图左上角的比例')
    target = printed.add_mutually_exclusive_group(required=True)
    target.add_argument('--image',metavar='OBJECT',help='指定截图对象编号')
    target.add_argument('--scan',action='store_true',help='仅识别本页的 PDF 或图片底图')
    target.add_argument('--clear',action='store_true',help='按完整编号清除此笔记的识别记录')
    index = sub.add_parser('index',help='按需建立本地 PDF 文字索引，默认前 64 页')
    index.add_argument('id')
    selection = index.add_mutually_exclusive_group()
    selection.add_argument('--pages',help='指定页，例如 1,3-6')
    selection.add_argument('--all',action='store_true',help='显式索引此笔记全部页面')
    selection.add_argument('--clear',action='store_true',help='清除此笔记的正文索引')
    search_parser.add_argument('--folder',help='仅查此目录和子目录')
    search_parser.add_argument('--recent', type=int, choices=(1,3,7),
                               help='包含今天在内的自然日数，按 UTC+8 计算')
    search_parser.add_argument('--priority',action='store_true',help='仅查当前优先笔记')
    if is_trial:
        search_parser.add_argument('--cached',action='store_true',help='使用已有目录，不刷新日期')
    plan_parser=sub.add_parser('plan',help='只读预览转换范围，不生成副本')
    plan_parser.add_argument('--folders',action='store_true',help='按目录统计')
    for p in (ls,search_parser,plan_parser):
        p.add_argument('text',nargs='?',default='')
    for p in (ls,search_parser):
        p.add_argument('--day',type=date.fromisoformat)
        p.add_argument('--until',type=date.fromisoformat)
    for p in (search_parser,plan_parser):
        p.add_argument('--limit',type=int,default=5)
        p.add_argument('--offset',type=int,default=0)
    space = sub.add_parser('storage',help='查看工作区用量及清理预览')
    space.add_argument('--clear-pages',action='store_true',help='仅删除通过摘要校验的缓存页图')
    prefs=sub.add_parser('policy',help='查看或设置转换规则，不执行同步')
    prefs.add_argument('mode',nargs='?',choices=(*policy.MODES,'inherit'))
    target=prefs.add_mutually_exclusive_group()
    target.add_argument('--folder',action='append',help='目录全名，含下级，可重复')
    target.add_argument('--id',help='单本完整编号')
    prefs.add_argument('--reset-limits',action='store_true',help='恢复自适应容量及默认频率阈值')
    for name in policy.LIMITS:
        prefs.add_argument('--'+name.replace('_','-'),type=int)
    inspect = sub.add_parser('inspect',help='只读核验本机布局或指定页，报告版本')
    inspect.add_argument('--page',type=int)
    regions = sub.add_parser('regions',help='定位指定页、指定日期的现存笔画')
    regions.add_argument('id')
    selection = regions.add_mutually_exclusive_group(required=True)
    selection.add_argument('page',type=int,nargs='?')
    selection.add_argument('--pages',help='1 至 16 页，如 2-5,8，默认只查笔迹')
    regions.add_argument('--preview',type=int,choices=range(1,7),help='另取前 N 张低清原页')
    regions.add_argument('--max-pixels',type=int,default=2000000)
    regions.add_argument('--highlight',action='store_true',help='预览时高亮指定单日')
    inspect.add_argument('id')
    regions.add_argument('--day',type=date.fromisoformat)
    regions.add_argument('--until',type=date.fromisoformat)
    regions.add_argument('--recent',type=int,choices=(1,3,7))
    regions.add_argument('--context',action='store_true',help='核验本地 PDF 底图，补充邻近文字候选')
    regions.add_argument('--offset',type=int,default=0)
    regions.add_argument('--limit',type=int,default=5)
    board = sub.add_parser('sketch',help='查看白板本地分块、日期和可见笔迹')
    board.add_argument('id')
    board.add_argument('--block',type=int,nargs=2,action='append',metavar=('X','Y'),help='网格坐标，可重复')
    board.add_argument('--render',action='store_true',help='合成所选范围的笔迹预览')
    view = board.add_mutually_exclusive_group()
    view.add_argument('--overview',action='store_true',help='生成带区域编号的本地全景图')
    view.add_argument('--regions',action='store_true',help='只列出几何区域与裁剪参数')
    view.add_argument('--region',metavar='R01',help='按区域编号查看高清局部')
    view.add_argument('--preflight',action='store_true',help='检查笔迹、可见对象和图片占位，不解码图片')
    view.add_argument('--text',action='store_true',help='分段提取可见原生文本')
    view.add_argument('--find',metavar='关键词',help='搜索可见原生文本')
    board.add_argument('--expect-map',help='限定本次区域图指纹，避免占位变化导致编号错位')
    board.add_argument('--skip-conflicts',action='store_true',help='排除冲突笔画的全部副本并标记部分覆盖')
    board.add_argument('--images',action='store_true',help='在白板预览中合成可核验的本地插图')
    board.add_argument('--mark-day',type=lambda s:date.fromisoformat(s).isoformat())
    board.add_argument('--day',type=date.fromisoformat)
    board.add_argument('--until',type=date.fromisoformat)
    board.add_argument('--recent',type=int,choices=(1,3,7))
    board.add_argument('--clip',type=float,nargs=4,metavar=('X','Y','W','H'))
    board.add_argument('--width',type=int,default=1600)
    board.add_argument('--offset',type=int,default=0)
    board.add_argument('--limit',type=int,default=5)
    preview=sub.add_parser('page',help='渲染一页')
    images=sub.add_parser('images',help='列出一页中的图片，按对象提取原图')
    for p in (preview,images):
        p.add_argument('id')
        p.add_argument('--saved',action='store_true',help='强制使用已有副本，不检查来源')
    for p in (preview,images,inspect,regions,toc,printed,board,exercise):
        p.add_argument('--retries', type=int, choices=range(4), default=1)
        p.add_argument('--expect-version',help='仅接受指定的本地校验清单版本')
    preview.add_argument('--json', action='store_true',help='附出处、版本和状态，变化时有限重试')
    preview.add_argument('--previous',action='store_true',help='仅查历史整页缓存，返回 JSON')
    preview.add_argument('--mark-day', type=lambda s:date.fromisoformat(s).isoformat(),help='高亮该日现存笔画')
    preview.add_argument('number',type=int)
    preview.add_argument('--width',type=int,default=1600)
    preview.add_argument('--clip',type=float,nargs=4,metavar=('X','Y','W','H'),
                         help='相对整页左上角的横坐标、纵坐标、宽和高，均为 0 到 1 的比例')
    images.add_argument('--page',type=int,required=True)
    images.add_argument('--details',action='store_true',help='显示资源、校验值和变换')
    mode=images.add_mutually_exclusive_group()
    mode.add_argument('--extract',metavar='OBJECT',help='按对象编号导出原始字节')
    mode.add_argument('--offset',type=int,default=0,help='跳过指定数量，每次返回至多 10 张')
    args = parser.parse_args(argv[1:] if is_trial else argv)
    if args.cmd=='sketch' and (args.overview or args.region is not None):
        args.render = args.images = True
    args.trial = is_trial
    return args


def main(argv=None):
    os.umask(0o077)
    require(not host.redirected(ROOT), "开发目录不能是链接")
    a = arguments(argv)
    if a.cmd in ('init','demo'):
        from . import onboarding
        onboarding.start(a,ROOT)
        return
    if a.cmd=='library':
        compact(library.run(a,ROOT,workspace,library_notes))
        return
    if a.cmd=='file':
        compact(file_cli.run(a,ROOT,workspace))
        return
    if a.cmd in ('search','regions','list','sketch'):
        if getattr(a,'recent',None):
            require(not a.day and not a.until, '--recent 不能同时指定 --day 或 --until')
            a.until = today()
            a.day = a.until - timedelta(days=a.recent-1)
        require(not a.until or (a.day and a.until>=a.day),'请使用有效的 --day 起日和 --until 止日')
        require(a.cmd!='regions' or a.day, '请指定 --day 或 --recent')
    if a.trial and a.cmd == 'setup':
        source = host.source_folder(a.source.expanduser())
        require(source.is_dir() and not host.redirected(source), '请选择实际的笔记目录')
        source = source.resolve()
        check_source(ROOT, source, read(ROOT/'state.json',{}))
        with workspace(ROOT):
            require(policy.load(ROOT) is not None, '请先设置 policy auto 或其他策略')
            trial.setup(ROOT, source)
        compact(dict(version=VERSION, configured=True))
        return
    if a.trial and a.cmd == 'stats':
        compact(trial.stats(ROOT, today()))
        return
    if a.trial and a.cmd in ('sync', 'search', 'page', 'images', 'regions', 'inspect', 'index', 'outline', 'fetch', 'ocr', 'sketch', 'exercise'):
        require(policy.load(ROOT) is not None, '试用策略缺失，已停止读取')
        with trial.measure(ROOT, today(), a.cmd) as counters:
            execute(a, counters)
    else:
        execute(a, {})


def execute(a, counters):
    if a.cmd in ('sync','status'):
        if a.cmd == 'sync':
            source = trial.source(ROOT) if a.trial else None
            report = sync(ROOT,source,immediate=a.now)
            counters.update(sync_errors=len(report.get('errors', {})), missing=len(report.get('missing', [])))
        else:
            report = read(ROOT/'status.json',{'status':'尚未检查'})
            from . import onboarding
            report.update(running_version=VERSION,last_task_version=report.get('version'),
                          coverage=onboarding.coverage(ROOT),tablet_latest='unknown')
        if a.brief:
            compact(brief(report))
        else:
            print(json.dumps(report,ensure_ascii=False,indent=2))
        return
    if a.cmd == 'policy':
        limits = {k:getattr(a,k) for k in policy.LIMITS}
        require(a.mode or not (a.folder or a.id), '请指定策略')
        if a.mode or a.reset_limits or any(v is not None for v in limits.values()):
            with workspace(ROOT):
                policy.configure(ROOT,a.mode,a.folder,a.id,reset_limits=a.reset_limits,**limits)
        current = policy.load(ROOT)
        compact(dict(policy=current or {'default':'full'},limits=policy.resources(ROOT,current)))
        return
    if a.cmd in ('page','images','regions','inspect','index','outline','fetch','ocr','sketch','exercise'):
        try:
            with workspace(ROOT):
                access(a,ROOT,read(ROOT/'state.json',{'notes':{},'pending':{}}),
                       policy.load(ROOT),read(ROOT/'status.json',{}),counters)
        except WorkspaceBusy:
            if a.cmd=='fetch' and a.pages is not None:
                result = dict(state='busy',requested_bytes=0,next='retry_serially')
            elif a.cmd in ('exercise','regions','index','ocr') or (a.cmd=='page' and a.json):
                result = dict(state='busy',next='retry_serially')
            else:
                raise
            counters['output_bytes'] = compact(result)
            counters['state_busy'] = 1
        return
    if a.cmd == 'search':
        require(a.offset >= 0 and 1 <= a.limit <= 50, '偏移量应非负，每批 1 到 50 条')
        require(not a.summary or a.day, '汇总需指定 --day 或 --recent')
        require(not (a.ocr and a.day),'OCR 只检索已选原图，请另用日期检索核对书写时间')
        if a.trial and not a.cached and not (a.body or a.ocr):
            report = sync(ROOT, trial.source(ROOT), immediate=True, dates_only=True,track_full=a.changes)
            require(report.get('dates_only'), '试用目录刷新失败，请检查 status 或用 search --cached 查旧目录')
    config = policy.load(ROOT)
    db=read(ROOT/'state.json',{'notes':{},'pending':{}})
    last=read(ROOT/'status.json',{})
    if a.cmd=='plan':
        compact(dry_plan(a,ROOT,db,config))
        return
    if a.cmd=='storage':
        text_file = ROOT/text_index.NAME
        ocr_file = ROOT/ocr.NAME
        from . import onboarding
        with workspace(ROOT):
            cleanup = onboarding.cache_preview(ROOT,a.clear_pages)
        files = ROOT/'files'
        if files.is_dir() and not host.redirected(files):
            with workspace(files):
                cleanup['standalone'] = onboarding.cache_preview(files,a.clear_pages)
        compact(dict(**policy.usage(ROOT),limits=policy.resources(ROOT,config),cleanup=cleanup,
                     ocr_index_bytes=ocr_file.lstat().st_size if ocr_file.is_file() else 0,
                     text_index_bytes=text_file.lstat().st_size if text_file.is_file() else 0,
                     saved=len(all_notes(db)),selection=last.get('selection')))
        return
    start=a.day and a.day.isoformat();end=(a.until or a.day)
    if a.cmd=='search':
        only = identify(db,config,a.id)[0] if a.id else None
        if a.changes:
            query = a.text.strip().casefold()
            rows = {key:row for key,row in registry(db,config)
                    if row['mode']=='priority' and (not only or key==only)
                    and (not a.folder or row['folder']==a.folder or row['folder'].startswith(a.folder+'/'))
                    and query in (row['folder']+'/'+row['title']+' '+key).casefold()}
            result = activity.lookup(ROOT,rows,db.get('catalog',{}),start,end and end.isoformat(),
                                     a.offset,a.limit,details=a.details)
            if not rows:
                result['warning'] = '匹配范围没有优先笔记，无法据此判断是否修改过'
            for key in ('folder_changes','unmapped'):
                if last.get(key):
                    result[key] = last[key]
        elif a.body or a.ocr:
            cached = getattr(a,'cached',False)
            source = None if cached else bound_source(a,ROOT,db)
            rows = {key:row for key,row in registry(db,config)
                    if (not only or key==only) and (not a.priority or row['mode']=='priority')
                    and (not a.folder or row['folder']==a.folder or row['folder'].startswith(a.folder+'/'))}
            if a.ocr:
                result = ocr.query(ROOT,source,rows,a.text,a.offset,a.limit,cached=cached)
            else:
                result = text_index.query(ROOT,source,rows,a.text,start,end and end.isoformat(),
                                          a.offset,a.limit,cached=cached,details=a.details)
            result['catalog_checked'] = last.get('checked')
            if a.body and result.get('date_state') in ('partial_match','incomplete'):
                result['date_warning'] = '仅覆盖已索引且日期可核实的文字页，检查 coverage 和 date_gaps'
            if not db.get('catalog') and not db.get('notes'):
                result['warning'] = '目录尚未建立，请先运行 search'
            for key in ('folder_changes','unmapped'):
                if last.get(key):
                    result[key] = last[key]
        else:
            result = search(db,config,last,a.text,start,end and end.isoformat(),a.offset,a.limit,
                            a.details,a.folder,root=ROOT,priority=a.priority,only=only,summary=a.summary)
        if start and not a.changes and (last.get('index_state') in ('missing','cloud_only','corrupt','partial')
                                      or not (db.get('catalog') or db.get('notes'))):
            result['date_state'] = dates.coverage_state(result['count'],True)
            result['date_warning'] = '目录可能不完整，不能据此判断未书写'
        if a.trial and a.cached:
            result.update(cached=True)
            result.setdefault('warning','使用上次目录或索引，可能早于来源')
        if a.trial and not (a.body or a.ocr):
            result.update(checked=last.get('checked'),tablet_latest='unknown',cached=a.cached)
            if last.get('errors',{}).get('index'):
                result.update(last_success=last.get('last_success'),index_state=last.get('index_state'))
        output_bytes = compact(result)
        if a.trial:
            counters.update(output_bytes=output_bytes, empty=int(not result['count']))
            for section in ('date_gaps', 'partial_pages', 'coverage', 'books', 'tracking_gaps'):
                for reason, n in result.get(section, {}).items():
                    counters[section + '_' + reason] = n
        return
    visible = dict(registry(db,config))
    results=[]
    for ident,n,pages in select(db,a.text,start,end and end.isoformat()):
        if ident not in visible:continue
        path=location(ROOT/'阅读副本',n)
        flags=[n['origin']]
        if visible[ident]['action']=='demand':flags.append('仅历史副本，按需读取最新页')
        if n.get('draft'):flags.append('缺少校验清单，仅预览')
        if ident in last.get('missing',[]):flags.append('来源缺失')
        if ident in db['pending'] or ident in last.get('errors',{}):flags.append('更新待核对')
        if not path.is_file():flags.append('文件缺失')
        results.append(dict(id=ident,title=n['title'],folder=n['folder'],pages=n['pages'],path=str(path),
            status=flags,converted=n['when'],warnings=n['warnings'],details=pages))
    report={'last':last.get('status'),'count':len(results),'matches':results}
    if a.text.strip() and not a.day and config is None:
        try:report['index_only_no_package']=index_hits(a.text)
        except Exception as exc:report['index_issue']=problem(exc)
    print(json.dumps(report,ensure_ascii=False))
if __name__=='__main__':
    try:main()
    except Exception as exc:
        print(problem(exc),file=sys.stderr);sys.exit(1)
