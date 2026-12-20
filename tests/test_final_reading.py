"""End-to-end study checks using only generated material."""
from argparse import Namespace
from datetime import datetime
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from benchmark_search import invoke, tree
from freenotes_reader import contents_ocr, exercise, render
from image_fixtures import package
from test_dates import stroke
from test_study import DAY

def scanned():
    with render.pdf.open() as target, render.pdf.open() as raster:
        for n,rows in enumerate([
            [(38,'第二章 进程调度'),(87,'08. 请计算进程周转时间。')],
            [(38,'第二章 参考答案与解析'),(120,'08. 选项甲'),(155,'周转时间等于完成时刻减去到达时刻。')],
            [(38,'第三章 存储管理'),(98,'16. 请计算页数。')],
            [(38,'第三章 存储管理'),(92,'3.2.3 本节习题答案与解析'),(575,'16. 选项乙'),(613,'地址分为页号和页内偏移两部分。')],
            [(38,'第二章 参考答案'),(238,'08. 选项甲')]],1):
            page=raster.new_page(width=480,height=680)
            for y,line in rows:
                page.insert_text((40,y),line,fontsize=19,fontname='china-s')
            out=target.new_page(width=480,height=680)
            out.insert_image(out.rect,stream=page.get_pixmap(matrix=render.pdf.Matrix(3,3)).tobytes("png"))
            if n==5:
                out.insert_text((230,665),'145',fontsize=9)
        return target.tobytes()


class ReadingTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name).resolve()
        src = folder/'模拟'
        src.mkdir()
        self.root = folder/'dev'
        self.book,_ = package(src,[stroke(1,0)+stroke(1,1),None,stroke(3,0),None,None],
                              {'PDFs/base.pdf':scanned()},templates={i:i-1 for i in range(1,6)})
        stamp = datetime(2026,1,2,12,tzinfo=render.TZ).timestamp()
        os.utime(self.book/'fileHash.dat',(stamp,stamp))
        tree(src,[('fixture','课程','合成习题')])
        invoke(self.root,'policy','priority')
        self.call('setup',str(src))
        self.call('search')
        self.version = self.call('inspect','fixture')['version']

    def call(self,*args):
        return invoke(self.root,'trial',*args)[0]

    def test_date_context(self):
        empty = self.call('search','合成习题','--day','2026-01-04')
        self.assertEqual(empty['date_state'],'no_match')
        info = empty['date_source']
        self.assertTrue(info['manifest_before_range'])
        self.assertEqual(info['latest_ink_day'],DAY)
        self.assertEqual(info['version'],self.version)
        self.assertEqual(self.call('search','不存在','--day',DAY)['scope_books'],0)
        self.assertTrue(self.call('search','--day',DAY,'--cached')['cached'])

    def test_multi(self):
        args = ('regions','fixture','--pages','1,3-4','--day',DAY)
        with patch.object(render,'open_background',side_effect=AssertionError('pdf')):
            data = self.call(*args)
        self.assertEqual([r['matching'] for r in data['pages']],[1,1,0])
        self.assertEqual(data['images'],0)
        self.assertEqual(self.call(*args,'--expect-version','old')['state'],'changing')
        self.assertEqual(self.call(*args,'--preview','2','--max-pixels','1')['images'],0)
        for reused in (0,2):
            result = self.call(*args,'--preview','2','--highlight')
            self.assertEqual(result['images'],2)
            self.assertEqual(result['reused_images'],reused)
            self.assertLessEqual(result['pixels'],2000000)
            self.assertTrue(Path(result['pages'][0]['path']).exists())
        (self.book/'FNPages/p3.dat').unlink()
        data = self.call(*args)
        self.assertEqual(data['pages'][1]['state'],'missing')
        self.assertEqual(data['pages'][0]['matching'],1)

    def test_header_only(self):
        with patch.object(contents_ocr,'recognize_png',side_effect=AssertionError('auto OCR')):
            out = self.call('exercise','fixture','8','--pages','5','--answers')
        self.assertEqual(out['state'],'incomplete')
        self.assertIn('sparse_text',out['gaps'])

    def test_ocr_explicit(self):
        args = ('exercise','fixture','8','--chapter','2','--pages','2','--ocr-pages','2')
        boxes = [[.1,.92,.04,'第二章 参考答案',.6],[.1,.8,.03,'08.',.04],[.2,.80,.03,'选项甲',.25]]
        with patch.object(contents_ocr,'recognize_png',return_value=boxes) as engine:
            self.assertEqual(self.call(*args,'--expect-version','bad')['state'],'changing')
            engine.assert_not_called()
            locked = (*args,'--expect-version',self.version)
            hidden = self.call(*locked)
            self.assertNotIn('选项甲',json.dumps(hidden,ensure_ascii=False))
            self.assertFalse(hidden['matches'])
            got = self.call(*locked,'--answers','--ink-day',DAY)
            self.assertEqual(got['matches'][0]['page'],2)
            self.assertEqual(got['ocr_reused'],1)
            self.assertEqual(engine.call_count,1)

    def test_heading_boundary(self):
        def page(n,*lines):
            return (n,'base',n-1,[(line,(.1,.1,.5,.2),line) for line in lines])
        pages = [page(1,'第一章参考答案'),page(2,'第二章计算机网络','08.题干')]
        args = Namespace(number=8,chapter=2,answers=True)
        self.assertFalse(exercise.scan(pages,args)[0])
        pages.append(page(3,'2.3.4本节习题答案与解析','08.选项乙'))
        self.assertEqual([r['page'] for r in exercise.scan(pages,args)[0]],[3])

    def test_running_header_is_not_a_new_section(self):
        def page(n,*lines):
            return (n,'base',n-1,[(line,(.1,.06+i*.14,.5,.09+i*.14),line)
                                   for i,line in enumerate(lines)])
        pages = [page(1,'2.3.4答案与解析','07.b'),
                 page(2,'第2章计算机网络','08.d','2.4本节习题','08.下一节题干')]
        args = Namespace(number=8,chapter=2,answers=True)
        found,_ = exercise.scan(pages,args)
        self.assertEqual([r['snippet'] for r in found],['08.d'])
        args.answers = False
        self.assertEqual(len(exercise.scan(pages,args)[0]),1)
        args.answers = True
        self.assertFalse(exercise.scan([pages[0],page(3,'第2章计算机网络','08.普通题')],args)[0])

    def test_unavailable_and_bounds(self):
        args = ('exercise','fixture','8','--pages','1-2','--expect-version',self.version)
        with patch.object(contents_ocr,'recognize_png',side_effect=NotImplementedError) as engine:
            for spec in ('all','3',''):
                self.assertFalse(self.call(*args,'--ocr-pages',spec).get('matches'))
            engine.assert_not_called()
            report = self.call(*args,'--ocr-pages','2')
            self.assertEqual(report['gaps']['ocr_unavailable'],'2')
            self.assertEqual(report['gaps']['no_text'],'1')

    def test_unselected_scan_and_batch_bounds(self):
        with patch.object(render,'page_png',side_effect=AssertionError('unexpected render')):
            result = self.call('regions','fixture','--pages','all','--day',DAY)
            self.assertNotIn('pages',result)
            data = self.call('regions','fixture','--pages','1,3','--preview','2',
                             '--max-pixels','10','--day',DAY)
            self.assertEqual(data['images'],0)
            self.assertEqual(data['pages'][1]['preview_state'],'budget_exceeded')

    def test_same_number_sections_and_isolated_code(self):
        def page(*texts):
            return [(1,'base',0,[(t,(.1,.2,.5,.3),t) for t in texts])]
        args = Namespace(number=8,chapter=2,answers=False)
        data,_ = exercise.scan(page('2.1本节习题','08.求长度','2.2本节习题','08.求个数'),args)
        self.assertEqual([item['section'] for item in data],['2.1','2.2'])
        self.assertFalse(exercise.scan(page('第二章','08.b'),args)[0])

    def test_cache_interop_and_budget(self):
        boxes = [[.1,.92,.04,'第二章 参考答案',.6],[.1,.8,.03,'08.选项甲',.2]]
        args = ('exercise','fixture','8','--pages','2','--answers','--ocr-pages','2',
                '--expect-version',self.version)
        with patch.object(contents_ocr,'recognize_png',return_value=boxes) as engine:
            self.call('ocr','fixture','--page','2','--scan')
            self.assertEqual(self.call(*args)['ocr_reused'],1)
            self.assertEqual(engine.call_count,1)
            with patch('freenotes_reader.policy.resources',return_value={'ocr_mib':0}):
                self.assertEqual(self.call(*args)['state'],'capacity')
            self.assertEqual(self.call(*args)['ocr_reused'],1)
        text = (self.root/'trial-stats.json').read_text()
        self.assertNotIn('选项甲',text)
        self.assertNotIn('fixture',text)

    def test_discontinuous_summary_budget(self):
        src = self.book.parent
        pages = [*range(18,24),*range(212,218)]
        layers = [None]*340
        for no in pages:
            layers[no-1] = stroke(no,0)
        package(src,layers,{})
        self.call('search')
        actual,size,_ = invoke(self.root,'trial','regions','fixture','--day',DAY,
                               '--pages','18-23,212-217')
        self.assertEqual(actual['images'],0)
        self.assertEqual([r['page'] for r in actual['pages']],pages)
        before = 0
        for row in actual['pages']:
            item,n,_ = invoke(self.root,'trial','regions','fixture',str(row['page']),'--day',DAY)
            before += n
            self.assertEqual(item['regions'][0]['clip'],row['clip'])
            self.assertEqual(item['hits'][DAY],row['matching'])
        self.assertLess(size,before*.5)
