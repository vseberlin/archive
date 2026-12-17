"""Model-space selection and parameter boundaries for visual retrieval."""

from unittest.mock import patch

from django.test import SimpleTestCase, override_settings

from . import archive_neighbors as neighbors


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
