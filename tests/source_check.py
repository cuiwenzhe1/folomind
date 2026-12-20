"""Local source acceptance. Run with .venv Python -IsB tests/source_check.py [--ocr]."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def run(*args):
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(('src','tests')), PYTHONUTF8='1',
               FREENOTES_SOURCE='', PYTHONOPTIMIZE='', PYTHONIOENCODING='utf-8')
    return subprocess.run([sys.executable,'-sB','-X','utf8',*args],cwd=ROOT,env=env,
                          capture_output=True,timeout=240,check=True)


def suite(*args):
    # Do not export raw unittest output, which may contain local paths.
    data = run(*args).stderr
    tests = re.search(rb'Ran (\d+) test',data)
    if not tests or not int(tests[1]):
        raise ValueError('empty test suite')
    count = int(tests[1])
    skip = re.search(rb'skipped=(\d+)',data)
    skipped = int(skip[1]) if skip else 0
    expected = ({b'macOS native',b'POSIX launcher, Windows has a separate test'} if os.name=='nt'
                else {b'Windows source launcher',b'Windows 11 native'})
    reasons = re.findall(rb"\.\.\. skipped '([^']+)'",data)
    if len(reasons)!=skipped or not set(reasons)<=expected:
        raise ValueError('unexpected skip')
    return dict(passed=count-skipped,skipped=skipped)


def numbers(data, *fields):
    return {k:data[k] for k in fields if type(data[k]) in (int,bool)}


def report(ocr):
    checks = {}
    def doctor():
        data = json.loads(run('-m','freenotes_reader','doctor','--self-test','--json').stdout)
        return {k:data[k] for k in ('version','source','os','arch','python','checks','failed',
                                     'axis_error_percent','retrieval','ocr','cloud')}
    def benchmark(name,*args):
        return json.loads(run('tests/benchmark_'+name+'.py',*args).stdout)
    def cross():
        return numbers(benchmark('cross_source'),'targets_top5','dated_top5','unchanged')
    def study():
        data = benchmark('study')
        return {key:numbers(data[key],'calls','images','json_bytes') for key in ('ink','solution')}

    tasks = dict(doctor=doctor, smoke=lambda:suite('tests/smoke.py'),
                 regression=lambda:suite('-m','unittest','discover','-s','tests','-v'),
                 pdf=lambda:numbers(benchmark('extended'),'top5','total'),
                 cross=cross,study=study)
    if ocr:
        tasks.update(scans=lambda:benchmark('scans'),printed=lambda:numbers(benchmark('print'),'hit','targets'),
                     regions=lambda:numbers(benchmark('ocr'),'matches','engine_calls'),
                     outline=lambda:numbers(benchmark('navigation','--ocr'),'ocr_matches','samples'))
    for key,function in tasks.items():
        try:
            checks[key] = function()
        except (OSError,subprocess.SubprocessError,ValueError,KeyError,TypeError) as exc:
            checks[key] = dict(error=type(exc).__name__)
    return checks


def passed(checks,ocr):
    if any(not data or 'error' in data for data in checks.values()):
        return False
    doctor = checks['doctor']
    return (doctor['failed']==0 and doctor['retrieval']['top5']==12
            and max(doctor['axis_error_percent'])<=.5
            and checks['smoke']['passed']==10
            and checks['pdf']['top5']>=11 and checks['cross']==dict(targets_top5=36,dated_top5=12,unchanged=True)
            and checks['study']['ink']['calls']<=3 and checks['study']['solution']['images']<=1
            and (not ocr or (checks['scans']['hit']==checks['scans']['reused']==3 and checks['printed']['hit']>=11 and checks['regions']['matches']==2
                             and checks['outline']['ocr_matches']==3)))


if __name__=='__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--ocr',action='store_true',help='Run printed OCR on generated fixtures too')
    args = parser.parse_args()
    checks = report(args.ocr)
    try:
        ok = passed(checks,args.ocr)
    except (KeyError,TypeError,ValueError):
        ok = False
    print(json.dumps(dict(automated='ok' if ok else 'failed',checks=checks),indent=2))
    raise SystemExit(0 if ok else 1)
