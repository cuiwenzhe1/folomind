"""Cross-machine comparison with the exact package fixtures, never a user profile."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from benchmark_files import benchmark
from benchmark_search import invoke
from freenotes_reader.wire import require

DAY = '2026-01-02'


def notes(folder, scratch):
    def call(*args):
        return invoke(scratch,*args)[0]
    call('policy','priority')
    call('trial','setup',str(folder))
    hit, = call('trial','search','--day',DAY)['matches']
    if hit.get('format')=='sketch':
        check = call('trial','sketch','fixture','--preflight')
        region = call('trial','sketch','fixture','--block','-1','0','--render','--day',DAY)
        require(Path(region['path']).is_file(),'missing block')
        return dict(blocks=check['blocks'], hits=len(hit['hit_blocks']),
                    visible=check['strokes'], matched=region['matched_strokes'])
    page = call('trial','inspect','fixture','--page','1')
    regions = call('trial','regions','fixture','1','--day',DAY)
    view = call('trial','page','fixture','1','--json','--mark-day',DAY,'--width','700')
    require(hit['hit_pages']==[1] and page['days']==['2026-01-01',DAY]
            and Path(view['path']).is_file(),'missing page')
    return dict(pages=page['pages'],visible=page['strokes'],matched=regions['hits'][DAY],
                undated=page['visible_undated'],regions=len(regions['regions']))


def measure(folder=None):
    with TemporaryDirectory(prefix='FoloMind Test ') as tmp:
        base = Path(tmp).resolve()
        result = {}
        if folder:
            result['notes'] = notes(folder/'notes',base/'pages')
            result['board'] = notes(folder/'board',base/'blocks')
            require(result['notes']==dict(pages=2,visible=5,matched=3,undated=1,regions=3),
                    'unexpected note metrics')
            require(result['board']==dict(blocks=3,hits=2,visible=2,matched=2),
                    'unexpected sketch metrics')
        with redirect_stdout(io.StringIO()) as output:
            benchmark(base,False,source=folder)
        data = json.loads(output.getvalue())
        result['retrieval'] = {k:data[k] for k in ('pages','queries','top5','selected_page_reads')}
        return result
