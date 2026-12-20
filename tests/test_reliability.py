"""End-to-end regressions using synthetic sources in isolated directories."""
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from freenotes_reader import reader, render, policy, dates, outline, text_index
from image_fixtures import package, field, number, vector, image, placement, manifest
from benchmark_search import invoke, tree
from test_retrieval import textbook


def sample(no, kind):
    def points(coords, radius):
        return b''.join(field(2, field(1, vector(x, 50)) + field(3, vector(radius))) for x in coords)
    pts = points([] if kind == 'empty' else [20,50,80], 4)
    ink = pts + (b'' if kind == 'undated' else field(3, number(1,1767320000)))
    pen = field(2, number(2,0 if kind == 'transparent' else 255))
    path = pen + field(3, vector(1,0,0,1)) + field(4,ink)
    if kind in ('erased','partial'):
        path += field(5, field(4,points([50],120 if kind == 'erased' else 16)))
    return field(3, field(2, field(1,path) + field(2,f'p{no}'.encode())))


class Reliability(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()/'dev'
        self.src = self.root.parent/'input'
        self.src.mkdir()
        kinds = ['erased','transparent','empty','partial','undated','mixed']
        layers = [sample(i,k) for i,k in enumerate(kinds,1)]
        layers[5] += sample(6,'undated') + placement(anchor='p6')
        self.book,self.files = package(self.src,layers, {
            'PDFs/base.pdf':textbook(['TCP']*6),'Objects/Images/red.png':image((255,0,0))},
            templates={i:i-1 for i in range(1,7)})
        tree(self.src,[('fixture','test','sample')])
        self.cli('policy','priority','--folder','test')
        self.cli('trial','setup',str(self.src))

    def cli(self,*args):
        return invoke(self.root,*args)[0]

    def trial(self,*args):
        return self.cli('trial',*args)

    def sync(self):
        return reader.sync(self.root,self.src,immediate=True)

    def snapshot(self):
        with closing(dates.connect(self.root)) as db:
            return {t:db.execute('SELECT * FROM '+t).fetchall()
                    for t in ('books','layers','days','baselines','observations')}

    def test_visibility_and_coverage_in_both_modes(self):
        for mode in ('demand','full'):
            if mode=='full':
                self.assertEqual(self.sync()['updated'],1)
            res = self.trial('search','--recent','1','--details')
            hit, = res['matches']
            self.assertEqual(hit['mode'],mode)
            self.assertEqual(hit['hit_pages'],[4,6])
            self.assertEqual(res['partial_pages'],{'undated':2})
            self.assertEqual(hit['hit_details'][1]['visible_undated'],1)
            self.assertEqual(self.trial('search','--recent','1','--summary')['incomplete_pages'],2)

    def test_inspect_fetch_and_highlight(self):
        self.trial('search')
        for no in ('1','2','3'):
            for cmd in [('inspect','fixture','--page',no),('fetch','fixture','--page',no,'--ink-only')]:
                result = self.trial(*cmd)
                self.assertEqual((result['strokes'],result['days']),(0,[]))
            self.assertEqual(self.trial('regions','fixture',no,'--recent','1')['count'],0)
            self.assertNotIn('path',self.trial('page','fixture',no,'--json','--mark-day','2026-01-02'))
        data,info = render.ink_layer(self.files['FNPages/p4.dat'],b'p4',300,400,{b'p4':0})
        with render.pdf.open(stream=data,filetype='pdf') as doc:
            pic = doc[0].get_pixmap()
            self.assertEqual(pic.pixel(render.PAD+50,50),(255,255,255))
            self.assertNotEqual(pic.pixel(render.PAD+20,50),(255,255,255))

    def test_body_filter_and_layer_scope(self):
        self.trial('search')
        self.trial('index','fixture','--all')
        result = self.trial('search','--body','TCP','--recent','1')
        self.assertEqual([m['page'] for m in result['matches']],[4,6])
        missing = self.trial('search','--body','missing','--details')
        self.assertEqual(missing['layers'],dict(pdf_text=6,images=1,ink=3,unknown=0))
        self.assertEqual([x['page'] for x in missing['review']['matches']],[4,5,6])

    def test_directory_loss_preserves_events_and_pdf(self):
        self.sync()
        self.cli('policy','--book-mib','1')
        (self.book/'PDFs/unused.pdf').write_bytes(b'A'*(policy.MIB+1))
        self.sync()
        self.files['FNPages/p1.dat'] = field(2,b'p1') + sample(1,'partial')
        (self.book/'FNPages/p1.dat').write_bytes(self.files['FNPages/p1.dat'])
        manifest(self.book,self.files)
        ok = self.sync()
        before = self.snapshot()
        self.assertTrue(before['observations'])
        pdf = next((self.root/'阅读副本').glob('*.pdf'))
        sha = reader.checkfile(pdf)
        path = self.src/'foldertree.frdata'
        data = path.read_bytes()
        path.unlink()
        for state in ('missing','corrupt','cloud_only'):
            if state=='corrupt':
                path.write_bytes(b'broken')
            if state=='cloud_only':
                path.write_bytes(data)
            with patch.object(policy,'placeholder',side_effect=lambda st:state=='cloud_only' and st.st_ino==path.stat().st_ino):
                report = self.sync()
            self.assertIn('index',report['errors'])
            self.assertEqual(report['index_state'],state)
            self.assertEqual(report['last_success'],ok['checked'])
            self.assertEqual(self.snapshot(),before)
            self.assertEqual(self.cli('search')['count'],1)
            self.assertEqual(reader.checkfile(pdf),sha)
        self.assertEqual(self.sync()['index_state'],'ready')
        self.assertEqual(self.snapshot(),before)

    def test_single_unmapped_preserves_history_until_explicit_exclusion(self):
        self.trial('search')
        path = self.src/'foldertree.frdata'
        data = path.read_bytes()
        before = self.snapshot()
        tree(self.src,[('other','test','another')])
        self.assertEqual(self.sync()['unmapped'],1)
        self.assertEqual(self.cli('search','sample')['count'],0)
        self.assertEqual(before,self.snapshot())
        path.write_bytes(data)
        self.trial('search')
        self.assertEqual(before,self.snapshot())
        self.cli('policy','skip','--id','fixture')
        self.sync()
        self.assertFalse(self.snapshot()['baselines'])

    def test_placeholder_after_plan(self):
        original = reader.planned
        for name in ['fileHash.dat','document.dat','FNPages/p1.dat','Objects/Images/red.png','PDFs/base.pdf']:
            inode = (self.book/name).stat().st_ino
            waiting = False
            def flip(*args):
                nonlocal waiting
                result = original(*args)
                waiting = True
                return result
            def guard(path,key,limit):
                self.assertNotEqual(name,key)
                return read(path,key,limit)
            read = reader.read_member
            with self.subTest(name=name), patch.object(reader,'planned',side_effect=flip), \
                 patch.object(policy,'placeholder',side_effect=lambda st:waiting and st.st_ino==inode), \
                 patch.object(reader,'read_member',side_effect=guard),patch.object(render,'read_member',side_effect=guard):
                result = self.sync()
                self.assertEqual((result['updated'],result['cloud_only']),(0,1))
        self.assertEqual(self.sync()['updated'],1)

    def test_ink_version_evicts_live_page(self):
        self.trial('search')
        args = ('page','fixture','4','--json')
        prev = self.trial(*args)
        with patch.object(render,'INK_VERSION','changed'):
            self.assertNotEqual(prev['path'],self.trial(*args)['path'])


    def test_legacy_database_rollback_and_observations(self):
        self.trial('search')
        self.files['FNPages/p2.dat'] = field(2,b'p2')+sample(2,'partial')
        (self.book/'FNPages/p2.dat').write_bytes(self.files['FNPages/p2.dat'])
        manifest(self.book,self.files)
        self.trial('search')
        with closing(dates.connect(self.root,write=True)) as db, db:
            db.executescript("""PRAGMA user_version=0;
                ALTER TABLE layers DROP COLUMN visible_strokes;
                ALTER TABLE layers DROP COLUMN visible_undated;
                UPDATE layers SET signature='old';
                UPDATE books SET stamp='legacy';
                INSERT INTO days VALUES('fixture',1,'2026-01-02');""")
        previous=self.snapshot()
        self.assertTrue(previous['observations'])
        with patch.object(dates,'index_book',side_effect=sqlite3.OperationalError('test')):
            with self.assertRaises(sqlite3.OperationalError):
                self.trial('search')
        self.assertEqual(self.snapshot(),previous)
        self.assertEqual(self.trial('search','--recent','1')['matches'][0]['hit_pages'],[2,4,6])
        after=self.snapshot()
        self.assertEqual(after['observations'],previous['observations'])
        self.assertEqual(after['baselines'],previous['baselines'])

    def test_legacy_body_and_version_change(self):
        self.trial('search')
        self.trial('index','fixture','--pages','1,4')
        with closing(dates.connect(self.root,write=True,name=text_index.NAME)) as db, db:
            db.executescript("""PRAGMA user_version=0;
                ALTER TABLE pages DROP COLUMN visual;
                ALTER TABLE pages DROP COLUMN geometry;
                ALTER TABLE pages DROP COLUMN extract_version;
                ALTER TABLE pages DROP COLUMN rules;
                UPDATE pages SET days='["2026-01-02"]';""")
        self.assertEqual(self.trial('search','--body','TCP','--recent','1')['count'],0)
        with patch.object(render,'open_background',side_effect=AssertionError('PDF reopened')):
            self.assertEqual(self.trial('index','fixture','--pages','1,4')['reused'],2)
            self.assertEqual(self.trial('search','--body','TCP','--recent','1')['count'],1)
        with patch.object(text_index,'TEXT_VERSION',44):
            self.assertEqual(self.trial('search','--body','TCP')['count'],0)
            self.assertEqual(self.trial('index','fixture','--pages','1')['extracted'],1)

    def test_outline_and_ocr_version(self):
        self.trial('search')
        self.trial('outline','fixture')
        with patch.object(outline,'OUTLINE_VERSION',21):
            self.assertFalse(self.trial('outline','fixture')['reused'])
        with patch.object(outline.contents_ocr,'recognize',return_value=['目录','第一章 2']) as ocr:
            args=('outline','fixture','--front','1','--ocr')
            self.trial(*args)
            self.assertTrue(self.trial(*args)['reused'])
            with patch.object(outline.contents_ocr,'engine_key',return_value='changed'):
                self.assertFalse(self.trial(*args)['reused'])
            self.assertEqual(ocr.call_count,2)

    def test_limit_preserves_prior_pdf(self):
        self.sync()
        prior = next((self.root/'阅读副本').glob('*.pdf'))
        digest = reader.checkfile(prior)
        self.files['FNPages/p1.dat'] += sample(1,'partial')
        (self.book/'FNPages/p1.dat').write_bytes(self.files['FNPages/p1.dat'])
        manifest(self.book,self.files)
        with patch.object(render,'MAX_ERASE_COMPARISONS',4):
            self.assertIn('擦除轨迹过多',self.sync()['errors']['fixture'])
            self.assertEqual(reader.checkfile(prior),digest)
            result = self.trial('search','--recent','1')
            self.assertEqual(result['partial_pages'],{'unverified':1,'undated':2})
        for limit in ('MAX_PAGES','MAX_POINTS','MAX_STROKES'):
            with patch.object(render,limit,1):
                self.assertIn('fixture',self.sync()['errors'])
                self.assertEqual(reader.checkfile(prior),digest)

    def test_old_saved_dates_not_assumed_complete(self):
        self.sync()
        path = self.root/'state.json'
        state = reader.read(path,{})
        state['notes']['fixture'].pop('date_version')
        reader.write(path,state)
        self.assertEqual(self.cli('search','--recent','1')['date_gaps'],{'legacy_dates':1})

    def test_late_asset_placeholder_and_recovery(self):
        self.sync()
        dest = next((self.root/'阅读副本').glob('*.pdf'))
        previous = reader.checkfile(dest)
        self.files['FNPages/p4.dat'] += sample(4,'partial')
        (self.book/'FNPages/p4.dat').write_bytes(self.files['FNPages/p4.dat'])
        manifest(self.book,self.files)
        original = policy.check_assets
        for asset in ('PDFs/base.pdf','Objects/Images/red.png'):
            waiting = False
            inode = (self.book/asset).stat().st_ino
            def flip(book):
                nonlocal waiting
                original(book)
                waiting=True
            with patch.object(policy,'check_assets',side_effect=flip), \
                 patch.object(policy,'placeholder',side_effect=lambda st: waiting and st.st_ino==inode):
                report = self.sync()
                self.assertEqual((report['updated'],report['cloud_only']),(0,1))
                self.assertEqual(reader.checkfile(dest),previous)
        self.assertEqual(self.sync()['updated'],1)


    def test_missing_parent_is_not_a_move_to_root(self):
        self.trial('search')
        before = self.snapshot()
        idx = self.src/'foldertree.frdata'
        valid = idx.read_bytes()
        tree(self.src,[('other','test','another')])
        idx.write_bytes(idx.read_bytes()+field(3,field(1,b'fixture')+field(2,b'absent')))
        self.assertEqual(self.sync()['index_state'],'partial')
        self.assertEqual(before,self.snapshot())
        idx.write_bytes(valid+valid)
        self.assertEqual(self.sync()['index_state'],'corrupt')
        self.assertEqual(before,self.snapshot())
        idx.write_bytes(valid)
        self.assertEqual(self.trial('search','sample')['count'],1)
        self.assertEqual(before,self.snapshot())

    def test_cross_page_anchor_and_unresolved_position(self):
        data = field(2,b'p1') + sample(2,'partial')
        self.assertEqual(dates.summary(data,b'p1',300,400,{b'p1':0,b'p2':400})['strokes'],0)
        self.assertEqual(dates.summary(data,b'p1',300,400,{b'p1':0,b'p2':20})['strokes'],1)
        self.assertEqual(dates.summary(data,b'p1',300,400,{b'p1':0})['date_issue'],'unverified')
        with self.assertRaisesRegex(ValueError,'笔迹位置'):
            render.ink_layer(data,b'p1',300,400,{b'p1':0})


    def test_draft_recheck_refuses_new_placeholder(self):
        (self.book/'fileHash.dat').unlink()
        book = render.DraftBook(self.book,local_only=True)
        book.get('FNPages/p1.dat')
        with patch.object(policy,'placeholder',return_value=True), \
             patch.object(render,'read_member',side_effect=AssertionError('placeholder opened')):
            with self.assertRaises(policy.CloudOnly):
                book.recheck()

    def test_eraser_counts_toward_page_sample_limit(self):
        with patch.object(render,'MAX_POINTS',3):
            with self.assertRaisesRegex(ValueError,'采样点过多'):
                dates.summary(self.files['FNPages/p4.dat'],b'p4',300,400,{b'p4':0})

