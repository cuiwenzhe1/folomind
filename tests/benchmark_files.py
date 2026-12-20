"""Fixed retrieval and optional local Vision benchmark on standalone files."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import statistics
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmark_ocr import print_sample
from benchmark_search import CASES, PAGES, invoke
from freenotes_reader import contents_ocr, render, text_index
from image_fixtures import image
from test_files import annotated_pdf
from test_retrieval import textbook


def generated(base):
    distractors = ['流量控制','TCP 与 UDP','DNS 服务','路由转发','确认报文','死锁预防',
                   'Cache 命中率','地址空间','同步与互斥','HTTP 报文','ARP 请求','信号量']
    lines = [distractors[i%len(distractors)] for i in range(PAGES)]
    for _,line,no in CASES:
        lines[no-1] = line
    lines[-1] = None
    (base/'textbook.pdf').write_bytes(textbook(lines))
    (base/'annotated.pdf').write_bytes(annotated_pdf())
    (base/'shot.png').write_bytes(print_sample())
    (base/'transparent.png').write_bytes(image((200,50,20,128),size=(160,100),split=True))
    (base/'rotated.jpg').write_bytes(image((150,50,20),'JPEG',(180,100),split=True,orientation=6))
    with render.pdf.open() as pdf:
        page=pdf.new_page(width=410,height=510)
        page.insert_image(render.pdf.Rect(0,140,410,260),filename=str(base/'shot.png'))
        assert not page.get_text()
        pdf.save(base/'scan.pdf')


def benchmark(base, vision, *, source=None):
    src,root=source or base/'src',base/'dev'
    if source is None:
        src.mkdir()
        generated(src)
    def call(op,name,*args):
        return invoke(root,'file',op,str(src/name),*args)
    def hashes():
        files = src.iterdir() if source is None else [src/'textbook.pdf']
        return {file:sha256(file.read_bytes()).digest() for file in files}
    before=hashes()
    times,sizes,hits=[],[],0
    with patch.object(text_index,'extract',wraps=text_index.extract) as extract:
        test,_,_=call('search','textbook.pdf','TCP','--pages','66-70')
        assert extract.call_count==5 and test['unsearched_pages']==PAGES-5
        for query,_,no in CASES:
            data,size,ms=call('search','textbook.pdf',query,'--pages',f'1-{PAGES}')
            hits+=int(no in {hit['page'] for hit in data['matches']})
            times.append(ms)
            sizes.append(size)
        assert extract.call_count==PAGES
    assert hits==len(CASES)
    assert not list(root.rglob('*.png')) and not list(root.rglob('*.pdf'))
    report=dict(pages=PAGES,queries=len(CASES),top5=hits,mean_bytes=round(statistics.mean(sizes)),
                median_ms=round(statistics.median(times),2),selected_page_reads=5,
                search_images=0,search_cache_bytes=sum(x.stat().st_size for x in root.rglob('*.sqlite3')))
    if vision:
        with patch.object(contents_ocr,'recognize_png',wraps=contents_ocr.recognize_png) as engine:
            for name,args in [('shot.png',()),('scan.pdf',('--page','1','--clip','0','.2','1','.4'))]:
                first,_,ms=call('ocr',name,*args)
                warm,_,repeat=call('ocr',name,*args)
                assert first['state']=='ready' and warm['reused']
                result,_,_=call('search',name,'TCP 窗口','--ocr')
                hit,=result['matches']
                assert hit['page']==1
                preview,_,_=call('page',name,'1','--clip',*map(str,hit['clip']),'--width','600')
                assert Path(preview['path']).is_file()
                report[name]=dict(first_ms=ms,repeat_ms=repeat,lines=first['count'])
            assert engine.call_count==2
            report.update(ocr_calls=engine.call_count)
    assert before==hashes()
    print(json.dumps(report,ensure_ascii=False))


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--ocr',action='store_true')
    with TemporaryDirectory() as tmp:
        benchmark(Path(tmp).resolve(),parser.parse_args().ocr)
