"""Position and cache check for image-only and page-number-only synthetic PDFs."""
import json
from pathlib import Path
import sys

from test_final_reading import ReadingTests


def run(output=None):
    case = ReadingTests()
    hit = reused = 0
    try:
        case.setUp()
        for no,chapter,number,y in ((2,2,8,120),(4,3,16,575),(5,2,8,238)):
            args = ('exercise','fixture',str(number),'--chapter',str(chapter),'--pages',str(no),
                    '--ocr-pages',str(no),'--expect-version',case.version,'--answers')
            first = case.call(*args)
            if first.get('count')!=1:
                continue
            row, = first['matches']
            x,t,w,h = row['clip']
            if not (row['page']==no and row['source']=='scan_ocr' and x<.16 and x+w>.32
                    and t<y/680<t+h+.008 and h<.35):
                continue
            image = case.call('page','fixture',str(no),'--json','--width','510',
                              '--expect-version',case.version,'--clip',*map(str,row['clip']))
            if image['state']!='verified_local':
                continue
            hit += 1
            if output:
                Path(output,f'scan-{no}.png').write_bytes(Path(image['path']).read_bytes())
            second = case.call(*args)
            reused += int(second['ocr_reused']==1 and second['ocr_pixels']==0
                          and second['matches']==first['matches'])
    finally:
        case.doCleanups()
    return dict(hit=hit,reused=reused,targets=3)


if __name__=='__main__':
    result = run(*sys.argv[1:])
    print(json.dumps(result))
    raise SystemExit(0 if result['hit']==result['reused']==3 else 1)
