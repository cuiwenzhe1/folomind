"""Opt-in local source binding and a rolling, content-free usage summary."""
from contextlib import contextmanager
from datetime import timedelta
import json
from pathlib import Path
import sqlite3
import sys
import time

from . import host
from . import policy
from .storage import atomic, read_member
from .wire import require


def setup(root, source):
    path = root / 'trial.json'
    require(not host.redirected(path), '试用配置路径异常')
    if path.exists():
        require(configured(root) == source, '已绑定其他来源，请用独立工作区')
        return
    require(any(p.suffix == '.frnote' and not host.redirected(p) and p.is_dir()
                for p in source.iterdir()), '请选择包含笔记包的本地目录')
    atomic(path, json.dumps({'source': str(source)}, ensure_ascii=False).encode())


def configured(root):
    require((root / 'trial.json').exists(), '请先运行 reader trial setup 并指定本地来源')
    value = json.loads(read_member(root, 'trial.json', 16384))
    source = host.local_path(Path(value['source']))
    require(source.is_absolute(), '试用来源路径异常')
    return source


class SourceOffline(ValueError):
    """The bound directory is unavailable, not an individual note member."""


def source(root):
    folder = configured(root)
    try:
        path = host.source_folder(folder)
    except FileNotFoundError as exc:
        raise SourceOffline('试用来源离线，可用 search --cached 查旧目录') from exc
    except OSError as exc:
        raise ValueError('试用来源离线，可用 search --cached 查旧目录') from exc
    require(not host.redirected(path) and path.is_dir() and path.resolve() == path,
            '试用来源离线或路径变化，可用 search --cached 查旧目录')
    return path


def stats(root, today):
    path = root / 'trial-stats.json'
    if not path.exists():
        return {}
    data = json.loads(read_member(root, path.name, policy.MIB))
    first = (today - timedelta(days=13)).isoformat()
    return {d: counts for d, counts in data.items() if first <= d <= today.isoformat()}


def save_stats(root, today, command, counts):
    # Never collect arguments, identifiers, paths, source text or error messages.
    usage = policy.usage(root)
    root.mkdir(exist_ok=True, parents=True)
    with host.lock_file(root / 'trial-stats.lock') as lock:
        host.try_lock(lock)
        data = stats(root, today)
        day = data.setdefault(today.isoformat(), {})
        day['workspace_bytes'] = usage['bytes']
        day['cache_bytes'] = sum(usage['by_directory'].get(k, 0) for k in ('cache', 'page-cache'))
        day['outline_bytes'] = usage['by_directory'].get('outline-cache',0)
        day['text_index_bytes'] = (root/'text.sqlite3').lstat().st_size if (root/'text.sqlite3').is_file() else 0
        day['ocr_index_bytes'] = (root/'ocr.sqlite3').lstat().st_size if (root/'ocr.sqlite3').is_file() else 0
        row = day.setdefault(command, {})
        for key, n in counts.items():
            row[key] = row.get(key, 0) + n
        atomic(root / 'trial-stats.json', json.dumps(data, sort_keys=True).encode())


@contextmanager
def measure(root, today, command):
    start = time.monotonic()
    counts = {'calls': 1}
    try:
        yield counts
    except Exception as exc:
        kind = ('io' if isinstance(exc, OSError) else 'database' if isinstance(exc, sqlite3.Error)
                else 'validation' if isinstance(exc, ValueError) else 'unexpected')
        counts['failed_' + kind] = 1
        raise
    finally:
        counts['elapsed_ms'] = round((time.monotonic() - start) * 1000)
        try:
            save_stats(root, today, command, counts)
        except (OSError, ValueError, TypeError, AttributeError):
            print('本次试用统计未保存', file=sys.stderr)
