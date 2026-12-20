"""Create synthetic samples only in a new preview directory. No network access."""
from pathlib import Path
import sys
import tempfile

root = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root/'examples'))
import first_read
from freenotes_reader import host


def create():
    target = root/'preview'
    if host.redirected(target):
        raise ValueError('请使用普通的 preview 目录')
    target.mkdir(exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix='cloud-test-',dir=target))
    first_read.sample(folder)
    print(folder.relative_to(root))


if __name__=='__main__':
    create()
