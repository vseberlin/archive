"""Corroboration is optional, local to the shortlist and source-bound."""
from unittest.mock import patch

from django.test import SimpleTestCase

from archive_research.workbench_inputs import _key
from archive_research.web.search import visual_context as context


PHOTO = _key('tfa', 'catalogue.objects', 'photo')
CROP = _key('wf-sender', 'region', 'wf-figure', 'g-page-01')
CAPTION = _key('wf-sender', 'passage', 'caption', 'page', 'cap')
OCR = _key('trafo', 'extract.ocr', 'batch-pages.zip', 'p001')
WF_SOURCE = dict(root='holdings', path='units/wf-sender/page.pdf', sha256='a'*64, page=1)
TRAFO_SOURCE = dict(root='holdings', path='units/trafo/page.tif', sha256='b'*64, page=1)


def vector(unit, role, **payload):
    return dict(unit=unit, key=_key(unit, 'embedding', role), kind='embedding',
                target_revision='c'*64, score=.8,
                payload=dict(image_role=role, **payload))


def record(key, payload, text='', digest='c'*64):
    return dict(key=key, payload=payload, text=text, digest=digest)


class VisualContextTests(SimpleTestCase):
    def setUp(self):
        self.seed = vector('tfa', 'photo', object_key=PHOTO)
        self.crop = vector('wf-sender', 'newspaper-crop', region_key=CROP, source=WF_SOURCE)
        self.trafo = vector('trafo', 'figure', view_key=_key('trafo', 'extract.region', 'batch-vision.zip', 'g-p001-2'),
                            source=TRAFO_SOURCE)
        self.records = {
            PHOTO: record(PHOTO, {'metadata': {'description': 'Prüfstand für Elektronenröhren in der Hochspannungsanlage'}}),
            CROP: record(CROP, {'method': 'wf-figure', 'source': WF_SOURCE, 'page_key': 'page', 'caption_candidates': ['cap']}),
            CAPTION: record(CAPTION, {'method': 'caption', 'source': WF_SOURCE, 'page_key': 'page'},
                            'Hochspannungsanlage zur Prüfung der Elektronenröhren'),
            OCR: record(OCR, {'source': TRAFO_SOURCE}, 'Hochspannungsanlage und Elektronenröhren'),
        }
        self.calls = []

    def lookup(self, alias, sql, params):
        self.calls.append(params)
        self.assertIn('record_key=ANY(%s)', sql)
        return [self.records[key] for key in params[2] if key in self.records]

    def corroborate(self, *rows):
        with patch.object(context, '_rows', side_effect=self.lookup), patch.object(context.wf_directory, 'snapshot', return_value=None):
            context.corroborate(self.seed, rows)

    def test_exact_context_and_batched_lookups_preserve_visual_scores(self):
        self.corroborate(self.crop, self.trafo)
        self.assertIn('Bildunterschrift (Vorschlag)', self.crop['context_reason'])
        self.assertIn('OCR derselben Seite', self.trafo['context_reason'])
        for row in (self.crop, self.trafo):
            self.assertIn('Elektronenröhren', row['context_reason'])
            self.assertEqual(row['score'], .8)
            self.assertIn('/recherche/?item=', row['context_url'])
        self.assertEqual(len(self.calls), 4)

    def test_stale_target_and_different_page_are_excluded(self):
        self.records[CROP]['digest'] = 'stale'
        self.records[OCR]['payload']['source'] = dict(TRAFO_SOURCE, page=2)
        self.corroborate(self.crop, self.trafo)
        self.assertNotIn('context_reason', self.crop)
        self.assertNotIn('context_reason', self.trafo)
        self.records[CROP]['digest'] = 'c'*64
        self.records[PHOTO]['digest'] = 'stale'
        self.corroborate(self.crop)
        self.assertNotIn('context_reason', self.crop)

    def test_ambiguous_or_mismatched_captions_are_excluded(self):
        self.records[CROP]['payload']['caption_candidates'].append('other')
        self.corroborate(self.crop)
        self.assertNotIn('context_reason', self.crop)
        self.records[CROP]['payload']['caption_candidates'] = ['cap']
        self.records[CAPTION]['payload']['source'] = dict(WF_SOURCE, page=2)
        self.corroborate(self.crop)
        self.assertNotIn('context_reason', self.crop)

    def test_no_single_surname_or_metadata_only_match(self):
        self.records[PHOTO]['payload']['metadata'] = dict(description='Kollege Schneider', creator='Elektronenröhren Hochspannungsanlage')
        self.records[CAPTION]['text'] = 'Genosse Schneider Elektronenröhren Hochspannungsanlage'
        self.corroborate(self.crop)
        self.assertNotIn('context_reason', self.crop)

    def test_full_name_with_current_directory_initial(self):
        self.records[PHOTO]['payload']['metadata']['description'] = 'Hans Schneider'
        self.records[CAPTION]['text'] = 'Mit Hans Schneider'
        with (patch.object(context, '_rows', side_effect=self.lookup),
              patch.object(context.wf_directory, 'snapshot', return_value=({}, {'schneider': []})),
              patch.object(context.wf_directory, 'Directory') as directory):
            directory.return_value.group.return_value = {'rows': [{'person': 'H. Schneider', 'url': '/entry'}]}
            context.corroborate(self.seed, [self.crop])
            self.assertIn('Hans Schneider', self.crop['context_reason'])
            self.assertEqual(self.crop['context_url'], '/entry')
            self.crop.pop('context_reason')
            self.crop.pop('context_url')
            directory.return_value.group.return_value = {'rows': [{'person': 'J. Schneider', 'url': '/entry'}]}
            context.corroborate(self.seed, [self.crop])
            self.assertNotIn('context_reason', self.crop)

    def test_unsupported_seed_never_scans_projection(self):
        self.seed = vector('feb', 'whole-page')
        self.corroborate(self.crop)
        self.assertEqual(self.calls, [])
