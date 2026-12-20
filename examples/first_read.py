"""Render a generated two-day Freenotes example. No personal input or live profile."""
import base64
import contextlib
from datetime import datetime
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

PROJECT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(PROJECT / name) for name in ('src', 'tests')]
import pymupdf as pdf
from freenotes_reader import host, reader, render
from image_fixtures import field, number, vector, package, placement
from test_policy import tree

DAY = '2026-01-02'
BLUE, BLACK, GREY = (0.2, 0.36, 0.95), (0.08, 0.11, 0.18), (0.32, 0.38, 0.48)


def label(page, x, y, text, size=10, color=BLACK, font='china-s'):
    page.insert_text((x, y), text, fontsize=size, fontname=font, color=color)


def paper():
    with pdf.open() as doc:
        p = doc.new_page(width=300, height=400)
        label(p, 18, 25, 'NETWORKS    /    04                                  TCP     01', 9, BLUE, 'hebo')
        label(p, 18, 56, 'TCP 流量控制', 18)
        label(p, 18, 78, '接收方通告的窗口，还能放下多少字节？', 10, GREY)
        label(p, 18, 188, '先看接收方通告的窗口大小。', 10)
        label(p, 18, 218, '再减去已经发出、还没确认的字节数。', 10)
        p.draw_line((18, 246), (282, 246), color=(.83, .86, .92), width=.6)
        label(p, 18, 273, '随堂练习', 12, BLUE)
        label(p, 18, 297, '只考虑流量控制，发送方还能发多少字节？', 10)
        for x, option in [(18, 'A    2 KB'), (112, 'B    4 KB'), (208, 'C    6 KB')]:
            label(p, x, 332, option, 12, BLACK, 'hebo')
        label(p, 18, 382, 'FoloMind    /    SYNTHETIC SAMPLE', 8, GREY, 'helv')
        p = doc.new_page(width=300, height=400)
        label(p, 18, 50, 'UDP 数据报', 18)
        return doc.tobytes()


def slide():
    with pdf.open() as doc:
        p = doc.new_page(width=264, height=72)
        p.draw_rect(p.rect, color=None, fill=(.94, .96, 1))
        label(p, 12, 18, '接收窗口  6 KB', 10, BLUE)
        for i in range(6):
            x = 12 + i * 40
            p.draw_rect((x, 26, x+37, 42), color=None, fill=BLUE if i < 2 else (.76,.82,1))
        label(p, 12, 61, '已发未确认  2 KB', 9)
        label(p, 187, 61, '可用  ? KB', 9)
        return p.get_pixmap(matrix=pdf.Matrix(4, 4)).tobytes('png')


def ink(points, day=None):
    data = b''.join(field(2, field(1, vector(x,y)) + field(3, vector(1.65))) for x,y in points)
    if day:
        stamp = int(datetime(2026, 1, day, 12, tzinfo=render.TZ).timestamp())
        data += field(3, number(1, stamp))
    line = field(2, number(2, 0x264AC9FF)) + field(3, vector(1,0,0,1)) + field(4, data)
    return field(3, field(2, field(1, line) + field(2, b'p1')))


def sample(src):
    layer = placement(rect=(18, 94, 264, 72))
    layer += ink([(18,61),(51,60),(84,62),(117,60)], 1)
    layer += ink([(20,192),(48,193),(78,191),(125,192)], 2)
    layer += ink([(139,183),(144,189),(150,179),(157,174)], 2)
    layer += ink([(145,314),(124,313),(108,318),(104,329),(111,339),
                  (136,342),(161,339),(171,330),(165,320),(149,315),(135,314)], 2)
    layer += ink([(20,223),(60,222),(98,224),(140,222)])
    package(src, [layer, None], {'PDFs/base.pdf':paper(), 'Objects/Images/red.png':slide()},
            templates={1:0, 2:1})
    tree(src, [('fixture', '课程/网络', '流量控制')])


def snapshot(src):
    return {p.relative_to(src): hashlib.sha256(p.read_bytes()).digest()
            for p in src.rglob('*') if p.is_file()}


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


def demo(base):
    src, root = base/'input', base/'workspace'
    src.mkdir()
    sample(src)
    before = snapshot(src)

    def cli(*args):
        buf = io.StringIO()
        with patch.object(reader, 'ROOT', root), patch.object(sys, 'argv', ['reader', *args]), \
                patch.dict(os.environ, {}, clear=True), contextlib.redirect_stdout(buf):
            reader.main()
        return json.loads(buf.getvalue())

    def trial(*args):
        return cli('trial', *args)

    cli('policy', 'priority', '--folder', '课程')
    trial('setup', str(src))
    trial('search')
    trial('index', 'fixture', '--pages', '1-2')
    hit, = trial('search', '--body', 'TCP 流量控制', '--day', DAY)['matches']
    check(hit['page'] == 1 and hit['source'] == 'pdf_text', '正文与日期联合查页失败')
    page = trial('inspect', 'fixture', '--page', '1')
    check(page['state'] == 'verified_local' and page['days'] == ['2026-01-01', DAY], '本页校验失败')
    version = ['--expect-version', page['version']]
    areas = trial('regions', 'fixture', '1', '--day', DAY, '--context', *version)
    check(areas['hits'] == {DAY:3} and areas['undated'] == 1 and
          [a['strokes'] for a in areas['regions']] == [1,1,1], '日期或区域数不符')
    check(areas['regions'][0]['nearby_images'], '缺少相邻题图')

    check(any('还能发多少字节' in t['snippet'] and not t.get('check_full_page')
              for t in areas['regions'][-1].get('nearby_text',[])), '缺少选项上方的练习题干')

    def view(*args):
        result = trial('page', 'fixture', '1', '--json', '--width', '1056', *version, *args)
        path = Path(result['path']).resolve()
        check(path.is_relative_to(root) and result['version'] == page['version'], '预览版本不符')
        return path.read_bytes()

    images = [view(), view('--mark-day', DAY)]
    check(images[0] != images[1], '高亮图与原图完全相同')
    images.extend(view('--clip', *map(str, a['clip'])) for a in areas['regions'])
    check(before == snapshot(src), '模拟笔记发生了变化')
    return images


def export(images):
    # Only the synthetic images leave the sandbox. No paths or debug output.
    template = Path(__file__).with_name('first_read.html').read_text(encoding='utf-8')
    for key, data in zip(('plain', 'marked', 'tick', 'line', 'answer'), images, strict=True):
        check(template.count('{{' + key + '}}') == 1, '示例模板缺少图像位置')
        template = template.replace('{{' + key + '}}', base64.b64encode(data).decode('ascii'))
    template = template.replace('{{version}}', render.VERSION)
    folder = PROJECT / 'preview'
    check(not host.redirected(folder), '请使用普通的 preview 目录')
    folder.mkdir(exist_ok=True)
    # Do not overwrite an earlier preview or follow an existing file link.
    with tempfile.NamedTemporaryFile('w', encoding='utf-8', prefix='first-read-',
                                     dir=folder, suffix='.html', delete=False) as output:
        output.write(template)
    print('第 1 页 · 1 月 2 日 3 笔 · 3 个区域 · 1 笔日期不明 · 模拟原件未变')
    print(Path(output.name).relative_to(PROJECT))


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as scratch:
        export(demo(Path(scratch).resolve()))
