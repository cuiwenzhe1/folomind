"""Optional local OCR. Adapters return normalized boxes with origin at bottom left."""
from pathlib import Path
import os
import sys

from . import rapid, render, vision


def backend():
    choice = os.getenv('FOLOMIND_OCR','auto')
    if choice == 'rapid' or (choice=='auto' and sys.platform=='win32'):
        return rapid if rapid.available() else None
    if choice in ('auto','vision') and sys.platform == 'darwin' and Path('/usr/bin/osascript').is_file():
        return vision
    return None


def engine_key():
    engine = backend()
    return engine.engine_key() if engine else ('unavailable',sys.platform)


def recognize_png(data):
    engine = backend()
    if engine is None:
        raise NotImplementedError('本机暂未提供 OCR，截图和扫描页请核对原图')
    return engine.recognize_png(data)


def lines(boxes):
    # Vision can separate the section, leaders and number. Its Y axis points up.
    rows = []
    for x,y,h,text,*_ in sorted(boxes,key=lambda v:-(v[1]+v[2]/2)):
        center = y+h/2
        if not rows or rows[-1][0]-center > max(h,rows[-1][1])*.65:
            rows.append((center,h,[]))
        rows[-1][2].append((x,text))
    return [' '.join(t for _,t in sorted(parts)) for _,_,parts in rows]


def recognize(page):
    return lines(recognize_png(render.page_png(page,1500)))
