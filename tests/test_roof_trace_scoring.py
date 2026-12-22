import unittest
from archive_research.web.research.roof_trace_scoring import score_trace


class RoofScores(unittest.TestCase):
    def score(self, segments, lines, tolerance=2):
        return score_trace({'segments': [dict(kind=k, points=p) for k, p in segments]},
                           {'id': 'candidate', 'roof': lines}, tolerance)

    def test_vertical_chimney_and_partial_gap_claim(self):
        chimney = [[0, 10], [5, 10], [5, 0], [9, 0], [9, 10]]
        trace = [('visible', chimney), ('hidden', [[9, 10], [19, 10]])]
        score = self.score(trace, [chimney, [[11, 10], [14, 10]], [[12, 9], [16, 9]]])
        self.assertEqual(score['visible_length_px'], 29)
        self.assertEqual((score['mean_distance_px'], score['within_tolerance_pct']), (0, 100))
        self.assertEqual((score['hidden_claimed_px'], score['hidden_span_px']), (5, 10))
        self.assertEqual([r['kind'] for r in score['issues']], ['hidden', 'hidden'])

    def test_parallel_offset_and_unassessed_exterior(self):
        trace = [('visible', [[20, 40], [120, 40]])]
        score = self.score(trace, [[[20, 44], [120, 44]], [[500, 500], [600, 500]]])
        self.assertEqual(score['mean_distance_px'], 4)
        self.assertEqual(score['missed_length_px'], 100)
        self.assertEqual(score['within_tolerance_pct'], 0)
        self.assertEqual(len(score['issues']), 1)

    def test_empty_prediction_and_single_visible_line(self):
        score = self.score([('visible', [[0, 0], [3, 4]])], [])
        self.assertIsNone(score['mean_distance_px'])
        self.assertEqual((score['missed_length_px'], score['visible_length_px']), (5, 5))

    def test_length_weighted_mean_and_spatial_index(self):
        lines = [[[x, 0], [x+1, 0]] for x in range(100)]
        s = self.score([('visible', [[10, 2], [30, 2]]),
                        ('visible', [[20, 8], [30, 8]])], lines)
        self.assertEqual((s['mean_distance_px'], s['within_tolerance_pct']), (4, 66.67))


if __name__ == '__main__':
    unittest.main()
