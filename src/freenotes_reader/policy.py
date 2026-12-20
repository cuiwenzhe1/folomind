"""Local conversion preferences and a metadata-only planner. No note decoding."""
from collections import Counter
from datetime import timedelta
import json
import os
from pathlib import Path
import shutil
import stat

from . import host
from .host import CloudOnly, placeholder
from .storage import atomic, read_member
from .wire import require, safe_id

MIB = 1024**2
MODES = ('auto', 'priority', 'full', 'demand', 'skip')
LIMITS = ('book_mib', 'budget_mib', 'cache_mib', 'active_days', 'text_mib', 'ocr_mib')


def check_assets(book):
    """Unreferenced images and PDF templates must not prevent conversion."""
    names = {f'PDFs/{p[3]}.pdf' for p in book.pages if p[3]}
    names.update(ref.resource for refs in book.images.values() for ref in refs)
    for name in names:
        try:
            if placeholder((book.path / name).lstat()):
                raise CloudOnly()
        except FileNotFoundError:
            continue  # Let the renderer report the exact page and object.


def validate(config):
    require(isinstance(config, dict) and not set(config) - {'default', 'folders', 'notes', *LIMITS},
            '转换策略含未知选项')
    require(config.get('default') in MODES, '缺少有效的默认策略')
    for key in LIMITS:
        if key in config:
            maximum = 14 if key == 'active_days' else 1048576
            require(type(config[key]) is int and 1 <= config[key] <= maximum,
                    f'{key} 必须为 1 至 {maximum} 的整数')
    for section in ('folders', 'notes'):
        rules = config.get(section, {})
        require(isinstance(rules, dict), '策略规则必须是对象')
        for key, value in rules.items():
            require(value in MODES, '无效的转换策略')
            if section == 'notes':
                safe_id(key.encode())
            else:
                require(all(part not in ('', '.', '..') for part in key.split('/')),
                        '请按 plan --folders 中的相对目录设置')
    return config


def load(root):
    path = root / 'policy.json'
    require(not host.redirected(path), '策略配置不能是链接')
    if not path.exists():
        return None  # Preserve the full-conversion workflow of existing installations.
    return validate(json.loads(read_member(root, path.name, MIB)))


def configure(root, mode, folders=(), ident=None, reset_limits=False, **limits):
    current = load(root)
    config = current or {'default': 'auto'}
    require(mode != 'inherit' or folders or ident is not None, '请指定要取消设置的目录或单本编号')
    if reset_limits:
        for key in LIMITS:
            config.pop(key, None)
    if mode:
        if folders or ident is not None:
            rules = config.setdefault('folders' if folders else 'notes', {})
            for key in folders or [ident]:
                if mode == 'inherit':
                    rules.pop(key, None)
                else:
                    rules[key] = mode
        else:
            config['default'] = mode
    config.update({k: v for k, v in limits.items() if v is not None})
    validate(config)
    encoded = json.dumps(config, ensure_ascii=False, indent=2).encode()
    require(len(encoded) <= MIB, '策略过大')
    if current is not None:
        previous = read_member(root, 'policy.json', MIB)
        if encoded == previous:
            return config
        atomic(root / 'policy.previous.json', previous)
    atomic(root / 'policy.json', encoded)
    return config


def match(config, ident, folder):
    if config is None:
        return 'full'
    if ident in config.get('notes', {}):
        return config['notes'][ident]
    while folder:
        if folder in config.get('folders', {}):
            return config['folders'][folder]
        folder = folder.rpartition('/')[0]
    return config['default']


