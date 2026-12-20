"""No cloud access. Selection, per-page reads and disk limits on synthetic books."""
import contextlib
from datetime import date, timedelta
import io
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from freenotes_reader import host, demand, policy, reader, render
from freenotes_reader.wire import qxor, qxor_blocks
from image_fixtures import gallery, image, manifest, package, placement
from test_baseline import field
from test_platform import redirected_link

TODAY = date(2026, 1, 10)


def tree(folder, rows):
    """rows contains (identifier, folder path, title) triples."""
    paths = {}
    result = bytearray()
    for key, path, title in rows:
        parent = b''
        for part in path.split('/') if path else ():
            if (parent,part) not in paths:
                child = f'f{len(paths)}'.encode()
                paths[parent,part] = child
                data = field(1,child) + field(2,parent) + field(4,part.encode())
                result.extend(field(2,data))
            parent = paths[parent,part]
        result.extend(field(3, field(1,key.encode()) + field(2,parent) + field(4,title.encode())))
    (folder/'foldertree.frdata').write_bytes(result)


class SelectionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)/'dev'
        self.src = Path(tmp.name)/'input'
        self.src.mkdir()
        self.book, self.files = gallery(self.src)
        tree(self.src,[('fixture','课程/网络','流量控制')])

    def cli(self,*args,online=True):
        out = io.StringIO()
        env = {'FREENOTES_SOURCE':str(self.src)} if online else {}
        with patch.object(reader,'ROOT',self.root), patch('sys.argv',['reader',*args]), \
                patch.dict(os.environ,env,clear=True), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(io.StringIO()):
            reader.main()
        text = out.getvalue().strip()
        return Path(text) if args[0]=='page' else json.loads(text)

    def sync(self):
        return self.cli('sync','--now','--brief')

    def test_plan_read_only_and_no_hidden_package_reads(self):
        self.assertFalse(self.root.exists())
        self.cli('plan')
        self.assertFalse(self.root.exists())
        self.cli('policy','auto')
        self.cli('policy','demand','--folder','课程')
        with patch.object(reader,'fingerprint',side_effect=AssertionError), \
                patch.object(render.Book,'__init__',side_effect=AssertionError), \
                patch.object(policy,'estimate',side_effect=AssertionError):
            self.assertEqual(self.cli('plan')['totals']['demand'],1)
            self.assertEqual(self.sync()['updated'],0)
            row, = self.cli('search','流量')['matches']
            self.assertEqual(row['folder'],'课程/网络')
            self.assertEqual(row['mode'],'demand')
            self.assertEqual(self.cli('search','--day','2026-01-10')['date_unindexed'],1)
            self.assertEqual(self.cli('storage')['saved'],0)
        self.assertFalse(list(self.root.rglob('*.pdf')))

    def test_folder_boundary_and_note_override(self):
        self.cli('policy','skip')
        self.cli('policy','priority','--folder','课程')
        self.cli('policy','demand','--folder','课程/网络')
        self.assertEqual(self.cli('plan')['matches'][0]['mode'],'demand')
        self.cli('policy','full','--id','fixture')
        self.assertEqual(self.sync()['updated'],1)
        self.cli('policy','inherit','--id','fixture')
        self.assertEqual(self.sync()['selection']['demand'],1)
        tree(self.src,[('fixture','课程表/网络','流量控制')])
        self.assertEqual(self.sync()['selection']['skip'],1)
        self.assertEqual(self.cli('search')['count'],0)
        self.assertEqual(self.cli('list')['count'],0)
        with self.assertRaises(ValueError):
            self.cli('page','fix','1','--saved')
        self.assertEqual(len(list((self.root/'阅读副本').glob('*.pdf'))),1)

    def test_unresolved_folder_rule_does_not_trigger_full_conversion(self):
        self.cli('policy','full')
        self.cli('policy','skip','--folder','课程')
        (self.src/'foldertree.frdata').unlink()
        self.assertEqual(self.cli('plan')['matches'][0]['reason'],'unknown_folder')
        self.assertEqual(self.sync()['updated'],0)
        (self.src/'foldertree.frdata').write_bytes(b'broken')
        self.assertEqual(self.sync()['errors'],1)
        self.assertFalse(list(self.root.rglob('*.pdf')))

    def test_frequency_counts_days_only_and_manual_mode_wins(self):
        self.cli('policy','auto')
        with patch.object(reader,'today',return_value=TODAY):
            self.sync()
            self.cli('search')
            self.cli('images','fix','--page','1')
            self.assertFalse(policy.history(self.root))
            for _ in range(2):
                self.cli('page','fix','2')
            self.assertEqual(self.sync()['selection']['demand'],1)
        with patch.object(reader,'today',return_value=TODAY+timedelta(days=1)):
            self.cli('images','fix','--page','1','--extract','red')
            self.assertEqual(self.sync()['updated'],1)
            self.cli('policy','demand','--folder','课程')
            self.assertEqual(self.sync()['selection']['demand'],1)
            self.cli('policy','auto','--folder','课程')
        with patch.object(reader,'today',return_value=TODAY+timedelta(days=15)):
            self.assertEqual(self.sync()['selection']['demand'],1)
            self.assertTrue(self.cli('page','fix','1','--saved',online=False).exists())

    def test_priority_size_pin_and_budget(self):
        self.cli('policy','priority','--book-mib','1','--budget-mib','1')
        (self.book/'PDFs'/'large.pdf').write_bytes(b'0'*(policy.MIB+1))
        self.assertEqual(self.cli('plan')['matches'][0]['reason'],'large')
        self.assertEqual(self.sync()['updated'],0)
        self.cli('policy','full','--id','fixture')
        self.assertEqual(self.sync()['updated'],1)
        sizes={'old':{'local':[policy.MIB,0,0]}}
        cfg={'default':'priority'}
        limits={'book_mib':8, 'budget_mib':1}
        rows=policy.plan([self.book],{},{},sizes,cfg,{},limits,TODAY)
        self.assertEqual(rows['fixture']['reason'],'budget')

    def test_resource_defaults_and_invalid_config(self):
        with patch.object(policy.os,'sysconf',create=True,side_effect=[2**21,4096]), \
                patch.object(policy.shutil,'disk_usage',return_value=shutil.disk_usage(self.src)._replace(free=1000*policy.MIB)):
            limits=policy.resources(self.root,{})
            self.assertEqual([limits[k] for k in policy.LIMITS],[32,50,10,2,10,10])
        self.cli('policy','auto')
        before=(self.root/'policy.json').read_bytes()
        for args in (['--cache-mib','-1'],['full','--folder','../course'],['skip','--id','../x']):
            with self.assertRaises(ValueError):
                self.cli('policy',*args)
        self.assertEqual(before,(self.root/'policy.json').read_bytes())
        (self.root/'policy.json').write_text('{"default":"misspelled"}')
        with self.assertRaises(ValueError):
            self.sync()

    def test_search_paged_with_chinese_and_stable_order(self):
        self.cli('policy','auto')
        rows=[]
        for n in range(9):
            ident=f'course{n}'
            (self.src/(ident+'.frnote')).mkdir()
            rows.append((ident,'课程/网络',f'窗口控制{n}'))
        tree(self.src,rows+[('fixture','课程/网络','窗口控制')])
        self.sync()
        one=self.cli('search','控制')
        self.assertEqual((one['count'],one['next_offset'],len(one['matches'])),(10,5,5))
        two=self.cli('search','控制','--offset','5')
        self.assertEqual(len({i['id'] for i in one['matches']+two['matches']}),10)
        self.assertNotIn('details',one['matches'][0])
        self.assertEqual(self.cli('search','窗口控制')['matches'][0]['id'],'fixture')
        with self.assertRaises(ValueError):
            self.cli('search','--limit','51')
        with self.assertRaises(ValueError):
            self.cli('page','course','1')

    def test_only_requested_layer_and_valid_cache_hit(self):
        self.cli('policy','demand')
        self.sync()
        (self.book/'FNPages/p2.dat').unlink()
        with patch.object(render,'render_one',wraps=render.render_one) as render_one:
            first=self.cli('page','fix','1')
            self.assertEqual(self.cli('page','fix','1'),first)
            self.assertEqual(render_one.call_count,1)
        self.assertFalse(list(self.root.rglob('*.pdf')))
        with self.assertRaisesRegex(ValueError,'第 2 页'):
            self.cli('page','fix','2')
        with self.assertRaises(ValueError):
            self.cli('page','fix','99')
        with self.assertRaises(ValueError):
            self.cli('page','fix','1',online=False)
        (self.book/'fileHash.dat').unlink()
        with self.assertRaisesRegex(ValueError,'清单'):
            self.cli('page','fix','1')

    def test_images_without_background_and_untouched_source(self):
        self.cli('policy','demand')
        self.sync()
        (self.book/'PDFs/base.pdf').unlink()
        self.assertEqual(self.cli('images','fix','--page','1')['count'],3)
        response=self.cli('images','fix','--page','1','--extract','red')
        self.assertEqual(Path(response['path']).read_bytes(),self.files['Objects/Images/red.png'])
        self.assertFalse(list(self.root.rglob('*.pdf')))
        self.assertFalse(list(self.root.glob('.read-*')))
        self.assertFalse((self.root/'cache').exists())

    def test_page_pixel_parity_including_annotations(self):
        with render.pdf.open(stream=self.files['PDFs/base.pdf'],filetype='pdf') as doc:
            doc[0].add_highlight_annot(render.pdf.Rect(30,10,140,28))
            data=doc.tobytes()
        self.files['PDFs/base.pdf']=data
        (self.book/'PDFs/base.pdf').write_bytes(data)
        manifest(self.book,self.files)
        self.cli('policy','demand')
        self.sync()
        def pages():
            return [self.cli('page','fix',str(i),'--width','700').read_bytes() for i in range(1,5)]
        before=pages()
        self.cli('policy','full')
        self.assertEqual(self.sync()['updated'],1)
        self.assertEqual(before,pages())

    def test_same_size_source_corruption_and_repair(self):
        self.cli('policy','demand')
        self.sync()
        result=self.cli('page','fix','1')
        source=self.book/'PDFs/base.pdf'
        st=source.stat()
        source.write_bytes(b'?'*st.st_size)
        os.utime(source,ns=(st.st_atime_ns,st.st_mtime_ns))
        with self.assertRaisesRegex(ValueError,'校验'):
            self.cli('page','fix','1')
        source.write_bytes(self.files['PDFs/base.pdf'])
        self.files['Objects/Images/red.png']=image((0,255,0))
        (self.book/'Objects/Images/red.png').write_bytes(self.files['Objects/Images/red.png'])
        manifest(self.book,self.files)
        self.assertNotEqual(result.read_bytes(),self.cli('page','fix','1').read_bytes())
        source.unlink()
        with redirected_link(source,self.book/'metadata.dat'), self.assertRaises(ValueError):
            self.cli('page','fix','1')

    def test_offline_saved_copy_and_source_binding(self):
        self.cli('policy','full')
        self.sync()
        old=next((self.root/'阅读副本').glob('*.pdf'))
        raw=old.read_bytes()
        self.cli('policy','demand')
        self.sync()
        other=self.src.parent/'other'
        other.mkdir()
        self.assertIn('source',reader.sync(self.root,other,True)['errors'])
        self.assertTrue(self.cli('page','fix','2','--saved',online=False).exists())
        self.assertEqual(old.read_bytes(),raw)
        with host.lock_file(self.root/'poll.lock') as lock:
            host.try_lock(lock)
            with self.assertRaisesRegex(ValueError,'另一进程'):
                self.cli('page','fix','2')

    def test_lru_only_removes_disposable_pages(self):
        c=demand.PageCache(self.root,8)
        a,b,d,e=[ch*64 for ch in 'abde']
        for k in (a,b):
            c.put(k,b'1234',[],[])
        c.get(a)
        c.put(d,b'5678',[],[])
        self.assertTrue(c.path(a).exists())
        self.assertFalse(c.path(b).exists())
        c.path(a).write_bytes(b'edit')
        c.put(e,b'3456',[],[])
        self.assertEqual(c.path(a).read_bytes(),b'edit')
        self.assertIsNone(c.get(a))
        with self.assertRaises(ValueError):
            c.put(b,b'0123456789',[],[])

    def test_streaming_checksum_and_memory_map_fallback(self):
        data=b'abcdef'*123
        self.assertEqual(qxor_blocks([data[:160],data[160:]],len(data)),qxor(data))
        with self.assertRaises(ValueError):
            qxor_blocks([data[:-1]],len(data))
        self.cli('policy','demand')
        self.sync()
        with patch.object(render.mmap,'mmap',side_effect=OSError):
            self.assertTrue(self.cli('page','fix','1').is_file())

    def test_automatic_placeholder_deferral_and_recovery(self):
        self.cli('policy','priority')
        target = self.book/'Objects/Images/red.png'
        ino = target.stat().st_ino
        with patch.object(policy,'placeholder',side_effect=lambda st:st.st_ino==ino):
            with patch.object(render.images,'decode',side_effect=AssertionError('downloaded')):
                result=self.sync()
                self.assertEqual((result['cloud_only'],result['selection']['demand']),(1,1))
                self.assertEqual(self.cli('search')['matches'][0]['reason'],'cloud_only')
            with patch.object(render.Book,'__init__',side_effect=AssertionError('reparsed')):
                self.assertEqual(self.sync()['cloud_only'],1)
        self.assertEqual(self.sync()['updated'],1)

    def test_policy_loss_never_converts_everything(self):
        self.cli('policy','demand')
        self.sync()
        (self.root/'policy.json').unlink()
        with self.assertRaisesRegex(ValueError,'策略文件缺失'):
            self.sync()
        self.assertFalse(list(self.root.rglob('*.pdf')))

    def test_policy_preserves_previous_choice(self):
        self.cli('policy','auto')
        self.cli('policy','skip','--folder','课程')
        self.cli('policy','skip','--folder','课程')
        previous = json.loads((self.root/'policy.previous.json').read_bytes())
        self.assertEqual(previous, {'default':'auto'})
        with self.assertRaisesRegex(ValueError,'目录或单本'):
            self.cli('policy','inherit')

    def test_materialized_pdf_reuses_verified_page(self):
        self.cli('policy','demand')
        self.sync()
        pdf = self.book/'PDFs/base.pdf'
        inode = pdf.stat().st_ino
        with patch.object(policy,'placeholder',side_effect=lambda st: st.st_ino==inode):
            with self.assertRaises(policy.CloudOnly):
                self.cli('page','fix','1')
        first = self.cli('page','fix','1')
        with patch.object(render,'render_one',side_effect=AssertionError('rendered twice')):
            self.assertEqual(first,self.cli('page','fix','1'))

    def test_reset_threshold_and_folder_search(self):
        self.cli('policy','auto','--active-days','1','--budget-mib','50')
        self.sync()
        self.assertEqual(self.cli('search','--folder','课')['count'],0)
        self.assertEqual(self.cli('search','--folder','课程')['count'],1)
        self.cli('page','fix','1')
        self.assertEqual(self.sync()['updated'],1)
        with self.assertRaises(ValueError):
            self.cli('policy','--active-days','15')
        self.assertEqual(self.cli('policy','--reset-limits')['policy'],{'default':'auto'})

    def test_changed_source_is_not_cached_or_exported(self):
        self.cli('policy','demand')
        self.sync()
        actual=render.render_one
        def mutate(*args):
            result=actual(*args)
            (self.book/'fileHash.dat').write_bytes(b'changed')
            return result
        with patch.object(render,'render_one',side_effect=mutate):
            with self.assertRaisesRegex(ValueError,'源文件有变化'):
                self.cli('page','fix','1')
        self.assertFalse((self.root/'page-cache').exists())
        manifest(self.book,self.files)
        original=render.images.ImageStore.records
        def replace(store,refs):
            result=original(store,refs)
            (self.book/'fileHash.dat').write_bytes(b'updated')
            return result
        with patch.object(render.images.ImageStore,'records',replace):
            with self.assertRaisesRegex(ValueError,'源文件有变化'):
                self.cli('images','fix','--page','1','--extract','red')
        self.assertFalse((self.root/'preview').exists())

    def test_region_is_rendered_from_source_and_cached_separately(self):
        from PIL import Image
        self.cli('policy','demand')
        self.sync()
        cli=('page','fix','1','--width','352')
        roi=('--clip','0','0','0.5','0.5')
        whole=self.cli(*cli)
        clip=self.cli(*cli,*roi)
        self.assertNotEqual(whole,clip)
        with Image.open(clip) as pic:
            self.assertEqual(pic.size,(352,400))
            self.assertEqual(pic.getpixel((150,140)),(255,0,0))
        self.cli('policy','full')
        self.sync()
        self.assertEqual(clip.read_bytes(), self.cli(*cli,*roi).read_bytes())
        for rect in [('nan','0','.5','.5'),('.5','.2','.7','.4'),('0','0','0','1')]:
            with self.assertRaisesRegex(ValueError,'局部'):
                self.cli(*cli,'--clip',*rect)
