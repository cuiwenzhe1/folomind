"""Generated multi-source files and trial notes, no personal folders."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from benchmark_search import invoke, tree
from freenotes_reader import contents_ocr, file_store, policy, text_index
from image_fixtures import image
from test_dates import TODAY
from test_navigation import book_pdf
from test_platform import redirected_link
from test_retrieval import mixed, textbook


class LibraryTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.root = base/'dev'
        self.a,self.b = base/'教材',base/'课堂 资料'
        self.a.mkdir()
        self.b.mkdir()
        self.pdf = self.a/'讲义.pdf'
        self.pdf.write_bytes(textbook(['TCP 滑动窗口',None,'例题']))
        self.pic = self.b/'图.png'
        self.pic.write_bytes(image((20,50,70)))

    def lib(self,*args):
        return invoke(self.root,'library',*map(str,args))[0]

    def add(self):
        self.assertEqual(self.lib('add','书',self.a,'--mode','priority')['state'],'added')
        self.assertEqual(self.lib('add','图',self.b)['mode'],'demand')

    def test_policies_no_implicit_read_or_discovery(self):
        self.add()
        with patch.object(file_store,'content_digest',side_effect=AssertionError('opened')):
            self.assertEqual(self.lib('refresh','图')['added'],1)
            self.assertEqual(self.lib('search','图')['matches'][0]['source'],'title')
        self.assertEqual(self.lib('refresh','书')['indexed'],1)
        with patch.object(file_store,'content_digest',side_effect=AssertionError('rehash')), \
             patch.object(text_index,'extract',side_effect=AssertionError('reparse')):
            self.assertEqual(self.lib('refresh','书')['unchanged'],1)
            with patch.object(os,'scandir',side_effect=AssertionError('scan')):
                found=self.lib('search','tCp 窗口')['matches'][0]
            self.assertEqual((found['collection'],found['page'],found['source']),('书',1,'pdf_text'))
        self.lib('mode','书','off')
        self.assertFalse(self.lib('search','TCP')['count'])
        self.assertEqual(self.lib('refresh','书')['state'],'disabled')
        self.assertFalse((self.root/'trial.json').exists())

    def test_move_change_delete_offline_and_version(self):
        self.add()
        self.lib('refresh','书')
        hit=self.lib('search','TCP')['matches'][0]
        self.assertEqual(self.lib('locate','书',hit['file'],'--expect-version',hit['version'])['path'],str(self.pdf))
        other=self.a/'新版.pdf'
        self.pdf.rename(other)
        self.assertFalse(self.lib('search','TCP')['count'])
        with patch.object(text_index,'extract',side_effect=AssertionError('reparsed')):
            self.assertEqual(self.lib('refresh','书')['moved'],1)
        self.assertEqual(self.lib('search','TCP')['matches'][0]['file'],other.name)
        away=self.a.with_name('离线')
        self.a.rename(away)
        self.assertEqual(self.lib('refresh','书')['state'],'offline')
        self.assertFalse(self.lib('search','TCP')['count'])
        away.rename(self.a)
        self.assertEqual(self.lib('search','TCP')['count'],1)
        old=other.stat()
        other.write_bytes(textbook(['UDP']))
        os.utime(other,ns=(old.st_atime_ns,old.st_mtime_ns))
        self.assertEqual(self.lib('locate','书',other.name,'--expect-version',hit['version'])['state'],'changing')
        self.assertFalse(self.lib('search','TCP')['count'])
        self.assertEqual(self.lib('refresh','书')['changed'],1)
        self.assertEqual(self.lib('search','UDP')['count'],1)
        other.unlink()
        self.assertEqual(self.lib('refresh','书')['deleted'],1)
        self.assertFalse(self.lib('search','UDP')['count'])

    def test_content_sharing_and_explicit_cleanup(self):
        self.add()
        copy=self.b/'副本.pdf'
        copy.write_bytes(self.pdf.read_bytes())
        self.lib('refresh','书')
        self.lib('refresh','图')
        self.assertEqual(self.lib('search','TCP')['count'],1)
        with patch.object(text_index,'extract',side_effect=AssertionError('duplicate')):
            self.lib('index','图',copy.name)
        self.assertEqual(self.lib('search','TCP')['count'],2)
        report=self.lib('status')
        self.assertGreater(report['database_bytes'],0)
        self.assertGreater(report['matches'][0]['shared_bytes'],0)
        self.assertEqual(self.lib('clear','书')['exclusive_bytes'],0)
        self.assertEqual(self.lib('search','TCP')['count'],2)
        self.lib('clear','书','--apply')
        self.assertEqual(self.lib('search','TCP')['matches'][0]['collection'],'图')
        self.assertGreater(self.lib('remove','图')['exclusive_bytes'],0)
        self.lib('remove','图','--apply')
        self.assertEqual(self.lib('status')['count'],1)
        self.assertEqual(copy.read_bytes(),self.pdf.read_bytes())

    def test_explicit_ocr_combined_with_handwriting_and_text(self):
        self.add()
        self.lib('refresh','图')
        self.lib('refresh','书')
        src=self.a.parent/'笔记'
        src.mkdir()
        mixed(src)
        tree(src,[('fixture','课程/网络','个人笔记')])
        invoke(self.root,'policy','priority','--folder','课程')
        invoke(self.root,'trial','setup',str(src))
        invoke(self.root,'trial','search')
        invoke(self.root,'trial','index','fix','--all')
        with patch.object(contents_ocr,'recognize_png',return_value=[[.1,.2,.1,'TCP 窗口',.6]]) as engine:
            for repeat in (False,True):
                r=self.lib('ocr','图',self.pic.name,'--clip',0,.5,1,.5)
                self.assertEqual(r['reused'],repeat)
            rows=self.lib('search','TCP 窗口')['matches']
            self.assertEqual({a['collection'] for a in rows},{'书','图','notes'})
            self.assertEqual(next(i for i in rows if i['source']=='ocr')['region'],[.1,.85,.6,.05])
            self.assertEqual(engine.call_count,1)
        day=self.lib('search','--day',TODAY)
        self.assertTrue(day['matches'][0]['hit_pages'])
        self.assertEqual(day['matches'][0]['source'],'pen_date')
        self.assertEqual(self.lib('search','TCP','--source','图')['count'],1)

    def test_outline_budget_and_selected_pages(self):
        self.add()
        self.pdf.write_bytes(book_pdf())
        other=self.a/'大书.pdf'
        other.write_bytes(textbook(['x']*40+['远处']))
        self.lib('refresh','书')
        row=self.lib('search','传输协议')['matches'][0]
        self.assertEqual((row['source'],row['page']),('outline',1))
        self.assertEqual(self.lib('search','远处')['coverage']['unindexed_pages'],9)
        with patch.object(text_index,'extract',wraps=text_index.extract) as extract:
            self.lib('index','书',other.name,'--pages','41')
            self.assertEqual(extract.call_count,1)
        self.assertEqual(self.lib('search','远处')['matches'][0]['page'],41)

    def test_failing_inputs_cannot_starve_the_queue(self):
        self.add()
        for i in range(4):
            (self.a/f'{i}.pdf').write_bytes(b'broken')
        first=self.lib('refresh','书')
        self.assertEqual((first['errors'],first['deferred']),({'damaged':4},1))
        self.assertEqual(self.lib('refresh','书')['indexed'],1)
        self.assertEqual(self.lib('search','TCP')['count'],1)
        files=self.lib('list','书','--limit',2)
        self.assertEqual((files['state'],files['next_offset']),('snapshot',2))
        self.assertEqual(files['matches'][0]['state'],'damaged')

    def test_same_bytes_distinct_selection_and_pagination(self):
        self.add()
        copy=self.b/'第二份.pdf'
        copy.write_bytes(self.pdf.read_bytes())
        self.lib('refresh','图')
        self.lib('refresh','书')
        self.lib('index','图',copy.name,'--pages','3')
        self.assertEqual(self.lib('search','TCP','--source','图')['count'],0)
        a=self.lib('search','例题','--limit','1')
        b=self.lib('search','例题','--limit','1','--offset',a['next_offset'])
        self.assertEqual({a['matches'][0]['collection'],b['matches'][0]['collection']},{'书','图'})
        self.assertFalse(self.lib('search','例题','--source','图','--day',TODAY)['count'])
        with patch.object(text_index,'TEXT_VERSION',999):
            self.assertFalse(self.lib('search','例题')['count'])
            self.assertEqual(self.lib('refresh','书')['indexed'],1)
            self.assertEqual(self.lib('search','例题')['coverage']['stale'],1)

    def test_cached_ocr_and_budget_failure(self):
        from freenotes_reader import images,library_index
        self.add()
        with patch.object(library_index,'MAX_BYTES',10):
            self.assertEqual(self.lib('refresh','书')['deferred'],1)
        (self.a/'同图.png').write_bytes(self.pic.read_bytes())
        self.lib('refresh','图')
        self.lib('refresh','书')
        with patch.object(contents_ocr,'recognize_png',return_value=[[.1,.1,.1,'校验码',.3]]) as engine:
            self.lib('ocr','图',self.pic.name)
            with patch.object(images,'decode',side_effect=AssertionError('redecode')):
                self.assertTrue(self.lib('ocr','图',self.pic.name)['reused'])
            self.assertTrue(self.lib('ocr','书','同图.png')['reused'])
            self.assertEqual(engine.call_count,1)
        self.assertEqual(self.lib('search','校验码')['count'],2)
        self.assertGreater(self.lib('clear','图')['shared_bytes'],0)
        self.lib('clear','图','--apply')
        self.assertEqual(self.lib('search','校验码')['count'],1)
        self.lib('clear','书','--apply')
        self.assertEqual(self.lib('search','校验码')['count'],0)

    def test_cli_preserves_coverage_when_a_source_is_offline(self):
        self.add()
        self.lib('refresh','书')
        self.lib('refresh','图')
        self.b.rename(self.b.with_name('暂时离线'))
        r=self.lib('search','TCP')
        self.assertEqual(r['count'],1)
        self.assertEqual(r['gaps'],{'图':'offline'})
        self.assertNotIn('gaps',self.lib('search','TCP','--source','书'))
        self.assertEqual(self.lib('search','TCP','--source','错别字')['state'],'invalid')

    def test_lock_partial_scan_and_rollback(self):
        from freenotes_reader import reader, library_store
        self.add()
        self.lib('refresh','书')
        with reader.workspace(self.root/'library'):
            self.assertEqual(self.lib('remove','书','--apply')['state'],'busy')
        with patch.object(library_store,'MAX_ENTRIES',0):
            self.assertEqual(self.lib('refresh','书')['state'],'too_large')
        self.assertEqual(self.lib('search','TCP')['count'],1)
        self.lib('refresh','图')
        def changing(*args):
            self.pic.write_bytes(image((10,20,0)))
            return [[.1,.1,.1,'changed',.4]]
        with patch.object(contents_ocr,'recognize_png',side_effect=changing):
            self.assertEqual(self.lib('ocr','图',self.pic.name)['state'],'changing')
        self.assertFalse(self.lib('search','changed')['count'])
        self.lib('search','private-query-marker')
        self.assertNotIn(b'private-query-marker',(self.root/'library/catalog.sqlite3').read_bytes())

    def test_boundaries_and_cloud(self):
        self.add()
        with redirected_link(self.a/'out.pdf',self.pic), redirected_link(self.a/'alias',self.b):
            result = self.lib('refresh','书')
            self.assertEqual((result['added'],result['skipped_links']),(1,2))
            self.assertEqual(self.lib('list','书')['count'],1)
        (self.a/'foo.frnote').mkdir()
        (self.a/'foo.frnote'/'raw.pdf').write_bytes(self.pdf.read_bytes())
        original=policy.placeholder
        inode=self.pdf.stat().st_ino
        with patch.object(policy,'placeholder',side_effect=lambda st:st.st_ino==inode or original(st)), \
             patch.object(file_store,'content_digest',side_effect=AssertionError('cloud opened')):
            r=self.lib('refresh','书')
            self.assertEqual(r['cloud_only'],1)
            self.assertEqual(self.lib('index','书',self.pdf.name)['state'],'cloud_only')
        self.assertEqual(self.lib('add','重复',self.a)['state'],'invalid')
        self.assertEqual(self.lib('index','书','../图.png')['state'],'invalid')
        self.assertEqual(self.lib('add','内部',self.root)['state'],'invalid')
