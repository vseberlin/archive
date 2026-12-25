"""Model-space selection and parameter boundaries for visual retrieval."""

from unittest.mock import patch

from django.test import SimpleTestCase, override_settings

from archive_research.web.search import archive_neighbors as neighbors


PHOTO = 'tfa:catalogue.objects:["photo"]'
CROP = 'wf-sender:region:["wf-figure","figure"]'


def embedding(unit, space, role, **payload):
    return {'key': f'{unit}:embedding:["{space}"]', 'kind': 'embedding',
            'unit': unit, 'space': space, 'text': '',
            'vector_revision': 'a' * 64, 'target_revision': 'b' * 64,
            'payload': {'image_role': role, **payload}}


class ArchiveNeighborsTests(SimpleTestCase):
    @patch.object(neighbors, '_rows')
    def test_invalid_parameters_do_not_query(self, rows):
        for key in ('', None, 'wf-sender', 'tfa:embedding:', 'tfa:embedding:\x00'):
            self.assertIsNone(neighbors.get_vector(key))
            self.assertEqual(neighbors.visual_neighbors(key), [])
            self.assertEqual(neighbors.visual_spaces(key), [])
        for kwargs in ({'limit': 0}, {'limit': True}, {'limit': '3'}, {'space': None},
                       {'space': ' space'}, {'unit': 'tfa\x00'}):
            self.assertEqual(neighbors.visual_neighbors(PHOTO, **kwargs), [])
        rows.assert_not_called()

    @patch.object(neighbors, '_rows')
    def test_exact_key_cannot_search_another_space(self, rows):
        seed = embedding('tfa', 'one', 'photo', object_key=PHOTO)
        rows.return_value = [seed]
        self.assertEqual(neighbors.visual_neighbors(seed['key'], space='two'), [])
        rows.assert_called_once()

    @override_settings(MACHINE={'workbench': {}}, WORKBENCH_VISUAL_SPACE=neighbors.CLIP_SPACE)
    @patch.object(neighbors, '_rows')
    def test_photo_prefers_installed_dino_without_explicit_configuration(self, rows):
        clip = embedding('tfa', 'clip', 'photo', object_key=PHOTO, method='openclip')
        dino = embedding('tfa', 'dino', 'photo', object_key=PHOTO, method='dinov3',
                         projection='dinov3-batch')
        rows.side_effect = [[clip, dino], [], []]
        self.assertEqual(neighbors.visual_neighbors(PHOTO, limit=999), [])
        self.assertEqual(rows.call_args_list[1].args[2], ['tfa', dino['key'], 'dino', 'a' * 64, 'b' * 64, '', '', 800, 100])
        self.assertEqual(rows.call_args.args[2], ['tfa', dino['key'], 'dino', 'a' * 64, 'b' * 64, '', '', None, 100])

    @override_settings(MACHINE={'workbench': {'visual_space': 'clip'}}, WORKBENCH_VISUAL_SPACE='clip')
    @patch.object(neighbors, '_rows')
    def test_explicit_configured_space_and_target_filter(self, rows):
        clip = embedding('wf-sender', 'clip', 'newspaper-crop', region_key=CROP, method='openclip')
        dino = embedding('wf-sender', 'dino', 'newspaper-crop', region_key=CROP, method='dinov3',
                         projection='dinov3-batch')
        hit = embedding('tfa', 'clip', 'photo', source={'path': 'units/TFA/photo.tif'})
        hit['score'] = 0.75
        rows.side_effect = [[dino, clip], [hit]]
        self.assertEqual(neighbors.visual_neighbors(CROP, unit='tfa', limit=1), [
            {**hit, 'text': 'photo.tif'},
        ])
        self.assertEqual(rows.call_args.args[2], ['wf-sender', clip['key'], 'clip', 'a' * 64, 'b' * 64, 'tfa', 'tfa', 8, 1])

    @patch.object(neighbors, '_rows')
    def test_space_list_keeps_exact_embedding_for_its_space(self, rows):
        clip = embedding('wf-sender', 'clip', 'newspaper-crop', region_key=CROP, method='openclip')
        dino = embedding('wf-sender', 'dino', 'newspaper-crop', region_key=CROP, method='dinov3')
        alternate = {**clip, 'key': 'wf-sender:embedding:["alternate"]'}
        rows.side_effect = [[clip], [alternate, dino]]
        options = neighbors.visual_spaces(clip['key'])
        self.assertEqual({row['space']: row['key'] for row in options},
                         {'clip': clip['key'], 'dino': dino['key']})
        self.assertTrue(all(row['label'] for row in options))


    def test_graph_routes_only_unrestricted_batch_and_retries_underfilled_hits(self):
        seed = embedding('tfa', neighbors.BATCH_SPACE, 'photo', object_key=PHOTO)
        hit = embedding('wf-sender', neighbors.BATCH_SPACE, 'newspaper-crop', region_key=CROP)
        with patch.object(neighbors, 'get_vector', return_value=seed), \
                patch.object(neighbors.vector_index, 'ranked', return_value=[hit]) as graph, \
                patch.object(neighbors, '_rows', return_value=[hit]) as exact:
            self.assertEqual(neighbors.visual_neighbors(seed['key'], limit=1)[0]['key'], hit['key'])
            exact.assert_not_called()
            self.assertIn('embedding::vector(384)', graph.call_args.args[1])
            self.assertIn('target_revision', graph.call_args.args[1])
            graph.return_value = []
            self.assertTrue(neighbors.visual_neighbors(seed['key'], limit=1))
            self.assertIsNone(exact.call_args.args[2][-2])
            self.assertTrue(neighbors.visual_neighbors(seed['key'], unit='wf-sender', limit=1))
            self.assertNotIn('embedding::vector', exact.call_args.args[1])
            self.assertEqual(graph.call_count, 2)
            self.assertEqual(neighbors.visual_neighbors(seed['key'], revision='old'), [])
            self.assertEqual(graph.call_count, 2)

    def test_only_pinned_cosine_spaces_have_matching_index_predicates(self):
        index = neighbors.vector_index
        for space, dim in ((neighbors.BATCH_SPACE, 384), (neighbors.CLIP_SPACE, 512)):
            ddl, query = index.create_sql(space), index.shortlist(space)
            self.assertIn('USING hnsw', ddl)
            self.assertIn('vector_cosine_ops', ddl)
            self.assertIn(index.predicate(space), ddl)
            self.assertIn(index.predicate(space), query)
            self.assertIn(f'embedding::vector({dim}) <=>', query)
            self.assertIn('ORDER BY distance LIMIT %s', query)
        with self.assertRaises(KeyError):
            index.shortlist('unknown')
