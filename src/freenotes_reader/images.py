"""Image references in paginated notebooks, in top-left paper coordinates."""
from dataclasses import asdict, dataclass
import io
import math
from pathlib import Path

from PIL import Image, ImageOps
import pymupdf as pdf

from . import host
from . import policy
from .storage import MAX_IMAGE_BYTES, atomic, read_member
from .wire import F, digest, require, safe_id

FORMATS = {'png': 'PNG', 'jpg': 'JPEG', 'jpeg': 'JPEG'}
MAX_PIXELS = 25_000_000
MAX_SIDE = 16_384
MAX_BOOK_BYTES = 256 * 1024**2
MAX_BOOK_PIXELS = 120_000_000
MAX_PLACEMENTS = 512
IDENTITY = (1, 0, 0, 1, 0, 0)


class PageIssue(ValueError):
    """An incomplete conversion. Never replace a verified copy on this error."""

    def __init__(self, page, message):
        self.page = page
        self.warning = message
        super().__init__(f'第 {page} 页 {message}')


@dataclass(frozen=True)
class Placement:
    page: int
    object: str
    resource: str
    rect: tuple[float, float, float, float]  # x, y, width, height before the transform
    matrix: tuple[float, float, float, float, float, float] = IDENTITY
    offset_y: float = 0
    kind: str = 'image'
    warnings: tuple[str, ...] = ()

    def pdf_matrix(self, pad, height):
        # Map the unit PDF image (origin at bottom left) into the paper.
        # Rotate about the untransformed rectangle centre in top-left axes.
        x, y, w, h = self.rect
        a, b, c, d, tx, ty = self.matrix
        cx = pad + x + w / 2 + tx
        cy = y + h / 2 + ty + self.offset_y
        return (a*w, -b*w, -c*h, d*h,
                cx - a*w/2 + c*h/2, height - cy + b*w/2 - d*h/2)


def resource_name(ref, directory):
    key = safe_id(ref[2])
    ext = safe_id(ref[3])
    require(ext.lower() in FORMATS, '图片扩展名不支持')
    return f'{directory}/{key}.{ext}'


def original_name(item):
    """The cache key is independent of the notebook's filename and object ID."""
    sha = item['sha256']
    require(len(sha) == 64 and all(c in '0123456789abcdef' for c in sha), '原图索引异常')
    ext = Path(item['resource']).suffix[1:].lower()
    require(ext in FORMATS, '原图扩展名异常')
    return sha + ('.png' if ext == 'png' else '.jpg')


def background(raw, page, width, height):
    try:
        ref = F(raw)
        path = resource_name(ref, 'Images')
        warnings = ('图片底图含未知变换，需核对',) if ref.get(7) or ref.get(8) else ()
        return Placement(page, safe_id(ref[1]), path, (0, 0, width, height),
                         kind='background', warnings=warnings)
    except (KeyError, ValueError) as exc:
        raise PageIssue(page, f'图片底图字段 5/4/2 无效 ({exc})') from exc


def object_geometry(obj):
    frame = F(obj[4])
    pos, size = F(frame[1]), F(frame[2])
    rect = (pos.get(1, 0), pos.get(2, 0), size[1], size[2])
    m = F(obj[5]) if 5 in obj else {1: 1, 4: 1}
    matrix = tuple(m.get(i, 0) for i in range(1, 7))
    a, b, c, d = matrix[:4]
    require(all(math.isfinite(v) and abs(v) <= 1e6 for v in rect + matrix)
            and min(rect[2:]) > 0, '图片坐标或尺寸异常')
    require(max(map(abs, (a, b, c, d))) <= 1000 and abs(a*d - b*c) > 1e-8
            and max(abs(a)*rect[2] + abs(c)*rect[3], abs(b)*rect[2] + abs(d)*rect[3]) <= 1e6,
            '图片变换异常')
    return rect, matrix, frame, m


def parse_object(raw, page, number, page_id, offsets):
    """Return a placement or a locatable warning for an unsupported object."""
    label = f'字段 4 第 {number} 个对象'
    try:
        entry = F(raw)
        key = safe_id(entry[1])
        label = f'对象 {key}'
        anchor = F(entry[2])
        obj = F(anchor[1])
        require(obj[1] == entry[1], '对象编号不一致')
        if 7 not in obj:
            kind = '文本对象 (字段 6)' if 6 in obj else (
                '全屏输入 (字段 10)' if 10 in obj else '未知对象 (缺少字段 7)')
            return None, f'{label} 未渲染{kind}'
        payload = F(obj[7])
        source = F(payload[2])
        resource = resource_name(source, 'Objects/Images')
        rect, matrix, frame, m = object_geometry(obj)
        dy = offsets[anchor[2]] - offsets[page_id]
        warnings = []
        if matrix != IDENTITY:
            warnings.append('非单位变换按矩形中心计算，需核对')
        if ((obj.get(9) and F(obj[9]) != {1: 1, 2: 1}) or set(m) - set(range(1, 7))
                or set(obj) - {1, 2, 3, 4, 5, 7, 8, 9, 11} or set(payload) - {1, 2}
                or set(source) - {1, 2, 3} or set(frame) - {1, 2}):
            warnings.append('含未知图片属性，裁剪或外观需核对')
        return Placement(page, key, resource, rect, matrix, dy, warnings=tuple(warnings)), None
    except (ValueError, TypeError, KeyError) as exc:
        reason = str(exc) if isinstance(exc, ValueError) else '缺少位置、资源或锚点'
        raise PageIssue(page, f'{label} 图片解析失败 ({reason})') from exc


