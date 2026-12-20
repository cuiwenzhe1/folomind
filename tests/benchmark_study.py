"""Replay the old and batched study paths on isolated synthetic notebooks."""
import json
from pathlib import Path
import sys

from benchmark_search import invoke
from freenotes_reader import __version__
from test_study import DAY, SPEC, TOTAL, StudyTests, ExerciseTests


def measure(case,legacy):
    count = size = images = 0
    elapsed = 0
    def call(*args):
        nonlocal count,size,elapsed,images
        data,n,ms = invoke(case.root,'trial',*args)
        count += 1
        size += n
        elapsed += ms
        if args[0]=='page':
            assert Path(data['path']).is_file()
            images += 1
        return data
    if isinstance(case,StudyTests):
        with case.cloud():
            query = ('search','模拟教材','--day',DAY)
            first = call(*query)
            assert not first['count'] and first['partial_pages']==dict(cloud_only=12)
            if legacy:
                note, = call('search','模拟教材','--details')['matches']
                requests = [('fetch',note['id'],'--page',str(p),'--ink-only')
                            for p,reason in note['date_issues'] if reason=='cloud_only']
                plans = [call(*args,'--dry-run') for args in requests]
                assert sum(p['needed_bytes'] for p in plans)==TOTAL
                results = [call(*args,'--expect-version',plan['version'])
                           for args,plan in zip(requests,plans)]
                assert sum(row['requested_bytes'] for row in results)==TOTAL
                check = call(*query)
            else:
                gap, = first['page_gaps']
                assert gap['pages']==SPEC
                args = ('fetch',gap['id'],'--pages',gap['pages'],'--ink-only','--day',DAY,
                        '--expect-version',gap['version'])
                plan = call(*args,'--dry-run')
                got = call(*args,'--max-bytes',str(plan['needed_bytes']))
                assert got['requested_bytes']==TOTAL
                check = got['recheck']
            assert check['hit_pages_total']==12 and len(set(case.opens))==12
    else:
        def preview(no,*opts):
            call('page','fixture',str(no),'--width','600','--json',*opts)
        if legacy:
            for no in range(3,8):
                preview(no)
        else:
            result = call('exercise','fixture','12','--chapter','3','--pages','3-7','--answers')
            hit, = result['matches']
            assert hit['page']==5 and result['gaps']=={'no_text':'4'}
            preview(hit['page'],'--expect-version',result['version'],'--clip',*map(str,hit['clip']))
    return dict(calls=count,json_bytes=size,images=images,elapsed_ms=round(elapsed,2))


def run(cls,legacy):
    case = cls()
    case.setUp()
    try:
        return measure(case,legacy)
    finally:
        case.doCleanups()


if __name__=='__main__':
    legacy = '--legacy' in sys.argv
    print(json.dumps(dict(version=__version__,legacy=legacy,ink=run(StudyTests,legacy),
                          solution=run(ExerciseTests,legacy))))
