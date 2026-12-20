"""The diagnostic and the optional return archive must not collect user data."""
import io
import json
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from freenotes_reader import bundle, doctor


class DoctorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.diagnostics = self.root/'diagnostics'
        self.diagnostics.mkdir()
        self.sample = self.root/'samples/test.pdf'
        self.code = self.root/'app/freenotes_reader/test.py'
        files = {}
        for path in (self.sample,self.code):
            path.parent.mkdir(parents=True)
            path.write_bytes(b'fixture')
            files[path.relative_to(self.root).as_posix()] = bundle.digest(path)
        (self.diagnostics/'manifest.json').write_text(json.dumps(files))

    def test_integrity_edit_and_corruption(self):
        self.assertEqual(bundle.verify(self.root)['modified'],0)
        self.code.write_bytes(b'edited')
        self.assertEqual(bundle.verify(self.root)['modified'],1)
        self.sample.write_bytes(b'bad')
        with self.assertRaises(ValueError):
            bundle.verify(self.root)
        (self.diagnostics/'manifest.json').write_text('{"../test":"a"}')
        with self.assertRaises(ValueError):
            bundle.verify(self.root)

    def test_extra_note_is_rejected_before_diagnostic_read(self):
        private = self.root/'samples/unrelated.pdf'
        private.write_bytes(b'not a fixture')
        with self.assertRaises(ValueError):
            bundle.verify(self.root)

    def test_missing_dependency_does_not_leak_details(self):
        with patch.object(doctor.importlib,'import_module',side_effect=ImportError('PRIVATE/example')), \
                patch.object(doctor,'self_test') as run:
            report = doctor.diagnose(True)
            run.assert_not_called()
        self.assertEqual(report['status'],'failed')
        self.assertEqual(report['unavailable']['pymupdf'],'import')
        self.assertNotIn('PRIVATE',json.dumps(report))

    def test_failure_report_omits_prints_and_paths(self):
        def fail(data):
            print('secret')
            raise ValueError('/private/secret.txt')
        with patch.object(doctor,'self_test',side_effect=fail), \
                patch.object(doctor,'ROOT',self.root), patch('sys.stdout',new_callable=io.StringIO) as out:
            self.assertEqual(doctor.main(['--self-test','--save','--json']),1)
        data = json.loads(out.getvalue())
        self.assertEqual(data['error'],['self_test','invalid'])
        self.assertEqual(data,json.loads((self.root/'.local/report.json').read_bytes()))
        self.assertNotIn('secret',out.getvalue())
        self.assertNotIn(str(self.root),out.getvalue())

    def test_return_archive_contains_only_edited_code(self):
        command = self.diagnostics/'changes.py'
        command.write_bytes((doctor.ROOT/'packaging/windows/changes.py').read_bytes())
        (self.diagnostics/'report.json').write_text('private')
        (self.root/'state.json').write_text('private')
        self.code.write_bytes(b'new code')
        with patch('sys.stdout',io.StringIO()):
            runpy.run_path(str(command))
        path, = self.diagnostics.glob('*.zip')
        with ZipFile(path) as z:
            self.assertEqual(set(z.namelist()),{'baseline.json','app/freenotes_reader/test.py'})
            self.assertEqual(z.read('app/freenotes_reader/test.py'),b'new code')
