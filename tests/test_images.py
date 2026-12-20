import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image, ImageChops

from freenotes_reader import host, reader, images
from freenotes_reader.render import PAD, pdf
from image_fixtures import gallery, image, manifest, package, placement, stroke
from test_platform import redirected_link

RED = 'Objects/Images/red.png'


class ImageTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / 'out'
        self.source = Path(tmp.name) / 'source'
        self.source.mkdir()

    def sync(self, ok=True):
        report = reader.sync(self.root, self.source, True)
        if ok:
            self.assertFalse(report['errors'], report)
        else:
            self.assertIn('fixture', report['errors'], report)
        return report

    def note(self):
        return reader.read(self.root/'state.json', {})['notes']['fixture']

    def file(self):
        return self.root / '阅读副本' / self.note()['file']

    def render(self, page=1):
        with pdf.open(self.file()) as doc:
            pix = doc[page-1].get_pixmap()
            return Image.frombytes('RGB', (pix.width, pix.height), pix.samples)

    def test_composition_order_alpha_reuse_pdf_and_ink(self):
        gallery(self.source)
        with patch.object(images, 'decode', wraps=images.decode) as decode:
            self.assertEqual(self.sync()['new_pages'], 4)
            self.assertEqual(decode.call_count, 4)
        self.assertEqual([x['object'] for x in self.note()['images']],
                         ['red', 'overlay', 'repeat', 'ref', 'turn', 'cross', 'top'])
        pic = self.render()
        self.assertEqual(pic.getpixel((PAD + 5, 50)), (0, 255, 255))
        self.assertEqual(pic.getpixel((PAD + 50, 70)), (255, 0, 0))
        self.assertEqual(pic.getpixel((PAD + 120, 95)), (0, 0, 0))
        r, g, b = pic.getpixel((PAD + 120, 85))
        self.assertTrue(120 <= r <= 130 and g == 0 and 120 <= b <= 130)
        self.assertEqual(pic.getpixel((PAD + 30, 300)), (255, 0, 0))
        with pdf.open(self.file()) as doc:
            self.assertIn('Vector background', doc[0].get_text())
            self.assertEqual(len(set(x[0] for x in doc[0].get_images())), 2)
            self.assertTrue(any(x[-1] == 'DCTDecode' for x in doc[1].get_images()))

    def test_rotation_background_cross_page_offset_and_clipping(self):
        gallery(self.source)
        self.sync()
        pic = self.render(2)
        self.assertGreater(pic.getpixel((PAD+50, 190))[1], 250)
        self.assertEqual(pic.getpixel((PAD-1, 190)), (255, 255, 255))
        self.assertEqual(pic.getpixel((PAD+140, 85)), (255, 0, 0))
        self.assertEqual(pic.getpixel((PAD+140, 175)), (0, 0, 255))
        self.assertEqual(pic.getpixel((PAD+240, 5)), (255, 0, 0))
        self.assertLess(pic.getpixel((PAD+240, 51))[2], 5)
        self.assertGreater(pic.getpixel((PAD+240, 51))[1], 250)
        self.assertEqual(self.render(3).getpixel((PAD+240, 399)), (255, 0, 0))
        self.assertEqual(self.render(4).getpixel((PAD+240, 5)), (255, 255, 255))
        self.assertIn('变换', self.note()['details'][1]['warnings'][0])

    def test_measured_bounds_placement_scale_rotation_translate_and_crop(self):
        # Independent expected bounds, measured from raster output in paper units.
        cases = [
            ((21.25, 61.75, 65.5, 103.75), (1, 0, 0, 1), (21.25, 61.75, 86.75, 165.5)),
            ((80, 100, 120, 60), (0, -1, 1, 0), (110, 70, 170, 190)),
            ((30, 60, 80, 40), (1.5, 0, 0, 2, 10, -5), (20, 35, 140, 115)),
            ((40, -15, 60, 40), (1, 0, 0, 1), (40, 0, 100, 25)),
        ]
        layers = [placement(rect=r, anchor=f'p{i}', matrix=m)
                  for i, (r, m, _) in enumerate(cases, 1)]
        package(self.source, layers, {RED: image((255, 0, 0))})
        self.sync()
        self.axis_error_percent = [0.,0.]
        for i, (_, _, expected) in enumerate(cases, 1):
            pic = self.render(i)
            bbox = ImageChops.invert(pic.getchannel('G')).getbbox()
            for axis, (actual, wanted) in enumerate(zip(bbox, expected)):
                dim, pad = (400, 0) if axis % 2 else (300, PAD)
                error = abs(actual - pad - wanted) / dim
                self.axis_error_percent[axis % 2] = max(self.axis_error_percent[axis % 2],error*100)
                self.assertLessEqual(error, .005, (i, bbox))

    def test_just_image_then_just_position_then_just_ink(self):
        book, files = gallery(self.source)
        self.sync()
        before = self.note()
        other = self.render(2)
        self.assertEqual(self.sync()['unchanged'], 1)
        key = 'Objects/Images/alpha.png'
        files[key] = image((0, 255, 0, 128))
        (book / key).write_bytes(files[key])
        manifest(book, files)
        with patch.object(images, 'decode', wraps=images.decode) as decode:
            report = self.sync()
            self.assertEqual(decode.call_count, 1)
        self.assertEqual((report['new_pages'], report['reused_pages'], report['layers']), (1, 3, 0))
        self.assertEqual(self.note()['page_keys'][1:], before['page_keys'][1:])
        self.assertEqual(self.render(2).tobytes(), other.tobytes())
        self.assertGreater(self.render().getpixel((PAD + 120, 85))[1], 120)
        data = {RED: files[RED]}
        for x in (35, 45):
            package(self.source, [placement(rect=(x, 50, 100, 80)) + stroke(), None], data)
            report = self.sync()
            self.assertEqual(report['layers'], 0)
            if x == 45:
                self.assertEqual((report['new_pages'], report['reused_pages']), (1, 1))
                self.assertEqual(self.render().getpixel((PAD+40, 70)), (255, 255, 255))
        package(self.source, [placement(rect=(45, 50, 100, 80)), None], data)
        report = self.sync()
        self.assertEqual((report['new_pages'], report['reused_pages'], report['layers']), (1, 1, 1))

    def test_invalid_image_keeps_last_good_original_and_pdf(self):
        book, files = package(self.source, [placement()], {RED: image((255, 0, 0))})
        self.sync()
        original = self.note()
        saved = self.file().read_bytes()
        path = book / RED
        path.unlink()
        self.assertEqual(self.sync(False)['warnings']['fixture'][0]['page'], 1)
        path.write_bytes(image((0, 0, 255)))
        self.assertIn('校验', self.sync(False)['errors']['fixture'])
        for bad in (b'bad data', image((255, 0, 0))[:50], image((255, 0, 0), 'JPEG')):
            package(self.source, [placement()], {RED: bad})
            self.sync(False)
        package(self.source, [placement()], {})
        self.assertIn('清单', self.sync(False)['errors']['fixture'])
        package(self.source, [placement(filename=None)], {})
        self.assertIn('字段 6', self.sync(False)['errors']['fixture'])
        self.assertEqual(self.file().read_bytes(), saved)
        self.assertEqual(self.note(), original)
        report = reader.image_report(self.root, 'fixture', original, 1, extract='red')
        self.assertEqual(Path(report['path']).read_bytes(), files[RED])

    def test_unsupported_object_has_page_and_number(self):
        package(self.source, [None, placement('other', None)], {})
        report = self.sync()
        self.assertEqual(report['warnings']['fixture'][0]['page'], 2)
        self.assertIn('other', self.note()['details'][0]['warnings'][0])
        self.assertEqual(self.note()['images'], [])
        self.assertEqual(self.sync()['warnings'], report['warnings'])

    def test_cross_page_layout_change_invalidates_only_dependent_pages(self):
        layers = [None, placement(rect=(20, 440, 80, 70)), None]
        data = {RED: image((255, 0, 0))}
        package(self.source, layers, data)
        self.sync()
        self.assertEqual(self.render(2).getpixel((PAD+60, 100)), (255, 0, 0))
        package(self.source, layers, data, heights={1: 450})
        report = self.sync()
        self.assertEqual((report['new_pages'], report['reused_pages']), (2, 1))
        self.assertEqual(self.render(2).getpixel((PAD+60, 100)), (255, 255, 255))
        self.assertEqual(self.render(2).getpixel((PAD+60, 5)), (255, 0, 0))

    def test_cache_repair_and_preserved_source_mtime(self):
        book, files = package(self.source, [placement()], {RED: image((255, 0, 0))})
        self.sync()
        cache = next((self.root/'cache'/'fixture'/'originals').iterdir())
        for corrupt in (None, b'', b'x' * len(files[RED])):
            if corrupt is None:
                cache.unlink()
            else:
                cache.write_bytes(corrupt)
            self.assertEqual(self.sync()['reused_pages'], 1)
            self.assertEqual(cache.read_bytes(), files[RED])
        path = book / RED
        st = path.stat()
        path.write_bytes(b'x' * st.st_size)
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
        self.assertIn('校验', self.sync(False)['errors']['fixture'])
        self.assertEqual(cache.read_bytes(), files[RED])

    def test_unverified_draft_cannot_read_images(self):
        book, _ = package(self.source, [placement()], {RED: image((255, 0, 0))})
        (book/'fileHash.dat').unlink()
        self.assertEqual(self.sync(False)['waiting'], 1)
        with patch('freenotes_reader.reader.time.time', return_value=10**10), \
                patch.object(images, 'decode') as decode:
            self.assertIn('清单', self.sync(False)['errors']['fixture'])
            decode.assert_not_called()
        self.assertFalse(list((self.root/'阅读副本').rglob('*.pdf')))

    def test_repeated_content_across_paths_and_parser_version(self):
        data = image((255, 0, 0), 'JPEG')
        layers = [placement('one', 'a.jpg'), placement('two', 'b.jpeg', anchor='p2')]
        package(self.source, layers, {'Objects/Images/a.jpg': data, 'Objects/Images/b.jpeg': data})
        with patch.object(images, 'decode', wraps=images.decode) as decode:
            self.sync()
            self.assertEqual(decode.call_count, 1)
        with pdf.open(self.file()) as doc:
            first = doc[0].get_images()[0][0]
            self.assertEqual(first, doc[1].get_images()[0][0])
            self.assertEqual(doc.xref_stream_raw(first), data)
        with patch('freenotes_reader.render.RENDER_VERSION', 'changed'):
            self.assertEqual(self.sync()['new_pages'], 2)

    def test_image_background_only_and_ignored_unused_asset(self):
        files = {'Images/page.png': image((5, 6, 7)), 'Objects/Images/unused.png': b'junk'}
        book, _ = package(self.source, [None], files, templates={1: 'page.png'})
        self.sync()
        self.assertEqual(self.render().getpixel((PAD+10, 10)), (5, 6, 7))
        self.assertEqual(self.note()['details'][0]['images'], 1)
        (book/'Objects/Images/unused.png').unlink()
        self.assertEqual(self.sync()['reused_pages'], 1)
        (book/'Images/page.png').unlink()
        self.assertEqual(self.sync(False)['warnings']['fixture'][0]['page'], 1)
        self.assertEqual(self.render().getpixel((PAD+10, 10)), (5, 6, 7))

    def test_transparent_pixels_and_unknown_attributes(self):
        from image_fixtures import field
        layer = (placement() + placement('clear', 'clear.png', extra=field(12, b'?'))
                 + placement('blue', 'blue.png', rect=(70, 50, 30, 30)))
        package(self.source, [layer], {
            RED: image((255, 0, 0)),
            'Objects/Images/clear.png': image((0, 0, 255, 0)),
            'Objects/Images/blue.png': image((0, 0, 255, 255)),
        })
        self.sync()
        pic = self.render()
        self.assertEqual(pic.getpixel((PAD+50, 60)), (255, 0, 0))
        self.assertEqual(pic.getpixel((PAD+80, 60)), (0, 0, 255))
        self.assertIn('裁剪', self.note()['images'][1]['warnings'][0])

    def test_image_limits_and_manifest_ambiguity(self):
        book, files = package(self.source, [placement()], {RED: image((1, 2, 3))})
        with patch.object(images, 'MAX_BOOK_BYTES', 1):
            self.assertIn('总大小', self.sync(False)['errors']['fixture'])
        with patch.object(images, 'MAX_BOOK_PIXELS', 1):
            self.assertIn('总像素', self.sync(False)['errors']['fixture'])
        with patch.object(images, 'MAX_PLACEMENTS', 0):
            self.assertIn('数量', self.sync(False)['errors']['fixture'])
        index = book / 'fileHash.dat'
        index.write_bytes(index.read_bytes() * 2)
        self.assertIn('重复', self.sync(False)['errors']['fixture'])
        manifest(book, files)
        self.assertEqual(self.sync()['updated'], 1)

    def test_bounded_summary_and_page_specific_lookup(self):
        layer = b''.join(placement(f'item{i}', None) for i in range(11))
        package(self.source, [layer, placement(anchor='p2')], {RED: image((255, 0, 0))})
        self.sync()
        note = self.note()
        brief = reader.image_report(self.root, 'fixture', note, 1)
        self.assertEqual((brief['count'], brief['warning_count'], len(brief['warnings'])), (0, 11, 10))
        self.assertEqual(len(reader.image_report(self.root, 'fixture', note, 1, details=True)['warnings']), 11)
        with self.assertRaises(ValueError):
            reader.image_report(self.root, 'fixture', note, 1, extract='red')

    def test_path_escape_limits_and_invalid_transforms(self):
        data = image((1, 2, 3))
        for layer in (placement(filename='../escape.png'), placement(filename='x.gif'),
                      placement(rect=(0, 0, float('nan'), 5)), placement(matrix=(0, 0, 0, 0)),
                      placement(anchor='missing'), placement() + placement()):
            package(self.source, [layer], {RED: data})
            self.assertIn('第 1 页', self.sync(False)['errors']['fixture'])
        book, _ = package(self.source, [placement()], {RED: data})
        with patch('freenotes_reader.render.MAX_IMAGE_BYTES', len(data) - 1):
            self.sync(False)
        with patch.object(images, 'MAX_PIXELS', 10):
            self.sync(False)
        path = book / RED
        other = self.source / 'other.png'
        path.rename(other)
        with redirected_link(path,other):
            self.sync(False)
        path.parent.rmdir()
        with redirected_link(path.parent,self.source):
            self.sync(False)
        self.assertEqual(other.read_bytes(), data)

    def test_cli_original_is_exact_offline_and_limited(self):
        data = image((255, 0, 0), 'JPEG', split=True, orientation=6)
        book, _ = package(self.source, [b''.join(placement(f'obj{i}', 'x.jpg') for i in range(11))],
                          {'Objects/Images/x.jpg': data})
        self.sync()
        book.rename(self.source / 'offline')
        def cli(*args):
            output = io.StringIO()
            with patch.object(reader, 'ROOT', self.root), patch('sys.argv', ['reader', *args]), \
                    contextlib.redirect_stdout(output):
                reader.main()
            return output.getvalue().strip()
        command = ('images', 'fix', '--page', '1')
        result = json.loads(cli(*command))
        self.assertEqual(result['next_offset'], 10)
        self.assertEqual(len(result['images']), 10)
        self.assertNotIn('resource', result['images'][0])
        item = json.loads(cli(*command, '--details', '--offset', '10'))['images'][0]
        self.assertEqual(item['orientation'], 6)
        original = json.loads(cli(*command, '--extract', 'obj0'))
        self.assertEqual(Path(original['path']).read_bytes(), data)
        self.assertEqual((original['id'], original['page']), ('fixture', 1))
        with Image.open(cli('page', 'fix', '1', '--width', '352')) as pic:
            self.assertGreater(pic.getpixel((PAD+70, 70))[2], 240)
        with self.assertRaises(ValueError):
            cli(*command, '--extract', '../x')
        with self.assertRaises(ValueError):
            cli('images', 'fix', '--page', '2')
        next((self.root/'cache'/'fixture'/'originals').iterdir()).write_bytes(b'bad')
        with self.assertRaises(ValueError):
            cli(*command, '--extract', 'obj0')

    def test_sync_lock_missing_page_offline_and_local_edit(self):
        book, files = gallery(self.source)
        self.sync()
        path = self.file()
        with host.lock_file(self.root/'poll.lock') as lock:
            host.try_lock(lock)
            self.assertIn('另一进程', self.sync_locked())
        layer = book/'FNPages/p1.dat'
        layer.unlink()
        self.sync(False)
        layer.write_bytes(files['FNPages/p1.dat'])
        self.assertIn('source', reader.sync(self.root, self.source/'offline', True)['errors'])
        path.write_bytes(b'user edit')
        self.assertIn('改动', self.sync(False)['errors']['fixture'])
        self.assertEqual(path.read_bytes(), b'user edit')

    def sync_locked(self):
        return reader.sync(self.root, self.source, True)['status']
