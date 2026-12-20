"""Export only existing, edited code files. Never include state, samples or logs."""
import json
from pathlib import Path
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile

from freenotes_reader import bundle, host

root = Path(__file__).resolve().parents[1]
build, files = bundle.manifest(root)
changed = {}
for name, expected in files.items():
    if not bundle.editable(name):
        continue
    path = root / name
    if host.redirected(path) or any(host.redirected(root/p) for p in path.relative_to(root).parents):
        raise ValueError('请在普通本地目录工作')
    if bundle.digest(path) != expected:
        changed[name] = expected

if changed:
    with tempfile.NamedTemporaryFile(dir=root/'diagnostics',suffix='.zip',delete=False) as tmp:
        with ZipFile(tmp,'w',ZIP_DEFLATED) as out:
            out.writestr('baseline.json',json.dumps(dict(build=build,before=changed),indent=2))
            for name in changed:
                out.write(root/name, name)
    print('修改文件数量',len(changed),'，请核对',Path(tmp.name).name)
else:
    print('未发现对原有代码的修改。新增文件、删除和改名请单独核对。')
