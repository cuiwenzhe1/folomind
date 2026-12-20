"""Only synthetic packages. No Vision installation is needed for this suite."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from freenotes_reader import contents_ocr, policy, render
from benchmark_navigation import scanned_contents
from benchmark_search import invoke, tree
from image_fixtures import package, placement, image, manifest


class TargetedOCR(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name).resolve()
        self.src, self.root = base/'source',base/'work'
        self.src.mkdir()
        self.book,self.files = package(self.src,[
            placement()+placement('other','absent.png'), placement('copy',anchor='p2'),None,None],
            {'Objects/Images/red.png':image((128,32,16)), 'PDFs/base.pdf':scanned_contents(),
             'Images/scan.png':image((19,20,31))},templates={1:0,3:0,4:'scan.png'})
        tree(self.src,[('fixture','test','sample')])
        invoke(self.root,'policy','priority')
        self.cli('setup',str(self.src))
        self.cli('search')
        engine=patch.object(contents_ocr,'recognize_png',return_value=[[.1,.2,.1,'TCP 滑动窗口',.6]])
        self.recognize=engine.start()
        self.addCleanup(engine.stop)
        self.target=('ocr','fixture','--page','1','--image','red')

    def cli(self,*args):
        return invoke(self.root,'trial',*args)[0]

    def find(self,*args):
        return self.cli('search','--ocr','tcp 窗口',*args)

    def test_local_reuse_and_lookup(self):
        self.assertEqual(self.find()['state'],'unavailable')
        with patch.object(render,'open_background',side_effect=AssertionError('unrelated PDF')):
            first = self.cli(*self.target)
            self.assertEqual(first['state'],'ready')
            self.assertFalse(first['reused'])
            self.assertTrue(self.cli(*self.target)['reused'])
            self.assertTrue(self.cli('ocr','fixture','--page','2','--image','copy')['reused'])
        self.assertEqual(self.recognize.call_count,1)
        with patch.object(render,'Book',side_effect=AssertionError('search opened source')):
            hit=self.find('--folder','test','--limit','1')
            self.assertEqual(hit['count'],2)
            self.assertEqual(hit['next_offset'],1)
            result=hit['matches'][0]
            self.assertEqual(result['source'],'screenshot_ocr')
            self.assertEqual(result['object'],'red')
            self.assertEqual(result['region'],[.1,.7,.6,.1])
            self.assertEqual(len(result['page_clip']),4)
            self.assertEqual(self.find('--offset','1')['matches'][0]['page'],2)
        self.assertNotIn('窗口',(self.root/'trial-stats.json').read_text())
        self.assertFalse(list(self.root.rglob('*.png')))
        self.assertFalse(list(self.root.rglob('*.pdf')))

    def test_scan_clip_and_clear_offline(self):
        args=('ocr','fixture','--page','3','--scan','--clip','0','.5','1','.5')
        self.assertEqual(self.cli(*args)['state'],'ready')
        with patch.object(render,'open_background',side_effect=AssertionError('PDF reopened')):
            self.assertTrue(self.cli(*args)['reused'])
        result=self.find()['matches'][0]
        self.assertEqual(result['region'],[.1,.85,.6,.05])
        self.assertEqual(result['source'],'scan_ocr')
        self.assertEqual(self.cli('ocr','fixture','--page','4','--scan')['state'],'ready')
        self.src.rename(self.src.parent/'offline')
        self.assertEqual(self.find('--cached')['count'],2)
        self.assertEqual(self.cli('ocr','fixture','--clear')['state'],'cleared')
        self.assertEqual(self.find('--cached')['count'],0)

    def test_invalidation_and_rollback(self):
        self.cli(*self.target)
        with patch.object(contents_ocr,'engine_key',return_value='new'):
            self.assertEqual(self.find()['coverage'],{'stale':1})
            self.assertFalse(self.cli(*self.target)['reused'])
        member='Objects/Images/red.png'
        self.files[member]=image((4,88,99))
        (self.book/member).write_bytes(self.files[member])
        manifest(self.book,self.files)
        self.assertEqual(self.find()['count'],0)
        self.assertFalse(self.cli(*self.target)['reused'])
        self.recognize.side_effect=RuntimeError('unavailable')
        self.assertIn('warning',self.cli('ocr','fixture','--page','3','--scan'))
        self.assertEqual(self.find()['count'],1)
        self.assertEqual(self.cli(*self.target,'--expect-version','old','--retries','0')['state'],'changing')

    def test_no_placeholders_and_no_implicit_ocr(self):
        self.cli('search','--body','TCP')
        self.cli('search','--ocr','TCP')
        self.cli('index','fixture','--pages','3')
        self.cli('search','--recent','1')
        inode=(self.book/'Objects/Images/red.png').stat().st_ino
        with patch.object(policy,'placeholder',side_effect=lambda st:st.st_ino==inode):
            self.assertEqual(self.cli(*self.target)['state'],'cloud_only')
        self.assertIn('warning',self.cli(*self.target,'--clip','0','0','4','1'))
        self.recognize.assert_not_called()

    def test_failure_during_recognition_and_capacity(self):
        def mutate(_):
            (self.book/'Objects/Images/red.png').write_bytes(image((77,33,22)))
            return []
        self.recognize.side_effect=mutate
        self.assertEqual(self.cli(*self.target,'--retries','0')['state'],'changing')
        self.assertEqual(self.find('--cached')['count'],0)
        with patch.object(policy,'resources',return_value=dict(ocr_mib=0)):
            self.assertIn('容量',self.cli(*self.target)['warning'])


    def test_only_changed_targets_need_new_recognition(self):
        self.cli(*self.target)
        scan = ('ocr','fixture','--page','3','--scan')
        self.cli(*scan)
        member = 'Objects/Images/red.png'
        self.files[member]=image((1,2,3))
        (self.book/member).write_bytes(self.files[member])
        manifest(self.book,self.files)
        self.assertEqual(self.find()['coverage'],{'stale':2})
        with patch.object(render,'open_background',side_effect=AssertionError('unrelated PDF opened')):
            current = self.cli(*self.target)
            self.assertFalse(current['reused'])
            hits = self.find()
            self.assertEqual(hits['count'],2)
            self.assertEqual({hit['version'] for hit in hits['matches']},{current['version']})
        self.assertEqual(self.recognize.call_count,3)

    def test_missing_and_stale_assets_are_not_rebound(self):
        self.cli(*self.target)
        (self.book/'Objects/Images/red.png').unlink()
        self.files['metadata.dat']+=b'\x22\x01a'
        (self.book/'metadata.dat').write_bytes(self.files['metadata.dat'])
        manifest(self.book,self.files)
        self.assertEqual(self.cli('ocr','fixture','--page','3','--scan')['state'],'ready')
        self.assertEqual(self.find()['coverage'],{'missing':1,'indexed':1})

    def test_oversized_index_failure_preserves_previous_content(self):
        self.cli(*self.target)
        self.recognize.return_value=[[.1,.2,.1,'字'*240,.6]]*500
        with patch.object(policy,'resources',return_value=dict(ocr_mib=.125)):
            info=self.cli('ocr','fixture','--page','3','--scan')
            self.assertIn('容量',info['warning'])
        self.assertEqual(self.find()['count'],1)


    def test_shared_content_and_cleanup_after_skip(self):
        second = self.src/'second2.frnote'
        second.mkdir()
        files = {}
        for name,data in self.files.items():
            if name in ('document.dat','metadata.dat','layout.dat'):
                data=data.replace(b'fixture',b'second2')
            files[name]=data
        for name,data in files.items():
            dest=second/name
            dest.parent.mkdir(exist_ok=True,parents=True)
            dest.write_bytes(data)
        manifest(second,files)
        tree(self.src,[('fixture','test','sample'),('second2','test','copy')])
        self.cli('search')
        self.cli(*self.target)
        self.assertTrue(self.cli('ocr','second2',*self.target[2:])['reused'])
        self.assertEqual(self.find()['count'],2)
        invoke(self.root,'policy','skip','--id','fixture')
        self.assertEqual(self.cli('ocr','fixture','--clear')['removed'],1)
        self.assertEqual(self.find()['matches'][0]['id'],'second2')
        self.assertEqual(self.recognize.call_count,1)

