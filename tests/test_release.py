"""Portable validation of Windows provider boundaries and optional offline OCR."""
from contextlib import contextmanager
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch, Mock
from types import SimpleNamespace

from freenotes_reader import fetch, host, rapid, contents_ocr


class Release(unittest.TestCase):
    def test_cloud_tags(self):
        for tag in (0,0xA0000003,0xA000000C,0x9000001B,0xB000001A):
            item = SimpleNamespace(st_file_attributes=0x400,st_reparse_tag=tag)
            self.assertTrue(host.redirect_stat(item))
        for variant in range(16):
            tag = 0x9000001A | (variant<<12)
            item = SimpleNamespace(st_file_attributes=0x1400,st_reparse_tag=tag,st_mode=stat.S_IFREG)
            self.assertTrue(host.cloud_file(item))
            self.assertFalse(host.redirect_stat(item))
            self.assertTrue(host.placeholder(item))
            with patch.object(host,'WINDOWS',True):
                fetch.local_windows_path(item)
                item.st_mode = stat.S_IFDIR
                with self.assertRaises(host.CloudOnly):
                    fetch.local_windows_path(item)

    def test_recall_requires_budget_and_explicit_request(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            path = root/'fileHash.dat'
            path.write_bytes(b'abc')
            api = Mock()
            @contextmanager
            def opened(*args):
                with path.open('rb') as f:
                    yield f,3
            with patch.object(host,'WINDOWS',True),patch('freenotes_reader.win_io',api,create=True), \
                    patch.object(host,'cloud_file',side_effect=lambda s:stat.S_ISREG(s.st_mode)), \
                    patch.object(fetch,'open_member',opened):
                req = fetch.Request(root,1,True)
                self.assertEqual(req.stage([path.name],'layout')['needed_bytes'],3)
                req.dry_run = False
                req.limit = 2
                self.assertEqual(req.stage([path.name],'layout')['state'],'budget_exceeded')
                api.hydrate.assert_not_called()
                req.limit = 3
                self.assertIsNone(req.stage([path.name],'layout'))
                api.hydrate.assert_called_once_with(path,3)
                self.assertEqual(req.requested,3)

    def test_rapid_coordinates_and_integrity(self):
        boxes = list(rapid.normalize([([[10,5],[60,5],[60,25],[10,25]],'TCP',.99)],100,50))
        self.assertEqual(boxes,[[.1,.5,.4,'TCP',.5]])
        with tempfile.TemporaryDirectory() as d:
            (Path(d)/rapid.MODELS['det'][0]).write_bytes(b'changed')
            with self.assertRaises(ValueError):
                rapid.models(Path(d))
        with patch.object(contents_ocr.sys,'platform','win32'),patch.object(rapid,'available',return_value=True), \
                patch.dict('os.environ',FOLOMIND_OCR='auto'):
            self.assertIs(contents_ocr.backend(),rapid)

    def test_windows_handle_validation_and_recall(self):
        # Load the actual adapter against simulated DLLs on non-Windows hosts.
        import ctypes as ct
        import importlib.util
        from contextlib import nullcontext
        from unittest.mock import MagicMock
        source = Path(host.__file__).with_name('win_io.py')
        spec = importlib.util.spec_from_file_location('freenotes_reader.probe_io',source)
        adapter = importlib.util.module_from_spec(spec)
        with patch.object(ct,'WinDLL',return_value=MagicMock(),create=True), \
                patch.dict('sys.modules',msvcrt=MagicMock()):
            spec.loader.exec_module(adapter)
        tag = 0x9000001a
        def query(handle,kind,ptr,length):
            self.assertEqual(kind,9)
            ptr._obj.attrs = 0x400
            ptr._obj.tag = tag
            return True
        status,recall = Mock(return_value=1),Mock(return_value=0)
        adapter.cloud_api = lambda: (status,recall)
        adapter.query = query
        adapter.cloud_handle = lambda path,size: nullcontext(42)
        self.assertFalse(adapter.probe('file',3))
        status.return_value = 0x31
        self.assertTrue(adapter.probe('file',3))
        recall.assert_not_called()
        status.side_effect = [0x31,1]
        adapter.hydrate('file',3)
        recall.assert_called_once_with(42,0,3,0,None)
        status.side_effect = None
        with self.assertRaises(host.CloudOnly):
            adapter.hydrate('file',3)
        status.return_value = 0xffffffff
        with self.assertRaises(ValueError):
            adapter.probe('file',3)
        tag = 0xa0000003
        with self.assertRaises(ValueError):
            adapter.hydrate('file',3)
        self.assertEqual(recall.call_count,2)