def resources(root, config):
    try:
        memory = host.memory_bytes() // MIB
    except (AttributeError, OSError, ValueError):
        memory = 0
    if memory <= 0:
        memory = 4096
    base = next(p for p in (root, *root.parents) if p.exists())
    free = shutil.disk_usage(base).free // MIB
    defaults = dict(active_days=2, book_mib=min(128, max(8, memory // 256)),
                    budget_mib=min(2048, memory // 16, free // 20),
                    cache_mib=min(128, memory // 128, free // 100),
                    text_mib=min(64, memory // 128, free // 100),
                    ocr_mib=min(16, memory // 256, free // 100))
    return dict(memory_mib=memory, free_mib=free,
                **{k: (config or {}).get(k, v) for k, v in defaults.items()})


def recent(history, ident, today):
    first = (today - timedelta(days=13)).isoformat()
    return sorted({d for d in history.get(ident, []) if first <= d <= today.isoformat()})


def history(root):
    path = root / 'visits.json'
    require(not host.redirected(path), '访问记录路径异常')
    return json.loads(path.read_bytes()) if path.exists() else {}


def visit(root, ident, today):
    visits = history(root)
    days = recent(visits, ident, today)
    if not days or days[-1] != today.isoformat():
        visits = {k: keep for k in visits if (keep := recent(visits, k, today))}
        visits[ident] = [*days, today.isoformat()]
        atomic(root / 'visits.json', json.dumps(visits, separators=(',', ':')).encode())


def estimate(folder, ceiling):
    """Only stat relevant files. Stop early for books already too large."""
    require(folder.is_dir() and not host.redirected(folder), '笔记目录异常')
    if placeholder(folder.lstat()):
        raise CloudOnly()
    require(not host.redirected(folder / 'Objects'), '图片目录异常')
    total = 0
    for group in ('PDFs', 'Objects/Images', 'Images', 'FNPages', ''):
        path = folder / group
        require(not host.redirected(path), '数据子目录异常')
        if not path.exists():
            continue
        if placeholder(path.lstat()):
            raise CloudOnly()
        for entry in path.iterdir():
            if not group and entry.name not in ('metadata.dat','document.dat','layout.dat','fileHash.dat'):
                continue
            st = entry.lstat()
            require(stat.S_ISREG(st.st_mode), '数据文件异常')
            if group in ('', 'FNPages') and placeholder(st):
                raise CloudOnly()
            total += st.st_size
            if total > ceiling:
                return total
    return max(total, 4096)


def plan(folders, paths, titles, saved, config, visits, limits, today):
    """Explicit full requests win. Charge retained PDFs even after a downgrade."""
    rows = {}
    candidates = []
    sizes = {k: n['local'][0] for k, n in saved.items() if n.get('local')}
    used = sum(sizes.values())
    ceiling = limits['book_mib'] * MIB
    for folder in folders:
        ident = folder.stem
        try:
            safe_id(ident.encode())
        except ValueError:
            # The sync loop reports invalid package names separately.
            continue
        old = saved.get(ident, {})
        path = paths.get(ident, '')
        mode = match(config, ident, path)
        days = recent(visits, ident, today)
        row = rows[ident] = dict(title=titles.get(ident) or old.get('title') or ident,
                                 folder=path, mode=mode, action='demand', reason=mode)
        if (config and config.get('folders') and ident not in paths
                and ident not in config.get('notes', {})):
            row.update(action='skip', reason='unknown_folder')
            continue
        if mode!='skip' and (folder/'FNBlocks').is_dir() and not (folder/'FNPages').is_dir():
            row['reason'] = 'sketch'
            continue
        if mode in ('skip', 'demand'):
            row['action'] = mode
            continue
        if mode == 'auto' and len(days) < limits['active_days']:
            row['reason'] = 'infrequent'
            continue
        try:
            size = estimate(folder, float('inf') if mode == 'full' else ceiling)
        except (ValueError, OSError, CloudOnly) as exc:
            # An explicit pin still goes through the regular converter's validation.
            if mode == 'full':
                row['action'] = 'full'
            else:
                row['reason'] = 'cloud_only' if isinstance(exc, CloudOnly) else 'estimate_failed'
            continue
        row['estimate_bytes'] = size
        if mode == 'full':
            used += max(0, size - sizes.get(ident, 0))
            row['action'] = 'full'
        elif size > ceiling:
            row['reason'] = 'large'
        else:
            candidates.append((mode != 'priority', -len(days), ident not in sizes, size, ident))
    for _, _, _, size, ident in sorted(candidates):
        extra = max(0, size - sizes.get(ident, 0))
        row = rows[ident]
        if used + extra > limits['budget_mib'] * MIB:
            row['reason'] = 'budget'
        else:
            row.update(action='full', reason='priority' if row['mode']=='priority' else 'frequent')
            used += extra
    return rows


def counts(rows):
    totals = Counter(r['action'] for r in rows.values())
    return {k: totals[k] for k in ('full', 'demand', 'skip')}


def batch(items, offset, limit):
    require(offset >= 0 and 1 <= limit <= 50, '偏移量应非负，每批 1 到 50 条')
    result = dict(count=len(items), matches=items[offset:offset+limit])
    if offset + limit < len(items):
        result['next_offset'] = offset + limit
    return result


def describe(rows, limits, text, folders, offset, limit):
    items = [dict(id=k, **r) for k, r in rows.items()
             if text.casefold() in (r['folder']+'/'+r['title']+' '+k).casefold()]
    items.sort(key=lambda row: (row['folder'], row['title'], row['id']))
    if folders:
        grouped = {}
        for row in items:
            tally = grouped.setdefault(row['folder'], Counter())
            tally[row['action']] += 1
        items = [dict(folder=k, **v) for k, v in grouped.items()]
    return dict(limits=limits, totals=counts(rows), **batch(items, offset, limit))


def usage(root):
    """Logical sizes within the workspace, without traversing the source."""
    sizes = Counter()
    for directory, subdirs, files in os.walk(root, followlinks=False):
        if host.WINDOWS:
            subdirs[:] = [name for name in subdirs if not host.reparse((Path(directory)/name).lstat())]
        for name in files:
            f = Path(directory) / name
            st = f.lstat()
            if stat.S_ISREG(st.st_mode):
                parts = f.relative_to(root).parts
                sizes[parts[0] if len(parts)>1 else 'metadata'] += st.st_size
    return dict(bytes=sum(sizes.values()), by_directory=dict(sizes))


def require_local(folder, name):
    """Reject placeholders before an indexer or status probe opens the member."""
    path = folder
    for part in ('', *name.split('/')):
        require(part not in ('.', '..') and '\\' not in part, '非法资源路径')
        if host.WINDOWS and part:
            host.windows_part(part)
        path = path / part
        st = host.source_stat(path)
        require(not stat.S_ISLNK(st.st_mode), '来源路径异常')
        if placeholder(st):
            raise CloudOnly('资源尚未下载')
        require(not host.redirect_stat(st), '拒绝重解析点，请选择本地副本')
    return st


def effective(config, db):
    if not config:
        return config
    rules = config.get('folders', {})
    aliases = db.get('folder_aliases', {})
    effective_rules = {}
    for path,mode in rules.items():
        target = aliases.get(path)
        if target and target not in rules:
            effective_rules[target] = mode
        elif path in db.get('folder_conflicts',[]):
            # Ambiguous path or a different folder reusing the previous name.
            effective_rules[path] = 'skip'
        else:
            effective_rules[path] = mode
    return {**config, 'folders': effective_rules}


def resolve(config, db, paths, identities):
    """Follow an unambiguous stable folder ID. Never guess from a similar name."""
    if not config:
        return config, {}
    previous = db.get('folder_bindings', {})
    rules = config.get('folders', {})
    counts = Counter(identities.values())
    lookup = {path: key for key, path in identities.items() if counts[path] == 1}
    bound, aliases, missing, conflicts = {}, {}, [], []
    for old in rules:
        key = previous.get(old) or lookup.get(old)
        if key:
            bound[old] = key
        target = identities.get(key)
        if target and target in lookup:
            if target == old:
                continue
            if target not in rules and target not in aliases.values():
                aliases[old] = target
                continue
        known_path = any(p == old or p.startswith(old+'/') for p in paths.values())
        if not key and counts[old]<=1 and known_path:
            continue  # Older exports only have the exact path.
        if old in counts or known_path:
            conflicts.append(old)
        missing.append(old)
    db.update(folder_bindings=bound, folder_aliases=aliases, folder_conflicts=conflicts)
    changes = {}
    if aliases:
        changes['moved'] = aliases
    if missing:
        changes['unmatched'] = missing
    return effective(config, db), changes
