"""Explicit outline plans, verified detector origins, and ordinary runner receipts."""
from dataclasses import asdict, replace
import hashlib
import json
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

import test_positioned_extraction as fixtures
from archive_research import Artifact, Page, Recipe, Region, Result, storage
from archive_research.receipts import outline_box, read_current
from archive_research.result_records import publish
from archive_research.runner import extract_one, load_plan


class OutlineRunnerTests(unittest.TestCase):
    setUp = fixtures.PositionedTests.setUp
    bind = fixtures.PositionedTests.bind

    def photo(self, name='photo.png', background='#1c2844'):
        path = self.input / name
        with Image.new('RGB', (160, 120), background) as image:
            ImageDraw.Draw(image).polygon(
                [(40, 53), (92, 27), (110, 54), (110, 91), (40, 91)], fill='#eaddac')
            image.save(path)
        return Page(self.bind(path), 1, 'image', 0, 160, 120)

    def parent(self, page):
        region = asdict(Region(.197, .15, .54, .65))
        proposal_id = 'whole:0'
        feature = {'kind': 'object-regions', 'regions': [{'id': proposal_id, 'region': region}]}
        data = json.dumps(feature).encode()
        name = 'synthetic-detector.json'
        storage.write(self.output, name, data)
        artifact = Artifact('artifacts', name, 'object-region-detections', hashlib.sha256(data).hexdigest())
        recipe = Recipe.create('object-regions', '2', detector='transformers-grounding-dino')
        result = Result(page, recipe, 'complete', 0, (artifact,))
        key = recipe.cache_key(page)
        row, evidence = publish(self.roots, 'artifacts', key, {
            'result': result.record(), 'feature': feature, 'words': [],
            'artifact_stamps': {name: storage.stamp(self.output / name)},
        })
        provenance = {'kind': 'grounding-dino', 'key': key, 'receipt_sha256': row['result_sha256'],
                      'evidence_sha256': evidence, 'proposal_id': proposal_id}
        return provenance, outline_box(page, region)

    def task(self, page, provenance=None, box=None):
        return {'id': 'building', 'extractor': 'object-outlines', 'page': asdict(page),
                'settings': {'box': box or {'x': 31, 'y': 18, 'width': 87, 'height': 78},
                             'box_provenance': provenance or {'kind': 'assistant',
                                                              'record': 'synthetic source observation'}}}

    def test_explicit_plan_runs_and_reuses_ordinary_receipt(self):
        page = self.photo()
        task = self.task(page)
        path = self.output / 'outline-plan.json'
        plan = {'format': 'archive-research-plan-1', 'metadata_adopted': False, 'tasks': [task]}
        path.write_text(json.dumps(plan))
        first = extract_one(self.roots, 'artifacts', load_plan(path)['tasks'][0])
        self.assertEqual(first['state'], 'complete', first)
        row, result, digest = read_current(self.roots, 'artifacts', first['key'])
        self.assertEqual(digest, first['result_sha256'])
        self.assertEqual(result.page, page)
        self.assertEqual(row['words'], [])
        self.assertEqual({a.kind for a in result.artifacts}, {'processed-page', 'object-outline-proposal'})
        artifact = next(a for a in result.artifacts if a.kind == 'object-outline-proposal')
        self.assertEqual(json.loads(self.roots.artifact(artifact).read_bytes()), row['feature'])
        self.assertEqual(row['feature']['status'], 'proposed')
        with patch('archive_research.runner.render', side_effect=AssertionError('must use receipt')):
            second = extract_one(self.roots, 'artifacts', task)
        self.assertTrue(second['reused'], second)
        self.assertEqual(second['result_sha256'], digest)

    def test_plan_requires_a_bounded_native_pixel_box_and_provenance(self):
        task = self.task(self.photo())
        path = self.output / 'invalid-outline-plan.json'
        for invalid in (
            {**task, 'settings': {}},
            {**task, 'settings': {**task['settings'], 'box_provenance': {'kind': 'detected'}}},
            {**task, 'region': asdict(Region(.1, .1, .3, .3))},
        ):
            path.write_text(json.dumps({'format': 'archive-research-plan-1', 'metadata_adopted': False,
                                        'tasks': [invalid]}))
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                load_plan(path)

    def test_detector_origin_binds_exact_view_proposal_box_and_receipt_key(self):
        page = self.photo()
        origin, box = self.parent(page)
        self.assertEqual(box, {'x': 31, 'y': 18, 'width': 87, 'height': 78})
        first = extract_one(self.roots, 'artifacts', self.task(page, origin, box))
        self.assertEqual(first['state'], 'complete', first)
        read_current(self.roots, 'artifacts', first['key'])

        other = self.photo('other.png', '#24442a')
        for task, problem in (
            (self.task(other, origin, box), 'belongs to another page'),
            (self.task(replace(page, kind='tiff', index=1), origin, box), 'belongs to another page'),
            (self.task(page, {**origin, 'proposal_id': 'whole:1'}, box), 'selected proposal'),
            (self.task(page, origin, {**box, 'x': box['x'] + 1}), 'differs from the selected'),
            (self.task(page, {**origin, 'key': '0' * 64}, box), 'must be a Grounding DINO detection receipt'),
        ):
            with self.subTest(problem=problem), patch('archive_research.runner.render',
                                                       side_effect=AssertionError('must reject before render')):
                outcome = extract_one(self.roots, 'artifacts', task)
                self.assertEqual(outcome['state'], 'error', outcome)
                self.assertIn(problem, outcome['error'])

    def test_corrupt_parent_is_refused_on_reopen_and_before_warm_reuse(self):
        page = self.photo()
        origin, box = self.parent(page)
        task = self.task(page, origin, box)
        first = extract_one(self.roots, 'artifacts', task)
        self.assertEqual(first['state'], 'complete', first)
        (self.output / ('evidence-' + origin['evidence_sha256'] + '.json')).write_bytes(b'tampered')
        with self.assertRaisesRegex(ValueError, 'Retained receipt changed'):
            read_current(self.roots, 'artifacts', first['key'])
        with patch('archive_research.runner.render', side_effect=AssertionError('must reject before render')):
            outcome = extract_one(self.roots, 'artifacts', task)
        self.assertEqual(outcome['state'], 'error', outcome)
        self.assertIn('Retained receipt changed', outcome['error'])


if __name__ == '__main__':
    unittest.main()
