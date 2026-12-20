"""Local Apple Vision adapter for selected printed content."""
import json
from pathlib import Path
import platform
import subprocess
import sys
import tempfile

from .wire import require


def engine_key():
    # Vision is shipped as part of macOS. Include system build and bridge code.
    from .wire import digest
    return (platform.mac_ver()[0],platform.version(),
            digest(Path(__file__).with_name('vision.js').read_bytes()))


def recognize_png(data):
    """Return x, bottom, height, text, width in normalized Vision coordinates."""
    runner = Path('/usr/bin/osascript')
    if sys.platform!='darwin' or not runner.is_file():
        raise NotImplementedError('本地识别仅适用于有 Vision 的 macOS')
    script = Path(__file__).with_name('vision.js')
    with tempfile.TemporaryDirectory(prefix='reader-contents-') as folder:
        path = Path(folder)/'page.png'
        path.write_bytes(data)
        try:
            result = subprocess.run([runner,'-l','JavaScript',script,path],capture_output=True,
                                    timeout=25,check=True)
        except subprocess.SubprocessError as exc:
            raise RuntimeError('本地识别失败或超时，请查看原页') from exc
        require(len(result.stdout)<=1024*1024,'识别结果过大')
        return json.loads(result.stdout)
