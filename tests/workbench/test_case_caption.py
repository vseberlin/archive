"""Case captions use the same source passage and correction as Prüfen."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.template.loader import render_to_string
from django.test import SimpleTestCase

from archive_research.web.research import case_caption


CAPTION = case_caption.Caption(
    'test-photo', 'INVENTORY-1', 'catalogue-key', 'figure-key', 'caption-key',
    'A printed test caption', (.1, .2, .4, .25), (10, 20, 50, 45), (11, 48, 48, 52),
    'units/test-photos/masters/photo.tif', 'masters/photo.tif',
)
CASE_KEY = 'test-newspaper-case'
PAGE_MASTER = 'units/test-newspapers/masters/newspaper.tif'
PAGE_PDF = {'root': 'holdings', 'path': 'units/test-newspapers/newspaper.pdf', 'sha256': 'a' * 64,
            'page': 2, 'representation': 'access_pdf'}


def install_bindings(test, **sections):
    tmp = TemporaryDirectory()
    test.addCleanup(tmp.cleanup)
    root = Path(tmp.name)
    path = root / 'case-bindings.json'
    path.touch(mode=0o600)
    path.write_text(json.dumps({'version': 1, **sections}))
    test.enterContext(test.settings(RUNTIME_ROOT=root))
    return path


def install_caption(test):
    return install_bindings(test, caption={'case': CASE_KEY, 'page_master': PAGE_MASTER, 'page_label': '2',
                                           'page_pdf': PAGE_PDF, 'captions': [vars(CAPTION)]})


class CaseCaptionTests(SimpleTestCase):
    def setUp(self):
        self.bindings_file = install_caption(self)
        self.spec = CAPTION
        spec = self.spec
        self.case_crop = {
            'key': spec.case_crop, 'available': True, 'preview_crop': True,
            'printed_page_label': '2', 'region_xywh': spec.case_box,
            'source': {'path': PAGE_MASTER},
            'ocr': {'status': 'ready', 'text': 'UNRELATED FULL PAGE OCR'},
        }
        case_photo = {'key': spec.case_photo, 'source': {'path': spec.photo_master}}
        assertions = [{'key': spec.case_photo + suffix, 'subject': spec.inventory,
                       'review': 'accepted', 'reviewer': 'reviewer', 'revision': 1, 'value': 'Accepted research claim',
                       'citation_keys': [spec.case_crop, spec.case_photo]}
                      for suffix in ('-name', '-reproduction')]
        self.record = SimpleNamespace(key=CASE_KEY, payload={'views': [self.case_crop, case_photo], 'assertions': assertions})
        self.line = {'key': spec.passage_key, 'text': 'A prlnted test caption',
                     'payload': {'source': PAGE_PDF, 'box_pdf_pt_xyxy': spec.pdf_line}}
        self.crop = {'key': spec.crop_key, 'payload': {'source': PAGE_PDF,
                                                      'box_pdf_pt_xyxy': spec.pdf_figure},
                     'page': {'payload': {'source': PAGE_PDF}}, 'captions': [self.line]}
        self.photo = {'key': spec.photo_key, 'payload': {'metadata': {'inventory': spec.inventory,
                                                                    'master_relative_path': spec.photo_relative}}}

    def test_case_renders_only_its_caption_and_reads_current_workbench_correction(self):
        reading = {'transcription': {'current': {'text': 'Saved line reading', 'author': 'reviewer', 'revision': 2}},
                   'relationship': {'current': {'role': 'caption'}}}
        with (patch.object(case_caption, 'settings', SimpleNamespace(DATABASES={'workbench': {}}, MACHINE={})),
              patch.object(case_caption.search, 'get_photo', return_value=self.photo),
              patch.object(case_caption.search, 'get_crop', return_value=self.crop),
              patch.object(case_caption, 'review_root', return_value='disposable-review-owner'),
              patch.object(case_caption, 'ReviewStore') as store):
            store.return_value.line.return_value = reading
            case_caption.case_readings(self.record, [self.case_crop])
        store.return_value.line.assert_called_once_with(self.crop, self.line)
        html = render_to_string('research_web/workspace_reading.html', {'view': self.case_crop})
        self.assertIn(self.spec.printed, html)
        self.assertIn(self.line['text'], html)
        self.assertIn('Saved line reading', html)
        self.assertIn('Case finding accepted by reviewer', html)
        self.assertIn('Accepted research claim', html)
        self.assertNotIn('UNRELATED FULL PAGE OCR', html)
        url = urlsplit(self.case_crop['caption_reading']['edit_url'])
        self.assertEqual(url.path, '/pruefen/')
        self.assertEqual(url.fragment, 'line-review')
        self.assertEqual(parse_qs(url.query), {'photo': [self.spec.photo_key], 'crop': [self.spec.crop_key],
                                              'line': [self.spec.passage_key]})

    def test_retained_decision_requires_exact_caption_and_photo(self):
        with (patch.object(case_caption, 'checked_cases', return_value=[self.record]),
              patch.object(case_caption, 'check_binding')):
            result = case_caption.prior_review(self.photo, self.crop)
            self.assertEqual(result['reproduction']['review'], 'accepted')
            self.assertEqual(result['attribution']['review'], 'accepted')
            self.assertEqual(result['printed'], self.spec.printed)
            self.line['payload']['box_pdf_pt_xyxy'] = (1, 2, 3, 4)
            self.assertIsNone(case_caption.prior_review(self.photo, self.crop))
            self.assertIsNone(case_caption.prior_review({**self.photo, 'key': 'another-photo'}, self.crop))

    def test_only_explicitly_saved_related_lines_reopen_with_the_correct_selection(self):
        heading = {**self.line, 'key': 'heading-line', 'text': 'Raw article heading'}
        context = {**self.line, 'key': 'context-line', 'text': 'Raw article context'}
        unrelated = {**self.line, 'key': 'unrelated-line', 'text': 'Unrelated OCR'}
        self.crop['captions'] += [heading, context, unrelated]
        decisions = {
            self.line['key']: {'relationship': {'current': None}, 'transcription': {'current': None}},
            'heading-line': {'relationship': {'current': {'role': 'heading'}},
                             'transcription': {'current': {'text': 'Saved article heading',
                                                          'author': 'reviewer', 'revision': 1}}},
            'context-line': {'relationship': {'current': {'role': 'context'}}, 'transcription': {'current': None}},
            'unrelated-line': {'relationship': {'current': {'role': 'unrelated'}}, 'transcription': {'current': None}},
        }
        with (patch.object(case_caption, 'settings', SimpleNamespace(DATABASES={'workbench': {}}, MACHINE={})),
              patch.object(case_caption.search, 'get_photo', return_value=self.photo),
              patch.object(case_caption.search, 'get_crop', return_value=self.crop),
              patch.object(case_caption, 'review_root', return_value='disposable-review-owner'),
              patch.object(case_caption, 'ReviewStore') as store):
            store.return_value.line.side_effect = lambda crop, line: decisions[line['key']]
            case_caption.case_readings(self.record, [self.case_crop])
        html = render_to_string('research_web/workspace_reading.html', {'view': self.case_crop})
        self.assertIn('Saved article heading', html)
        self.assertIn('Raw article heading', html)
        self.assertIn('Raw article context', html)
        self.assertNotIn('Unrelated OCR', html)
        rows = self.case_crop['caption_reading']['related_lines']
        self.assertEqual([parse_qs(urlsplit(row['edit_url']).query)['line'] for row in rows],
                         [['heading-line'], ['context-line']])

    def test_optional_private_binding_is_withheld_when_missing_or_invalid(self):
        self.assertEqual(case_caption.captions_for_photo(self.spec.photo_key), (self.spec,))
        self.bindings_file.chmod(0o644)
        self.assertFalse(case_caption.is_caption_crop(self.record, self.case_crop))
        self.bindings_file.chmod(0o600)
        self.bindings_file.write_text('{')
        self.assertIsNone(case_caption.newspaper_reading(self.crop))
        self.bindings_file.unlink()
        self.assertIsNone(case_caption.prior_review(self.photo, self.crop))
        case_caption.case_readings(self.record, [self.case_crop])
        self.assertNotIn('caption_reading', self.case_crop)
