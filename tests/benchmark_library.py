"""Generated cross-source benchmark. Optional Apple Vision runs only on a synthetic crop."""
import argparse
import hashlib
import json
from pathlib import Path
import statistics
import tempfile
from unittest.mock import patch

from benchmark_files import generated
from benchmark_search import CASES, invoke
from freenotes_reader import contents_ocr, text_index


def run(base, vision):
    dev = base/'dev'
    a,b = base/'课程',base/'题图'
    a.mkdir()
    b.mkdir()
    generated(a)
    (b/'习题.png').write_bytes((a/'shot.png').read_bytes())
    (b/'同版教材.pdf').write_bytes((a/'textbook.pdf').read_bytes())
    def inputs():
        return {p:hashlib.sha256(p.read_bytes()).digest() for f in (a,b) for p in f.iterdir()}
    def call(*args):
        return invoke(dev,'library',*args)[0]
    original = inputs()
    for folder in (a,b):
        call('add',folder.name,str(folder))
        call('refresh',folder.name)
    with patch.object(text_index,'extract',wraps=text_index.extract) as extract:
        for pages in ('1-90','91-180'):
            call('index','课程','textbook.pdf','--pages',pages)
        copy = call('index','题图','同版教材.pdf','--pages','66-70')
        assert copy['reused']==5 and extract.call_count==180
        for folder in (a,b):
            assert call('refresh',folder.name)['added']==0
        hits,sizes,times = 0,[],[]
        for query,_,target in CASES:
            r,size,ms = invoke(dev,'library','search',query)
            hits += any(i['collection']=='课程' and i['page']==target for i in r['matches'])
            sizes.append(size)
            times.append(ms)
        assert hits==len(CASES) and extract.call_count==180
    assert not list(dev.rglob('*.pdf')) and not list(dev.rglob('*.png'))
    report = dict(queries=len(CASES),top5=hits,mean_bytes=round(statistics.mean(sizes)),
                  median_ms=round(statistics.median(times),2),images=0,
                  database_bytes=call('status')['database_bytes'],shared_pages=copy['reused'])
    if vision:
        with patch.object(contents_ocr,'recognize_png',wraps=contents_ocr.recognize_png) as engine:
            for name,rel in (('题图','习题.png'),('课程','shot.png')):
                op = ('ocr',name,rel,'--clip','0','0','1','0.58')
                assert call(*op)['state']=='indexed'
                assert call(*op)['reused']
            rows = call('search','TCP 窗口')['matches']
            assert {hit['collection'] for hit in rows if hit['source']=='ocr'}=={'题图','课程'}
            assert engine.call_count==1
            report['vision_calls'] = engine.call_count
            hit = next(r for r in rows if r['source']=='ocr')
            locked = ('--expect-version',hit['version'])
            path = call('locate',hit['collection'],hit['file'],*locked)['path']
            preview = invoke(dev,'file','page',path,'1','--width','650',
                             '--clip',*map(str,hit['clip']),*locked)[0]
            assert Path(preview['path']).is_file()
    assert inputs()==original
    return report


if __name__=='__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--ocr',action='store_true')
    options = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        print(json.dumps(run(Path(tmp).resolve(),options.ocr)))
