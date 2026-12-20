"""Offline checks. Never serialize exceptions, absolute paths or captured output."""
import argparse
from contextlib import redirect_stdout, redirect_stderr
import hashlib
from datetime import datetime, timezone
import importlib
import io
import json
import os
from pathlib import Path
import platform
import sys
import tempfile
import time
import unittest

from . import __version__, host, storage

PACKAGE = Path(__file__).resolve().parent
ROOT = PACKAGE.parents[1]
PORTABLE = PACKAGE.parent.name == 'app'
DIAGNOSTICS = ROOT/'diagnostics' if PORTABLE else ROOT
COMPONENTS = {'sqlite3':'sqlite_version', 'pymupdf':'VersionBind',
              'PIL':'__version__', 'reportlab':'Version', 'charset_normalizer':'__version__'}

# Explicit selection. Never discover code or source data in the working directory.
COVERAGE = [
    'test_platform.ContractTests',
    'test_release.Release',
    'test_onboarding.Onboarding',
    'test_study.StudyTests.test_body_dates_after_fetch',
    'test_dates.DateTests.test_recent_boundaries_multiple_dates_and_no_render',
    'test_dates.DateTests.test_only_changed_layer_reparsed_and_old_hits_removed',
    'test_dates.DateTests.test_offline_cache_and_lost_index',
    'test_reliability.Reliability.test_visibility_and_coverage_in_both_modes',
    'test_images.ImageTests.test_measured_bounds_placement_scale_rotation_translate_and_crop',
    'test_images.ImageTests.test_composition_order_alpha_reuse_pdf_and_ink',
    'test_images.ImageTests.test_invalid_image_keeps_last_good_original_and_pdf',
    'test_images.ImageTests.test_sync_lock_missing_page_offline_and_local_edit',
    'test_sketch.SketchTests.test_search_and_cache',
    'test_sketch.SketchTests.test_dates_independent_of_object_coverage',
    'test_sketch.SketchTests.test_unknown_wire_fields_are_located',
    'test_recovery.Recovery.test_first_link_then_state_write_failure',
    'test_recovery.Recovery.test_cache_png_after_save_failure',
    'test_recovery.Recovery.test_corrupt_index_can_be_quarantined_and_rebuilt',
    'test_recovery.Recovery.test_plain_page_does_not_recall',
    'test_recovery.Recovery.test_case_alias',
    'test_sketch.SketchTests.test_copy_variants_and_conflict_exclusion',
    'test_sketch.SketchTests.test_preflight_metadata_and_visibility',
    'test_sketch.SketchTests.test_region_decodes_only_intersecting_images_and_validates_map',
    'test_sketch.SketchTests.test_text_map_and_crop',
    'test_cross_source.CrossSourceTests',
    'test_study.ExerciseTests',
    'test_study.StudyTests.test_status_separates_history',
    'test_library.LibraryTests.test_move_change_delete_offline_and_version',
    'test_library.LibraryTests.test_lock_partial_scan_and_rollback',
    'test_files.FileReaderTests.test_version_and_path_identity',
    'test_files.FileReaderTests.test_reject_invalid_and_offline_sources',
]


def source_id():
    h = hashlib.sha256()
    for path in sorted(PACKAGE.iterdir()):
        if path.suffix in ('.py','.js') and not host.redirected(path):
            h.update(path.name.encode() + b'\0' + hashlib.sha256(path.read_bytes()).digest())
    return h.hexdigest()[:16]


def failure(exc):
    if isinstance(exc, (ImportError, ModuleNotFoundError)):
        return 'import'
    if isinstance(exc, PermissionError):
        return 'access'
    if isinstance(exc, OSError):
        return 'io'
    if isinstance(exc, AssertionError):
        return 'assertion'
    if isinstance(exc, ValueError):
        return 'invalid'
    return 'runtime'


class Results(unittest.TestResult):
    def __init__(self):
        super().__init__()
        self.issues = []

    def addSuccess(self,test):
        if hasattr(test,'axis_error_percent'):
            self.geometry = [round(n,4) for n in test.axis_error_percent]

    def record(self, test, err):
        self.issues.append([test.id().split(' ')[0], failure(err[1])])

    addFailure = addError = record

    def addSkip(self,test,reason):
        self.issues.append([test.id().split(' ')[0],'skipped'])

    def addSubTest(self, test, subtest, err):
        if err:
            self.record(test, err)


