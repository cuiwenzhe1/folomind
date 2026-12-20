"""Textbook navigation, page changes and targeted placeholder reads on generated inputs."""
from contextlib import closing, contextmanager
import sqlite3
import unittest
from unittest.mock import patch

from freenotes_reader import dates, fetch, outline, policy, reader, render
from image_fixtures import field, image, manifest, package, placement
import test_dates as fixture
import test_retrieval as retrieval
from test_platform import redirected_link
from test_policy import tree


def book_pdf(heading='流量控制'):
    with render.pdf.open() as doc:
        for n in range(6):
            doc.new_page().insert_text((30,30),f'Only body {n+1}')
        doc.set_toc([[1,'传输协议',1],[2,'UDP',2],[2,'TCP',3],[3,heading,4],[3,'连接建立',5],
                     [1,'应用层',6],[1,'No destination',-1]])
        return doc.tobytes()


class Example(unittest.TestCase):
    cli = retrieval.RetrievalTests.cli
    run_trial = retrieval.RetrievalTests.run_trial
    change = fixture.DateTests.change

    def setUp(self):
        fixture.DateTests.setUp(self)
        clock = patch.object(reader,'now',return_value='2026-01-02T08:00:00+08:00')
        self.clock = clock.start()
        self.addCleanup(clock.stop)
        self.run_trial('search')

    def assign(self,templates,data):
        self.book,self.files = package(self.src,[None]*len(templates),{'PDFs/base.pdf':data},
                                       templates=dict(enumerate(templates,1)))


