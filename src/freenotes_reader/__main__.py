"""Keep doctor reachable even if a native PDF/image library fails to load."""
import sys


def run():
    if sys.argv[1:2] == ['doctor']:
        from .doctor import main
        return main(sys.argv[2:])
    try:
        from . import reader
    except (ImportError, OSError):
        print('组件无法加载，请运行 folomind doctor --json 检查本地运行库',file=sys.stderr)
        return 1
    try:
        reader.main()
    except Exception as exc:
        print(reader.problem(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(run())
