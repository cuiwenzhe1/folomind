"""Twelve generated labels. Check both recognition and box orientation."""
import json
import pymupdf as pdf
from freenotes_reader import contents_ocr, text_index

LABELS = ('滑动窗口','进程调度','内存分配','数据结构','HTTP','Cache','UDP','DNS',
          'TCP 传输控制','LRU 页面置换','ARP 地址解析','CPU 指令周期')


def run():
    with pdf.open() as doc:
        page = doc.new_page(width=460,height=720)
        for i,label in enumerate(LABELS):
            page.insert_text((30,48+57*i),label,fontname='china-s',fontsize=26)
        png = page.get_pixmap(matrix=pdf.Matrix(3,3)).tobytes('png')
    boxes = contents_ocr.recognize_png(png)
    missing = []
    for i,label in enumerate(LABELS):
        line = ''.join(b[3] for b in sorted(boxes) if abs((1-b[1]-b[2]/2)*720-(38+i*57))<23)
        if text_index.fold(label) not in text_index.fold(line):
            missing.append(i+1)
    print(json.dumps(dict(engine=contents_ocr.backend().__name__,targets=len(LABELS),
                          hit=len(LABELS)-len(missing),missed=missing)))
    return len(missing)<=1


if __name__=='__main__':
    raise SystemExit(0 if run() else 1)
