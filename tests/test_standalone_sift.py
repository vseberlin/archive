"""Standalone feature receipts must cover empty views and re-open without extraction."""
from contextlib import redirect_stdout
import io
import json
import unittest
from unittest.mock import patch

from PIL import Image
import test_positioned_extraction as fixtures
from archive_research import Page
from archive_research.cli import main
from archive_research.plan_builder import page_tasks
from archive_research.runner import extract_one, load_plan


class StandaloneSiftTests(unittest.TestCase):
    setUp = fixtures.PositionedTests.setUp
    bind = fixtures.PositionedTests.bind

    def run_view(self, image, name, *, settings=None, region=None):
        path = self.input / name
        image.save(path)
        page = Page(self.bind(path), 1, 'image', 0, *image.size)
        spec = {'material': 'photo', 'models': {}, 'extractors': ['sift-features']}
        tasks, skipped = page_tasks(spec, name, page)
        self.assertEqual(skipped, [])
        task, = tasks
        task.update(settings=settings or {}, region=region)
        plan = self.base / 'plan.json'
        plan.write_text(json.dumps({'format': 'archive-research-plan-1', 'metadata_adopted': False, 'tasks': [task]}))
        outcome = extract_one(self.roots, 'artifacts', load_plan(plan)['tasks'][0])
        self.assertEqual(outcome['state'], 'complete', outcome)
        row = json.loads((self.output / (outcome['key'] + '.json')).read_text())
        return task, outcome, row

    def test_zero_keypoints_are_complete_reusable_and_match_without_reading_pixels(self):
        import numpy as np
        task, first, row = self.run_view(Image.new('L', (256, 123), 127), 'blank.png')
        arrays = next(a for a in row['result']['artifacts'] if a['kind'] == 'sift-feature-arrays')
        with np.load(self.output / arrays['path'], allow_pickle=False) as archive:
            self.assertEqual(archive['points'].shape, (0, 2))
            self.assertEqual(archive['descriptors'].shape, (0, 128))
            self.assertEqual(archive['shape'].tolist(), [123, 256])
        config = self.base / 'roots.toml'
        config.write_text(f'[roots.source]\npath="{self.input}"\naccess="read"\n'
                          f'[roots.artifacts]\npath="{self.output}"\naccess="work"\n')
        with patch('PIL.Image.open', side_effect=AssertionError('decoded an image')), \
             patch('cv2.SIFT_create', side_effect=AssertionError('constructed a detector')):
            again = extract_one(self.roots, 'artifacts', task)
            self.assertTrue(again['reused'])
            self.assertEqual(first['evidence_sha256'], again['evidence_sha256'])
            # A descriptor-only comparison must still work when both pixel files are offline.
            prepared = next(a for a in row['result']['artifacts'] if a['kind'] == 'processed-page')
            (self.output / prepared['path']).rename(self.base / 'offline-prepared.png')
            (self.input / 'blank.png').rename(self.base / 'offline-source.png')
            output = io.StringIO()
            with redirect_stdout(output):
                main(['sift-match', '--roots', str(config), '--source-key', first['key'],
                      '--target-key', first['key']])
            result = json.loads(output.getvalue())
            self.assertEqual(result['status'], 'insufficient_features')
            self.assertEqual(result['matches'], 0)
            self.assertFalse(result['identity_confirmed'])

    def test_rotated_crop_proxy_coordinates_return_to_source(self):
        import numpy as np
        from archive_research.extractors.sift_features import compare_receipts
        rng = np.random.default_rng(7)
        image = Image.fromarray(rng.integers(0, 256, size=(601, 801), dtype=np.uint8))
        task, outcome, row = self.run_view(image, 'detail.png', settings={'proxy_edge': 256, 'clockwise': 90},
                                           region={'x': .25, 'y': .25, 'width': .5, 'height': .5})
        feat = row['feature']
        width, height = feat['processed_size']
        self.assertEqual(max(width, height), 256)
        a, b, c, d, e, f = feat['processed_to_source']
        # OpenCV integer positions denote pixel centers. Map outer edges back to the
        # indicated source crop, including outward rounding from the fractional region.
        corners = [(a*x+b*y+c, d*x+e*y+f)
                   for x in (-.5, width-.5) for y in (-.5, height-.5)]
        np.testing.assert_allclose([min(x for x,y in corners), min(y for x,y in corners),
                                    max(x for x,y in corners), max(y for x,y in corners)],
                                   [200, 150, 601, 451], atol=1e-8)
        artifact = next(a for a in row['result']['artifacts'] if a['kind'] == 'sift-feature-arrays')
        path = self.output / artifact['path']
        data = path.read_bytes()
        path.write_bytes(data[:-1])
        with self.assertRaisesRegex(ValueError, 'Artifact'):
            compare_receipts(self.roots, 'artifacts', outcome['key'], outcome['key'])