def decode(data, expected):
    """Validate both container and pixels. Keep JPEG bytes unless EXIF rotates."""
    with Image.open(io.BytesIO(data), formats=['PNG', 'JPEG']) as im:
        require(im.format == expected, '实际格式与扩展名不符')
        w, h = im.size
        require(0 < min(w, h) and max(w, h) <= MAX_SIDE and w*h <= MAX_PIXELS, '像素尺寸超限')
        require(not getattr(im, 'is_animated', False), '不支持动态图片')
        im.verify()
    with Image.open(io.BytesIO(data), formats=[expected]) as im:
        im.load()
        orientation = im.getexif().get(274, 1)
        require(orientation in range(1, 9), 'EXIF 方向异常')
        if orientation != 1:
            out = io.BytesIO()
            ImageOps.exif_transpose(im).convert('RGBA').save(out, 'PNG')
            data = out.getvalue()
    return (w, h), orientation, data


class ImageStore:
    """One validated source per path and one embedded image per content hash."""

    def __init__(self, book, cache, previous=()):
        self.book = book
        self.root = cache / 'originals'
        require(not host.redirected(self.root), '原图缓存目录异常')
        self.by_path = {}
        self.assets = {}
        self.xrefs = {}
        self.previous = {original_name(item): item for item in previous}
        self.total_bytes = self.total_pixels = 0

    def _load(self, ref, data, sha, fmt):
        self.total_bytes += len(data)
        require(self.total_bytes <= MAX_BOOK_BYTES, '单本图片总大小超限')
        filename = original_name(dict(sha256=sha, resource=ref.resource))
        old = self.previous.get(filename)
        # Reuse dimensions only after rechecking the source against both the
        # current manifest and the SHA-256 validated by this decoder version.
        if old and old['orientation'] == 1:
            pixels, orientation, stream = tuple(old['pixels']), 1, data
        else:
            pixels, orientation, stream = decode(data, fmt)
        self.total_pixels += pixels[0] * pixels[1]
        require(self.total_pixels <= MAX_BOOK_PIXELS, '单本图片总像素超限')
        dest = self.root / filename
        require(not host.redirected(dest), '原图缓存路径异常')
        if (not dest.exists() or dest.stat().st_size != len(data)
                or digest(read_member(self.root, filename, MAX_IMAGE_BYTES)) != sha):
            atomic(dest, data)
        self.assets[sha] = (fmt, pixels, orientation, stream)

    def resolve(self, ref):
        if ref.resource in self.by_path:
            return self.by_path[ref.resource]
        try:
            require(ref.resource in self.book.hashes, '清单中缺少图片')
            data = self.book.get(ref.resource)
            sha = self.book.tokens[ref.resource]
            fmt = FORMATS[Path(ref.resource).suffix[1:].lower()]
            if sha not in self.assets:
                self._load(ref, data, sha, fmt)
            actual, pixels, orientation, _ = self.assets[sha]
            require(fmt == actual, '实际格式与扩展名不符')
            item = dict(sha256=sha, pixels=pixels, orientation=orientation)
            self.by_path[ref.resource] = item
            return item
        except policy.CloudOnly:
            raise
        except Exception as exc:
            reason = str(exc) if isinstance(exc, ValueError) else '文件缺失、路径异常或解码失败'
            raise PageIssue(ref.page, f'对象 {ref.object} 图片不可用 ({reason})') from exc

    def draw(self, sheet, ref, pad):
        sha = self.by_path[ref.resource]['sha256']
        stream = self.assets[sha][3]
        height = sheet.rect.height
        # insert_image registers the XObject, including the PNG soft mask.
        # Wrap only its unit-square stream in our affine transform. The page
        # media box clips overflow, preserving the same side margins as ink.
        unit = pdf.Rect(0, height - 1, 1, height)
        xref = self.xrefs.get(sha, 0)
        self.xrefs[sha] = sheet.insert_image(unit, stream=None if xref else stream,
                                             xref=xref, keep_proportion=False)
        doc = sheet.parent
        content = sheet.get_contents()[-1]
        matrix = ' '.join(f'{v:.8f}' for v in ref.pdf_matrix(pad, height))
        doc.update_stream(content, f'q {matrix} cm\n'.encode() + doc.xref_stream(content) + b'\nQ\n')

    def records(self, refs):
        return [{**asdict(ref), **self.resolve(ref)} for ref in refs]
