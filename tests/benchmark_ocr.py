"""Local OCR end-to-end check. All originals are generated in memory."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from freenotes_reader import contents_ocr, render, ocr
from benchmark_search import invoke,tree
from image_fixtures import package,placement
from test_dates import stroke


def print_sample():
    with render.pdf.open() as original:
        page = original.new_page(width=410,height=120)
        page.insert_text((30,51),'TCP',fontsize=33)
        page.insert_text((132,51),'滑动窗口',fontname='china-s',fontsize=33)
        page.insert_text((30,98),'UDP',fontsize=31)
        page.insert_text((132,98),'传输层',fontname='china-s',fontsize=31)
        return render.page_png(page,1300)


def probes():
    # Two controlled stress cases. Neither is a natural handwriting corpus.
    with render.pdf.open() as original:
        hand = original.new_page(width=210,height=115)
        for pts in ([(31,20),(48,26),(63,59),(91,92)],[(52,36),(40,64),(18,95)],
                    [(115,26),(118,90)],[(115,30),(188,24),(181,88)],[(118,85),(182,82)]):
            hand.draw_polyline(pts,color=(.1,.13,.35),width=4,lineCap=1,lineJoin=1)
        han = ''.join(contents_ocr.recognize(hand)).replace(' ','')
        math = original.new_page(width=280,height=120)
        for x,s in ((20,'x'),(67,'+'),(110,'y'),(159,'='),(200,'z')):
            math.insert_text((x,78),s,fontsize=35)
            if s.isalpha():
                math.insert_text((x+19,58),'2',fontsize=20)
        formula = ''.join(contents_ocr.recognize(math)).replace(' ','')
        return dict(simulated_ink=han,ink_exact=han=='入口',formula=formula,
                    superscripts_exact=formula=='x²+y²=z²')


def run(folder):
    src,root = folder/'input',folder/'dev'
    src.mkdir()
    png = print_sample()
    with render.pdf.open() as pdf:
        for n in (1,2,3):
            page=pdf.new_page(width=410,height=510)
            if n==1:
                page.insert_text((30,76),'TCP',fontsize=32)
            if n==3:
                page.insert_image(render.pdf.Rect(0,140,410,260),stream=png)
                assert not page.get_text()
        raw=pdf.tobytes()
    shot=placement(key='slide',filename='slide.png',rect=(20,120,260,76),anchor='p2')
    package(src,[None,shot+stroke(2,0),None],{'Objects/Images/slide.png':png,
            'PDFs/base.pdf':raw},templates={1:0,2:1,3:2})
    tree(src,[('fixture','课程/网络','模拟识别')])
    invoke(root,'policy','priority')
    def trial(*args):
        return invoke(root,'trial',*args)
    trial('setup',str(src))
    trial('search')
    trial('index','fixture','--pages','1-3')
    assert [r['page'] for r in trial('search','--body','TCP')[0]['matches']]==[1]
    report={}
    targets=[('2','--image','slide'),('3','--scan','--clip','0','.2','1','.4')]
    with patch.object(contents_ocr,'recognize_png',wraps=contents_ocr.recognize_png) as bridge:
        for no,*args in targets:
            cmd=('ocr','fixture','--page',no,*args)
            result,_,ms=trial(*cmd)
            cached,_,warm=trial(*cmd)
            assert result['state']=='ready' and cached['reused'],result
            report[result['source']]=dict(lines=result['lines'],ms=ms,warm_ms=warm)
        hits,size,elapsed=trial('search','--ocr','TCP 窗口')
        assert hits['count']==2,hits
        report.update(matches=hits['count'],output_bytes=size,search_ms=elapsed,
                      engine_calls=bridge.call_count,db_bytes=(root/ocr.NAME).stat().st_size)
        assert bridge.call_count==2
        for hit in hits['matches']:
            path=trial('page','fixture',str(hit['page']),'--width','720','--json',
                       '--clip',*map(str,hit['page_clip']),'--expect-version',hit['version'])[0]['path']
            assert Path(path).is_file()
    report.update(probes())
    trial('ocr','fixture','--clear')
    assert trial('search','--ocr','TCP')[0]['count']==0
    return report


if __name__=='__main__':
    with TemporaryDirectory() as temp:
        print(json.dumps(run(Path(temp).resolve()),ensure_ascii=False,indent=2))
