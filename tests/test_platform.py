"""Platform contract tests. Every target is a temporary synthetic file."""
from contextlib import contextmanager
import json
import subprocess
import sys
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from freenotes_reader import contents_ocr, evidence, file_store, host, policy, storage


@contextmanager
def redirected_link(link, target):
    """Use a real NTFS junction when Windows denies symlink creation."""
    try:
        link.symlink_to(target, target_is_directory=target.is_dir())
    except OSError as exc:
        if os.name != 'nt' or exc.winerror != 1314:
            raise
        import _winapi
        with tempfile.TemporaryDirectory() as tmp:
            folder = target if target.is_dir() else Path(tmp).resolve()
            if target.is_file():
                (folder/target.name).write_bytes(target.read_bytes())
            _winapi.CreateJunction(str(folder), str(link))
            try:
                assert link.is_junction() and host.redirected(link)
                yield
            finally:
                link.rmdir()
    else:
        try:
            yield
        finally:
            link.unlink()


class ContractTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='拾页 Test ')
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name).resolve()

    def test_cloud_bits_and_redirects(self):
        for bit in (0x1000, 0x40000, 0x400000):
            self.assertTrue(policy.placeholder(SimpleNamespace(st_file_attributes=bit)))
        self.assertTrue(policy.placeholder(SimpleNamespace(st_flags=0x40000000)))
        self.assertFalse(policy.placeholder(SimpleNamespace(st_file_attributes=0x20)))
        self.assertTrue(host.reparse(SimpleNamespace(st_file_attributes=0x400)))
        self.assertEqual(evidence.category(self.busy()), 'changing')

    @staticmethod
    def busy():
        error = PermissionError()
        error.winerror = 32
        return error

    def test_reject_windows_special_paths(self):
        for name in ('C:other','another:zone', 'x.', 'COM1.txt', 'nul', 'LPT2', '..', 'a ', 'x/y','a\\b',''):
            with self.subTest(name=name), self.assertRaises(ValueError):
                host.windows_part(name)
        host.windows_part('课后 1.pdf')

    def test_windows_preflight_cannot_request_cloud_files(self):
        from freenotes_reader import fetch
        req = fetch.Request(self.folder, 1, False)
        (self.folder/'fileHash.dat').write_bytes(b'sample')
        with patch.object(host,'WINDOWS',True), \
                patch.object(host,'placeholder',side_effect=[False,True]), \
                patch.object(fetch,'open_member',side_effect=AssertionError('cloud read')):
            with self.assertRaises(policy.CloudOnly):
                req.stage(['fileHash.dat'],'layout')
        self.assertEqual((req.files,req.requested),(0,0))

    def test_retry_only_transient_errors(self):
        with patch.object(os,'replace',side_effect=[self.busy(),self.busy(),None]) as call, \
                patch('time.sleep') as wait:
            host.replace('temp','dest')
            self.assertEqual((call.call_count,wait.call_count),(3,2))

    def test_metadata_fallback_without_memory_map(self):
        from freenotes_reader import render
        from benchmark_search import invoke
        from test_files import annotated_pdf
        path = self.folder/'样本.pdf'
        path.write_bytes(annotated_pdf())
        with patch.object(render.mmap,'mmap',side_effect=OSError):
            info = invoke(self.folder/'cache','file','inspect',str(path))[0]
        self.assertEqual(info['pages'],2)

    def test_unsupported_ocr_preserves_visual_access(self):
        from benchmark_search import invoke
        from image_fixtures import image
        pic = self.folder/'图片.png'
        pic.write_bytes(image((1,2,3)))
        def call(command,*args):
            return invoke(self.folder/'cache','file',command,str(pic),*args)[0]
        with patch.object(contents_ocr,'backend',return_value=None):
            self.assertFalse(call('inspect')['capabilities']['ocr'])
            self.assertEqual(call('ocr')['state'],'unsupported')
            self.assertTrue(Path(call('page','1')['path']).is_file())

    def test_failed_write_preserves_last_good(self):
        path = self.folder/'缓存 试验'
        storage.atomic(path,b'ok')
        with patch.object(os,'replace',side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                storage.atomic(path,b'new')
        self.assertEqual(path.read_bytes(),b'ok')
        self.assertEqual(list(self.folder.iterdir()),[path])

    def test_lock_reentry_and_release(self):
        path = self.folder/'poll.lock'
        with host.lock_file(path) as first, host.lock_file(path) as second:
            host.try_lock(first)
            with self.assertRaises(BlockingIOError):
                host.try_lock(second)
        with host.lock_file(path) as third:
            host.try_lock(third)

    def test_unsupported_ocr_no_subprocess(self):
        with patch.object(contents_ocr.rapid,'available',return_value=False), \
                patch.object(contents_ocr.sys,'platform','win32'), patch('subprocess.run') as run:
            self.assertIsNone(contents_ocr.backend())
            with self.assertRaises(NotImplementedError):
                contents_ocr.recognize_png(b'none')
            run.assert_not_called()

    def test_same_size_preserved_mtime_invalidates(self):
        path = self.folder/'试题.png'
        path.write_bytes(b'123')
        first = file_store.path_signature(path)
        import time
        time.sleep(.025)
        path.write_bytes(b'456')
        os.utime(path, ns=(first[3],first[3]))
        self.assertNotEqual(file_store.path_signature(path),first)


@unittest.skipUnless(os.name=='nt','Windows 11 native')
class WindowsTests(unittest.TestCase):
    def test_disguised_cloud_tag_and_budget(self):
        from freenotes_reader import fetch, win_io
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp).resolve()
            path = folder/'笔迹.dat'
            path.write_bytes(b'abc')
            original = path.lstat()
            masked = os.stat_result(original,dict(st_file_attributes=0x500020,st_reparse_tag=0))
            actual_stat = Path.lstat
            def stat_for(item):
                return masked if item==path else actual_stat(item)
            tag = win_io.AttributeTag(0x501620,0x9000401a)
            real_tag = win_io.attribute_tag
            def tag_for(handle):
                return real_tag(handle) if win_io.info(handle).attributes & 0x10 else tag
            with patch.object(Path,'lstat',stat_for), \
                    patch.object(win_io,'attribute_tag',side_effect=tag_for), \
                    patch.object(win_io,'cloud_api',return_value=(lambda *_:0x39,None)), \
                    patch.object(win_io,'hydrate',side_effect=AssertionError('implicit recall')):
                self.assertTrue(host.cloud_file(host.source_stat(path)))
                req = fetch.Request(folder,1,True)
                self.assertEqual(req.stage([path.name],'ink')['needed_bytes'],3)
                req.dry_run,req.limit = False,0
                self.assertEqual(req.stage([path.name],'ink')['state'],'budget_exceeded')
                self.assertEqual((req.files,req.requested),(0,0))
                with self.assertRaises(host.CloudOnly):
                    storage.read_member(folder,path.name,3)
                tag.tag = 0xa0000003
                with self.assertRaises(ValueError):
                    req.metadata(path.name)

    def test_placeholder_mode_restored_on_query_error(self):
        from freenotes_reader import win_io
        events = []
        def switch(mode):
            events.append(mode)
            return 1
        with patch.object(win_io,'placeholder_mode',return_value=switch), \
                patch.object(win_io,'query',side_effect=OSError):
            with self.assertRaises(OSError):
                win_io.attribute_tag(42)
        self.assertEqual(events,[2,1])

    def test_library_nested_windows_paths(self):
        from benchmark_search import invoke
        from test_files import annotated_pdf
        from image_fixtures import image
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            folder = base/'教材'/'第 1 周'
            folder.mkdir(parents=True)
            pdf = folder/'例题.pdf'
            pdf.write_bytes(annotated_pdf())
            (folder/'题图.png').write_bytes(image((1,2,3)))
            def call(*args):
                return invoke(base/'cache','library',*args)[0]
            call('add','书',str(folder.parent))
            self.assertEqual(call('refresh','书')['added'],2)
            rel = str(pdf.relative_to(folder.parent))
            result = call('index','书',rel,'--pages','1')
            self.assertEqual(result['state'],'indexed')
            self.assertEqual(result['file'],'第 1 周/例题.pdf')
            found = call('locate','书',rel,'--expect-version',result['version'])
            self.assertEqual(Path(found['path']),pdf)
            with patch.object(contents_ocr,'backend',return_value=None):
                self.assertEqual(call('ocr','书',r'第 1 周\题图.png')['state'],'unsupported')
            for bad in (r'..\例题.pdf',r'C:例题.pdf',r'\\server\file.pdf',
                        r'第 1 周\例题.pdf:extra',r'第 1 周\\例题.pdf',str(pdf)):
                with self.subTest(path=bad):
                    self.assertEqual(call('locate','书',bad)['state'],'invalid')

    def test_disconnected_trial_source_and_recovery(self):
        from freenotes_reader import trial, win_io
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            root, source = base/'cache',base/'笔记'
            (source/'fixture.frnote').mkdir(parents=True)
            trial.setup(root,source)
            away = base/'离线'
            source.rename(away)
            def probe():
                trial.source(root)
                return dict(state='local')
            result = evidence.run(probe,2)
            self.assertEqual((result['state'],result['attempts']),('offline',1))
            away.rename(source)
            self.assertEqual(probe()['state'],'local')
            with patch.object(trial,'configured',return_value=source), \
                    patch.object(win_io.kernel,'GetDriveTypeW',return_value=1):
                self.assertEqual(evidence.run(probe,0)['state'],'offline')

    def test_no_system_python_needed(self):
        from freenotes_reader import doctor
        if doctor.PORTABLE:
            self.assertTrue(sys.flags.isolated)
            self.assertEqual(Path(sys.executable).resolve(),doctor.ROOT/'runtime/python.exe')
            self.assertEqual(sys.version_info[:2],(3,14))
            env = dict(os.environ,PATH='',PYTHONHOME='invalid',PYTHONPATH='invalid')
            shell = str(Path(os.environ['SystemRoot'])/'System32/cmd.exe')
            output = subprocess.run([shell,'/d','/c','folomind.cmd','doctor','--json'],
                                    cwd=doctor.ROOT,env=env,capture_output=True,check=True,timeout=60)
            self.assertEqual(json.loads(output.stdout)['status'],'ok')
        self.assertGreater(host.memory_bytes(),0)
        self.assertEqual(sys.maxsize,2**63-1)
        self.assertNotIn('fcntl',sys.modules)

    def test_open_handles_and_special_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            path = base/'中文 数据'
            path.write_bytes(b'123')
            with storage.open_member(base,path.name,10) as (stream,size):
                self.assertEqual(stream.read(),b'123')
                self.assertEqual(file_store.path_signature(path),
                                 file_store.signature(os.fstat(stream.fileno()),fd=stream.fileno()))
            for name in ('NUL','C:relative','中文 数据:stream'):
                with self.assertRaises(ValueError):
                    storage.read_member(base,name,10)

    def test_replace_while_open_preserves_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp).resolve()
            target = folder/'原件'
            target.write_bytes(b'ok')
            with storage.open_member(folder,target.name,10) as (stream,_):
                with self.assertRaises(PermissionError):
                    storage.atomic(target,b'new')
                self.assertEqual(stream.read(),b'ok')
            storage.atomic(target,b'new')
            self.assertEqual(target.read_bytes(),b'new')

    def test_junction_is_not_followed(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            (base/'other').mkdir()
            (base/'other'/'input.pdf').write_bytes(b'outside')
            subprocess.run([str(Path(os.environ['SystemRoot'])/'System32/cmd.exe'),
                            '/d','/c','mklink','/J','link','other'],cwd=base,
                           capture_output=True,check=True)
            try:
                with self.assertRaises(ValueError):
                    storage.read_member(base,'link/input.pdf',100)
            finally:
                (base/'link').rmdir()


@unittest.skipUnless(os.sys.platform=='darwin','macOS native')
class MacTests(unittest.TestCase):
    def test_macos_adapter(self):
        self.assertTrue(policy.placeholder(SimpleNamespace(st_flags=0x40000000)))
        self.assertEqual(contents_ocr.backend() is not None,Path('/usr/bin/osascript').is_file())