class OutlineTests(Example):
    def toc(self,*args):
        return self.run_trial('outline','fix',*args)

    def test_outline_precedes_text_no_layer_no_images_correct_mapping(self):
        self.assign([0,None,1,2,3,4,5],book_pdf())
        with patch.object(render.pdf.Page,'get_text',side_effect=AssertionError('read body')), \
                patch.object(render.Book,'model',side_effect=AssertionError('read layer')), \
                patch.object(render,'render_one',side_effect=AssertionError('rendered')):
            data = self.toc('ｔＣｐ 控制')
            self.assertEqual((data['source'],data['entries'],data['skipped']),('bookmark',6,1))
            hit, = data['matches']
            self.assertEqual((hit['section'],hit['pdf_page'],hit['page']),('流量控制',4,5))
            self.assertIn('TCP',hit['parent'])
            with patch.object(render,'open_background',side_effect=AssertionError('reopened PDF')):
                self.assertTrue(self.toc('UDP')['reused'])
                roots = self.toc('--depth','1','--limit','1')
                self.assertEqual((roots['count'],roots['next_offset']),(2,1))
                self.assertEqual(self.toc('无关')['count'],0)
        self.assertFalse(list(self.root.rglob('*.pdf')))
        self.assertFalse(list(self.root.rglob('*.png')))
        self.assertNotIn('控制',(self.root/'trial-stats.json').read_text())

    def test_duplicate_missing_destinations_and_replacement(self):
        self.assign([0,1,3,3],book_pdf())
        self.assertEqual(self.toc('控制')['matches'][0]['candidates'],[3,4])
        self.assertEqual(self.toc('TCP')['matches'][0]['issue'],'unmapped')
        old = self.toc()['version']
        self.change('PDFs/base.pdf',book_pdf('新章'))
        self.assertEqual(self.toc('--expect-version',old,'--retries','0')['state'],'changing')
        self.assertEqual(self.toc('新章')['count'],1)
        self.assertEqual(self.toc('控制')['count'],0)

    def test_reuse_after_ink_change_and_reproject_after_reorder(self):
        self.book,self.files = package(self.src,[fixture.stroke(1,1),None],
                {'PDFs/base.pdf':book_pdf()},templates={1:0,2:3})
        initial = self.toc('控制')
        self.assertEqual(initial['matches'][0]['page'],2)
        with patch.object(render,'open_background',side_effect=AssertionError('reopened PDF')):
            self.change('FNPages/p1.dat',field(2,b'p1')+fixture.stroke(1,0))
            updated = self.toc('控制')
            self.assertNotEqual(initial['version'],updated['version'])
            self.assertTrue(updated['reused'])
            pages = render.L(render.F(self.files['document.dat'])[4],1)
            sizes = render.L(self.files['layout.dat'],3)
            self.change('document.dat',field(2,b'fixture')+field(4,b''.join(field(1,p) for p in pages[::-1])))
            self.change('layout.dat',field(1,b'fixture')+b''.join(field(3,s) for s in sizes[::-1]))
            hit, = self.toc('控制')['matches']
            self.assertEqual((hit['pdf_page'],hit['page']),(4,1))

    def test_clear_one_outline_offline_then_rebuild(self):
        self.assign([0,1],book_pdf())
        self.toc()
        self.toc('--front','1')
        other = self.root/'outline-cache/other.json'
        other.write_bytes(b'{}')
        self.assertEqual(self.toc('控制','--clear')['state'],'unverified')
        offline = self.src.with_name('offline')
        self.src.rename(offline)
        self.assertEqual(self.toc('--clear')['files'],2)
        self.assertEqual(self.toc('--clear')['files'],0)
        self.assertEqual(other.read_bytes(),b'{}')
        offline.rename(self.src)
        self.assertFalse(self.toc()['reused'])

    def test_manual_front_and_verified_offset(self):
        self.assign([0,1,2,3],retrieval.textbook(['目录','UDP ........ 1','TCP ........ 2','topic']))
        with render.pdf.open() as doc:
            pg = doc.new_page()
            for i,line in enumerate(('Contents','UDP ........ 1','TCP ........ 2')):
                pg.insert_text((30,30+20*i),line)
            for _ in range(3):
                doc.new_page()
            self.change('PDFs/base.pdf',doc.tobytes())
        data = self.toc('TCP')
        self.assertEqual(data['matches'][0]['issue'],'offset_unknown')
        hit, = self.toc('tcp','--front','1','--page-offset','1')['matches']
        self.assertEqual((hit['printed'],hit['contents_page'],hit['page']),(2,1,3))
        self.assertEqual(self.toc('--front','1-19')['state'],'unverified')
        continued = outline.contents(['3.2 标题 ........ 12','3.3 新章 ........ 13'],2)
        self.assertEqual([row[2] for row in continued],[12,13])

    def test_scan_fallback_is_bounded(self):
        self.assign(list(range(30)),retrieval.textbook([None]*30))
        result = self.toc()
        self.assertEqual((result['state'],result['scanned'],result['no_text']),('no_text',12,12))
        self.assertEqual(self.toc('--front','2-3')['scanned'],2)
        self.assertFalse(list(self.root.rglob('*.png')))

    def test_source_change_does_not_publish_bad_cache(self):
        self.assign(list(range(6)),book_pdf())
        self.toc()
        path = self.root/'outline-cache/fixture.json'
        prior = path.read_bytes()
        self.change('PDFs/base.pdf',book_pdf('改版'))
        read = outline.read_directory
        def race(*args):
            rows = read(*args)
            (self.book/'layout.dat').touch()
            return rows
        with patch.object(outline,'read_directory',side_effect=race):
            self.assertEqual(self.toc('--retries','0')['state'],'changing')
        self.assertEqual(path.read_bytes(),prior)
        self.assertEqual(self.toc('改版')['count'],1)
        path.write_bytes(b'{}')
        self.assertFalse(self.toc()['reused'])

    def test_no_implicit_ocr_and_limited_ocr_cache(self):
        self.assign([0,1,2,3,4],retrieval.textbook([None]*5))
        with patch.object(outline.contents_ocr,'recognize',return_value=['目录','第一章 网络 2']) as ocr:
            self.assertEqual(self.toc()['state'],'no_text')
            for args in [('--ocr',),('--ocr','--front','1-5')]:
                self.assertEqual(self.toc(*args)['state'],'unverified')
            ocr.assert_not_called()
            hit = self.toc('网络','--front','1','--ocr')
            self.assertEqual(hit['source'],'contents_ocr')
            self.assertEqual(hit['matches'][0]['printed'],2)
            self.assertNotIn('page',hit['matches'][0])
            actual = self.toc('网络','--front','1','--ocr','--page-offset','1')
            self.assertEqual(actual['matches'][0]['page'],3)
            ocr.assert_called_once()
            self.assertEqual(self.toc()['state'],'no_text')

    def test_split_ocr_boxes_and_offset(self):
        boxes = [[.85,.81,.04,'42'],[.1,.7,.06,'第二章'],[.1,.8,.06,'第一章'],[.85,.71,.04,'86']]
        self.assertEqual(outline.contents_ocr.lines(boxes),['第一章 42','第二章 86'])

    def test_cached_pdf_now_placeholder(self):
        self.assign([0,1],book_pdf())
        self.toc()
        inode = (self.book/'PDFs/base.pdf').stat().st_ino
        with patch.object(policy,'placeholder',side_effect=lambda st:st.st_ino==inode):
            self.assertEqual(self.toc()['state'],'cloud_only')


