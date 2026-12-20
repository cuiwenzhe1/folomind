"""Synthetic, unbound document workflow. No cloud account or Vision required."""
import io
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PIL import Image
from freenotes_reader import contents_ocr, file_store, images, policy, render, storage, text_index
from benchmark_search import invoke
from image_fixtures import image
from test_platform import redirected_link
from test_retrieval import textbook


def annotated_pdf():
    with render.pdf.open() as pdf:
        page = pdf.new_page(width=400,height=300)
        page.insert_text((40,70),'TCP window',fontsize=22)
        page.add_highlight_annot(page.search_for('TCP'))
        ink = page.add_ink_annot([[(65,110),(130,110)],[(90,135),(140,150)]])
        ink.set_info(creationDate='D:20261215120000',modDate="D:20261216160500+08'00'")
        ink.set_border(width=5)
        ink.set_colors(stroke=(1,0,0))
        ink.update()
        page.add_text_annot((216,130),'Check window size')
        page.set_rotation(90)
        page = pdf.new_page(width=400,height=300)
        page.insert_image(page.rect,stream=image((150,80,50)))
        pdf.set_toc([[1,'传输层',1],[2,'TCP 窗口',2]])
        return pdf.tobytes()


class FileReaderTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.root = base/'dev'
        self.pdf = base/'课 件.pdf'
        self.pdf.write_bytes(annotated_pdf())
        self.picture = base/'试题.png'
        self.picture.write_bytes(image((200,50,20,128),size=(160,100),split=True))

    def run_file(self, cmd, *args, path=None):
        return invoke(self.root,'file',cmd,str(path or self.pdf),*args)[0]

    def test_unbound_read_and_outline(self):
        with patch.dict(os.environ,{},clear=True):
            info = self.run_file('inspect')
            self.assertEqual((info['state'],info['pages'],info['format']),('verified_local',2,'pdf'))
            self.assertFalse(info['capabilities']['pen_dates'])
            found = self.run_file('outline','窗口','--expect-version',info['version'])
            self.assertEqual(found['matches'][0]['page'],2)
            self.assertEqual(found['id'],info['id'])
            self.assertEqual(self.run_file('search','tCp WinDow')['matches'][0]['page'],1)
        self.assertEqual(set(p.name for p in self.root.iterdir()),{'files'})
        self.assertFalse(list(self.root.rglob('*.pdf')))

    def test_ranges_default_and_reuse(self):
        self.pdf.write_bytes(textbook(['TCP']*60+['窗口 123']))
        with patch.object(text_index,'extract',wraps=text_index.extract) as extract:
            first = self.run_file('search','tcp')
            self.assertEqual(extract.call_count,32)
            self.assertEqual(len(first['matches']),5)
            self.assertEqual(first['unsearched_pages'],29)
            second = self.run_file('search','tcp','--offset','5')
            self.assertEqual(second['matches'][0]['page'],6)
            self.assertEqual(extract.call_count,32)
            last = self.run_file('search','窗口','--pages','60-61')
            self.assertEqual(extract.call_count,34)
            self.assertEqual(last['matches'][0]['page'],61)
            self.assertEqual(self.run_file('search','窗口')['state'],'no_match')
        self.assertFalse(list(self.root.rglob('*.png')))

    def test_annotation_coordinates_follow_rotated_page(self):
        result = self.run_file('annotations','--page','1')
        hits = {hit['type']:hit for hit in result['matches']}
        self.assertTrue({'Ink','Text','Highlight'}<=hits.keys())
        self.assertEqual(hits['Text']['snippet'],'Check window size')
        ink=hits['Ink']
        self.assertEqual(ink['date_scope'],'annotation')
        self.assertNotEqual(ink['created'],ink['modified'])
        self.assertNotIn('days',ink)
        x,y,w,h=ink['region']
        self.assertTrue(x<.63<x+w and y<.25<y+h)
        args=('page','1','--clip',*map(str,ink['clip']),'--width','500')
        view=self.run_file(*args)
        with Image.open(view['path']) as pic:
            self.assertGreater(sum(r>200 and g<90 and b<90 for r,g,b in pic.get_flattened_data()),50)
        with patch.object(render,'page_png',side_effect=AssertionError('rerender')):
            self.assertEqual(self.run_file(*args)['path'],view['path'])

    def test_png_and_exif_jpeg(self):
        view=self.run_file('page','1','--width','640',path=self.picture)
        with Image.open(view['path']) as im:
            self.assertEqual(im.size,(640,400))
            self.assertEqual(im.getpixel((15,15)),(0,0,255))
            self.assertGreater(im.getpixel((500,50))[1],110)
        other=self.picture.with_suffix('.JPEG')
        other.write_bytes(image((150,50,20),'JPEG',(180,100),split=True,orientation=6))
        result=self.run_file('page','1','--width','500',path=other)
        with Image.open(result['path']) as im:
            self.assertEqual(im.size,(500,900))
            self.assertGreater(im.getpixel((250,50))[2],200)
            self.assertGreater(im.getpixel((250,800))[0],110)
        self.assertEqual(self.run_file('search','absent',path=other)['state'],'no_text')
        self.assertEqual(self.run_file('annotations','--page','1',path=other)['state'],'unsupported')

    def test_targeted_ocr_and_source_coordinates(self):
        for path,no in ((self.pdf,'2'),(self.picture,'1')):
            args=('ocr','--page',no,'--clip','0','.5','1','.5')
            with patch.object(contents_ocr,'recognize_png',return_value=[[.1,.2,.1,'TCP 窗口',.6]]) as engine:
                self.assertEqual(self.run_file('search','TCP','--ocr',path=path)['count'],0)
                self.assertFalse(self.run_file(*args,path=path)['reused'])
                with patch.object(render,'page_png',side_effect=AssertionError('unexpected raster')):
                    self.assertTrue(self.run_file(*args,path=path)['reused'])
                    found=self.run_file('search','tcp 窗口','--ocr',path=path)
                    self.assertEqual(found['matches'][0]['region'],[.1,.85,.6,.05])
                    self.assertEqual(found['matches'][0]['page'],int(no))
                self.assertEqual(engine.call_count,1)
                with patch.object(contents_ocr,'engine_key',return_value='updated'):
                    self.assertEqual(self.run_file('search','TCP','--ocr',path=path)['count'],0)
        self.assertEqual(self.run_file('ocr')['state'],'invalid')
        self.assertEqual(self.run_file('search','TCP','--pages','2')['state'],'no_text')

    def test_version_and_path_identity(self):
        view = self.run_file('page','1')
        other=self.pdf.parent/'copied.pdf'
        other.write_bytes(self.pdf.read_bytes())
        self.assertNotEqual(view['id'],self.run_file('inspect',path=other)['id'])
        self.run_file('search','TCP')
        old=self.pdf.stat()
        self.pdf.write_bytes(textbook(['new text']))
        os.utime(self.pdf,ns=(old.st_atime_ns,old.st_mtime_ns))
        self.assertEqual(self.run_file('search','TCP')['count'],0)
        self.assertEqual(self.run_file('page','1','--expect-version',view['version'])['state'],'changing')
        current = self.run_file('page','1')
        self.assertNotEqual(current['path'],view['path'])
        self.assertTrue(Path(view['path']).is_file())

    def test_reject_file_symlink(self):
        link=self.pdf.parent/'link.pdf'
        with redirected_link(link,self.pdf):
            self.assertEqual(self.run_file('inspect',path=link)['state'],'invalid')

    def test_reject_invalid_and_offline_sources(self):
        bad=self.pdf.with_suffix('.doc')
        bad.write_bytes(b'not a pdf')
        self.assertEqual(self.run_file('inspect',path=bad)['state'],'unsupported')
        with patch.object(policy,'placeholder',return_value=True):
            self.assertEqual(self.run_file('inspect')['state'],'cloud_only')
        with patch.object(storage,'MAX_PDF_BYTES',20):
            self.assertEqual(self.run_file('inspect')['state'],'too_large')
        with render.pdf.open(stream=self.pdf.read_bytes(),filetype='pdf') as doc:
            self.pdf.write_bytes(doc.tobytes(encryption=render.pdf.PDF_ENCRYPT_AES_256,
                                             owner_pw='owner',user_pw='open'))
        self.assertEqual(self.run_file('inspect')['state'],'locked')
        self.pdf.write_bytes(b'broken')
        self.assertEqual(self.run_file('inspect')['state'],'damaged')
        self.pdf.write_bytes(b'%PDF-1.7\n1 0 obj')
        self.assertEqual(self.run_file('inspect')['state'],'incomplete')
        self.pdf.unlink()
        self.assertEqual(self.run_file('inspect')['state'],'missing')

    def test_mid_read_change_rolls_back(self):
        def change(*args):
            self.picture.write_bytes(image((0,30,25)))
            return [[.1,.2,.1,'old',.6]]
        with patch.object(contents_ocr,'recognize_png',side_effect=change):
            self.assertEqual(self.run_file('ocr','--page','1',path=self.picture)['state'],'changing')
        self.assertEqual(self.run_file('search','old','--ocr',path=self.picture)['count'],0)

    def test_repeat_avoids_rehash_and_decode(self):
        self.run_file('inspect',path=self.picture)
        with patch.object(contents_ocr,'recognize_png',return_value=[[.1,.2,.1,'test',.6]]):
            first=self.run_file('page','1',path=self.picture)
            self.run_file('ocr',path=self.picture)
        with patch.object(images,'decode',side_effect=AssertionError('decoded twice')), \
             patch.object(file_store,'content_digest',side_effect=AssertionError('rehashed')), \
             patch.object(storage.os,'walk',side_effect=AssertionError('directory traversal')):
            self.assertEqual(self.run_file('page','1',path=self.picture)['path'],first['path'])
            self.assertTrue(self.run_file('ocr',path=self.picture)['reused'])
            self.assertEqual(self.run_file('search','test','--ocr',path=self.picture)['count'],1)
            self.assertEqual(self.run_file('inspect',path=self.picture)['pixels'],[160,100])

    def test_only_targeted_sources_and_no_query_in_cache(self):
        original = file_store.storage.open_member
        with patch.object(file_store.storage,'open_member',wraps=original) as observed:
            self.run_file('search','unique-private-query','--pages','1')
            self.assertEqual(observed.call_count,1)
            self.assertEqual(observed.call_args.args[0],Path(self.pdf.anchor))
            self.assertEqual(observed.call_args.args[1],self.pdf.relative_to(self.pdf.anchor).as_posix())
        for item in self.root.rglob('*.sqlite3'):
            self.assertNotIn(b'unique-private-query',item.read_bytes())
            self.assertNotIn(os.fsencode(self.pdf),item.read_bytes())

    def test_front_contents_and_unknown_times(self):
        from freenotes_reader.standalone import annotation_date
        for date in (None,'','D:20260230','D:20260105120070','not a date'):
            self.assertIsNone(annotation_date(date))
        self.pdf.write_bytes(textbook(['目录\n第一节 ....... 1','TCP']))
        self.assertEqual(self.run_file('outline','第一节')['matches'][0]['issue'],'offset_unknown')
        hit=self.run_file('outline','第一节','--page-offset','1')['matches'][0]
        self.assertEqual((hit['printed'],hit['page']),(1,2))

