"""An offline smoke test. No user account, notebook or model is needed."""
import os
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from freenotes_reader.reader import discover, sync
from freenotes_reader.render import ROOT, pdf, qxor


def varint(value):
    out = bytearray()
    while value >= 128:
        out.append((value & 127) | 128)
        value >>= 7
    return bytes(out) + bytes([value])


def field(number, data):
    return varint(number * 8 + 2) + varint(len(data)) + data


def sample(folder):
    """Build one synthetic page and a matching QuickXorHash manifest."""
    ident = b"fixture"
    book = folder / "fixture.frnote"
    book.mkdir()
    page_id = field(1, b"page")
    size = b"\x0d" + struct.pack("<f", 300) + b"\x15" + struct.pack("<f", 450)
    files = {
        "metadata.dat": field(1, ident) + field(3, "示例".encode()),
        "document.dat": field(2, ident) + field(4, field(1, page_id + field(5, field(3, b"")))),
        "layout.dat": field(1, ident) + field(3, field(1, size) + field(5, b"page")),
    }
    manifest = bytearray()
    for name, data in files.items():
        (book / name).write_bytes(data)
        key = f"/{book.name}/{name}".encode()
        manifest.extend(field(1, field(1, key) + field(2, qxor(data))))
    (book / "fileHash.dat").write_bytes(manifest)
    return book


class ReaderTests(unittest.TestCase):
    def test_private_defaults(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(discover())
        base = Path(__file__).resolve().parents[1]
        if base.name == 'diagnostics' and (base/'manifest.json').is_file():
            base = base.parent
        self.assertEqual(ROOT, base / ".local")

    def test_reject_nested_output_before_writing(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp)
            with self.assertRaises(ValueError):
                sync(source / "out", source, True)
            self.assertFalse((source / "out").exists())

    def test_render_reuse_and_preserve(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, dest = Path(tmp) / "notebooks", Path(tmp) / "reader"
            source.mkdir()
            book = sample(source)
            first = sync(dest, source, True)
            self.assertEqual(first["updated"], 1, first)
            file = next((dest / "阅读副本").glob("*.pdf"))
            saved = file.read_bytes()
            with pdf.open(file) as doc:
                self.assertEqual(len(doc), 1)
                self.assertEqual(doc.metadata["title"], "示例")
                self.assertEqual(doc[0].get_pixmap().height, 450)
            stamp = file.stat().st_mtime_ns
            self.assertEqual(sync(dest, source, True)["unchanged"], 1)
            self.assertEqual(file.stat().st_mtime_ns, stamp)
            (book / "metadata.dat").write_bytes(b"partial")
            self.assertIn("fixture", sync(dest, source, True)["errors"])
            self.assertEqual(file.read_bytes(), saved)