class ChangeTests(Example):
    def delta(self,*args):
        return self.run_trial('search','--changes',*args)

    def test_removal_without_new_ink_and_no_repeat(self):
        self.assertEqual(self.delta()['count'],0)
        self.change('FNPages/p1.dat',field(2,b'p1')+fixture.stroke(1,1))
        self.change('FNPages/p2.dat',field(2,b'p2'))
        self.assertEqual(self.run_trial('search','--recent','1')['count'],0)
        result = self.delta('--recent','1')
        self.assertEqual(result['counts'],dict(ink_reduced=1,ink_cleared=1))
        self.assertEqual(sorted(x['delta'] for x in result['matches']),[-2,-1])
        self.assertEqual(self.delta('--cached')['count'],2)
        self.assertEqual(self.delta('--day','2026-01-01')['count'],0)
        self.assertEqual(self.delta('--folder','其他')['count'],0)
        with patch.object(render.Book,'__init__',side_effect=AssertionError('reopened')):
            self.assertEqual(self.delta('--id','fix')['count'],2)

    def test_partial_never_implies_erasure(self):
        layer = self.book/'FNPages/p2.dat'
        original = layer.read_bytes()
        layer.unlink()
        report = self.delta()
        self.assertEqual(report['tracking_gaps'],dict(partial=1))
        self.assertEqual(report['count'],0)
        layer.write_bytes(original)
        self.assertEqual(self.delta()['count'],0)
        self.change('FNPages/p2.dat',field(2,b'p2'))
        self.assertEqual(self.delta()['counts'],dict(ink_cleared=1))

    def test_tracking_detail_under_partial_sync(self):
        self.change('FNPages/p2.dat',field(2,b'p2'))
        self.assertNotIn('tracking',self.delta())
        (self.book/'FNPages/p3.dat').unlink()
        report = self.delta('--details','--folder','课程/网络')
        entry, = report['tracking']['matches']
        self.assertEqual(entry['state'],'partial')
        self.assertEqual(entry['baseline'],report['first_baseline'])
        self.assertEqual(entry['page_issues'],[[3,'missing']])
        event, = report['matches']
        self.assertTrue(event['current_unverified'])
        self.assertEqual(event['change'],'ink_cleared')
        self.assertFalse(self.delta('--details','--folder','其他')['tracking']['matches'])

    def test_coverage_has_its_own_pagination_even_without_activity(self):
        tree(self.src,[('fixture','课程/网络','流量控制'),('missing','课程/习题','模拟练习')])
        page = self.delta('--details','--limit','1')
        self.assertEqual(page['count'],0)
        self.assertEqual(page['tracking']['next_offset'],1)
        self.assertEqual(page['tracking']['matches'][0]['state'],'missing')
        other = self.delta('--cached','--details','--offset','1','--limit','1')
        self.assertEqual(other['tracking']['matches'][0]['state'],'tracked')

    def test_dev1_index_migration_without_reopening_layers(self):
        with closing(sqlite3.connect(self.root/dates.NAME)) as db, db:
            db.executescript('DROP TABLE baselines; DROP TABLE observations;')
        self.assertEqual(self.delta('--cached')['state'],'not_initialized')
        with patch.object(dates,'parse_layer',side_effect=AssertionError('reparsed layer')):
            self.assertEqual(self.delta()['count'],0)
        self.change('FNPages/p2.dat',field(2,b'p2')+fixture.stroke(2,0)*3)
        self.assertEqual(self.delta()['counts'],dict(ink_increased=1))

    def test_reorder_delete_add_and_same_count_change(self):
        doc = render.F(self.files['document.dat'])
        pages = render.L(doc[4],1)
        sizes = render.L(self.files['layout.dat'],3)
        def reorder(order):
            self.change('document.dat',field(2,b'fixture')+field(4,b''.join(field(1,pages[i]) for i in order)))
            self.change('layout.dat',field(1,b'fixture')+b''.join(field(3,sizes[i]) for i in order))
        reorder([1,0,3,4])
        self.assertEqual(self.delta()['counts'],dict(page_reordered=2,page_removed=1))
        reorder([1,0,2,3,4])
        self.assertEqual(self.delta()['counts']['page_added'],1)
        self.change('FNPages/p2.dat',field(2,b'p2')+fixture.stroke(2,2,shift=(20,12)))
        latest = self.delta('--limit','2')
        self.assertEqual(latest['matches'][0]['change'],'layer_changed')
        self.assertEqual(latest['matches'][0]['page'],1)
        self.assertTrue(latest['matches'][1]['historical'])
        self.assertEqual(latest['next_offset'],2)

    def test_metadata_and_new_book_window(self):
        tree(self.src,[('fixture','课程/第二周','重命名'),('newbook','课程/习题','习题')])
        (self.src/'newbook.frnote').mkdir()
        data = self.delta()
        self.assertEqual(data['counts'],dict(book_moved=1,book_renamed=1,book_discovered=1))
        self.clock.return_value = '2026-01-17T01:00:00+08:00'
        self.assertEqual(self.delta()['count'],0)
        with closing(sqlite3.connect(self.root/dates.NAME)) as db, db:
            self.assertEqual(db.execute('SELECT count(*) FROM observations').fetchone()[0],0)


