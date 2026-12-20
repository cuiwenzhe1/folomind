"""First-use flows in an empty working directory."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from benchmark_search import invoke
from test_study import DAY, sample
from freenotes_reader import policy, render


class Onboarding(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()/'dev'
        self.source = self.root.parent/'模拟 资料'
        self.source.mkdir()
        sample(self.source)

    def run_cli(self,*args):
        return invoke(self.root,*args)[0]

    def test_init(self):
        with patch.object(render,'open_background',side_effect=AssertionError('PDF')):
            self.run_cli('init','notes',str(self.source),'--folder','课程')
            result = self.run_cli('trial','search','--day',DAY,'--cached')
        self.assertEqual(result['hit_pages_total'],12)
        self.assertEqual(policy.load(self.root)['default'],'demand')
        self.assertFalse(list(self.root.rglob('*.pdf')))
        self.assertEqual(self.run_cli('status')['coverage']['priority'],1)
        with self.assertRaises(ValueError):
            self.run_cli('init','notes',str(self.source),'--folder','不存在')
        self.assertEqual(policy.load(self.root)['folders'],{'课程':'priority'})

    def test_file_library_and_cache(self):
        pdf = self.source/'fixture.frnote'/'PDFs'/'base.pdf'
        self.assertEqual(self.run_cli('init','file',str(pdf))['pages'],1)
        self.run_cli('init','library',str(pdf.parent),'--name','课程')
        self.assertFalse((self.root/'trial.json').exists())
        self.run_cli('init','notes',str(self.source),'--id','fixture')
        preview = self.run_cli('trial','page','fixture','1','--json')
        image = Path(preview['path'])
        self.assertEqual(self.run_cli('storage')['cleanup']['pages'],1)
        self.assertTrue(image.exists())
        self.run_cli('storage','--clear-pages')
        self.assertFalse(image.exists())
        self.run_cli('trial','page','fixture','1','--json')
        image.write_bytes(b'changed')
        self.assertEqual(self.run_cli('storage','--clear-pages')['cleanup']['skipped'],1)
        self.assertTrue(image.exists())
        self.assertTrue(pdf.exists())

    def test_preview_does_not_bind_or_convert(self):
        data = self.run_cli('init','notes',str(self.source))
        self.assertEqual(data['matches'][0]['id'],'fixture')
        self.assertFalse((self.root/'trial.json').exists())
        self.assertIsNone(policy.load(self.root))
        self.assertFalse(list(self.root.glob('*.sqlite3')))
