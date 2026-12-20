"""Date retrieval and private trial workflow, using generated data only."""
import contextlib
from datetime import date, datetime, time, timedelta
import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from freenotes_reader import reader, render, policy, dates, trial
from image_fixtures import field, number, vector, manifest, package, pdf_background
from test_platform import redirected_link
from test_policy import tree

TODAY = date(2026, 1, 2)


def stroke(no, ago, at=time.min, *, shift=(0,0)):
    ts = datetime.combine(TODAY - timedelta(days=ago), at, tzinfo=render.TZ)
    stamp = field(3, number(1, int(ts.timestamp())))
    points = b''.join(field(2, field(1, vector(x, 50)) + field(3, vector(3.5))) for x in (20, 80))
    path = field(2, number(2, 255)) + field(3, vector(1, 0, 0, 1, *shift)) + field(4, points + stamp)
    return field(3, field(2, field(1, path) + field(2, f'p{no}'.encode())))


class DateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / 'dev'
        self.src = self.root.parent / 'input'
        self.src.mkdir()
        layers = [stroke(1, 0) * 2 + stroke(1, 1, time.max), stroke(2, 2),
                  stroke(3, 6), stroke(4, 7), None]
        self.book, self.files = package(self.src, layers, {'PDFs/base.pdf': pdf_background()},
                                        templates={1:'pdf'})
        tree(self.src, [('fixture', '课程/网络', '流量控制')])
        self.cli('policy', 'priority', '--folder', '课程')
        self.cli('trial', 'setup', str(self.src))

    def cli(self, *args):
        out = io.StringIO()
        with patch.object(reader, 'ROOT', self.root), patch.object(reader, 'today', return_value=TODAY), \
                patch('sys.argv', ['reader', *args]), patch.dict(os.environ, {}, clear=True), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            reader.main()
        if 'page' in args:
            return Path(out.getvalue().strip())
        return json.loads(out.getvalue())

    def query(self, *args):
        return self.cli('trial', 'search', '--recent', '7', *args)

    def change(self, key, data):
        self.files[key] = data
        (self.book / key).write_bytes(data)
        manifest(self.book, self.files)

    def test_recent_boundaries_multiple_dates_and_no_render(self):
        with patch.object(render, 'build', side_effect=AssertionError('rendered')), \
                patch.object(render.images, 'decode', side_effect=AssertionError('decoded')), \
                patch.object(render, 'ink_layer', side_effect=AssertionError('painted')):
            for n, expected in [(1,[1]), (3,[1,2]), (7,[1,2,3])]:
                result = self.cli('trial','search','流量','--recent',str(n),'--priority','--details')
                self.assertEqual(result['day'], (TODAY-timedelta(days=n-1)).isoformat())
                self.assertEqual(result['hit_pages_total'], len(expected))
                hit, = result['matches']
                self.assertEqual(hit['hit_pages'], expected)
                self.assertEqual(hit['pages'], 5)
                self.assertEqual(hit['hit_details'][0]['strokes'], 3)
            self.assertEqual(hit['hit_details'][0]['days'], ['2026-01-01','2026-01-02'])
        self.assertFalse(list(self.root.rglob('*.pdf')))
        self.assertFalse((self.root/'visits.json').exists())
        result = self.cli('search','--day','2025-12-26')
        self.assertEqual(result['matches'][0]['hit_pages'], [4])
        for invalid in [('--recent','7','--day','2026-01-02'), ('--recent','1','--until','2026-01-02')]:
            with self.assertRaises(ValueError):
                self.cli('search',*invalid)

    def test_normal_sync_large_book_then_full_then_demand(self):
        self.cli('policy','--book-mib','1')
        (self.book/'PDFs/unused.pdf').write_bytes(b'X'*(policy.MIB+1))
        with patch.dict(os.environ, {'FREENOTES_SOURCE': str(self.src)}):
            result = reader.sync(self.root, immediate=True)
        self.assertEqual(result['dates']['indexed'], 1)
        self.assertEqual(result['updated'], 0)
        live = self.cli('search','--recent','7','--details')['matches'][0]
        self.assertEqual(live['mode'], 'demand')
        self.cli('policy','--book-mib','4')
        self.assertEqual(self.cli('trial','sync','--now')['updated'], 1)
        saved = self.query('--details')['matches'][0]
        self.assertEqual(saved['mode'], 'full')
        self.assertEqual(saved['hit_details'], live['hit_details'])
        with contextlib.closing(sqlite3.connect(self.root/dates.NAME)) as db, db:
            self.assertEqual(db.execute('SELECT count(*) FROM days').fetchone()[0], 0)
        self.cli('policy','demand','--id','fixture')
        with patch.object(render.Book,'__init__',side_effect=AssertionError('read manual demand')):
            self.assertEqual(self.query()['date_unindexed'], 1)
        self.assertTrue(self.cli('trial','page','fix','1','--saved').exists())

    def test_only_changed_layer_reparsed_and_old_hits_removed(self):
        self.query()
        with patch.object(render.Book, '__init__', side_effect=AssertionError('unchanged opened')):
            self.assertEqual(self.query()['hit_pages_total'], 3)
        self.change('FNPages/p2.dat', field(2, b'p2') + stroke(2, 14))
        with patch.object(dates, 'summary', wraps=dates.summary) as parse:
            self.assertEqual(self.query()['matches'][0]['hit_pages'], [1,3])
            self.assertEqual(parse.call_count, 1)
        stats = self.cli('status')['dates']
        self.assertEqual((stats['updated_layers'], stats['reused_layers']), (1,3))
        self.assertEqual(self.cli('search','--day','2025-12-19')['hit_pages_total'], 1)
        self.change('FNPages/p2.dat', field(2,b'p2'))
        self.query()
        self.assertEqual(self.cli('search','--day','2025-12-19')['count'], 0)

    def test_missing_corrupt_and_recovered(self):
        self.query()
        file = self.book/'FNPages/p1.dat'
        st = file.stat()
        original = file.read_bytes()
        file.write_bytes(b'?' * len(original))
        os.utime(file,ns=(st.st_atime_ns, st.st_mtime_ns))
        result = self.query('--details')
        self.assertEqual(result['partial_pages'], {'unverified':1})
        self.assertEqual(result['matches'][0]['date_issues'], [[1,'unverified']])
        self.assertEqual(result['matches'][0]['hit_pages'], [2,3])
        file.unlink()
        self.assertEqual(self.query()['partial_pages'], {'missing':1})
        file.write_bytes(original)
        self.assertEqual(self.query()['hit_pages_total'],3)
        (self.book/'fileHash.dat').unlink()
        result = self.query()
        self.assertEqual(result['date_gaps'], {'missing':1})
        self.assertEqual(result['hit_pages_total'],0)
        manifest(self.book,self.files)
        self.assertEqual(self.query()['hit_pages_total'],3)

    def test_never_reads_cloud_or_background(self):
        original = render.read_member
        forbidden = {'FNPages/p2.dat','PDFs/base.pdf'}
        def local_only(path, name, limit):
            self.assertNotIn(name, forbidden)
            return original(path, name, limit)
        inode = (self.book/'FNPages/p2.dat').stat().st_ino
        with patch.object(policy,'placeholder',side_effect=lambda st:st.st_ino==inode), \
                patch.object(render,'read_member',side_effect=local_only):
            result = self.query()
            self.assertEqual(result['partial_pages'], {'cloud_only':1})
            self.assertEqual(result['matches'][0]['hit_pages'],[1,3])
        self.assertEqual(self.query()['hit_pages_total'],3)
        inode = (self.book/'document.dat').stat().st_ino
        with patch.object(policy,'placeholder',side_effect=lambda st:st.st_ino==inode), \
                patch.object(render.Book, '__init__', side_effect=AssertionError('not local')):
            self.assertEqual(self.query()['date_gaps'], {'cloud_only':1})

    def test_offline_cache_and_lost_index(self):
        self.query()
        self.src.rename(self.src.with_name('offline'))
        with self.assertRaisesRegex(ValueError,'离线'):
            self.query()
        cached = self.query('--cached')
        self.assertTrue(cached['cached'])
        self.assertEqual(cached['hit_pages_total'],3)
        (self.root/dates.NAME).unlink()
        self.assertEqual(self.query('--cached')['date_gaps'], {'index_missing':1})

    def test_missing_package_and_directory_index(self):
        self.query()
        tree(self.src, [('fixture','课程/网络','流量控制'), ('absent','课程','未到齐')])
        result = self.query()
        self.assertEqual(result['date_gaps'], {'missing':1})
        self.assertEqual(result['hit_pages_total'],3)
        self.assertEqual(self.cli('status','--brief')['missing'],1)
        (self.src/'foldertree.frdata').unlink()
        with self.assertRaisesRegex(ValueError, '刷新失败'):
            self.query()
        self.assertEqual(self.query('--cached')['hit_pages_total'],3)

    def test_no_timestamp_and_missing_layer_are_not_silent(self):
        from image_fixtures import stroke as undated
        self.change('FNPages/p1.dat', field(2,b'p1') + undated())
        result = self.query('--details')
        self.assertEqual(result['partial_pages'], {'undated':1})
        self.assertEqual(result['matches'][0]['hit_pages'],[2,3])
        self.assertEqual(self.cli('trial','stats')[TODAY.isoformat()]['search']['partial_pages_undated'],1)

    def test_changed_full_book_is_read_live_without_replacement(self):
        self.cli('trial','sync','--now')
        dest = next((self.root/'阅读副本').glob('*.pdf'))
        old = dest.read_bytes()
        self.change('FNPages/p2.dat', field(2,b'p2') + stroke(2,10))
        fresh = self.query()
        self.assertEqual(fresh['matches'][0]['mode'],'demand')
        self.assertEqual(fresh['matches'][0]['hit_pages'],[1,3])
        self.assertEqual(dest.read_bytes(),old)

    def test_symlink_and_content_free_statistics(self):
        target = self.root/'external'
        target.write_bytes(b'keep this')
        with redirected_link(self.root/dates.NAME,target), self.assertRaisesRegex(ValueError,'索引路径'):
            self.query()
        self.assertEqual(target.read_bytes(),b'keep this')
        self.assertEqual(self.cli('trial','stats')[TODAY.isoformat()]['search']['failed_validation'],1)

    def test_policy_changes_and_unsupported(self):
        self.query()
        self.cli('policy','demand','--folder','课程')
        self.assertEqual(self.cli('search','--recent','7')['count'],0)
        with patch.object(render.Book, '__init__', side_effect=AssertionError('excluded')):
            self.assertEqual(self.query('--priority')['count'],0)
            self.assertEqual(self.query()['date_unindexed'],1)
        self.cli('policy','priority','--folder','课程')
        (self.book/'FNPages').rename(self.book/'FNBlocks')
        self.assertEqual(self.query()['date_gaps'], {'unsupported':1})

    def test_metrics_do_not_include_arguments_or_identifiers(self):
        self.query('流量控制')
        self.assertTrue(self.cli('trial','page','fix','1','--width','400').exists())
        with self.assertRaises(ValueError):
            self.cli('trial','page','fix','1234')
        row = self.cli('trial','stats')[TODAY.isoformat()]
        self.assertGreater(row['search']['output_bytes'], 0)
        self.assertGreater(row['cache_bytes'], 0)
        self.assertEqual(row['page']['calls'], 2)
        self.assertEqual(row['page']['failed_validation'], 1)
        data = json.dumps(row,ensure_ascii=False)
        for private in ('fixture','流量控制','课程',str(self.src)):
            self.assertNotIn(private,data)
        self.assertFalse(trial.stats(self.root, TODAY+timedelta(days=14)))

    def test_read_only_source_and_binding(self):
        self.query()
        self.assertFalse(list(self.src.rglob('*.sqlite*')))
        other = self.src.parent/'other'
        other.mkdir()
        with self.assertRaisesRegex(ValueError, '来源'):
            self.cli('trial','setup',str(other))
        with self.assertRaisesRegex(ValueError,'输入与输出'):
            self.cli('trial','setup',str(self.root.parent))
        (self.root/'policy.json').unlink()
        with self.assertRaisesRegex(ValueError, '策略'):
            self.query()

    def test_changed_during_scan_and_repair(self):
        original = dates.summary
        def mutate(raw, key, *geometry):
            result = original(raw, key, *geometry)
            if key == b'p1':
                (self.book/'fileHash.dat').write_bytes(b'mutated')
            return result
        with patch.object(dates, 'summary', side_effect=mutate):
            result = self.query()
            self.assertEqual(result['date_gaps'], {'unverified':1})
            self.assertEqual(result['count'],0)
        manifest(self.book,self.files)
        self.assertEqual(self.query()['hit_pages_total'],3)