class FetchTests(Example):
    def setUp(self):
        super().setUp()
        self.book,self.files = package(self.src,[placement()+fixture.stroke(1,1),fixture.stroke(2,1)],
                                      {'Objects/Images/red.png':image((255,0,0)),
                                       'PDFs/base.pdf':book_pdf()},templates={1:0,2:1})
        self.opened = []

    @contextmanager
    def cloud(self,*names):
        inodes = {(self.book/n).lstat().st_ino for n in names}
        real_open = fetch.open_member
        @contextmanager
        def materialize(folder,name,maximum):
            self.opened.append(name)
            inodes.discard((folder/name).lstat().st_ino)
            with real_open(folder,name,maximum) as result:
                yield result
        with patch.object(policy,'placeholder',side_effect=lambda st:st.st_ino in inodes), \
                patch.object(fetch,'open_member',side_effect=materialize):
            yield

    def get(self,*args):
        return self.run_trial('fetch','fix',*args)

    def test_no_implicit_fetch_target_only_and_recheck(self):
        names = ['metadata.dat','FNPages/p1.dat','FNPages/p2.dat','Objects/Images/red.png','PDFs/base.pdf']
        with self.cloud(*names):
            self.run_trial('search')
            self.assertEqual(self.run_trial('outline','fix')['state'],'cloud_only')
            self.assertEqual(self.run_trial('page','fix','1','--json')['state'],'cloud_only')
            estimate = self.get('--page','1','--dry-run')
            self.assertEqual(estimate['stage'],'layout')
            self.assertEqual(self.opened,[])
            result = self.get()
            self.assertEqual(result['ink_pages'],[1,2])
            self.assertEqual(self.opened,['metadata.dat'])
            locked = ['--page','1','--expect-version',result['version']]
            result = self.get(*locked,'--ink-only')
            self.assertEqual((result['scope'],result['strokes']),('ink',1))
            self.assertEqual(self.opened,['metadata.dat','FNPages/p1.dat'])
            dry = self.get(*locked,'--dry-run')
            self.assertEqual((dry['stage'],dry['needed_files']),('assets',2))
            got = self.get(*locked)
            self.assertEqual((got['state'],got['scope']),('verified_local','page_checksums'))
            self.assertEqual(got['requested_bytes'],dry['needed_bytes'])
            self.assertEqual(self.get(*locked)['requested_bytes'],0)
            with patch.object(render,'open_background',side_effect=AssertionError('preview opened PDF')):
                self.assertEqual(self.get(*locked,'--dry-run')['state'],'local_available')
            self.assertNotIn('FNPages/p2.dat',self.opened)
            self.assertEqual(self.run_trial('inspect','fix','--page','2')['state'],'cloud_only')
        self.assertFalse(list(self.root.rglob('*.png')))
        self.assertFalse(list(self.root.rglob('*.pdf')))

    def test_over_budget_stops_before_any_asset(self):
        self.change('PDFs/base.pdf',b' '*policy.MIB+book_pdf())
        with self.cloud('PDFs/base.pdf','Objects/Images/red.png'):
            response = self.get('--page','1','--max-mib','1')
            self.assertEqual(response['state'],'budget_exceeded')
            self.assertGreater(response['needed_bytes'],policy.MIB)
            self.assertFalse(self.opened)

    def test_offline_mismatch_and_unknown_page(self):
        with self.cloud('FNPages/p1.dat'):
            self.assertEqual(self.get('--page','1','--expect-version','old')['state'],'changing')
            self.assertFalse(self.opened)
        self.assertEqual(self.get('--page','3')['state'],'unverified')
        self.src.rename(self.src.with_name('offline'))
        self.assertEqual(self.get()['state'],'offline')

    def test_never_fetch_unverified_or_redirected_asset(self):
        name = 'Objects/Images/red.png'
        self.files.pop(name)
        manifest(self.book,self.files)
        with self.cloud(name):
            self.assertEqual(self.get('--page','1')['state'],'changing')
            self.assertFalse(self.opened)
        self.change(name,image((0,0,0)))
        (self.book/name).unlink()
        with redirected_link(self.book/name,self.book/'layout.dat'):
            self.assertEqual(self.get('--page','1')['state'],'unverified')
        self.assertFalse(self.opened)
