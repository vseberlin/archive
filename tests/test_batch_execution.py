"""Bounded subprocess progress, timeout and selective resume on invented PDFs."""
from dataclasses import asdict
import json
import os
import shutil
import sys
import unittest
from unittest.mock import patch

import test_positioned_extraction as fixtures
from archive_research import pipeline
from archive_research.preparation import inspect_page
from archive_research.web.fixtures import pdf_bytes


class BatchExecutionTests(unittest.TestCase):
    setUp = fixtures.PositionedTests.setUp
    bind = fixtures.PositionedTests.bind
    pdf = fixtures.PositionedTests.pdf

    def plan(self):
        first = self.pdf()
        second_file = self.input / 'second.pdf'
        second_file.write_bytes(pdf_bytes('SECOND PAGE', 1, '2', 'Different text'))
        second = inspect_page(self.roots, self.bind(second_file), 2, 'pdf', 1)
        config = self.base / 'roots.toml'
        config.write_text(f'[roots.source]\npath={json.dumps(str(self.input))}\naccess="read"\n'
                          f'[roots.artifacts]\npath={json.dumps(str(self.output))}\naccess="work"\n')
        plan = self.base / 'plan.json'
        plan.write_text(json.dumps({'format': 'archive-research-plan-1', 'metadata_adopted': False,
                                    'tasks': [{'id': str(i), 'page': asdict(page), 'extractor': 'pdf-text',
                                               'settings': {'dpi': 100}} for i, page in enumerate((first, second))]}))
        return config, plan

    def test_bounded_chunk_progress_and_resume(self):
        config, plan = self.plan()
        first = pipeline.extract(config, plan, chunk_size=2, worker_timeout=30)
        self.assertEqual([a['state'] for a in first['attempts']], ['complete', 'complete'], first)
        second = pipeline.extract(config, plan, chunk_size=2, worker_timeout=30)
        self.assertTrue(all(a['reused'] for a in second['attempts']), second)
        progress = list(self.output.glob('worker-*.json'))
        self.assertEqual(len(progress), 1)
        self.assertEqual(len(json.loads(progress[0].read_text())['attempts']), 2)

    def test_timeout_keeps_finished_prefix_and_retry_uses_its_receipt(self):
        config, plan = self.plan()
        sentinel_dirs = [self.output / name for name in ('.page-unrelated', '.worker-scratch-unrelated')]
        for directory in sentinel_dirs:
            directory.mkdir()
            (directory / 'keep.txt').write_text('unrelated')
        marker = self.base / 'scratch-paths.json'
        tools = self.base / 'tools'
        tools.mkdir()
        pdftotext = tools / 'pdftotext'
        real_pdftotext = shutil.which('pdftotext')
        pdftotext.write_text(f'''#!{sys.executable}
import json
import os
from pathlib import Path
import sys
import time

if '-bbox-layout' in sys.argv and sys.argv[-2] == {str(self.input / 'second.pdf')!r}:
    root = Path({str(self.output)!r})
    paths = sorted(str(path) for path in root.glob('.worker-scratch-*/.page-*/*.png'))
    Path({str(marker)!r}).write_text(json.dumps(paths))
    time.sleep(60)
os.execv({real_pdftotext!r}, [{real_pdftotext!r}, *sys.argv[1:]])
''')
        pdftotext.chmod(0o700)
        # Pause on item two, after rendering its scratch and publishing item one.
        with patch.dict(os.environ, {'PATH': str(tools) + os.pathsep + os.environ['PATH']}):
            timed_out = pipeline.extract(config, plan, chunk_size=2, worker_timeout=3)
        self.assertEqual([a['state'] for a in timed_out['attempts']], ['complete', 'worker_timeout'])
        scratch_paths = json.loads(marker.read_text())
        self.assertEqual([os.path.basename(path) for path in scratch_paths], ['processed.png', 'render.png'])
        self.assertCountEqual(self.output.glob('.worker-scratch-*'), [sentinel_dirs[1]])
        self.assertCountEqual(self.output.glob('.page-*'), [sentinel_dirs[0]])
        for directory in sentinel_dirs:
            self.assertEqual((directory / 'keep.txt').read_text(), 'unrelated')
        resumed = pipeline.extract(config, plan, chunk_size=2, worker_timeout=30)
        self.assertTrue(resumed['attempts'][0]['reused'])
        self.assertEqual(resumed['attempts'][1]['state'], 'complete')

    def test_invalid_worker_bounds_fail_before_launch(self):
        config, plan = self.plan()
        for size, timeout in ((0, 30), (17, 30), (1, 0)):
            with self.subTest(size=size, timeout=timeout), self.assertRaisesRegex(ValueError, 'worker limits'):
                pipeline.extract(config, plan, chunk_size=size, worker_timeout=timeout)


if __name__ == '__main__':
    unittest.main()
