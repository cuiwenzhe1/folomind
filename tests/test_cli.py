"""Exercise the actual launcher from outside an isolated checkout."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from PIL import Image

from image_fixtures import gallery
from test_policy import tree


@unittest.skipIf(os.name=="nt", "POSIX launcher, Windows has a separate test")
class LauncherTests(unittest.TestCase):
    """macOS shell and relative file arguments."""
    def test_select_render_save_and_reopen_offline(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        root, src = base / 'reader test', base / '模拟来源'
        root.mkdir()
        src.mkdir()
        _, files = gallery(src)
        tree(src, [('fixture', '课程/网络', '流量控制')])
        project = Path(__file__).resolve().parents[1]
        shutil.copytree(project / 'src', root / 'src')
        shutil.copy(project / 'reader', root)
        (root / '.venv').symlink_to(sys.prefix, target_is_directory=True)

        def cli(*args, online=True):
            env = os.environ.copy()
            env.pop('FREENOTES_SOURCE', None)
            if online:
                env['FREENOTES_SOURCE'] = str(src)
            result = subprocess.run([root / 'reader', *args], cwd=base, env=env,
                                    capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, (args, result.stderr))
            if '--json' in args or (args[0] != 'page' and args[:2] != ('trial', 'page')):
                return json.loads(result.stdout)
            path = Path(result.stdout.strip())
            self.assertTrue(path.is_relative_to(root), path)
            with Image.open(path) as png:
                self.assertEqual(png.size, (352, 400))
                png.verify()
            if '--saved' in args:
                self.assertIn('已保存版本', result.stderr)
            return path.read_bytes()

        directory = base / '单独 资料'
        directory.mkdir()
        (directory/'题目.png').write_bytes(files['Objects/Images/red.png'])
        self.assertEqual(cli('library','add','练习',directory.name,online=False)['mode'],'demand')
        self.assertEqual(cli('library','refresh','练习',online=False)['added'],1)
        self.assertEqual(cli('library','search','题目',online=False)['matches'][0]['file'],'题目.png')
        self.assertEqual(cli('status', '--brief')['status'], '尚未检查')
        picture = base / '独立 picture.png'
        picture.write_bytes(files['Objects/Images/red.png'])
        self.assertEqual(cli('file','inspect',picture.name,online=False)['format'],'png')
        self.assertFalse((root / '.local/trial.json').exists())
        cli('policy', 'auto')
        self.assertEqual(cli('plan', '--folders')['totals']['demand'], 1)
        self.assertFalse((root / '.local/state.json').exists())
        self.assertEqual(cli('sync', '--now', '--brief')['updated'], 0)
        self.assertEqual(cli('search', '流量', '--folder', '课程')['count'], 1)
        export = cli('images', 'fix', '--page', '1', '--extract', 'red')
        self.assertEqual(Path(export['path']).read_bytes(), files['Objects/Images/red.png'])
        clip = ('page', 'fix', '1', '--clip', '0', '0', '0.5', '0.5', '--width', '352')
        first = cli(*clip)
        self.assertFalse(list(root.rglob('*.pdf')))
        cli('policy', 'priority', '--folder', '课程/网络')
        self.assertEqual(cli('plan', '--folders')['totals']['full'], 1)
        self.assertTrue(cli('trial','setup',str(src),online=False)['configured'])
        summary = cli('trial','search','--recent','3','--priority',online=False)
        self.assertEqual(summary['partial_pages'], {'undated':1})
        self.assertEqual(cli('trial','search','--changes',online=False)['count'],0)
        self.assertEqual(cli('trial','outline','fix',online=False)['state'],'no_outline')
        self.assertEqual(cli('trial','fetch','fix','--dry-run',online=False)['requested_files'],0)
        self.assertEqual(first, cli('trial',*clip,online=False))
        self.assertEqual(cli('trial','index','fix','--pages','1',online=False)['coverage'],{'indexed':1})
        hit, = cli('trial','search','--body','vector',online=False)['matches']
        checks = cli('trial','inspect','fix','--page','1',online=False)
        self.assertEqual(checks['version'],hit['version'])
        preview = cli('trial',*clip,'--json','--expect-version',hit['version'],online=False)
        self.assertEqual(first,Path(preview['path']).read_bytes())
        self.assertFalse(list(root.rglob('*.pdf')))
        self.assertEqual(cli('trial','status','--brief')['dates']['indexed'], 1)
        cli('policy', 'full', '--id', 'fixture')
        self.assertEqual(cli('sync', '--now', '--brief')['updated'], 1)
        cli('policy', 'inherit', '--id', 'fixture')
        cli('policy', 'demand', '--folder', '课程/网络')
        self.assertEqual(cli('sync', '--now', '--brief')['selection']['demand'], 1)
        self.assertEqual(first, cli(*clip, '--saved', online=False))
        self.assertEqual(cli('images', 'fix', '--page', '1', '--saved', online=False)['count'], 3)
        self.assertTrue(cli('search', '--details', online=False)['matches'][0]['saved'])
        self.assertEqual(cli('storage')['saved'], 1)
        src.rename(base/'offline')
        self.assertTrue(cli('trial','search','--cached',online=False)['cached'])
        self.assertEqual(first,cli('trial',*clip,'--saved',online=False))


@unittest.skipUnless(os.name=='nt','Windows source launcher')
class WindowsSourceLauncher(unittest.TestCase):
    def test_relative_chinese_cmd_arguments(self):
        """Use the source venv via a disposable local junction, no account changes."""
        import _winapi
        from freenotes_reader import __version__, doctor
        if doctor.PORTABLE:
            self.skipTest('Source checkout only')
        with tempfile.TemporaryDirectory(prefix='拾页 Test ') as tmp:
            base = Path(tmp).resolve()
            project = Path(__file__).resolve().parents[1]
            src = base/'模拟 来源'
            src.mkdir()
            gallery(src)
            tree(src,[('fixture','课程/网络','流量控制')])
            shutil.copytree(project/'src',base/'src')
            shutil.copytree(project/'examples',base/'examples')
            shutil.copytree(project/'tests',base/'tests')
            shutil.copy(project/'folomind.cmd',base)
            link = base/'.venv'
            _winapi.CreateJunction(str(Path(sys.prefix).resolve()),str(link))
            shell = str(Path(os.environ['SystemRoot'])/'System32/cmd.exe')
            def call(*args):
                result = subprocess.run([shell,'/d','/c','folomind.cmd',*args],
                    cwd=base,env=dict(os.environ,PYTHONPATH='invalid',PYTHONHOME='invalid'),
                    timeout=60,capture_output=True,check=True)
                return json.loads(result.stdout)
            try:
                self.assertEqual(call('doctor','--json')['version'],__version__)
                demo = subprocess.run([shell,'/d','/c','folomind.cmd','demo'],cwd=base,
                                      timeout=60,capture_output=True,check=True)
                lines = demo.stdout.decode('utf-8').splitlines()
                self.assertIn('第 1 页',lines[0])
                self.assertTrue((base/lines[-1]).is_file())
                self.assertEqual(call('init','notes',src.name)['state'],'preview')
                self.assertEqual(call('init','notes',src.name,'--folder','课程')['coverage']['priority'],1)
                self.assertEqual(call('trial','search','流量')['count'],1)
            finally:
                link.rmdir()
