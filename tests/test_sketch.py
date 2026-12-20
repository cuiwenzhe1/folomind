"""Only generated sparse whiteboards. No imports from the research workspace."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from PIL import Image

from benchmark_search import invoke, tree
from image_fixtures import field, number, vector, manifest
from test_platform import redirected_link
from freenotes_reader import reader, render, policy, sketch


def stroke(key, xy, *, erased=False, transparent=False, color=0x124B89FF):
    pts = b''.join(field(2,field(1,vector(x,y))+field(3,vector(6))) for x,y in xy)
    raw = (field(1,key)+field(2,number(2,0 if transparent else color))+
           field(3,vector(1,0,0,1))+field(4,pts+field(3,number(1,1767320000))))
    if erased:
        marks = b''.join(field(2,field(1,vector(140,y))+field(3,vector(24))) for y in (40,100))
        raw += field(5,field(4,marks))
    return raw


def content(bid,cid,inks,layer=b''):
    head = field(1,cid)+field(2,bid)
    if layer:
        head += field(4,layer)
    for raw in inks:
        idx = field(1,raw)+field(2,bid)
        if layer:
            idx += field(3,layer)
        head += field(3,field(1,render.F(raw)[1])+field(2,idx))
    return head


def block(bid,x,y,cid=None,layer=False):
    indices = number(1,x%2**64)+number(2,y%2**64)
    data = field(1,bid)+field(2,indices)
    if cid:
        data += field(3,cid)
    if layer:
        data += field(4,field(1,b'overlay')+field(2,b'c3'))
    return field(1,data)


def layers(visible):
    return (field(2,number(3,1))+field(3,field(1,b'overlay')+number(5,int(visible))+number(6,1)))


def fixture(src):
    folder = src/'fixture.frnote'
    (folder/'FNBlocks').mkdir(parents=True)
    index = block(b'a',-1,0,b'c1',True)+block(b'b',0,0,b'c2')+block(b'blank',30,-22)
    shared = stroke(b'cross',[(100,70),(180,70)],erased=True)
    hidden = stroke(b'cross',[(120,120),(160,120)],color=0xAA4400FF)
    files = {
        'document.dat':field(2,b'fixture')+number(3,1)+field(5,index),
        'metadata.dat':field(1,b'fixture')+number(2,1),
        'layerInfo.dat':layers(False),
        'FNBlocks/c1.dat':content(b'a',b'c1',[shared,stroke(b'pen',[(60,30),(100,70)])]),
        'FNBlocks/c2.dat':content(b'b',b'c2',[shared,stroke(b'invisible',[(15,5)],transparent=True),
                                              stroke(b'gone',[(140,60),(140,80)],erased=True)]),
        'FNBlocks/c3.dat':content(b'a',b'c3',[hidden],b'overlay'),
    }
    for k,v in files.items():
        (folder/k).write_bytes(v)
    manifest(folder,files)
    tree(src,[('fixture','test','sample')])
    return folder,files


class SketchTests(TestCase):
    def setUp(self):
        t = TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name).resolve()/'workspace'
        self.src = self.root.parent/'input'
        self.book,self.files = fixture(self.src)
        invoke(self.root,'policy','priority','--folder','test')
        invoke(self.root,'trial','setup',str(self.src))
        self.search = self.run_cli('search','--recent','1')

    def run_cli(self,*args):
        return invoke(self.root,'trial',*args)[0]

    def board(self,*args):
        return self.run_cli('sketch','fix',*args)

    def change(self,k,v):
        self.files[k] = v
        (self.book/k).write_bytes(v)
        manifest(self.book,self.files)

    def test_search_and_cache(self):
        hit, = self.search['matches']
        self.assertEqual(hit['hit_blocks'],[[-1,0],[0,0]])
        self.assertEqual(self.search['hit_pages_total'],0)
        self.assertEqual(self.search['hit_blocks_total'],2)
        self.assertNotIn('hit_pages',hit)
        with patch.object(sketch,'indexed',side_effect=AssertionError('unchanged')):
            result = self.run_cli('search','--recent','1','--summary')
            self.assertEqual(result['matches'][0]['blocks'],2)
        self.assertEqual(self.run_cli('search','--cached','--recent','1')['count'],1)
        self.assertEqual(self.run_cli('inspect','fix')['blocks'],3)
        self.assertFalse(list((self.root/'阅读副本').glob('*.pdf')))
        self.assertEqual(self.run_cli('search','--changes','--recent','1')['tracked'],0)

    def test_negative_selection_and_version(self):
        result = self.board('--block','-1','0','--render','--day','2026-01-02')
        self.assertEqual(result['loaded_files'],1)
        self.assertEqual(result['matched_strokes'],2)
        self.assertEqual(result['hidden_files'],1)
        self.assertEqual(self.board('--expect-version','old')['state'],'changing')
        self.assertNotIn('path',self.board('--block','10','10','--render'))
        self.assertNotIn('path',self.board('--day','2026-01-01','--render'))
        self.assertEqual(self.board('--limit','1')['next_offset'],1)

    def test_ink_layer_and_swept_erase(self):
        out = self.board('--render','--width','400')
        self.assertEqual(out['state'],'verified_local')
        self.assertEqual((out['records'],out['duplicates'],out['strokes']),(5,1,2))
        with Image.open(out['path']) as pic:
            scale = pic.width/190
            def pixel(x,y):
                return pic.getpixel((int((x-25)*scale),int((y+5)*scale)))
            self.assertEqual(pixel(140,70),(255,255,255))
            self.assertNotEqual(pixel(110,70),(255,255,255))
        self.change('layerInfo.dat',layers(True))
        updated = self.board('--render','--width','400')
        self.assertEqual(updated['strokes'],3)
        self.assertNotEqual(out['path'],updated['path'])
        self.assertTrue(Path(out['path']).is_file())
        self.assertEqual(self.board('--render','--width','400')['path'],updated['path'])
        highlight = self.board('--render','--mark-day','2026-01-02','--clip','0','0','1','1')
        self.assertNotEqual(highlight['path'],updated['path'])

    def test_placeholder_not_opened_and_return(self):
        skip = {'FNBlocks/c2.dat','layerInfo.dat'}
        ids = {(self.book/k).stat().st_ino for k in skip}
        original = render.read_member
        def guard(folder,name,limit):
            self.assertNotIn(name,skip)
            return original(folder,name,limit)
        with patch.object(policy,'placeholder',side_effect=lambda st: st.st_ino in ids), \
                patch.object(render,'read_member',side_effect=guard):
            out = self.board('--render')
            self.assertEqual(out['state'],'partial')
            self.assertEqual(out['visibility'],'unknown')
            self.assertEqual(out['gaps'],dict(cloud_only=1,unknown_layer=1))
            self.assertEqual(out['loaded_files'],1)
            self.assertEqual(self.run_cli('search','--recent','1')['partial_sketches'],1)
        self.assertEqual(self.run_cli('search','--recent','1')['partial_sketches'],0)

    def test_missing_changed_conflict_and_scope(self):
        key = 'FNBlocks/c2.dat'
        (self.book/key).unlink()
        self.assertEqual(self.board()['gaps'],dict(missing=1))
        (self.book/key).write_bytes(b'bad data')
        self.assertEqual(self.board('--render','--retries','0')['state'],'changing')
        self.assertEqual(self.board('--block','-1','0')['strokes'],2)
        self.change(key,content(b'b',b'c2',[stroke(b'cross',[(10,10)])]))
        failure = self.board('--render')
        self.assertIn('冲突',failure['warning'])
        self.assertNotIn('path',failure)
        self.assertEqual(self.run_cli('search','--recent','1')['count'],0)
        self.change(key,content(b'bad',b'c2',[]))
        self.assertIn('编号不一致',self.board()['warning'])

    def test_safe_paths_budget_and_graphics_limits(self):
        with patch.object(sketch,'MAX_BYTES',1):
            self.assertNotIn('path',self.board('--render'))
        with patch.object(render,'MAX_ERASE_COMPARISONS',1):
            self.assertIn('擦除',self.board()['warning'])
        self.change('document.dat',field(2,b'fixture')+number(3,1)+field(5,block(b'a',1,1,b'../bad')))
        self.assertEqual(self.board()['state'],'unverified')

    def test_duplicate_index_and_unknown_objects(self):
        (self.book/'FNBlocksObject').mkdir()
        self.change('FNBlocksObject/c1.dat',b'opaque')
        self.assertEqual(self.board()['state'],'partial')
        self.change('document.dat',field(2,b'fixture')+number(3,1)+field(5,block(b'a',1,1)+block(b'b',1,1)))
        self.assertIn('坐标重复',self.board()['warning'])

    def test_selective_fetch_is_bounded_and_explicit(self):
        from freenotes_reader import fetch
        real_open = fetch.open_member
        fetched = []
        labels = ['FNBlocks/c2.dat','FNBlocks/c1.dat','layerInfo.dat']
        pending = {(self.book/n).stat().st_ino for n in labels}
        def materialize(folder,name,size):
            fetched.append(name)
            pending.remove((folder/name).stat().st_ino)
            return real_open(folder,name,size)
        with patch.object(policy,'placeholder',side_effect=lambda st:st.st_ino in pending), \
                patch.object(fetch,'open_member',side_effect=materialize):
            request = ('fetch','fix','--block','0','0')
            report = self.run_cli(*request,'--dry-run')
            self.assertEqual(report['needed_files'],2)
            self.assertEqual(report['needed_bytes'],sum(len(self.files[n]) for n in labels[::2]))
            self.assertEqual(self.run_cli(*request,'--expect-version','old')['state'],'changing')
            self.assertEqual(fetched,[])
            self.assertEqual(self.run_cli('fetch','fix','--layers')['requested_files'],1)
            self.assertEqual(self.run_cli(*request)['requested_files'],1)
            self.assertEqual(fetched,['layerInfo.dat','FNBlocks/c2.dat'])
            self.assertEqual(self.board()['gaps'],dict(cloud_only=1))

    def test_fetch_limit_and_bad_hash(self):
        key = 'FNBlocks/c2.dat'
        self.change(key,content(b'b',b'c2',[])+field(5,b'x'*policy.MIB))
        inode = (self.book/key).stat().st_ino
        with patch.object(policy,'placeholder',side_effect=lambda st:st.st_ino==inode):
            result = self.run_cli('fetch','fix','--block','0','0','--max-mib','1')
            self.assertEqual(result['state'],'budget_exceeded')
            self.assertEqual(result['requested_files'],0)
        (self.book/key).write_bytes(b'corrupt')
        self.assertEqual(self.run_cli('fetch','fix','--block','0','0')['state'],'changing')

    def test_snapshot_race_and_symlink(self):
        target = self.book/'FNBlocks/c1.dat'
        original = sketch.indexed
        def race(*args):
            yield from original(*args)
            target.touch()
        with patch.object(sketch,'indexed',side_effect=race):
            result = self.board('--render','--retries','0')
            self.assertEqual(result['state'],'changing')
            self.assertNotIn('path',result)
        target.unlink()
        with redirected_link(target,self.book/'FNBlocks/c2.dat'):
            self.assertNotIn('path',self.board('--render'))

    def test_swept_eraser_date_and_separate_paths(self):
        from freenotes_reader.eraser import surviving_runs
        path = [(0,0,1),(100,0,1)]
        self.assertEqual(surviving_runs(path,[[(50,20,10)],[(50,-20,10)]]),[[(0,0),(100,0)]])
        for eraser in ([(50,20,10),(50,-20,10)],[(50,0,10)]):
            left,right = surviving_runs(path,[eraser])
            self.assertEqual((left[0],right[-1]),((0,0),(100,0)))
            self.assertAlmostEqual(left[-1][0],45)
            self.assertAlmostEqual(right[0][0],55)
        self.assertFalse(surviving_runs([(50,0,1)],[[(50,0,2)]]))

    def test_hidden_layer_never_contributes_dates(self):
        self.change('layerInfo.dat',field(2,number(3,0))+field(3,field(1,b'overlay')))
        self.assertEqual(self.run_cli('search','--recent','1')['count'],0)
        out = self.board('--render')
        self.assertEqual((out['strokes'],out['hidden_files']),(0,3))
        self.assertNotIn('path',out)

    def add_images(self):
        from image_fixtures import placement,image
        (self.book/'FNBlocksObject').mkdir()
        (self.book/'Objects/Images').mkdir(parents=True)
        for cid,bid in [('c1','a'),('c2','b')]:
            obj = render.F(placement(anchor=bid,rect=(40,10,160,120)))[4]
            raw = field(1,cid.encode())+field(2,bid.encode())+field(3,obj)
            self.change('FNBlocksObject/'+cid+'.dat',raw)
        self.change('Objects/Images/red.png',image((255,0,0)))

    def test_object_scope_dedup_and_overlay(self):
        self.add_images()
        raw = self.board('--render')
        self.assertEqual(raw['state'],'partial')
        result = self.board('--render','--images','--width','448')
        self.assertEqual((result['object_files'],result['images']),(2,1))
        self.assertEqual(result['state'],'verified_local')
        with Image.open(result['path']) as pic:
            self.assertEqual(pic.getpixel((30,30)),(255,255,255))
            self.assertTrue(all(abs(a-b)<=1 for a,b in zip(pic.getpixel((224,184)),(18,75,137))))
            self.assertEqual(pic.getpixel((264,184)),(255,0,0))
        self.assertFalse(list(self.root.glob('.sketch-*')))
        self.assertNotEqual(raw['path'],result['path'])
        self.assertNotIn('path',self.board('--images'))
        self.change('Objects/Images/red.png',b'bad')
        self.assertNotIn('path',self.board('--render','--images'))
        self.assertEqual(self.board()['strokes'],2)

    def test_object_placeholder_is_partial(self):
        self.add_images()
        path = self.book/'Objects/Images/red.png'
        inode = path.stat().st_ino
        with patch.object(policy,'placeholder',side_effect=lambda st:st.st_ino==inode):
            result = self.board('--render','--images')
            self.assertEqual(result['state'],'partial')
            self.assertEqual(result['object_gaps'],1)
            self.assertEqual(result['images'],0)
        self.assertEqual(self.board('--render','--images')['images'],1)

    def test_copy_variants_and_conflict_exclusion(self):
        import struct
        from freenotes_reader.sketch_copies import sample_variant
        def make(extra=b'',x=60,tail=b''):
            pt = field(1,vector(x,30))+field(3,vector(6))+extra+b'Q'+struct.pack('<d',2)
            return (field(1,b'dup')+field(2,number(2,255))+field(3,vector(1,0,0,1))+
                    field(4,field(2,pt)+field(3,number(1,1767320000)))+tail)
        extra = b'!'+struct.pack('<d',3)+b'9'+struct.pack('<d',4)
        short,long = make(),make(extra)
        self.assertTrue(sample_variant(short,long))
        self.assertTrue(sample_variant(long,short))
        for other in (make(extra,61),make(extra[:9]),make(extra+extra),
                      make(extra,tail=field(5,b'')),make(extra,tail=number(9,1)),
                      make(extra[:-8]+struct.pack('<d',float('nan')))):
            self.assertFalse(sample_variant(short,other))
        self.change('FNBlocks/c1.dat',content(b'a',b'c1',[short]))
        self.change('FNBlocks/c2.dat',content(b'b',b'c2',[long]))
        result = self.board('--render')
        self.assertEqual((result['unique_ids'],result['sample_variants'],result['strokes']),(1,1,1))
        self.assertTrue(result['warnings'])
        self.change('FNBlocks/c2.dat',content(b'b',b'c2',[make(extra,61)]))
        self.assertNotIn('path',self.board('--render'))
        out = self.board('--render','--skip-conflicts')
        self.assertEqual((out['state'],out['gaps'],out['days']),('partial',{'conflicts':1},[]))
        self.assertTrue(all(not m['strokes'] and not m['days'] for m in out['matches']))
        self.assertNotIn('path',out)
        self.change('FNBlocks/c1.dat',content(b'a',b'c1',[short,stroke(b'other',[(20,20)])]))
        self.assertEqual(self.board('--render','--skip-conflicts')['strokes'],1)

    def add_text(self,body):
        from image_fixtures import placement
        (self.book/'FNBlocksObject').mkdir(exist_ok=True)
        extra = field(6,field(6,field(1,body)))
        raw = render.F(placement(key='word',filename='',anchor='a',
                                 rect=(300,20,200,90),extra=extra))[4]
        self.change('FNBlocksObject/c1.dat',field(1,b'c1')+field(2,b'a')+field(3,raw))

    def test_text_map_and_crop(self):
        self.add_text('示例 ABC\n第二行'.encode())
        out = self.board('--text')
        self.assertEqual(out['matches'][0]['text'],'示例 ABC\n第二行')
        self.assertEqual(self.board('--find','abc')['count'],1)
        self.assertFalse(self.board('--find','xyz')['count'])
        index = self.board('--regions')
        marker = next(m for m in index['matches'] if m['kind']=='text')
        view = self.board('--overview')
        self.assertEqual(view['map_id'],index['map_id'])
        self.assertNotEqual(view['path'],self.board('--render','--images')['path'])
        crop = self.board('--region',marker['region'],'--expect-map',view['map_id'])
        with Image.open(crop['path']) as im:
            self.assertLess(im.convert('L').getextrema()[0],150)
        self.assertNotIn('path',self.board('--region','R99'))
        self.assertNotIn('path',self.board('--region','R01','--expect-map','old','--retries','0'))
        self.assertNotIn('path',self.board('--overview','--clip','0','0','1','1'))
        self.add_text(b'A'*399+b'need' + b'B'*500)
        self.assertEqual(self.board('--text','--limit','1')['next_offset'],1)
        self.assertIn('need',self.board('--find','need')['matches'][0]['text'])
        self.add_text(b'\xff')
        self.assertEqual(self.board('--text')['state'],'partial')

    def test_preflight_metadata_and_visibility(self):
        self.add_images()
        with patch.object(render.images.ImageStore,'resolve',side_effect=AssertionError('decoded')):
            p = self.board('--preflight')
            self.assertEqual((p['image_files'],p['selected_objects'],p['object_files']),(1,2,2))
            self.assertEqual(self.board('--regions')['matches'][0]['kind'],'image')
        self.change('layerInfo.dat',field(2,number(3,0))+field(3,field(1,b'overlay')))
        self.assertEqual(self.board('--preflight')['image_files'],0)

    def test_staged_fetch_objects_and_images(self):
        from freenotes_reader import fetch
        self.add_images()
        keys = ['FNBlocksObject/c1.dat','FNBlocksObject/c2.dat','Objects/Images/red.png']
        pending = {(self.book/n).stat().st_ino for n in keys}
        fetched = []
        original = fetch.open_member
        def materialize(folder,name,size):
            fetched.append(name)
            pending.remove((folder/name).stat().st_ino)
            return original(folder,name,size)
        with patch.object(policy,'placeholder',side_effect=lambda st:st.st_ino in pending), \
                patch.object(fetch,'open_member',side_effect=materialize):
            cmd = ('fetch','fix','--block','-1','0','--images')
            info = self.run_cli(*cmd,'--dry-run')
            self.assertEqual((info['stage'],info['needed_files'],info['partial_estimate']),('objects',1,True))
            partial = self.board('--preflight')
            self.assertEqual(partial['asset_gaps'],{'cloud_only':2})
            self.assertEqual([r['block'] for r in partial['matches'] if r['asset_gap']],[[-1,0],[0,0]])
            self.assertEqual(fetched,[])
            self.assertEqual(self.run_cli(*cmd)['requested_files'],2)
            self.assertEqual(fetched,[keys[0],keys[2]])
            self.assertEqual(self.run_cli('fetch','fix','--sketch','--images')['requested_files'],1)
            self.assertEqual(self.board('--preflight')['asset_gaps'],{})
        (self.book/keys[2]).write_bytes(b'bad')
        self.assertEqual(self.run_cli('fetch','fix','--sketch','--images')['state'],'changing')

    def test_image_fetch_cumulative_limit(self):
        from freenotes_reader import fetch
        self.add_images()
        key='Objects/Images/red.png'
        self.change(key,b'x'*policy.MIB)
        pending = {(self.book/n).stat().st_ino for n in [key,'FNBlocksObject/c1.dat']}
        original = fetch.open_member
        def materialize(folder,name,size):
            self.assertNotEqual(name,key)
            pending.remove((folder/name).stat().st_ino)
            return original(folder,name,size)
        with patch.object(policy,'placeholder',side_effect=lambda st:st.st_ino in pending), \
                patch.object(fetch,'open_member',side_effect=materialize):
            cmd = ('fetch','fix','--sketch','--images','--max-mib','1')
            out = self.run_cli(*cmd)
            self.assertEqual((out['state'],out['requested_files'],out['stage']),('budget_exceeded',1,'assets'))
            self.assertFalse(self.run_cli(*cmd,'--dry-run')['partial_estimate'])

    def test_region_decodes_only_intersecting_images_and_validates_map(self):
        from image_fixtures import placement,image
        self.add_images()
        obj = render.F(placement(key='far',filename='far.png',anchor='b',
                                 rect=(1600,1000,150,180)))[4]
        self.change('FNBlocksObject/c2.dat',field(1,b'c2')+field(2,b'b')+field(3,obj))
        self.change('Objects/Images/far.png',image((0,0,255)))
        meta = self.board('--regions')
        self.assertEqual(meta['image_files'],2)
        region = next(m for m in meta['matches'] if m['kind']=='image')
        cmd = ('--region',region['region'],'--expect-map',meta['map_id'],'--retries','0')
        crop = self.board(*cmd)
        self.assertEqual(crop['decoded_images'],1)
        cached = self.board(*cmd)
        self.assertEqual((cached['cache_hit'],cached['decoded_images']),(True,0))
        self.assertEqual(crop['path'],cached['path'])
        self.assertEqual(self.board('--overview')['decoded_images'],2)
        inode = (self.book/'Objects/Images/far.png').stat().st_ino
        with patch.object(policy,'placeholder',side_effect=lambda st:st.st_ino==inode):
            self.assertEqual(self.board(*cmd)['state'],'changing')
            self.assertEqual(self.board('--preflight')['asset_gaps'],{'cloud_only':1})
        self.assertEqual(self.board('--overview')['decoded_images'],0)

    def test_text_visibility_and_cross_block_dedup(self):
        self.add_text(b'same')
        from image_fixtures import placement
        obj = render.F(placement(key='word',filename='',anchor='b',rect=(300,20,200,90),
                                 extra=field(6,field(6,field(1,b'same')))))[4]
        self.change('FNBlocksObject/c2.dat',field(1,b'c2')+field(2,b'b')+field(3,obj))
        self.assertEqual(self.board('--text')['count'],1)
        self.assertEqual(self.board('--block','0','0','--text')['count'],1)
        self.change('layerInfo.dat',field(2,number(3,0))+field(3,field(1,b'overlay')))
        self.assertEqual(self.board('--text')['count'],0)
        inode = (self.book/'layerInfo.dat').stat().st_ino
        with patch.object(policy,'placeholder',side_effect=lambda st:st.st_ino==inode):
            out = self.board('--text')
            self.assertEqual((out['count'],out['visibility']),(0,'unknown'))

    def test_sketch_fetch_no_unreferenced_or_hidden_assets(self):
        self.add_images()
        self.change('Objects/Images/extra.png',b'not an image')
        inode = (self.book/'Objects/Images/extra.png').stat().st_ino
        with patch.object(policy,'placeholder',side_effect=lambda st:st.st_ino==inode):
            cmd = ('fetch','fix','--sketch','--images','--dry-run')
            self.assertEqual(self.run_cli(*cmd)['needed_files'],0)
            self.change('layerInfo.dat',field(2,number(3,0))+field(3,field(1,b'overlay')))
            out = self.run_cli(*cmd)
            self.assertEqual((out['selected_images'],out['selected_objects']),(0,0))

    def test_edge_notes_expand_crop_without_moving_image(self):
        from types import SimpleNamespace
        from freenotes_reader import sketch_map
        from freenotes_reader.images import Placement
        ref=Placement(1,'box','', (300,200,200,200))
        assets=SimpleNamespace(refs=[(0,0,ref)],texts=[])
        def region(box):
            items=[(0,(None,None,None,None,box))]
            rows=sketch_map.locate(items,assets,(0,0,1000,1000))
            return next(row for row in rows if row['kind']=='image')
        nearby=region((413,215,600,375))
        # A single very long line should not extend a question to the next one.
        self.assertLess(nearby['clip'][0]+nearby['clip'][2],.6)
        extended=region((425,215,596,375))
        self.assertEqual(extended['bounds'],nearby['bounds'])
        self.assertGreater(extended['clip'][0]+extended['clip'][2],.596)

    def test_dates_independent_of_object_coverage(self):
        self.add_images()
        self.add_text('示例'.encode())
        with patch.object(sketch.sketch_images.Objects,'load',side_effect=AssertionError('object decode')):
            result = self.run_cli('search','--recent','1')
            self.assertEqual((result['date_state'],result['partial_sketches']),('match',0))
            self.assertEqual(self.run_cli('search','--day','2025-01-01')['date_state'],'no_match')
        self.assertEqual(self.board()['state'],'partial')
        self.assertEqual(self.board()['ink_state'],'verified_local')
        (self.book/'FNBlocks/c2.dat').unlink()
        self.assertEqual(self.run_cli('search','--recent','1')['date_state'],'partial_match')

    def test_unknown_wire_fields_are_located(self):
        raw = content(b'a',b'c1',[stroke(b'pen',[(10,20),(40,20)])+number(100,2)])
        self.change('FNBlocks/c1.dat',raw)
        self.change('layerInfo.dat',layers(True)+number(101,2))
        out = self.board()
        self.assertEqual(out['state'],'partial')
        self.assertIn('101',str(out['warnings']))
        self.assertIn('100',str(out['warnings']))
        self.assertIn('(-1, 0)',str(out['warnings']))
        self.assertEqual(self.run_cli('search','--recent','1')['date_state'],'partial_match')

    def test_unknown_text_payload_retains_known_text_with_warning(self):
        from image_fixtures import placement
        (self.book/'FNBlocksObject').mkdir()
        text = field(6,field(6,field(1,b'ABC')+number(97,1))+number(98,1))
        raw = render.F(placement(key='text',filename='',anchor='a',extra=text+number(99,1)))[4]
        self.change('FNBlocksObject/c1.dat',field(1,b'c1')+field(2,b'a')+field(3,raw))
        result = self.board('--text')
        self.assertEqual(result['state'],'partial')
        self.assertEqual(result['matches'][0]['text'],'ABC')
        for marker in ('97','98','99','(-1, 0)'):
            self.assertIn(marker,str(result['warnings']))
        self.assertEqual(self.run_cli('search','--recent','1')['date_state'],'match')
