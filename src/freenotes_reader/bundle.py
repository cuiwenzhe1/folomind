"""Local transfer manifest. Check for incomplete copies, separate editable code."""
import hashlib
import json
from pathlib import Path

from . import host
from .wire import require


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def editable(name):
    return (name.startswith(('app/freenotes_reader/', 'diagnostics/tests/', 'diagnostics/examples/'))
            and name.endswith(('.py','.js','.html'))) or (name.endswith('.cmd') and '/' not in name)


def manifest(root):
    path = root/'diagnostics/manifest.json'
    require(not host.redirected(path.parent) and not host.redirected(path), '诊断目录不可用')
    data = path.read_bytes()
    files = json.loads(data)
    require(isinstance(files,dict) and files,'清单为空')
    for name in files:
        require(name and not Path(name).anchor and '\\' not in name and ':' not in name
                and all(p not in ('', '.', '..') for p in name.split('/')), '清单路径异常')
    return hashlib.sha256(data).hexdigest()[:16], files


def verify(root):
    build, files = manifest(root)
    folders = set()
    changed = 0
    for name, expected in files.items():
        # The user fills out this worksheet during the first and second pass.
        if name=='验收表.md':
            continue
        path = root/name
        for parent in path.parents:
            if parent == root or parent in folders:
                break
            require(not host.redirected(parent), '清单目录异常')
            folders.add(parent)
        require(not host.redirected(path) and path.is_file(),'缺少随包文件')
        if digest(path)!=expected:
            require(editable(name), '运行环境或样本发生变化')
            changed += 1
    # Do not let extra files added to the fixtures become diagnostic input.
    samples = root/'samples'
    if samples.is_dir():
        require(not host.redirected(samples),'样本目录异常')
        for item in samples.rglob('*'):
            require(not host.redirected(item) and (item.is_dir() or
                    item.relative_to(root).as_posix() in files),'样本目录包含未登记文件')
    return dict(build=build, modified=changed)
