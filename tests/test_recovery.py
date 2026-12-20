"""Failure boundaries for a generated source and a disposable local workspace."""
from pathlib import Path
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from benchmark_search import invoke, tree
from freenotes_reader import reader, policy, demand, render, contents_ocr
from image_fixtures import package, manifest, field, number, image, placement
from test_retrieval import textbook
from test_reliability import sample


class Recovery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()/'work'
        self.src = self.root.parent/'input'
        self.src.mkdir()
        self.book,self.files = package(self.src,[sample(1,'partial')+placement()],
            {'PDFs/base.pdf':textbook(['TCP']), 'Objects/Images/red.png':image((40,50,60))},
            templates={1:0})
        tree(self.src,[('fixture','course','sample')])

    def sync(self):
        return reader.sync(self.root,self.src,immediate=True)

    def trial(self,*args):
        return invoke(self.root,'trial',*args)[0]

    def setup_notes(self):
        invoke(self.root,'policy','priority')
        self.trial('setup',str(self.src))
        self.trial('search')

    def change(self):
        self.files['PDFs/base.pdf'] = textbook(['changed'])
        (self.book/'PDFs/base.pdf').write_bytes(self.files['PDFs/base.pdf'])
        manifest(self.book,self.files)

    def target(self):
        path, = (self.root/'阅读副本').glob('*.pdf')
        return path

    def verify_recovery(self):
        expected = reader.checkfile(self.target())
        with patch.object(reader,'build',side_effect=AssertionError('repeated conversion')):
            result = self.sync()
        self.assertFalse(result['errors'])
        state = reader.read(self.root/'state.json',{})
        self.assertEqual(state['notes']['fixture']['sha256'],expected)
        self.assertEqual(self.sync()['unchanged'],1)

    def test_first_link_then_state_write_failure(self):
        with patch.object(reader,'write',side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                self.sync()
        self.verify_recovery()

    def interrupt(self):
        code = """
import os,sys
from pathlib import Path
from freenotes_reader import reader
original=reader.write
def stop(path,data):
    if path.name=='state.json' and 'fixture' in data['notes']:
        os._exit(71)
    original(path,data)
reader.write=stop
reader.sync(Path(sys.argv[1]),Path(sys.argv[2]),immediate=True)
"""
        env = dict(os.environ,PYTHONPATH=str(Path(reader.__file__).resolve().parents[1]))
        proc = subprocess.run([sys.executable,'-sB','-c',code,str(self.root),str(self.src)],
                              env=env,timeout=30)
        self.assertEqual(proc.returncode,71)

    def test_replace_then_process_exit(self):
        self.assertEqual(self.sync()['updated'],1)
        before = reader.checkfile(self.target())
        self.change()
        self.interrupt()
        self.assertNotEqual(reader.checkfile(self.target()),before)
        self.verify_recovery()
        self.assertEqual(reader.checkfile(self.root/'previous/fixture.pdf'),before)

    def test_interrupted_then_user_edit_is_preserved(self):
        self.interrupt()
        self.target().write_bytes(b'local edit')
        self.assertIn('fixture',self.sync()['errors'])
        self.assertEqual(self.target().read_bytes(),b'local edit')

    def test_failed_replace_retries_old_target(self):
        self.sync()
        self.change()
        original = reader.host.replace
        dest = self.target()
        def fail(src,target):
            if target==dest:
                raise PermissionError()
            return original(src,target)
        with patch.object(reader.host,'replace',side_effect=fail):
            self.assertIn('fixture',self.sync()['errors'])
        self.assertEqual(self.sync()['updated'],1)

    def test_corrupt_index_can_be_quarantined_and_rebuilt(self):
        self.setup_notes()
        with patch.object(contents_ocr,'recognize_png',return_value=[[.2,.3,.1,'TCP',.3]]):
            for kind,cmd,query in [('text',('index','fixture','--pages','1'),'--body'),
                                   ('ocr',('ocr','fixture','--page','1','--image','red'),'--ocr')]:
                with self.subTest(db=kind):
                    path = self.root/(kind+'.sqlite3')
                    data = b'invalid sqlite db'
                    path.write_bytes(data)
                    self.assertEqual(self.trial(*cmd)['state'],'corrupt_index')
                    for flags in ([],['--cached']):
                        self.assertEqual(self.trial('search',query,'TCP',*flags)['state'],'corrupt_index')
                    self.assertEqual(path.read_bytes(),data)
                    result = self.trial(cmd[0],'fixture','--clear')
                    self.assertTrue(result['quarantined'])
                    self.assertEqual((self.root/result['backup']).read_bytes(),data)
                    self.assertEqual(self.trial(*cmd)['state'],'ready')
                    self.assertEqual(self.trial('search',query,'TCP')['count'],1)

    def test_index_busy_never_quarantines(self):
        self.setup_notes()
        self.trial('index','fixture','--pages','1')
        with patch.object(sqlite3,'connect',side_effect=sqlite3.OperationalError('database is locked')):
            self.assertEqual(self.trial('index','fixture','--clear')['state'],'busy')
        self.assertEqual(self.trial('search','--body','TCP')['count'],1)

    def test_cache_png_after_save_failure(self):
        cache = demand.PageCache(self.root,1000000)
        key = 'a'*64
        data = image((1,2,3))
        with patch.object(cache,'save',side_effect=OSError('interrupted')):
            with self.assertRaises(OSError):
                cache.put(key,data,[],[])
        reopened = demand.PageCache(self.root,1000000)
        self.assertEqual(reopened.put(key,data,[],[])[0].read_bytes(),data)
        self.assertEqual(invoke(self.root,'storage')[0]['cleanup']['pages'],1)

    def test_unregistered_png_is_preserved(self):
        cache = demand.PageCache(self.root,1000000)
        path = cache.path('e'*64)
        path.parent.mkdir(parents=True)
        path.write_bytes(b'external')
        preview = invoke(self.root,'storage','--clear-pages')[0]['cleanup']
        self.assertEqual(preview['untracked'],1)
        self.assertEqual(path.read_bytes(),b'external')

    def test_identical_legacy_page_is_not_deleted(self):
        cache = demand.PageCache(self.root,1000000)
        key = 'b'*64
        path = cache.path(key)
        data = image((1,2,3))
        path.parent.mkdir(parents=True)
        path.write_bytes(data)
        self.assertEqual(cache.put(key,data,[],[])[0],path)
        with self.assertRaisesRegex(ValueError,'外部改动'):
            cache.put(key,image((4,5,6)),[],[])
        self.assertEqual(invoke(self.root,'storage','--clear-pages')[0]['cleanup']['untracked'],1)
        self.assertEqual(path.read_bytes(),data)

    def test_mixed_search_reports_broken_index(self):
        self.setup_notes()
        db = self.root/'text.sqlite3'
        db.write_bytes(b'corrupt')
        found = invoke(self.root,'library','search','TCP')[0]
        self.assertEqual(found['state'],'unavailable')
        self.assertEqual(found['notes']['index_errors'],{'body':'corrupt_index'})
        with reader.workspace(self.root):
            self.assertEqual(self.trial('index','fixture','--clear')['state'],'busy')
        self.assertEqual(db.read_bytes(),b'corrupt')

    def test_bad_fields_isolated(self):
        for ident in ['a','b']:
            folder = self.src/(ident+'.frnote')
            folder.mkdir()
            code = ident.encode()
            files = {k:field(1,code)+v[9:] if k=='layout.dat' else field(2,code)+v[9:]
                     for k,v in self.files.items() if k in ('layout.dat','document.dat')}
            files['metadata.dat'] = field(1,code)+number(3,1)
            for k,v in files.items():
                (folder/k).write_bytes(v)
            manifest(folder,files)
            if ident=='a':
                (folder/'fileHash.dat').write_bytes(field(1,number(1,1)))
        tree(self.src,[(i,'course',i) for i in ('fixture','a','b')])
        self.setup_notes()
        found = self.trial('search','--recent','1')
        self.assertEqual(found['count'],1)
        self.assertEqual(found['date_gaps']['unverified'],2)

    def test_case_alias(self):
        self.root.mkdir()
        alias = self.root.with_name('WORK')
        if not alias.exists():
            alias = self.root
        self.assertTrue(alias.samefile(self.root))
        self.assertEqual(invoke(self.root,'library','add','unsafe',str(alias))[0]['state'],'invalid')
        (self.root/'files').mkdir()
        (self.root/'files/x.pdf').write_bytes(self.files['PDFs/base.pdf'])
        self.assertEqual(invoke(self.root,'file','inspect',str(alias/'files/x.pdf'))[0]['state'],'invalid')
        with self.assertRaises(ValueError):
            reader.sync(self.root,alias,immediate=True)

    def test_plain_page_does_not_recall(self):
        self.setup_notes()
        inode = (self.book/'PDFs/base.pdf').stat().st_ino
        with patch.object(policy,'placeholder',side_effect=lambda st:st.st_ino==inode), \
                patch.object(render,'render_one',side_effect=AssertionError('reading cloud asset')):
            version = self.trial('inspect','fixture')['version']
            for flags in ([],['--mark-day','2026-01-02'],['--expect-version',version]):
                with self.assertRaises(policy.CloudOnly):
                    self.trial('page','fixture','1',*flags)
            self.assertEqual(self.trial('page','fixture','1','--json')['state'],'cloud_only')

    def test_manifest_and_eraser_limits(self):
        with patch.object(render,'MAX_MANIFEST_ENTRIES',1), self.assertRaisesRegex(ValueError,'清单条目'):
            render.Book(self.book)
        points = [(0,0,1),(20,0,1)]
        cuts = [[(5,0,2)],[(15,0,2)]]
        with self.assertRaisesRegex(ValueError,'端点'):
            render.surviving_runs(points,cuts,limit=5)
        self.assertEqual(len(render.surviving_runs(points,cuts,limit=6)),3)
