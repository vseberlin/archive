"""Archive-wide matching boundaries, score fusion and live verification."""
from unittest.mock import patch

from django.test import SimpleTestCase

from archive_research import sift_geometry, sift_retrieval as sift
from archive_research.workbench_inputs import _key
from archive_research.web.search import visual_search as visual
from archive_research.web.search import reproduction_search


def record(i):
    key = _key('trafo', 'extract.region', 'run.zip', str(i))
    src = dict(root='holdings', path='units/trafo/source', page=i, sha256='a'*64)
    view = dict(root='research', member=f'{i}.png', member_sha256=str(i))
    return dict(unit='trafo', key='trafo:embedding:'+str(i), space=visual.BATCH_SPACE,
                vector_revision='v', payload=dict(view_key=key, source=src, input=view))


def binding(i):
    row = record(i)
    return dict(key=visual._view(row), source=row['payload']['source'], raster=str(i))


class VisualSearchTests(SimpleTestCase):
    def test_newspaper_keeps_dino_rank_when_photo_has_no_sift_binding(self):
        key = 'tfa:catalogue.objects:photo'
        warnings = []
        hit = record(2)
        with (patch.object(visual.neighbors, 'visual_neighbors', return_value=[hit]) as find,
              patch.object(visual, '_display_rows', return_value={}),
              patch.object(visual, '_local') as sift_search):
            matches = visual.newspaper(key, 'probe', warnings)
        find.assert_called_once_with(key, space=visual.BATCH_SPACE, unit='probe', limit=10)
        sift_search.assert_not_called()
        self.assertEqual(matches, [dict(hit, reason='DINOv3 Rang 1 · ohne SIFT')])
        self.assertEqual(warnings, [])

    def test_archive_and_study_share_method_resolution_and_revision_checks(self):
        seed = dict(record(1), target_revision='photo')
        option = dict(space=seed['space'], key=seed['key'])
        with (patch.object(visual.neighbors, 'visual_spaces', return_value=[option]),
              patch.object(visual.neighbors, 'get_vector', return_value=seed),
              patch.object(visual, 'search', return_value=([record(2)], [])) as run):
            for method in visual.METHODS:
                archive = visual.for_record(seed['key'], method, 'trafo')
                study = visual.for_record('photo', method, 'trafo', target_revision='photo')
                self.assertEqual(archive, study)
                run.assert_called_with(seed, method, 'trafo', 20)
            run.reset_mock()
            for params in (dict(target_revision='expired'), dict(vector_revision='expired'),
                           dict(method='unknown'), dict(limit=1000)):
                with self.assertRaises(ValueError):
                    visual.for_record('photo', **params)
            run.assert_not_called()

    def test_clip_only_record_keeps_its_own_space(self):
        seed = dict(record(1), space=visual.CLIP_SPACE)
        option = dict(space=seed['space'], key=seed['key'])
        with (patch.object(visual.neighbors, 'visual_spaces', return_value=[option]),
              patch.object(visual.neighbors, 'get_vector', return_value=seed),
              patch.object(visual.neighbors, 'visual_neighbors', return_value=[]) as run):
            visual.for_record('photo', 'CLIP')
            run.assert_called_once_with(seed['key'], unit='', limit=20, revision='v')
            with self.assertRaises(ValueError):
                visual.for_record('photo', 'Kombiniert')

    def test_exact_page_and_member_are_both_required(self):
        row = record(1)
        item = binding(1)
        self.assertTrue(visual._bound(item, row))
        self.assertFalse(visual._bound(dict(item, raster='different'), row))
        self.assertFalse(visual._bound(dict(item, source=dict(item['source'], page=2)), row))
        self.assertFalse(visual._bound(binding(2), row))

    def test_figure_has_a_distinct_raster_and_direct_member(self):
        item = binding(1)
        key = _key('feb', 'extract.figure', 'packet', '1.png', 'figure')
        result = dict(path='packet', root='research', member_sha256='1')
        data = dict(member='1.npz', sha256='x', keypoints=10,
                    result=dict(path='packet', archive_member='1.npz', member_sha256='x'))
        payload = dict(source=item['source'], result=result, content=dict(features=dict(sift=data)))
        row = sift._archive_row('feb', key, 'v', payload)
        self.assertEqual((row['key'], row['raster'], row['direct']), (key, '1', True))
        data['result']['member_sha256'] = 'wrong'
        with self.assertRaises(ValueError):
            sift._archive_row('feb', key, 'v', payload)

    def test_self_repeat_and_changed_view_never_display(self):
        seed = record(0)
        duplicate = record(2)
        duplicate['payload']['source']['page'] = 1
        items = [binding(0), binding(1), binding(2), dict(binding(3), raster='stale')]
        items[2]['source']['page'] = 1
        records = {visual._view(r): r for r in [seed, record(1), duplicate, record(3)]}
        with patch.object(visual, '_display_rows', return_value=records):
            self.assertEqual(visual._present(seed, items, 20), [record(1)])

    def test_sift_does_not_consult_global_neighbors_or_context(self):
        with patch.object(visual, '_local', return_value=([record(1)], None, {})), \
                patch.object(visual.neighbors, 'visual_neighbors') as dino, \
                patch.object(visual, 'clip') as clip:
            rows, warnings = visual.search(record(0), 'SIFT')
        self.assertEqual(warnings, [])
        self.assertEqual(rows[0]['ranks'], {'SIFT': 1})
        dino.assert_not_called()
        clip.assert_not_called()

    def test_verification_reserves_slots_and_promotes_only_supported_hits(self):
        rows = visual._fuse({'CLIP': [record(9), record(8), record(7)],
                             'DINOv3': [record(8), record(9), record(7)],
                             'SIFT': [record(i) for i in range(1, 10)]})
        lookup = {visual._view(record(i)): binding(i) for i in range(1, 10)}
        checked = []

        def check(left, right):
            checked.append(right)
            return dict(reason='supported' if right=='7' else 'weak_geometry',
                        supported=right=='7', matched=25, inliers=22, attempted=True)

        with patch.object(sift, 'features', side_effect=lambda r: [(r[0],r[0]['raster'])]), \
                patch.object(sift_geometry, 'verify', side_effect=check):
            visual._verify(rows, 'query', lookup)
        self.assertEqual(checked[:2], ['1','2'])
        self.assertEqual(set(checked), {'1','2','7','8','9'})
        results = visual._results(rows, 20)
        self.assertEqual(results[0]['key'], record(7)['key'])
        self.assertNotIn('score', results[0])
        self.assertEqual(results[0]['ranks'], {'CLIP':3, 'DINOv3':3, 'SIFT':7})

    def test_saved_verdict_is_preserved_and_live_target_requires_current_digest(self):
        hits = [dict(key='a', digest='a', evidence={'trial': True}),
                dict(key='b', digest='b', evidence=None), dict(key='c', digest='c', evidence=None)]
        def features(keys, reverse):
            return [(dict(raster='b') if reverse else dict(source=dict(sha256='seed')), 'x')]
        with patch.object(sift, 'queries', side_effect=features), \
                patch.object(sift_geometry, 'verify', return_value=dict(reason='supported')) as verify:
            reproduction_search._live_checks('seed', False, dict(digest='seed'), hits)
        verify.assert_called_once()
        self.assertEqual(hits[0]['evidence'], {'trial': True})
        self.assertTrue(hits[1]['evidence']['live'])
        self.assertIsNone(hits[2]['evidence'])

    def test_busy_search_does_not_start_a_second_scan(self):
        with reproduction_search._LOCK, patch.object(visual, '_local') as sift_search:
            rows, warnings = visual.search(record(0), 'Kombiniert')
        self.assertFalse(rows)
        self.assertTrue(warnings)
        sift_search.assert_not_called()


    def test_clip_retries_after_display_filter_and_uses_exact_for_one_unit(self):
        seed = record(0)
        query = dict(key='trafo:extract.embedding:a', kind='extract.embedding', unit='trafo',
                     vector_revision='v')
        with patch.object(visual, '_clip_seed', return_value=query), \
                patch.object(visual.vector_index, 'ranked', return_value=[]) as graph, \
                patch.object(visual, '_rows', return_value=[]) as exact, \
                patch.object(visual, '_present', side_effect=[[], [record(1)], [record(2)]]):
            self.assertEqual(visual.clip(seed, limit=1), [record(1)])
            self.assertEqual(visual.clip(seed, 'trafo', 1), [record(2)])
            graph.assert_called_once()
            self.assertIn('embedding::vector(512)', graph.call_args.args[1])
            self.assertEqual(exact.call_count, 2)
            self.assertEqual(exact.call_args.args[2][-3:-1], ['trafo', 'trafo'])
