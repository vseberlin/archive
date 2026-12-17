"""Small, independent search fixtures. No archive or database access."""
from pathlib import Path
import json
import runpy
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

from archive_research import sift, sift_retrieval as search


class SiftRetrievalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.index = Path(self.tmp.name) / 'test.npz'
        rng = np.random.default_rng(42)
        self.samples = [rng.integers(0, 100, size=(n, 128)).astype('f') for n in (260, 0, 187, 510)]
        self.rows = [dict(key=str(i), count=len(x), revision='current') for i, x in enumerate(self.samples)]
        with patch.object(search, 'features', return_value=(
                (r, (None, x, None)) for r, x in zip(self.rows, self.samples))):
            search.build(self.rows, self.index)

    def test_partial_reproduction_and_batch_order(self):
        index = search.load_index(self.rows, self.index)
        partial = self.samples[2][::3] + 1
        single = search.rank(index, [partial])[0]
        self.assertEqual(search.candidates(single, self.rows, 1)[0][0]['key'], '2')
        combined = search.rank(index, [self.samples[1], self.samples[3], partial], workers=2)
        np.testing.assert_array_equal(single, combined[2])
        self.assertEqual(combined[1].argmax(), 3)
        self.assertEqual(search.candidates(combined[0], self.rows, 20), [])
        self.assertTrue((combined[:, 1] == 0).all())

    def test_no_padding_and_tie_break(self):
        hits = search.candidates(np.array([2., 0., 2., 0.]), self.rows, 20)
        self.assertEqual([r['key'] for r, _ in hits], ['0', '2'])

    def test_edited_binding_invalidates_cache(self):
        for field in ('key', 'revision', 'count'):
            rows = [dict(self.rows[0], **{field: 10}), *self.rows[1:]]
            with self.assertRaisesRegex(ValueError, 'Stale SIFT index'):
                search.load_index(rows, self.index)

    def test_incomplete_rebuild_does_not_replace_index(self):
        data = self.index.read_bytes()
        with patch.object(search, 'features', return_value=[]), self.assertRaises(ValueError):
            search.build(self.rows, self.index)
        self.assertEqual(self.index.read_bytes(), data)

    def test_tfa_collapses_equal_receipts_only_with_matching_master_and_frame(self):
        source = dict(root='holdings', representation='master', sha256='a'*64, frame=0)
        artifact = dict(root='research', path='tfa/a', sha256='b'*64)
        def bind(src, art):
            return ('photo', 'rev', json.dumps(src), json.dumps(art))
        first = bind(source, artifact)
        same = bind(source, dict(artifact, path='tfa/b'))
        self.assertEqual(len(search._photo_rows([first, same])), 1)
        for conflict in (bind(dict(source, frame=1), artifact),
                         bind(source, dict(artifact, sha256='c'*64))):
            with self.assertRaisesRegex(ValueError, 'Ambiguous'):
                search._photo_rows([first, conflict])

    def test_reverse_batch_preserves_crop_order_and_unknown_counts(self):
        rows = [dict(key=r['key'], artifact={'path': r['key']}) for r in self.rows]
        inputs = [(r, (None, x, None)) for r, x in zip(rows, self.samples)]
        with patch.object(search, 'features', return_value=inputs):
            search.build(rows, self.index)
        index = search.load_index(rows, self.index)
        np.testing.assert_array_equal(np.diff(index[2]), [260, 0, 187, 510])
        with patch.object(search, 'gallery', return_value=self.rows), patch.object(search, 'features', return_value=inputs):
            found = search.queries(['3', '1', '0', '2'], reverse=True)
            self.assertEqual([r['key'] for r, _ in found], ['3', '1', '0', '2'])
            with self.assertRaises(ValueError):
                search.queries(['3', '1', '0', '7'], reverse=True)

    def test_reverse_panel_keeps_reproduction_direction_and_checks_hashes(self):
        check = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'tools/workbench-sift.py'))['check_panel']
        photos = [dict(key=f'p{i}', source=dict(path=str(i), sha256=str(i))) for i in range(7769)]
        crops = [(dict(key=f'c{i}', raster=f'h{i}'), None) for i in range(30)]
        cases = [dict(photo_postgres_key=f'p{i}', crop_postgres_key=f'c{i}',
                      photo_master=dict(path=str(i), sha256_catalogue=f'sha256:{i}'),
                      crop_locator=dict(member_sha256=f'h{i}')) for i in range(30)]
        check(cases, crops, photos, True)
        with self.assertRaises(ValueError):
            check(cases, crops[::-1], photos, True)
        photos[4]['source']['sha256'] = 'changed'
        with self.assertRaises(ValueError):
            check(cases, crops, photos, True)

    def test_hash_join_includes_zero_and_repeated_values(self):
        words = np.array([4, 1, 0, 5, 0, 65535], dtype='<u2')
        probes = np.array([0, 1, 0, 65535], dtype='<u2')
        found = [(int(g), int(q)) for a, b in search._collisions(words, probes) for g, q in zip(a, b)]
        self.assertEqual(found, [(1, 1), (2, 0), (2, 2), (4, 0), (4, 2), (5, 3)])

    def test_frequent_words_are_chunked(self):
        words = np.full(1025, 7, dtype='<u2')
        batches = list(search._collisions(words, words))
        self.assertEqual(sum(len(a) for a, b in batches), len(words)**2)
        self.assertTrue(all(len(a) <= 262144 for a, b in batches))
        self.assertEqual(int(batches[-1][1][-1]), 1024)

    def test_no_vote_on_blank_and_invalid_features(self):
        index = search.load_index(self.rows, self.index)
        with self.assertRaises(ValueError):
            search.rank(index, [self.samples[1]])
        with self.assertRaises(ValueError):
            search.rank(index, [-self.samples[0]])

    def test_zero_inlier_homography_stays_unsupported(self):
        cv = Mock()
        n = sift.DEFAULTS['min_inliers']
        cv.FlannBasedMatcher.return_value.knnMatch.return_value = [
            (SimpleNamespace(queryIdx=i, trainIdx=i, distance=1), SimpleNamespace(distance=5))
            for i in range(n)]
        cv.findHomography.return_value = np.eye(3), np.zeros((n, 1), dtype=np.uint8)
        engine = SimpleNamespace(cv=cv, np=np, profile=sift.DEFAULTS)
        arrays = (np.arange(2*n, dtype='f').reshape(n, 2), self.samples[0][:n], np.array([100, 100]))
        result = sift.compare_features(engine, arrays, arrays)
        self.assertEqual((result['status'], result['matches'], result['inliers']), ('not_supported', n, 0))
        cv.perspectiveTransform.assert_not_called()

    def test_forced_geometry_is_never_counted_as_retrieval(self):
        tool = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'tools/workbench-sift.py'))
        evaluate = tool['evaluate']
        report = {'depth': 20, 'results': [{'candidates': []}]}
        with patch.dict(evaluate.__globals__, check_panel=lambda *a: None,
                        verification=lambda *a: ({(0, 'target'): {'status': 'supported'}}, {})):
            evaluate(report, [{'crop_postgres_key': 'target', 'inventory': 'test'}], [], [], 1)
        self.assertIsNone(report['results'][0]['rank'])
        self.assertTrue(all(values['20'] == 0 for values in report['hits'].values()))
        self.assertEqual(report['results'][0]['diagnostic_only']['status'], 'supported')
