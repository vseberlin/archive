from types import SimpleNamespace
from unittest.mock import patch

from django.test import RequestFactory, SimpleTestCase

from archive_research.web.research import case_caption, workspace
from archive_research.web.ui import views
from .test_case_caption import CAPTION, CASE_KEY, PAGE_MASTER, install_caption


class CropReadingScopeTests(SimpleTestCase):
    def setUp(self):
        self.source = {'path': 'issue.pdf', 'root': 'sample', 'size_bytes': 120, 'mtime_ns': 42}
        self.view = {'source': self.source, 'page_sequence': 2, 'preview_crop': True,
                     'region_xywh': [.1, .2, .4, .25]}
        self.page = {'source': self.source, 'kind': 'pdf', 'index': 2}
        self.region = dict(zip(('x', 'y', 'width', 'height'), self.view['region_xywh']))
        self.entry = {'key': 'selected', 'kind': 'extraction', 'availability': 'available',
                      'evidence': {'page': self.page, 'region': self.region}}
        self.cache = {'status': 'ready', 'text': 'Selected crop reading', 'extraction_key': 'selected'}

    def test_preview_ocr_and_exact_regional_extraction_remain_available(self):
        projection = {'entries': [self.entry]}
        preview_cache = {'status': 'ready', 'text': 'Text read from the crop preview'}
        with patch.object(workspace, 'ocr_status', return_value=preview_cache):
            self.assertEqual(workspace.prepared_text(self.view, None), preview_cache)
        with patch.object(workspace, 'ocr_status', return_value=self.cache):
            self.assertEqual(workspace.prepared_text(self.view, projection), self.cache)
            with patch.object(workspace, 'text_projection', return_value=projection):
                self.assertEqual(workspace.citation_text(self.view), self.cache)

    def test_external_ocr_cache_requires_the_same_region_page_and_source(self):
        for region, page in [(None, self.page), ({**self.region, 'x': .2}, self.page),
                             (self.region, {**self.page, 'index': 1}),
                             (self.region, {**self.page, 'source': {**self.source, 'mtime_ns': 43}})]:
            entry = {**self.entry, 'evidence': {'region': region, 'page': page}}
            with (self.subTest(region=region, page=page),
                  patch.object(workspace, 'ocr_status', return_value=self.cache)):
                for projection in (None, {'entries': [entry]}):
                    reading = workspace.prepared_text(self.view, projection)
                    self.assertEqual(reading['status'], 'unavailable')
                    self.assertNotIn('text', reading)

    def test_citation_reopens_case_reading_without_generic_page_ocr(self):
        install_caption(self)
        caption = CAPTION
        view = {**self.view, 'key': caption.case_crop, 'printed_page_label': '2',
                'source': {'path': PAGE_MASTER}, 'region_xywh': caption.case_box,
                'label': 'Newspaper detail', 'preview': {}}
        photo = {'key': caption.case_photo, 'source': {'path': caption.photo_master}}
        record = SimpleNamespace(key=CASE_KEY, revision='rev', payload={'views': [view, photo], 'assertions': []})
        request = RequestFactory().get(f'/cases/{CASE_KEY}/')
        request.user = SimpleNamespace(is_staff=True, is_authenticated=True)
        with (patch.object(views, 'comparison_view', return_value=(record, view)),
              patch.object(views, 'check_binding'),
              patch.object(case_caption, 'settings', SimpleNamespace(DATABASES={})),
              patch.object(workspace, 'citation_text') as generic_reading):
            response = views.citation(request, record.key, view['key'])
        self.assertContains(response, caption.printed)
        self.assertNotContains(response, 'Optional OCR')
        generic_reading.assert_not_called()
        self.assertNotIn('caption_reading', view)
