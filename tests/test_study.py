"""Synthetic, offline regression of a partial two-chapter study session."""
from contextlib import contextmanager
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from benchmark_search import invoke, tree
from freenotes_reader import __version__, fetch, policy, reader, render
from image_fixtures import field, package
from test_dates import stroke
from test_retrieval import textbook

DAY = '2026-01-02'
PAGES = [*range(18,24),*range(212,218)]
SPEC = '18-23,212-217'
TOTAL = 1503050


def sample(src):
    layers = [None]*340
    for i,n in enumerate(PAGES):
        line = stroke(n,0)+(stroke(n,1) if not i else b'')
        size = TOTAL//12 + (i<TOTAL%12)
        pad = size-len(field(2,f'p{n}'.encode()))-len(line)-4
        layers[n-1] = line+field(9,b'x'*pad)
    folder,_ = package(src,layers,{'PDFs/base.pdf':textbook(['模拟页'])},templates={18:0})
    tree(src,[('fixture','课程','模拟教材')])
    return folder


class StudyTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.src,self.root = base/'书',base/'dev'
        self.src.mkdir()
        self.book = sample(self.src)
        self.call('policy','priority')
        self.call('trial','setup',str(self.src))
        self.opens = []

    def call(self,*args):
        return invoke(self.root,*args)[0]

    def query(self,*args):
        return self.call('trial','search','模拟教材','--day',DAY,*args)

    def batch(self,*args,spec=SPEC):
        return self.call('trial','fetch','fixture','--pages',spec,'--ink-only','--day',DAY,*args)

    @contextmanager
    def cloud(self,pages=PAGES,hook=None):
        ids = {(self.book/f'FNPages/p{n}.dat').stat().st_ino for n in pages}
        original = fetch.open_member
        @contextmanager
        def materialize(folder,name,size):
            self.opens.append(name)
            if hook:
                hook(len(self.opens))
            ids.discard((folder/name).stat().st_ino)
            with original(folder,name,size) as result:
                yield result
        with patch.object(policy,'placeholder',side_effect=lambda st:st.st_ino in ids), \
                patch.object(fetch,'open_member',side_effect=materialize):
            yield

    def test_body_dates_after_fetch(self):
        for batch in (True,False):
            with self.cloud([18]):
                self.query()
                self.call('trial','index','fixture','--pages','18')
                query = ('trial','search','模拟页','--body','--day',DAY)
                self.assertEqual(self.call(*query)['count'],0)
                version = self.batch('--dry-run',spec='18')['version']
                with patch.object(render,'open_background',side_effect=AssertionError('PDF')):
                    if batch:
                        self.batch('--expect-version',version,spec='18')
                    else:
                        self.call('trial','fetch','fixture','--page','18','--ink-only')
                    self.assertEqual(self.call(*query)['matches'][0]['page'],18)
                    self.assertEqual(self.call(*query,'--cached')['count'],1)

    def test_two_chapters_budget_and_recheck(self):
        def inputs():
            return [sha256(p.read_bytes()).digest() for p in sorted(self.src.rglob('*')) if p.is_file()]
        before = inputs()
        with self.cloud(), patch.object(render,'open_background',side_effect=AssertionError('PDF')):
            empty = self.query()
            self.assertEqual(empty['date_state'],'incomplete')
            self.assertEqual(empty['count'],0)
            gap, = empty['page_gaps']
            self.assertEqual((gap['pages'],gap['estimated_bytes']),(SPEC,TOTAL))
            self.assertEqual(self.query('--summary')['date_state'],'incomplete')
            plan = self.batch('--dry-run')
            self.assertEqual((plan['needed_files'],plan['needed_bytes']),(12,TOTAL))
            self.assertEqual(gap['version'],plan['version'])
            lock = ('--expect-version',plan['version'])
            self.assertEqual(self.batch(*lock,'--max-bytes',str(TOTAL-1))['state'],'budget_exceeded')
            self.assertEqual(self.batch('--expect-version','old')['state'],'changing')
            self.assertFalse(self.opens)
            got = self.batch(*lock,'--max-bytes',str(TOTAL))
            self.assertEqual((got['requested_bytes'],got['requested_files']),(TOTAL,12))
            self.assertEqual(got['recheck']['hit_pages_total'],12)
            self.assertEqual(got['recheck']['date_state'],'match')
            self.assertEqual(self.query('--cached','--details')['matches'][0]['hit_pages'],PAGES)
            self.assertEqual(self.batch(*lock)['requested_bytes'],0)
            self.assertEqual(len(set(self.opens)),12)
        self.assertEqual(before,inputs())
        self.assertEqual(self.call('trial','search','--day','2026-01-01')['hit_pages_total'],1)
        self.assertEqual(self.call('trial','search','--day','2025-12-01')['date_state'],'no_match')
        self.assertFalse(list(self.root.rglob('*.pdf')))

    def test_partial_failure_retry_only_remaining(self):
        def offline(n):
            if n==2:
                raise TimeoutError('offline')
        with self.cloud([18,19,212],offline):
            first = self.query()
            self.assertEqual(first['date_state'],'partial_match')
            lock = ('--expect-version',first['page_gaps'][0]['version'])
            failed = self.batch(*lock)
            self.assertEqual(failed['state'],'offline')
            self.assertEqual(failed['recheck']['hit_pages_total'],10)
            self.assertEqual(failed['retry_pages'],'19,212')
            ok = self.batch(*lock)
            self.assertEqual(ok['requested_files'],2)
            self.assertEqual(ok['recheck']['hit_pages_total'],12)

    def test_version_changes_during_read(self):
        def change(n):
            if n==1:
                file = self.book/'fileHash.dat'
                file.write_bytes(file.read_bytes()+b'bad')
        with self.cloud(hook=change):
            version = self.query()['page_gaps'][0]['version']
            result = self.batch('--expect-version',version)
            self.assertEqual(result['state'],'changing')
            self.assertNotIn('recheck',result)
            self.assertEqual(len(self.opens),1)

    def test_lock_invalid_selection_and_missing(self):
        with self.cloud():
            version = self.query()['page_gaps'][0]['version']
            with reader.workspace(self.root):
                self.assertEqual(self.batch('--dry-run')['state'],'busy')
            for spec in ('1-65','all','0','400','18-2'):
                self.assertEqual(self.batch('--dry-run',spec=spec)['state'],'invalid')
            self.assertEqual(self.batch()['state'],'invalid')
            (self.book/'FNPages/p19.dat').unlink()
            self.assertEqual(self.batch('--expect-version',version)['state'],'missing')
            self.assertFalse(self.opens)

    def test_demand_only_checks_selected_pages(self):
        self.call('policy','demand','--id','fixture')
        self.call('trial','search')
        with self.cloud():
            plan = self.batch('--dry-run',spec='18,18,19')
            self.assertEqual(plan['needed_files'],2)
            done = self.batch('--expect-version',plan['version'],spec='18,19')
            self.assertEqual(done['recheck']['scope'],'selection')
            self.assertEqual(done['recheck']['pages'],'18-19')
            self.assertEqual(len(self.opens),2)
            self.assertEqual(self.query()['date_state'],'incomplete')

    def test_missing_and_unknown_estimate(self):
        (self.book/'FNPages/p18.dat').unlink()
        with self.cloud([19]):
            (self.book/'FNPages/p19.dat').write_bytes(b'')
            result = self.query()
            self.assertEqual(result['partial_pages'],{'missing':1,'cloud_only':1})
            self.assertEqual(result['page_gaps'][0]['pages'],'19')
            self.assertIsNone(result['page_gaps'][0]['estimated_bytes'])
            self.assertFalse(self.opens)

    def test_one_selected_page_does_not_fetch_neighbors_or_clear_the_gap(self):
        with self.cloud():
            version = self.query()['page_gaps'][0]['version']
            selected = self.batch('--expect-version',version,spec='18')
            self.assertEqual(self.opens,['FNPages/p18.dat'])
            self.assertEqual(selected['recheck']['date_state'],'partial_match')
            self.assertEqual(selected['recheck']['pages'],'18')
            self.assertEqual(selected['recheck']['page_gaps'][0]['pages'],'19-23,212-217')
            self.assertEqual(self.call('library','search','--day',DAY)['date_state'],'partial_match')
            self.assertNotIn('page_gaps',self.query('--summary'))

    def test_status_separates_history(self):
        old = {'version':'1.4.1-dev.3','status':'旧任务'}
        reader.write(self.root/'status.json',old)
        result = self.call('trial','status','--brief')
        self.assertEqual(result['running_version'],__version__)
        self.assertEqual(result['last_task_version'],old['version'])
        self.assertEqual(reader.read(self.root/'status.json',{}),old)


