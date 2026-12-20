"""Fixed, generated retrieval corpus. Run with PYTHONPATH=src:tests."""
import argparse
import contextlib
import io
import json
import os
from pathlib import Path
import statistics
try:
    import resource
except ImportError:
    resource = None
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

from PIL import Image

from freenotes_reader import policy, reader
from image_fixtures import package
from test_dates import TODAY, stroke
from test_policy import tree

# Each row gives the query, a relevant source page, and the page number (1-based).
CASES = [
    ('控制','传输控制协议与流量控制',8),
    ('确认','累计确认与选择确认',19),
    ('dns','DNS 递归查询 DNS',27),
    ('转发','存储转发与分组转发',43),
    ('arp 地址','ARP 地址解析协议',57),
    ('tCp 窗口','TCP 窗口与拥塞避免',68),
    ('ＵＤＰ校验','UDP 校验和计算',83),
    ('HTTP 持久','HTTP 持久连接与管线化',98),
    ('地址映射','逻辑地址映射到物理地址',115),
    ('Cache 缺失','Cache 缺失与访问局部性',130),
    ('死锁','死锁检测和死锁解除',151),
    ('互斥 信号量','进程互斥与同步信号量',173),
]
PAGES = 180


def fixture(source):
    from test_retrieval import textbook
    distractors = ['流量控制','TCP 与 UDP','DNS 服务','路由转发','确认报文','死锁预防',
                   'Cache 命中率','地址空间','同步与互斥','HTTP 报文','ARP 请求','信号量']
    lines = [distractors[i%len(distractors)] for i in range(PAGES)]
    for _,line,no in CASES:
        lines[no-1] = line
    lines[-1] = None
    package(source,[stroke(i,i%9) for i in range(1,PAGES+1)],
            {'PDFs/base.pdf':textbook(lines)},templates={i+1:i for i in range(PAGES)})
    tree(source,[('fixture','课程/系统','综合练习')])


def invoke(root,*args):
    out = io.StringIO()
    start = time.perf_counter()
    with patch.object(reader,'ROOT',root),patch.object(reader,'today',return_value=TODAY), \
            patch.object(sys,'argv',['reader',*args]),contextlib.redirect_stdout(out):
        reader.main()
    return json.loads(out.getvalue()),len(out.getvalue().encode()),round((time.perf_counter()-start)*1000,2)


def baseline(root,source):
    invoke(root,'policy','priority','--folder','课程')
    invoke(root,'trial','setup',str(source))
    result,_,_ = invoke(root,'trial','sync','--now','--brief')
    assert result['available']==1
    result,size,ms = invoke(root,'list')
    assert len(result['matches'][0]['details'])==PAGES
    hits = 0
    for query,_,no in CASES:
        result,_,_ = invoke(root,'trial','search',query)
        hits += any(no in note.get('hit_pages',[]) for note in result['matches'])
    return dict(version=reader.VERSION,list_bytes=size,list_ms=ms,top5=hits,pages=PAGES)


def compare(folder,source,old):
    from freenotes_reader import text_index
    root = folder/'dev'
    invoke(root,'policy','priority','--folder','课程')
    invoke(root,'trial','setup',str(source))
    date_counts = {}
    started = time.perf_counter()
    for n in (1,3,7):
        result,_,_ = invoke(root,'trial','search','--recent',str(n),'--details')
        if n == 1:
            date_ms = round((time.perf_counter()-started)*1000,2)
        actual = result['matches'][0]['hit_pages']
        assert actual == [i for i in range(1,PAGES+1) if i%9<n]
        date_counts[n] = len(actual)
    before = policy.usage(root)['bytes']
    indexed,_,first_ms = invoke(root,'trial','index','fixture','--all')
    warm,_,warm_ms = invoke(root,'trial','index','fixture','--all')
    assert warm['reused']==PAGES and warm['extracted']==0
    hits,sizes,times = 0,[],[]
    for query,_,no in CASES:
        result,size,ms = invoke(root,'trial','search','--body',query)
        hits += no in [hit['page'] for hit in result['matches']]
        sizes.append(size)
        times.append(ms)
    assert not list(root.rglob('*.png')) and not list(root.rglob('*.pdf'))
    report = dict(version=reader.VERSION,baseline=old,pages=PAGES,coverage=indexed['coverage'],
                  queries=len(CASES),top5=hits,dates=date_counts,images_in_queries=0,
                  index_bytes=(root/text_index.NAME).stat().st_size,
                  workspace_growth=policy.usage(root)['bytes']-before,
                  first_index_ms=first_ms,reuse_ms=warm_ms,
                  query_median_ms=round(statistics.median(times),2),
                  mean_bytes=round(statistics.mean(sizes)),max_bytes=max(sizes),
                  reduction_percent=round(100*(1-statistics.mean(sizes)/old['list_bytes']),2))
    regions,_,_ = invoke(root,'trial','regions','fixture','27','--recent','1')
    for label,options in [('preview',['--width','700']),
                          ('crop',['--width','1200','--clip',*map(str,regions['regions'][0]['clip'])])]:
        result,_,ms = invoke(root,'trial','page','fixture','27','--json',*options)
        png = Path(result['path'])
        with Image.open(png) as pic:
            report[label] = dict(ms=ms,bytes=png.stat().st_size,pixels=pic.size)
            pic.verify()
    report.update(strokes=PAGES, first_dates_ms=date_ms,
                  peak_rss_bytes=None if resource is None else resource.getrusage(resource.RUSAGE_SELF).ru_maxrss *
                  (1 if sys.platform=='darwin' else 1024))
    print(json.dumps(report,ensure_ascii=False,indent=2))
    assert hits/len(CASES)>=.9 and report['reduction_percent']>=90


if __name__=='__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--baseline-src',type=Path,help='Optional trusted previous checkout src directory')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp).resolve()
        source = folder/'input'
        source.mkdir()
        fixture(source)
        if args.baseline_src:
            # Import only the previous implementation in the comparison process.
            script = """from benchmark_search import baseline,Path,json,sys
print(json.dumps(baseline(Path(sys.argv[1]),Path(sys.argv[2]))))"""
            paths = (args.baseline_src.resolve(), Path(__file__).resolve().parent)
            raw = subprocess.check_output([sys.executable,'-sB','-c',script,str(folder/'old'),str(source)],
                env={**os.environ,'PYTHONPATH':os.pathsep.join(map(str,paths))})
            old = json.loads(raw)
        else:
            old = baseline(folder/'old',source)
        compare(folder,source,old)
