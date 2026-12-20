"""Standalone synthetic outline benchmark, with an optional macOS OCR check."""
import argparse
import json
from pathlib import Path
import tempfile
from unittest.mock import patch

from freenotes_reader import policy, render
from benchmark_search import invoke
from image_fixtures import package
from test_policy import tree


def scanned_contents():
    with render.pdf.open() as original:
        page = original.new_page(width=520,height=320)
        for n,line in enumerate(['目录','第一章 传输层','第二章 网络层','第三章 流量控制']):
            y = 46+n*56
            page.insert_text((38,y),line,fontsize=23,fontname='china-s')
            if n:
                page.insert_text((255,y),'.'*26,fontsize=20)
                page.insert_text((432,y),['','12','32','81'][n],fontsize=22)
        png = render.page_png(page,1050)
    with render.pdf.open() as pdf:
        page = pdf.new_page(width=520,height=320)
        page.insert_image(page.rect,stream=png)
        assert not page.get_text()
        return pdf.tobytes()


def report(folder,ocr):
    src,root = folder/'input',folder/'workspace'
    src.mkdir()
    pages = 300
    with render.pdf.open() as pdf:
        for _ in range(pages):
            pdf.new_page()
        pdf.set_toc([[1 if i%10==1 else 2,f'章节 {i:03}',i] for i in range(1,pages+1)])
        package(src,[None]*pages,{'PDFs/base.pdf':pdf.tobytes()},
                templates={i+1:i for i in range(pages)})
    tree(src,[('fixture','课程','模拟教材')])
    invoke(root,'policy','priority')
    invoke(root,'trial','setup',str(src))
    invoke(root,'trial','search')
    args = ['trial','outline','fixture','章节 265']
    with patch.object(render.pdf.Page,'get_text',side_effect=AssertionError('unexpected extraction')):
        first,size,ms = invoke(root,*args)
        assert first['matches'][0]['page']==265
        with patch.object(render,'open_background',side_effect=AssertionError('PDF reopened')):
            hot,_,reuse_ms = invoke(root,*args)
            assert hot['reused']
    assert not list(root.rglob('*.pdf')) and not list(root.rglob('*.png'))
    result = dict(entries=first['entries'],bytes=size,first_ms=ms,reuse_ms=reuse_ms,
                  cache_bytes=policy.usage(root)['by_directory']['outline-cache'])
    if ocr:
        package(src,[None],{'PDFs/base.pdf':scanned_contents()},templates={1:0})
        assert invoke(root,*args[:3])[0]['state']=='no_text'
        data,_,ocr_ms = invoke(root,*args[:3],'--front','1','--ocr')
        found = [(r['section'].replace(' ',''),r['printed']) for r in data['matches']]
        expected = [('第一章传输层',12),('第二章网络层',32),('第三章流量控制',81)]
        result.update(ocr_ms=ocr_ms,ocr_matches=sum(item in found for item in expected),samples=3)
    return result


if __name__=='__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--ocr',action='store_true',help='仅对一页合成扫描目录运行本地 Vision')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        print(json.dumps(report(Path(tmp).resolve(),args.ocr),indent=2))