def self_test(report):
    from unittest.mock import patch
    if not __debug__:
        raise RuntimeError('需要启用断言')
    with patch.object(sys,'path',[str(DIAGNOSTICS/'tests'),str(DIAGNOSTICS/'examples'),*sys.path]), \
            patch.dict(os.environ,{'FREENOTES_SOURCE':''}):
        from smoke import CASES
        names = [*CASES,*COVERAGE]
        if host.WINDOWS:
            names.append('test_platform.WindowsTests')
        if sys.platform=='darwin':
            names.append('test_platform.MacTests')
        result = Results()
        unittest.TestLoader().loadTestsFromNames(names).run(result)
        report.update(checks=result.testsRun, failed=len(result.issues))
        if hasattr(result,'geometry'):
            report['axis_error_percent'] = result.geometry
        if result.issues:
            report['issues'] = result.issues[:10]
        with tempfile.TemporaryDirectory(prefix='拾页 Test ') as scratch:
            import first_read
            first_read.demo(Path(scratch).resolve())
            report['mixed_page'] = 'ok'
        from portable_cases import measure
        metrics = measure(ROOT/'samples' if PORTABLE else None)
        report.update(metrics)
        if PORTABLE:
            from .bundle import verify
            reference = json.loads((DIAGNOSTICS/'reference.json').read_bytes())
            report['reference_match'] = metrics==reference
            if not report['reference_match'] or verify(ROOT)['build']!=report['build']:
                raise ValueError('样本结果或清单有变化')
            report['samples_unchanged'] = True


def diagnose(run_tests):
    started = time.monotonic()
    arch = platform.machine().lower()
    data = dict(version=__version__, os=sys.platform,
                arch=arch if arch in ('amd64','x86_64','arm64','aarch64','x86') else 'other',
                checked=datetime.now(timezone.utc).isoformat(timespec='seconds'),
                python=platform.python_version(), portable=PORTABLE,
                dependencies={}, ocr='unavailable', status='failed')
    if host.WINDOWS:
        data['windows_build'] = sys.getwindowsversion().build
    stage = 'startup'
    try:
        data['source'] = source_id()
        if PORTABLE:
            from .bundle import verify
            stage = 'bundle'
            data.update(verify(ROOT))
        stage = 'dependencies'
        for name, attr in COMPONENTS.items():
            try:
                version = getattr(importlib.import_module(name),attr)
                data['dependencies'][name] = str(version)
            except Exception as exc:
                data.setdefault('unavailable',{})[name] = failure(exc)
        if data.get('unavailable'):
            return data
        from . import contents_ocr
        engine = contents_ocr.backend()
        data['cloud'] = 'local'
        if host.WINDOWS:
            from . import win_io
            if win_io.cloud_api():
                data['cloud'] = 'cfapi_unverified'
        elif sys.platform=='darwin':
            data['cloud'] = 'file_provider'
        if engine:
            data['ocr'] = engine.__name__.split('.')[-1]
            if data['ocr']=='rapid':
                try:
                    engine.engine()
                except Exception:
                    data['ocr'] = 'broken'
                    data['error'] = ['ocr','runtime_or_model']
                    return data
        if run_tests:
            stage = 'self_test'
            self_test(data)
        if not data.get('failed'):
            data['status'] = 'ok'
    except Exception as exc:
        data['error'] = [stage,failure(exc)]
    finally:
        data['elapsed_ms'] = round(1000*(time.monotonic()-started))
    return data


def main(argv):
    parser = argparse.ArgumentParser(prog='folomind doctor',description='离线环境检查，仅使用模拟数据')
    parser.add_argument('--self-test',action='store_true',help='验证读图、索引、检索和异常处理')
    parser.add_argument('--json',action='store_true',help='输出脱敏 JSON')
    parser.add_argument('--save',action='store_true',help='保存本机自检报告')
    args = parser.parse_args(argv)
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        report = diagnose(args.self_test)
    if args.save:
        try:
            folder = DIAGNOSTICS if PORTABLE else ROOT/'.local'
            if host.redirected(folder):
                raise ValueError()
            storage.atomic(folder/'report.json',json.dumps(report,indent=2).encode())
        except (OSError,ValueError):
            report.update(status='failed',save_error=True)
    ok = report['status']=='ok'
    if args.json:
        print(json.dumps(report,separators=(',',':')))
    else:
        print('FoloMind',__version__, '检查通过' if ok else '检查未完成或失败')
        if 'checks' in report:
            print('合成测试',report['checks'],'项，失败',report['failed'],'项')
        if 'retrieval' in report:
            r=report['retrieval']
            print(f"教材检索 Top 5 命中 {r['top5']}/{r['queries']}")
        print('OCR',report['ocr'],'云文件接口',report.get('cloud','unknown'))
        if report['ocr']=='unavailable':
            print('本地 OCR 未启用，截图和扫描页请核对原图。')
        if report.get('save_error'):
            print('报告无法保存，请解压到可写的本地目录。')
        if not ok:
            print(json.dumps(report,indent=2))
    return 0 if ok else 1
