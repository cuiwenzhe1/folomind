"""Synthetic paginated packages. No sample is read from a user directory."""
import io
from pathlib import Path
import struct

from PIL import Image
import pymupdf as pdf

from freenotes_reader.wire import qxor
from test_baseline import field, varint


def number(key, value):
    return varint(key * 8) + varint(value)


def vector(*values):
    return b''.join(varint(8*i + 5) + struct.pack('<f', v)
                    for i, v in enumerate(values, 1) if v)


def image(color, fmt='PNG', size=(60, 40), *, split=False, orientation=None):
    im = Image.new('RGBA' if len(color) == 4 else 'RGB', size, color)
    if split:
        im.paste((0, 0, 255), (0, 0, size[0]//2, size[1]))
    out = io.BytesIO()
    opts = {}
    if orientation is not None:
        exif = Image.Exif()
        exif[274] = orientation
        opts['exif'] = exif
    im.save(out, format=fmt, **opts)
    return out.getvalue()


def reference(filename):
    key, ext = filename.rsplit('.', 1)
    return field(1, b'ref') + field(2, key.encode()) + field(3, ext.encode())


def placement(key='red', filename='red.png', rect=(30, 50, 120, 80), *,
              anchor='p1', matrix=(1, 0, 0, 1), extra=b''):
    frame = field(1, vector(*rect[:2])) + field(2, vector(*rect[2:]))
    ref = field(7, field(2, reference(filename))) if filename else field(6, b'')
    obj = (field(1, key.encode()) + number(2, 1) + field(4, frame)
           + field(5, vector(*matrix)) + ref + field(9, vector(1, 1)) + extra)
    item = field(1, key.encode()) + field(2, field(1, obj) + field(2, anchor.encode()))
    return field(4, item)


def stroke():
    pts = b''.join(field(2, field(1, vector(x, 95)) + field(3, vector(8)))
                   for x in (40, 200))
    s = field(2, number(2, 255)) + field(3, vector(1, 0, 0, 1)) + field(4, pts)
    return field(3, field(2, field(1, s) + field(2, b'p1')))


def pdf_background():
    with pdf.open() as doc:
        page = doc.new_page(width=300, height=400)
        page.draw_rect(page.rect, fill=(0, 1, 1))
        page.insert_text((35, 30), 'Vector background')
        return doc.tobytes()


def page(desc, i, template, height):
    key = f'p{i}'.encode()
    if template == 'pdf':
        bg = field(4, field(2, b'base'))
    elif isinstance(template, int):
        bg = field(4, field(2, b'base') + number(3, template))
    elif template:
        bg = field(5, field(4, field(2, reference(template))))
    else:
        bg = field(5, field(3, b''))
    info = field(1, key) + bg + (field(6, key) if desc is not None else b'')
    layout = field(1, vector(300, height)) + field(5, key)
    return field(1, info), field(3, layout)


def manifest(book, files):
    data = b''.join(field(1, field(1, f'/{book.name}/{k}'.encode()) + field(2, qxor(v)))
                    for k, v in files.items())
    (book / 'fileHash.dat').write_bytes(data)


def package(source, layers, assets, *, templates=None, heights=None):
    book = Path(source) / 'fixture.frnote'
    book.mkdir(exist_ok=True)
    files = dict(assets)
    pages, sizes = [], []
    for i, layer in enumerate(layers, 1):
        desc, size = page(layer, i, (templates or {}).get(i), (heights or {}).get(i, 400))
        pages.append(desc)
        sizes.append(size)
        if layer is not None:
            files[f'FNPages/p{i}.dat'] = field(2, f'p{i}'.encode()) + layer
    files.update({
        'document.dat': field(2, b'fixture') + field(4, b''.join(pages)),
        'layout.dat': field(1, b'fixture') + b''.join(sizes),
        'metadata.dat': field(1, b'fixture') + field(3, b'Image fixture'),
    })
    for name, data in files.items():
        path = book / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(data)
    manifest(book, files)
    return book, files


def gallery(source):
    return package(source, [
        placement() + placement('overlay', 'alpha.png', (100, 70, 100, 100))
        + placement('repeat', 'red.png', (20, 260, 75, 90)) + stroke(),
        placement('turn', 'split.png', (80, 100, 120, 60), anchor='p2', matrix=(0, -1, 1, 0))
        + placement('cross', 'red.png', (200, 380, 80, 70)),
        placement('top', 'red.png', (200, 380, 80, 70), anchor='p3'),
        None,
    ], {
        'Objects/Images/red.png': image((255, 0, 0)),
        'Objects/Images/alpha.png': image((0, 0, 255, 128)),
        'Objects/Images/split.png': image((255, 0, 0), split=True),
        'Objects/Images/unused.png': b'not an image',
        'Images/paper.jpeg': image((255, 255, 0), 'JPEG', (75, 100)),
        'PDFs/base.pdf': pdf_background(),
    }, templates={1: 'pdf', 2: 'paper.jpeg'})
