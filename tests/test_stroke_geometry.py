"""Synthetic pen encodings, independent of personal notes and export files."""
import struct
import unittest

from freenotes_reader.render import PAD, ink_layer, pdf
from image_fixtures import field, number, vector


def synthetic_layer(typ, size, *, marker=3, shape=None):
    pen = number(1, typ) + number(2, 255)
    path = b''.join(field(2, field(1, vector(x, y)) + field(3, vector(size, size)))
                    for x, y in ((25, 50), (50, 65), (75, 50)))
    if marker is not None:
        path += number(6, marker)
    if shape is not None:
        path += field(4, number(1, 1001) + field(2, shape) + vector(0, 0, size) + number(5, 0))
    stroke = field(2, pen) + field(3, vector(1, 0, 0, 1)) + field(4, path)
    return field(2, b'p') + field(3, field(2, field(1, stroke) + field(2, b'p')))


def render_stroke(*args, **kwargs):
    raw = synthetic_layer(*args, **kwargs)
    data, info = ink_layer(raw, b'p', 100, 100, {b'p': 0})
    with pdf.open(stream=data, filetype='pdf') as doc:
        return doc[0].get_drawings()[0], doc[0].get_pixmap(), info['warnings']


class StrokeGeometryTests(unittest.TestCase):
    def test_radius_and_legacy_fallback(self):
        for typ, size, marker, width in [(0, 2.5, 3, 1), (1, 2.75, 3, 1.5),
                                         (2, 8, 3, 12), (0, 3, None, 2.49),
                                         (2, 8, 1, 8), (1, 1, 3, .83)]:
            with self.subTest(typ=typ, size=size, marker=marker):
                line, _, warnings = render_stroke(typ, size, marker=marker)
                self.assertAlmostEqual(line['width'], width, places=4)
                self.assertFalse(warnings)

    def test_explicit_endpoints_override_bent_samples(self):
        _, pic, warnings = render_stroke(2, 5, shape=struct.pack('<4d', 25, 50, 75, 50))
        self.assertEqual(pic.pixel(PAD+50, 50), (0, 0, 0))
        self.assertEqual(pic.pixel(PAD+50, 65), (255, 255, 255))
        self.assertFalse(warnings)

    def test_unknown_shape_warns_and_invalid_coordinates_fail(self):
        _, pic, warnings = render_stroke(1, 4, shape=b'?' * 48)
        self.assertIn('几何笔迹', warnings[0])
        self.assertEqual(pic.pixel(PAD+50, 65), (0, 0, 0))
        with self.assertRaisesRegex(ValueError, '直线坐标'):
            render_stroke(1, 4, shape=struct.pack('<4d', 25, 50, float('nan'), 80))
