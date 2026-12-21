"""Synthetic SIFT arrays exercise live geometry without archive access."""
import json
import unittest

import numpy as np

from archive_research.sift_geometry import verify


class SiftGeometryTests(unittest.TestCase):
    def setUp(self):
        self.rng = np.random.default_rng(42)
        self.points = self.rng.uniform(50, 900, (80, 2)).astype('f')
        self.descriptors = self.rng.integers(0, 100, (80, 128)).astype('f')
        self.shape = np.array([1000, 1000])

    def features(self, points=None, descriptors=None):
        return (self.points if points is None else points,
                self.descriptors if descriptors is None else descriptors, self.shape)

    def test_projective_match_with_outliers_and_permutation(self):
        x, y = self.points.T
        scale = 1 + x * 0.00015 + y * 0.00008
        target = np.column_stack(((0.8*x + 0.07*y + 50) / scale,
                                  (-0.04*x + 0.9*y + 70) / scale)).astype('f')
        target[:20] = self.rng.uniform(0, 1000, (20, 2))
        order = self.rng.permutation(len(target))
        result = verify(self.features(), self.features(target[order], self.descriptors[order] + 1))
        self.assertTrue(result['attempted'])
        self.assertTrue(result['supported'], result)
        self.assertEqual(result['matched'], 80)
        self.assertGreaterEqual(result['inliers'], 60)
        self.assertLess(result['median_symmetric_error'], 4)
        self.assertEqual(result, verify(self.features(), self.features(target[order], self.descriptors[order] + 1)))
        json.dumps(result, allow_nan=False)

    def test_fewer_than_twelve_distinct_matches_do_not_attempt_ransac(self):
        target = self.features(self.points[:11], self.descriptors[:11])
        result = verify(self.features(), target)
        self.assertFalse(result['supported'])
        self.assertFalse(result['attempted'])

    def test_ambiguous_descriptors_do_not_create_matches(self):
        repeated = np.repeat(self.descriptors[:1], 80, axis=0)
        result = verify(self.features(descriptors=repeated), self.features(descriptors=repeated))
        self.assertEqual(result['matched'], 0)
        self.assertFalse(result['supported'])
        self.assertFalse(result['attempted'])

    def test_unrelated_geometries_remain_unsupported(self):
        target = self.rng.uniform(0, 1000, (80, 2)).astype('f')
        result = verify(self.features(), self.features(target))
        self.assertTrue(result['attempted'])
        self.assertFalse(result['supported'])
        self.assertEqual(result['matched'], 80)
        self.assertLess(result['inlier_ratio'], 0.5)

    def test_collinear_or_concentrated_geometry_does_not_confirm_match(self):
        line = np.column_stack((self.points[:, 0], self.points[:, 0] * 0 + 500))
        small = self.points / 10
        for points in (line, small):
            with self.subTest(points=points):
                result = verify(self.features(), self.features(points.astype('f')))
                self.assertGreaterEqual(result['matched'], 12)
                self.assertFalse(result['supported'])
        self.assertEqual(verify(self.features(), self.features(line.astype('f')))['reason'],
                         'degenerate_geometry')
        small_result = verify(self.features(), self.features(small.astype('f')))
        self.assertEqual(small_result['inliers'], small_result['matched'])

    def test_repeated_keypoint_locations_are_counted_once(self):
        points = np.tile(self.points[:8], (10, 1))
        result = verify(self.features(points=points), self.features(points=points))
        self.assertEqual(result['matched'], 8)
        self.assertFalse(result['attempted'])
        self.assertFalse(result['supported'])
