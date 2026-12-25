"""Printed captions and adjoining headlines have different roles on a newspaper page."""
from django.http import Http404
from django.test import SimpleTestCase
from archive_research.web.history.caption_review import crop_review
from archive_research.web.links import _media_url


class CaptionSelectionTests(SimpleTestCase):
    def setUp(self):
        def line(key, rect):
            return {'key': key, 'digest': 'a' * 64, 'payload': {'box_pdf_pt_xyxy': rect}, 'text': key}
        self.crop = {'key': 'figure', 'payload': {'box_pdf_pt_xyxy': [200, 80, 500, 300]},
                     'captions': [line('neighbor', [3, 304, 125, 317]),
                                  line('heading', [229, 61, 460, 78]),
                                  line('distant', [215, 332, 495, 344]),
                                  line('caption', [247, 305, 455, 318])]}
    def context(self, line=''):
        return crop_review(None, self.crop, line, lambda **kwargs: str(kwargs),
                           _media_url, None)

    def test_select_caption_then_heading_without_mixing_columns(self):
        ctx = self.context()
        self.assertEqual([r['key'] for r in ctx['near_lines']], ['caption', 'heading'])
        self.assertEqual(ctx['review_line']['key'], 'caption')
        self.assertIn('revision=' + 'a' * 64, ctx['review_line']['image'])
        self.assertEqual(self.context('heading')['review_line']['label'], 'Direkt über dem Foto')
        self.assertEqual(self.context('neighbor')['review_line']['key'], 'neighbor')
        with self.assertRaises(Http404):
            self.context('unbound')

    def test_only_distant_text_requires_deliberate_selection(self):
        self.crop['captions'] = self.crop['captions'][:1]
        self.assertIsNone(self.context()['review_line'])
