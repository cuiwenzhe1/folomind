"""Small offline examples for page ranking and optional spatial context."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from benchmark_search import invoke, tree
from freenotes_reader import ocr, policy, render, text_index
from image_fixtures import package, image, placement
from test_dates import stroke
from test_retrieval import textbook


class CrossSourceTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.dev = self.base/'dev'

    def call(self,*args):
        return invoke(self.dev,*args)[0]

    def bind(self, lines, layer=None, assets=None):
        src = self.base/'笔记'
        src.mkdir()
        layers = [stroke(i,0) for i in range(1,len(lines)+1)]
        if layer:
            layers[0] += layer
        book,_ = package(src,layers,dict({'PDFs/base.pdf':textbook(lines)},**(assets or {})),
                         templates={i+1:i for i in range(len(lines))})
        tree(src,[('fixture','课程','自测')])
        self.call('policy','priority')
        self.call('trial','setup',str(src))
        self.call('trial','search','--day','2026-01-02')
        return book

    def regions(self,*args):
        return self.call('trial','regions','fixture','1','--day','2026-01-02',*args)

    def test_joint_order_and_date(self):
        lines = ['TCP TCP TCP 传输控制协议 窗口','窗口与TCP','TCP 窗口']
        self.bind(lines)
        self.call('trial','index','fixture','--all')
        for name in ('教材','课件'):
            folder = self.base/name
            folder.mkdir()
            pdf = folder/'材料.pdf'
            pdf.write_bytes(textbook(lines))
            self.call('library','add',name,str(folder))
            self.call('library','refresh',name)
            self.call('library','index',name,pdf.name,'--pages','1-3')
        query = 'ＴＣＰ 窗口'
        standalone = self.call('file','search',str(pdf),query)
        self.assertEqual([r['page'] for r in standalone['matches']],[3,2,1])
        with patch.object(text_index,'extract',side_effect=AssertionError('unexpected read')):
            hits = self.call('library','search',query)['matches']
            self.assertEqual({h['collection'] for h in hits[:3]},{'教材','课件','notes'})
            self.assertEqual([h['page'] for h in hits],[3,3,3,2,2])
            dated = self.call('library','search',query,'--day','2026-01-02')
            self.assertEqual([r['page'] for r in dated['matches']],[3,2,1])
            self.assertEqual(dated['coverage']['sources_without_pen_dates'],2)

    def test_excerpt_and_ocr_follow_closest_occurrences(self):
        terms = text_index.terms_for('TCP 窗口')
        boxes = [(0,0,1,.1,'TCP'+'例'*120),(0,.5,1,.6,'窗口与 TCP')]
        region,snippet = ocr.matched_region(boxes,(0,0,1,1),terms)
        self.assertEqual(region,[0,.5,1,.1])
        self.assertIn('窗口与 TCP',snippet)
        self.assertLessEqual(len(snippet),82)

    def test_context_is_local_optional_and_versioned(self):
        book = self.bind(['1. TCP 滑动窗口的作用是什么？'])
        with patch.object(render,'open_background',side_effect=AssertionError('unexpected PDF')):
            plain = self.regions()
            self.assertNotIn('pdf_context',plain)
            self.assertEqual(self.regions('--context','--expect-version','old','--retries','0')['state'],'changing')
        data = self.regions('--context','--expect-version',plain['version'])
        self.assertEqual(data['pdf_context'],'available')
        row, = data['regions']
        hit, = row['nearby_text']
        self.assertEqual(hit['relation'],'above')
        self.assertIn('TCP',hit['snippet'])
        x,y,w,h = row['clip']
        a,b,c,d = hit['rect']
        self.assertTrue(x<=a and y<=b and x+w>=a+c and y+h>=b+d)
        (book/'PDFs/base.pdf').unlink()
        missing = self.regions('--context')
        self.assertEqual(missing['pdf_context'],'missing')
        self.assertEqual(missing['regions'],plain['regions'])

    def test_context_checks_pdf_changes_and_rejects_unverified_rotation(self):
        self.bind(['已校验的题干'])
        initial = self.regions()
        original = render.Book.local_stamp
        def changing(book,name):
            stamp = original(book,name)
            if name.endswith('.pdf') and name in book.verified_backgrounds:
                return (*stamp,1)
            return stamp
        with patch.object(render.Book,'local_stamp',changing):
            data = self.regions('--context')
        self.assertEqual(data['pdf_context'],'changing')
        self.assertEqual(data['regions'],initial['regions'])
        with patch.object(render.pdf.Page,'rotation',90):
            data = self.regions('--context')
        self.assertEqual(data['pdf_context'],'unsupported')
        self.assertEqual(data['regions'],initial['regions'])

    def test_overlapping_words_and_oversize_context(self):
        self.assertEqual(text_index.closest('经常考查的页表项',['页表','表项']),[5,6])
        self.bind(['邻近题干'])
        with patch.object(render.pdf.Page,'get_text',return_value=[(1,2,3,4,'a'*32769,0,0)]):
            result = self.regions('--context')
        self.assertEqual(result['pdf_context'],'too_long')
        self.assertNotIn('nearby_text',result['regions'][0])

    def test_context_skips_placeholder_and_blank_page(self):
        self.bind([None])
        self.assertEqual(self.regions('--context')['pdf_context'],'no_text')
        local = policy.require_local
        def guard(folder,name):
            if name.endswith('.pdf'):
                raise policy.CloudOnly()
            return local(folder,name)
        with patch.object(policy,'require_local',side_effect=guard), \
                patch.object(render,'open_pdf_stream',side_effect=AssertionError('read')):
            r = self.regions('--context')
        self.assertEqual(r['pdf_context'],'cloud_only')
        self.assertEqual(r['count'],1)

    def test_images_rank_by_geometry_not_file_order(self):
        shapes = [('far',(10,0,70,8)),('side',(86,40,60,25)),('near',(15,20,70,25)),
                  ('page',(0,0,300,400)),('other',(240,20,40,15))]
        self.bind([None],b''.join(placement(key,rect=rect) for key,rect in shapes),
                  {'Objects/Images/red.png':image((20,40,80))})
        with patch.object(render.images,'decode',side_effect=AssertionError('decoded')):
            row, = self.regions()['regions']
        self.assertEqual([(c['object'],c['relation']) for c in row['nearby_images']],
                         [('near','above'),('side','right'),('far','above')])
