"""Synthetic controls for provider-independent geographic comparison."""

from contextlib import redirect_stderr
from copy import deepcopy
import hashlib
from io import StringIO
import json
from math import sqrt
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET

from PIL import Image

from archive_research.geomatching import compare, main, publish_output


def area(area_id, edges):
    return {'id': area_id, 'crs': 'EPSG:25833', 'bbox': [0, 0, 200, 200],
            'source_id': 'synthetic survey', 'edition': 'test edition', 'coverage': 'present',
            'survey_period': [1930, 1932],
            'edges': [{'id': f'line-{index}', 'feature_id': f'building-{index // 3}',
                       'points': [list(a), list(b)]} for index, (a, b) in enumerate(edges)]}


def fixture():
    right_site = [((18, 30, 8), (75, 30, 8)), ((18, 30, 8), (18, 65, 8)),
                  ((18, 65, 8), (75, 65, 8)), ((75, 65, 8), (75, 30, 8)),
                  ((85, 140, 13), (147, 140, 13)), ((95, 116, 9), (157, 116, 9)),
                  ((85, 140, 13), (95, 116, 9)), ((44, 100, 19), (52, 124, 19))]
    wrong_site = [((24, 30 + 15 * i, 8), (85 + 7 * i, 30 + 10 * i, 8)) for i in range(8)]
    # Independent reference for north at 30° elevation, 2 pixels/metre.
    observations = [{'id': f'stroke-{index}',
                     'points': [[350 - 2 * x, 125 + y - sqrt(3) * z] for x, y, z in edge]}
                    for index, edge in enumerate(right_site)]
    return {'observation': {'source_id': 'synthetic source image', 'image_size': [400, 400],
                            'period': [1930, 1930], 'edges': observations},
            'areas': [area('positive', right_site), area('wrong-site', wrong_site)],
            'search': {'bearings': [0, 90, 180, 270], 'elevations': [15, 30, 45],
                       'scales': [0.8, 1, 1.25], 'offsets': [-0.15, 0, 0.15]}}


