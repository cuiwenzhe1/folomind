"""Local-only fixtures for search, evidence checks and ink provenance."""
import contextlib
import io
import json
import os
import unittest
from unittest.mock import patch

from PIL import Image

from freenotes_reader import dates, evidence, policy, reader, render, text_index
from image_fixtures import field, image, package, placement, stroke as undated
import test_dates as fixture


def textbook(lines):
    with render.pdf.open() as doc:
        for text in lines:
            page = doc.new_page(width=300, height=400)
            if text:
                page.insert_text((16, 24), text, fontname='china-s', fontsize=10)
            else:
                page.draw_rect((5, 5, 20, 20), fill=(0,0,1))
        return doc.tobytes()


def mixed(source):
    def line(day,x,y):
        return fixture.stroke(1,day,shift=(x,y-50))
    ink = line(0,0,80)+line(0,0,85)+line(0,160,300)+line(1,15,200)+undated()
    return package(source,[placement(rect=(20,40,90,35))+ink,fixture.stroke(2,1),None,None],
                   {'PDFs/base.pdf':textbook(['滑动窗口 TCP 流量控制','UDP 数据报',None]),
                    'Objects/Images/red.png':image((255,200,100),split=True)},
                   templates={1:0,2:1,3:2,4:30})


class RetrievalTests(unittest.TestCase):
    change = fixture.DateTests.change

    def cli(self,*args):
        out = io.StringIO()
        with patch.object(reader,'ROOT',self.root), patch.object(reader,'today',return_value=fixture.TODAY), \
                patch('sys.argv',['reader',*args]), patch.dict(os.environ,{},clear=True), \
                contextlib.redirect_stdout(out):
            reader.main()
        return json.loads(out.getvalue())

    def setUp(self):
        fixture.DateTests.setUp(self)
        self.book,self.files = mixed(self.src)
        self.run_trial('search')

    def run_trial(self,*args):
        return self.cli('trial',*args)

    def index(self,*args):
        return self.run_trial('index','fix',*args)

    def body(self,text,*args):
        return self.run_trial('search','--body',text,*args)

    def test_scope_mixed_terms_and_date(self):
        self.assertEqual(self.body('控制')['books'],{'not_indexed':1})
        with patch.object(render.images,'decode',side_effect=AssertionError('image read')), \
                patch.object(render,'build',side_effect=AssertionError('book rendered')):
            result = self.index('--pages','1,3-4')
        self.assertEqual(result['coverage'],dict(indexed=1,no_text=1,unsupported=1))
        self.assertEqual(result['unindexed_pages'],1)
        with patch.object(render.Book,'__init__',side_effect=AssertionError('opened book')), \
                patch.object(render,'open_background',side_effect=AssertionError('opened pdf')):
            hit, = self.body('ｔＣｐ 控制','--day','2026-01-02','--folder','课程','--id','fix')['matches']
            self.assertEqual(hit['page'],1)
            self.assertEqual(hit['source'],'pdf_text')
            self.assertIn('滑动',hit['snippet'])
            self.assertEqual(hit['days'],['2026-01-02'])
            self.assertEqual(self.body('控制','--folder','其他')['count'],0)
            self.assertEqual(self.body('tcp流量','--priority')['count'],1)
            self.assertEqual(self.body('窗口','--recent','1')['count'],1)
            self.assertEqual(self.body('控制','--day','2025-12-30')['count'],0)
            self.assertEqual(self.body('UDP')['coverage']['not_indexed'],1)
            self.assertEqual(self.body('只在查询中出现的私有词')['state'],'no_match')
        stats = (self.root/'trial-stats.json').read_text()
        for value in ('私有词','fixture','滑动','课程',str(self.src)):
            self.assertNotIn(value,stats)
        self.assertFalse(list(self.root.rglob('*.pdf')))
        self.assertFalse(list(self.root.rglob('*.png')))
        self.assertEqual(self.index('--clear')['state'],'cleared')
        self.assertEqual(self.body('控制')['state'],'unavailable')

    def test_incremental_and_stale_layer(self):
        self.index('--pages','1-2')
        with patch.object(text_index,'extract',side_effect=AssertionError('re-extracted')):
            with patch.object(dates,'parse_layer',side_effect=AssertionError('reparsed')):
                self.assertEqual(self.index('--pages','1-2')['reused'],2)
            key = 'FNPages/p1.dat'
            (self.book/key).write_bytes(field(2,b'p1') + fixture.stroke(1,3))
            self.assertEqual(self.body('控制','--recent','1')['date_gaps'],dict(stale=1))
            self.change(key,(self.book/key).read_bytes())
            self.assertEqual(self.body('控制')['books'],dict(stale=1))
            self.assertEqual(self.index('--pages','1')['reused'],1)
            self.assertEqual(self.body('控制','--recent','1')['count'],0)
            self.assertEqual(self.body('控制','--recent','7')['count'],1)

    def test_delete_reorder_and_pdf_change(self):
        self.index('--all')
        # Reorder the actual descriptors and their matching layout IDs. Drop pages 3 and 4.
        doc,layout = map(render.F,[self.files['document.dat'],self.files['layout.dat']])
        pages,sizes = render.L(doc[4],1),render.L(self.files['layout.dat'],3)
        self.change('document.dat',field(2,doc[2])+field(4,field(1,pages[1])+field(1,pages[0])))
        self.change('layout.dat',field(1,layout[1])+field(3,sizes[1])+field(3,sizes[0]))
        self.assertEqual(self.body('控制')['state'],'unavailable')
        result = self.index('--pages','2')
        self.assertEqual((result['removed'],result['unindexed_pages']),(4,1))
        self.assertEqual(self.body('控制')['matches'][0]['page'],2)
        self.assertEqual(self.body('UDP')['count'],0)
        self.index('--all')
        self.assertEqual(self.body('UDP')['matches'][0]['page'],1)
        key = 'PDFs/base.pdf'
        (self.book/key).write_bytes(textbook(['重传','校验']))
        self.assertEqual(self.body('控制')['coverage'],dict(stale=2))
        with patch.object(evidence.time,'sleep'):
            self.assertEqual(self.index('--all')['state'],'changing')
        self.assertEqual(self.body('控制','--cached')['count'],1)
        self.change(key,(self.book/key).read_bytes())
        self.index('--all')
        self.assertEqual(self.body('重传')['matches'][0]['page'],2)
        self.assertEqual(self.body('控制')['count'],0)

    def test_big_book_selected_pages_and_placeholders(self):
        many = 160
        self.book,self.files = package(self.src,[None]*many,
            {'PDFs/base.pdf':textbook([f'DNS {i}' for i in range(many)])},
            templates={i+1:i for i in range(many)})
        inode = (self.book/'PDFs/base.pdf').stat().st_ino
        with patch.object(policy,'placeholder',side_effect=lambda st:st.st_ino==inode), \
                patch.object(render,'open_background',side_effect=AssertionError('cloud open')):
            self.assertEqual(self.index('--pages','151')['coverage'],dict(cloud_only=1))
            self.assertEqual(self.run_trial('inspect','fix','--page','151')['state'],'cloud_only')
        with patch.object(text_index,'extract',wraps=text_index.extract) as extract:
            self.assertEqual(self.index('--pages','151,153')['unindexed_pages'],158)
            self.assertEqual([c.args[1] for c in extract.call_args_list],[150,152])
        self.assertEqual(self.body('DNS')['count'],2)
        self.assertEqual(self.index()['selected'],64)
        self.assertFalse(list(self.root.rglob('*.pdf')))

    def test_regions_highlight_context_and_version(self):
        current = self.run_trial('inspect','fix','--page','1')
        self.assertEqual(current['state'],'verified_local')
        self.assertEqual(current['tablet_latest'],'unknown')
        self.assertEqual(current['date_issue'],'undated')
        self.assertEqual(current['days'],['2026-01-01','2026-01-02'])
        common = ['--expect-version',current['version']]
        report = self.run_trial('regions','fix','1','--recent','1',*common)
        self.assertEqual(report['undated'],1)
        self.assertEqual(report['hits'],{'2026-01-02':3})
        self.assertEqual(report['count'],2)
        first,second = report['regions']
        self.assertEqual((first['strokes'],second['strokes']),(2,1))
        self.assertEqual(first['nearby_images'][0]['relation'],'above')
        x,y,w,h = first['clip']
        l,t,iw,ih = first['nearby_images'][0]['rect']
        self.assertTrue(x<=l and y<=t and x+w>=l+iw and y+h>=t+ih)
        self.assertTrue(first['bounds'][1] < .20 < sum(first['bounds'][1::2]))
        self.assertTrue(second['bounds'][0] < (180+render.PAD)/352 < sum(second['bounds'][::2]))
        multi = self.run_trial('regions','fix','1','--recent','3','--limit','1')
        self.assertEqual((multi['count'],multi['next_offset']),(3,1))
        plain = self.run_trial('page','fix','1','--json','--width','704',*common)
        marked = self.run_trial('page','fix','1','--json','--width','704','--mark-day','2026-01-02',*common)
        self.assertNotEqual(plain['path'],marked['path'])
        with Image.open(plain['path']) as a, Image.open(marked['path']) as b:
            self.assertEqual(a.getpixel((142,400)),b.getpixel((142,400)))
            self.assertLess(a.getpixel((142,160))[0],30)
            self.assertGreater(b.getpixel((142,160))[0],130)
        cut = self.run_trial('page','fix','1','--json','--clip',*map(str,first['clip']),'--width','1100')
        with Image.open(cut['path']) as im:
            self.assertGreaterEqual(im.width,1100)
        self.assertEqual(self.run_trial('page','fix','1','--previous')['path'],plain['path'])
        self.assertEqual(self.run_trial('regions','fix','1','--day','2025-12-30')['count'],0)

    def test_missing_asset_and_retry_then_offline(self):
        page = self.run_trial('page','fix','1','--json')
        asset = self.book/'Objects/Images/red.png'
        raw = asset.read_bytes()
        asset.unlink()
        for args in [('inspect','fix','--page','1'),('page','fix','1','--json')]:
            data = self.run_trial(*args,'--retries','0')
            self.assertEqual((data['state'],data['attempts']),('missing',1))
            self.assertEqual(data['previous_version'],page['version'])
        with patch.object(evidence.time,'sleep',side_effect=lambda _:asset.write_bytes(raw)):
            checked = self.run_trial('inspect','fix','--page','1')
            self.assertEqual((checked['state'],checked['attempts']),('verified_local',2))
        self.src.rename(self.src.with_name('disconnected'))
        self.assertEqual(self.run_trial('inspect','fix')['state'],'offline')
        self.assertEqual(self.run_trial('page','fix','1','--json')['state'],'offline')
        history = self.run_trial('page','fix','1','--previous')
        self.assertEqual((history['state'],history['path']),('historical',page['path']))

    def test_version_guard_and_torn_layer(self):
        first = self.run_trial('inspect','fix')
        key = 'FNPages/p1.dat'
        (self.book/key).write_bytes(b'in transit')
        with patch.object(evidence.time,'sleep'):
            failure = self.run_trial('inspect','fix','--page','1','--retries','2')
        self.assertEqual((failure['state'],failure['attempts']),('changing',3))
        self.change(key,field(2,b'p1')+fixture.stroke(1,1))
        args = ['--retries','0','--expect-version',first['version']]
        for cmd in [('inspect','fix'),('regions','fix','1','--recent','1'),('page','fix','1','--json')]:
            self.assertEqual(self.run_trial(*cmd,*args)['state'],'changing')
        self.assertNotEqual(self.run_trial('inspect','fix')['version'],first['version'])

    def test_unsupported_format_and_invalid_scope(self):
        (self.book/'FNPages').rename(self.book/'FNBlocks')
        self.assertEqual(self.run_trial('inspect','fix')['state'],'unsupported')
        self.assertEqual(self.index()['state'],'unsupported')
        self.assertEqual(self.run_trial('page','fix','1','--json')['state'],'unsupported')
        self.run_trial('search')
        self.assertEqual(self.body('控制')['books'],dict(unsupported=1))
        with self.assertRaises(ValueError):
            self.body(' ')

    def test_stable_folder_rename_and_unresolved_name(self):
        def rename(title, key=b'long-stable-folder-id'):
            folders = field(2,field(1,key)+field(4,title.encode()))
            entry = field(3,field(1,b'fixture')+field(2,key)+field(4,b'note'))
            (self.src/'foldertree.frdata').write_bytes(folders+entry)
            return self.run_trial('search','--priority','--recent','1')
        self.assertEqual(rename('课程')['count'],1)
        moved = rename('网络课程')
        self.assertEqual(moved['count'],1)
        self.assertEqual(moved['folder_changes']['moved'],{'课程':'网络课程'})
        self.assertEqual(rename('别的课',b'another-stable-folder-id')['folder_changes']['unmatched'],['课程'])

    def test_summary_and_date_provenance(self):
        data = self.run_trial('search','--summary','--day','2026-01-01','--until','2026-01-02')
        self.assertEqual(data['matches'],[dict(folder='课程/网络',books=1,pages=2)])
        self.assertEqual((data['hit_books_total'],data['hit_pages_total'],data['incomplete_pages']),(1,2,1))
        self.assertNotIn('fixture',json.dumps(data))
        found = self.run_trial('search','流量','--recent','1')['matches'][0]
        self.assertEqual(found['source'],['title','pen_date'])
        page = self.run_trial('regions','fix','1','--recent','3')
        self.assertEqual([r['days'] for r in page['regions']],
                         [['2026-01-02'],['2026-01-01'],['2026-01-02']])
        with self.assertRaises(ValueError):
            self.run_trial('search','--summary')

    def test_missing_pdf_rollback_and_cache_recovery(self):
        self.index('--pages','1-2')
        pdf = self.book/'PDFs/base.pdf'
        pdf.unlink()
        result = self.index('--pages','1-2')
        self.assertTrue(result['retained_previous'])
        self.assertEqual(result['state'],'missing')
        self.assertEqual(self.body('控制')['coverage'],dict(missing=2,not_indexed=2))
        offline = self.body('控制','--cached')
        self.assertTrue(offline['cached'])
        self.assertEqual(offline['count'],1)
        pdf.write_bytes(self.files['PDFs/base.pdf'])
        self.assertEqual(self.body('控制')['coverage'],dict(stale=2,not_indexed=2))
        self.assertEqual(self.index('--pages','1')['coverage'],dict(indexed=1))
        self.assertEqual(self.body('控制')['count'],1)

    def test_unsupported_object_does_not_replace_history(self):
        original = self.run_trial('page','fix','1','--json')
        key = 'FNPages/p1.dat'
        self.change(key,self.files[key]+field(17,b'unknown'))
        self.assertEqual(self.run_trial('inspect','fix','--page','1')['state'],'unsupported')
        partial = self.run_trial('page','fix','1','--json')
        self.assertEqual(partial['state'],'unsupported')
        self.assertNotIn('path',partial)
        self.assertEqual(self.run_trial('page','fix','1','--previous')['version'],original['version'])

    def test_images_locked_to_read_version(self):
        version = self.run_trial('inspect','fix')['version']
        args = ['images','fix','--page','1','--expect-version',version,'--retries','0']
        image_list = self.run_trial(*args)
        self.assertEqual(image_list['version'],version)
        self.assertEqual(image_list['images'][0]['object'],'red')
        self.change('Objects/Images/red.png',image((0,0,0)))
        refused = self.run_trial(*args,'--extract','red')
        self.assertEqual(refused['state'],'changing')
        self.assertFalse((self.root/'preview').exists())

    def test_change_during_local_read_and_index(self):
        layer = self.book/'FNPages/p1.dat'
        original = evidence.regions.locate
        def change_layer(*args):
            result = original(*args)
            layer.write_bytes(b'changed')
            return result
        with patch.object(evidence.regions,'locate',side_effect=change_layer):
            self.assertEqual(self.run_trial('regions','fix','1','--recent','1','--retries','0')['state'],
                             'changing')
        layer.write_bytes(self.files['FNPages/p1.dat'])
        self.index('--pages','1')
        extract = text_index.extract
        def change_manifest(*args):
            result = extract(*args)
            path = self.book/'fileHash.dat'
            path.write_bytes(path.read_bytes())
            return result
        with patch.object(text_index,'extract',side_effect=change_manifest),patch.object(evidence.time,'sleep'):
            result = self.index('--pages','2')
            self.assertEqual((result['state'],result['attempts']),('changing',2))
        self.assertEqual(self.body('控制','--cached')['count'],1)
        self.assertEqual(self.body('UDP','--cached')['count'],0)

    def test_placeholder_layer_does_not_block_pdf(self):
        inode = (self.book/'FNPages/p1.dat').stat().st_ino
        with patch.object(policy,'placeholder',side_effect=lambda st:st.st_ino==inode):
            info = self.index('--pages','1')
            self.assertEqual(info['date_gaps'],dict(cloud_only=1))
            self.assertEqual(self.body('控制')['count'],1)
            self.assertEqual(self.body('控制','--recent','3')['date_gaps'],dict(cloud_only=1))
            self.assertEqual(self.run_trial('page','fix','1','--json')['state'],'cloud_only')
        self.assertEqual(self.index('--pages','1')['reused'],1)
        self.assertEqual(self.body('控制','--recent','3')['count'],1)

    def test_storage_limit_and_clear(self):
        self.cli('policy','--text-mib','1')
        self.index('--pages','1')
        self.assertGreater(self.cli('storage')['text_index_bytes'],0)
        pages = list(range(1,21))
        self.book,self.files = package(self.src,[None]*len(pages),{'PDFs/base.pdf':textbook(['abc']*20)},
                                       templates={i:i-1 for i in pages})
        with patch.object(text_index,'extract',return_value=('indexed','字'*16000)):
            refused = self.index('--all')
        self.assertEqual(refused['state'],'capacity')
        self.assertIn('容量',refused['warning'])
        self.assertLessEqual(self.cli('storage')['text_index_bytes'],policy.MIB)
        self.assertEqual(self.body('控制','--cached')['count'],1)
        self.assertEqual(self.index('--clear')['state'],'cleared')

    def test_ambiguous_and_reused_folder_names(self):
        cfg = dict(default='auto',folders={'课程':'priority'})
        db = {}
        policy.resolve(cfg,db,{'fixture':'课程'},{'a':'课程'})
        current,notice = policy.resolve(cfg,db,{'fixture':'新名','other':'课程'},{'a':'新名','b':'课程'})
        self.assertEqual(notice['moved'],{'课程':'新名'})
        self.assertEqual(policy.match(current,'fixture','新名'),'priority')
        self.assertEqual(policy.match(current,'other','课程'),'auto')
        current,notice = policy.resolve(cfg,db,{'fixture':'课程'},{'a':'课程','b':'课程'})
        self.assertEqual(notice['unmatched'],['课程'])
        self.assertEqual(policy.match(current,'fixture','课程'),'skip')