def exercises(src):
    with render.pdf.open() as doc:
        def page(*lines):
            p = doc.new_page(width=300,height=400)
            for y,text in lines:
                p.insert_text((16,y),text,fontname='china-s',fontsize=11)
        page((25,'第三章 存储管理'),(312,'12. 一个进程有 8 个页面。'),(338,'每页大小为 4 KB。'))
        page((30,'求该进程的逻辑地址空间。'),(90,'13. 下一个问题'))
        page((30,'第4章 文件系统'),(64,'第12题 文件目录'))
        page()
        page((30,'第三章 参考答案与解析'),(65,'12、选项乙'),(92,'根据页面大小计算。'))
        page((30,'13. 正确答案为丙'))
        page((30,'第四章 答案解析'),(65,'12. 选项甲'))
        pdf = doc.tobytes()
    book,_ = package(src,[stroke(1,0,shift=(0,300))]+[None]*6,
                     {'PDFs/base.pdf':pdf},templates={i:i-1 for i in range(1,8)})
    tree(src,[('fixture','课程','模拟练习')])
    return book


class ExerciseTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        src = base/'笔记'
        src.mkdir()
        self.root = base/'dev'
        self.book = exercises(src)
        invoke(self.root,'policy','priority')
        invoke(self.root,'trial','setup',str(src))
        invoke(self.root,'trial','search')

    def find(self,*args,pages='1-7'):
        return invoke(self.root,'trial','exercise','fix','12','--pages',pages,*args)[0]

    def test_scope_no_solution_leaks_and_ambiguous_numbers(self):
        report = self.find()
        self.assertTrue(report['ambiguous'])
        self.assertEqual([r['page'] for r in report['matches']],[1,3])
        self.assertEqual(report['gaps'],{'no_text':'4'})
        for text in ('选项','乙','丙','逻辑地址空间','正确答案'):
            self.assertNotIn(text,json.dumps(report,ensure_ascii=False))
        row, = self.find('--chapter','3')['matches']
        self.assertEqual(row['continuation']['page'],2)
        self.assertEqual(row['chapter'],3)
        self.assertIn('clip',row)
        self.assertEqual(self.find('--answers')['count'],2)
        answer, = self.find('--chapter','3','--answers')['matches']
        self.assertEqual(answer['page'],5)
        self.assertIn('乙',answer['snippet'])

    def test_selected_only_and_no_inference_across_gaps(self):
        calls = []
        original = render.pdf.Page.get_text
        def record(page,*args,**kwargs):
            calls.append(page.number)
            return original(page,*args,**kwargs)
        with patch.object(render.pdf.Page,'get_text',record), \
                patch.object(render.images,'decode',side_effect=AssertionError('image')):
            result = self.find(pages='1,3')
            self.assertEqual(calls,[0,2])
            self.assertNotIn('continuation',result['matches'][0])
            self.assertEqual(self.find('--expect-version','old')['state'],'changing')
            self.assertEqual(calls,[0,2])
        self.assertEqual(self.find(pages='4')['state'],'incomplete')
        self.assertEqual(self.find('--chapter','3',pages='3')['state'],'no_match')
        self.assertNotIn('snippet',self.find('--limit','1')['matches'][0])
        self.assertEqual(self.find('--limit','1')['next_offset'],1)
        self.assertFalse(list(self.root.rglob('*.png')))

    def test_chapter_does_not_propagate_over_missing_page(self):
        from freenotes_reader import exercise
        from argparse import Namespace
        def page(n,text):
            return n,'base',n-1,[(text,(.2,.1,.7,.2),text)]
        rows = [page(1,'第三章'),page(3,'12.题干')]
        result,unknown = exercise.scan(rows,Namespace(number=12,chapter=3,answers=False))
        self.assertEqual((result,unknown),([],{3}))
        with reader.workspace(self.root):
            self.assertEqual(self.find()['state'],'busy')
            self.assertEqual(invoke(self.root,'trial','page','fixture','1','--json')[0]['state'],'busy')

    def test_optional_ink_evidence(self):
        found, = self.find('--chapter','3','--ink-day',DAY)['matches']
        self.assertEqual(found['nearby_ink'][0]['strokes'],1)
        self.assertEqual(found['nearby_ink'][0]['relation'],'below')
        prior, = self.find('--chapter','3','--ink-day','2026-01-01')['matches']
        self.assertNotIn('nearby_ink',prior)
        (self.book/'FNPages/p1.dat').unlink()
        missing, = self.find('--chapter','3','--ink-day',DAY)['matches']
        self.assertEqual(missing['ink_state'],'missing')
        self.assertNotIn('ink_state',self.find(pages='1')['matches'][0])

    def test_cloud_pdf_is_not_opened(self):
        ino = (self.book/'PDFs/base.pdf').stat().st_ino
        with patch.object(policy,'placeholder',side_effect=lambda st:st.st_ino==ino), \
                patch.object(render,'open_pdf_stream',side_effect=AssertionError('download')):
            self.assertEqual(self.find()['state'],'cloud_only')