class GeometryMatching(unittest.TestCase):
    def test_spatial_layout_distinguishes_positive_and_wrong_site(self):
        report = compare(fixture())
        self.assertEqual(report['status'], 'geometry_distinguishes_candidates')
        self.assertEqual(report['highest_geometry_score_area'], 'positive')
        self.assertGreater(report['geometry_margin'], 0.5)
        positive, wrong = report['areas']
        self.assertAlmostEqual(positive['geometry_score'], 1.0)
        self.assertEqual(positive['view']['bearing'], 0)
        self.assertEqual(positive['view']['elevation'], 30)
        self.assertAlmostEqual(positive['view']['pixels_per_metre'], 2)
        self.assertEqual(positive['matched_edge_count'], 8)
        self.assertEqual(positive['tested_transforms'], wrong['tested_transforms'])
        self.assertEqual(positive['model_edges'][0]['provenance'][0]['feature_id'], 'building-0')

    def test_equivalent_geometry_ambiguous_with_substituted_area_configuration(self):
        payload = fixture()
        duplicate = deepcopy(payload['areas'][0])
        duplicate.update(id='another-configured-area', source_id='another provider')
        duplicate['bbox'] = [500, 300, 700, 500]
        for edge in duplicate['edges']:
            edge['points'] = [[x + 500, y + 300, z] for x, y, z in edge['points']]
        payload['areas'][1] = duplicate
        report = compare(payload)
        self.assertEqual(report['status'], 'inconclusive')
        self.assertAlmostEqual(report['geometry_margin'], 0)
        self.assertIsNone(report['highest_geometry_score_area'])
        self.assertCountEqual(report['highest_geometry_score_areas'], ['positive', 'another-configured-area'])
        self.assertIn('insufficient_geometry_margin', report['reasons'])
        self.assertEqual(report['areas'][1]['source_id'], 'another provider')
        self.assertEqual(report['areas'][1]['bbox'], (500, 300, 700, 500))

    def test_modern_comparison_with_unverified_period_is_inconclusive(self):
        payload = fixture()
        payload['areas'][0].update(survey_period=[2024, 2024], coverage='partial',
                                   coverage_note='Historic building may have been rebuilt')
        payload['areas'][1].update(survey_period=None, coverage='unknown')
        report = compare(payload)
        self.assertEqual(report['status'], 'inconclusive')
        self.assertIn('incomplete_period_comparison', report['reasons'])
        self.assertEqual(report['highest_geometry_score_area'], 'positive')
        positive, wrong = report['areas']
        self.assertAlmostEqual(positive['geometry_score'], 1)
        self.assertEqual(positive['evidence_limits'], ['coverage_partial', 'outside_observation_period'])
        self.assertIn('survey_period_unknown', wrong['evidence_limits'])
        payload['observation']['period'] = None
        self.assertIn('observation_period_unknown', compare(payload)['areas'][0]['evidence_limits'])

    def test_shared_outline_counts_once_with_both_provider_ids(self):
        payload = fixture()
        edges = payload['areas'][0]['edges']
        duplicate = deepcopy(edges[0])
        duplicate.update(id='also-in-footprints', source_id='cadastre')
        duplicate['points'].reverse()
        edges.append(duplicate)
        positive = compare(payload)['areas'][0]
        self.assertEqual(len(positive['model_edges']), 8)
        self.assertEqual(len(positive['model_edges'][0]['provenance']), 2)
        self.assertAlmostEqual(positive['geometry_score'], 1)

    def test_absent_geometry_retains_candidate(self):
        payload = fixture()
        payload['areas'][1].update(edges=[], coverage='missing')
        result = compare(payload)
        self.assertEqual(result['status'], 'inconclusive')
        self.assertIn('insufficient_measurable_candidates', result['reasons'])
        self.assertIsNone(result['geometry_margin'])
        self.assertIsNone(result['areas'][1]['geometry_score'])

    def test_cli_writes_bound_geometry_receipt_and_source_overlays(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            payload = fixture()
            image = root / 'source.png'
            Image.new('RGB', (400, 400), 'white').save(image)
            payload['observation']['image_path'] = str(image)
            digest = hashlib.sha256(image.read_bytes()).hexdigest()
            payload['observation']['provenance'] = {'crop_sha256': digest}
            path, receipt = root / 'input.json', root / 'report.json'
            path.write_text(json.dumps(payload), encoding='utf-8')
            main([str(path), str(receipt), '--overlays'])
            report = json.loads(receipt.read_text(encoding='utf-8'))
            self.assertEqual(report['input_sha256'], hashlib.sha256(path.read_bytes()).hexdigest())
            self.assertEqual(report['observation']['image_sha256'], digest)
            namespace = {'svg': 'http://www.w3.org/2000/svg'}
            for candidate in report['areas']:
                svg = ET.parse(root / candidate['overlay_file'])
                self.assertEqual(svg.find('svg:title', namespace).text, candidate['id'])
                self.assertTrue(svg.find('svg:image', namespace).get('href').startswith('data:image/png;base64,'))
                self.assertEqual(len(svg.findall('svg:g/svg:line', namespace)), 16)

    def test_interrupted_overlay_publication_can_be_replayed_and_detects_conflicts(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source, receipt = root / 'input.json', root / 'report.json'
            first, second = root / 'report-area-01.svg', root / 'report-area-02.svg'
            source.write_text(json.dumps(fixture()), encoding='utf-8')

            def stop_after_first_overlay(path, content):
                if path == second:
                    raise OSError('interrupted publication')
                publish_output(path, content)

            command = [str(source), str(receipt), '--overlays']
            with patch('archive_research.geomatching.publish_output', side_effect=stop_after_first_overlay):
                self.assert_cli_error(command, 'interrupted publication')
            first_identity = (first.stat().st_ino, first.read_bytes())
            self.assertFalse(second.exists())
            self.assertFalse(receipt.exists())
            main(command)
            self.assertEqual((first.stat().st_ino, first.read_bytes()), first_identity)
            self.assertTrue(second.is_file())
            receipt_bytes = receipt.read_bytes()
            with patch('archive_research.geomatching.publish_output', side_effect=AssertionError):
                main(command)
            second.write_bytes(b'conflicting SVG')
            self.assert_cli_error(command, 'File exists with conflicting contents')
            self.assertEqual(second.read_bytes(), b'conflicting SVG')
            self.assertEqual(receipt.read_bytes(), receipt_bytes)
            second.unlink()
            receipt.write_bytes(b'conflicting report')
            self.assert_cli_error(command, 'File exists with conflicting contents')
            self.assertFalse(second.exists())

    def test_same_size_crop_with_wrong_digest_is_rejected_with_or_without_overlay(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source, receipt = root / 'input.json', root / 'report.json'
            image = root / 'source.png'
            Image.new('RGB', (400, 400), 'white').save(image)
            digest = hashlib.sha256(image.read_bytes()).hexdigest()
            Image.new('RGB', (400, 400), 'black').save(image)
            payload = fixture()
            payload['observation']['provenance'] = {'crop_sha256': digest}
            payload['observation']['image_path'] = str(image)
            source.write_text(json.dumps(payload), encoding='utf-8')
            for options in ([], ['--overlays']):
                self.assert_cli_error([str(source), str(receipt), *options],
                                      'differs from observation provenance.crop_sha256')
            self.assertFalse(receipt.exists())
            self.assertEqual(sorted(path.name for path in root.iterdir()), ['input.json', 'source.png'])

    def assert_cli_error(self, command, message):
        captured = StringIO()
        with redirect_stderr(captured), self.assertRaises(SystemExit) as failure:
            main(command)
        self.assertEqual(failure.exception.code, 2)
        self.assertIn(message, captured.getvalue())


if __name__ == '__main__':
    unittest.main()
