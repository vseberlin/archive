"""Synthetic checks of physical finding aids and pinned reproduction bindings."""
from unittest.mock import Mock, patch

from django.template.loader import render_to_string
from django.test import SimpleTestCase

from archive_research.workbench_inputs import _key

from archive_research.web.research import reproduction
from archive_research.web.ui import workbench_catalogue


class PhysicalInventoryTests(SimpleTestCase):
    def test_bestand_normalizes_complete_tfa_numbers_and_retains_suffixes(self):
        select = self.enterContext(patch.object(workbench_catalogue.archive_search.search,'_rows'))
        select.return_value = [dict(unit='tfa',kind='catalogue.objects',key='internal-key',text='Foto',
                                    payload={'metadata':{'inventory':'TFA-1234567','title':'Foto'}})]
        row, = workbench_catalogue._objects('', '12 34 567', 0)
        _,sql,params = select.call_args.args
        self.assertIn("unit='tfa' AND upper(meta->>'inventory')=%s", sql)
        self.assertEqual(params[3], 'TFA-1234567')
        self.assertTrue(row['physical_inventory'])
        self.assertIsNone(row['uid'])

        for query in ('TFA 495878', 'TFA495878', 'TFA-495878'):
            workbench_catalogue._objects('', query, 0)
            params = select.call_args.args[2]
            self.assertEqual(params[3], 'TFA-495878')
            self.assertEqual(params[5:8], ['TFA-495878'] * 3)
        for query in ('TFA1234567-02', 'TFA 1234567-02', 'TFA-1234567-02'):
            workbench_catalogue._objects('', query, 0)
            params = select.call_args.args[2]
            self.assertEqual(params[3], 'TFA-1234567-02')
            self.assertFalse(params[4])
            self.assertEqual(params[5], 'TFA-1234567-02')

    def test_bestand_uses_valid_payload_uid_and_never_uses_record_key_as_uid(self):
        cursor = Mock()
        key = 'catalogue-key'
        for supplied, expected in (('ISS-0000-0000-Y', 'ISS-0000-0000-Y'), (key, 'Nicht erfasst')):
            with self.subTest(supplied=supplied):
                cursor.fetchone.return_value = ('TFA-1234567', 'Foto', None, None, supplied, False)
                record = workbench_catalogue._tfa_details(cursor, key)
                html = render_to_string('research_web/workbench_catalogue.html',
                                        {'record_key': key, 'record': record})
                self.assertIn('Physischer Findhinweis · TFA-1234567', html)
                self.assertIn('UID · ' + expected, html)


class PinnedReproductionTests(SimpleTestCase):
    def setUp(self):
        self.source = {'path': 'units/feb/masters/report.pdf', 'page': 2, 'sha256': 'a' * 64, 'root': 'holdings'}
        result = {'key': 'figure-1', 'path': 'feb/figures.zip', 'sha256': 'b' * 64,
                  'archive_member': 'figure.png', 'member_sha256': 'c' * 64}
        figure_key = _key('feb', 'extract.figure', 'figure-1')
        photo_key = _key('tfa', 'catalogue.objects', 'fixture-photo')
        crop_key = _key('feb', 'embedding', 'dinov3-batch', figure_key)
        image_key = _key('tfa', 'embedding', 'dinov3-batch', photo_key)
        other_key = _key('tfa', 'catalogue.objects', 'fixture-alternative')
        self.endpoint_keys = [figure_key, photo_key, crop_key, image_key, other_key]
        inventory = 'TFA-1234567'
        caption = 'Demonstration'
        self.proof = {
            'visual_query': {'source': self.source, 'result': result, 'feb_figure': figure_key,
                             'tfa_ranks': [{'key': photo_key}, {'key': other_key}]},
            'feb_page_geometry': {'record_key': 'FEB-fixture', 'result_key': result['key'], 'page': 2,
                                  'source_path': self.source['path'], 'source_sha256': self.source['sha256'],
                                  'source_root': 'holdings', 'result_member': result['archive_member']},
            'sift': {'source_npz_sha256': 'd' * 64},
            'documentary_search': {'matched_records': [{'unit': 'tfa', 'kind': 'catalogue.objects',
                                                       'record_key': photo_key, 'excerpt': inventory + '\nDescription'}]},
            'source_pdf_hash_verified': True, 'figure_crop_hash_verified': True, 'tfa_access_hash_verified': True,
            'tfa_access_sha256': 'sha256:' + 'e' * 64, 'tfa_access_relative_path': 'export/photo.jpg',
            'visible_photo_number': '12 34 567', 'printed_caption': caption,
        }
        self.metadata = {'inventory': inventory, 'title': 'Gerät im Labor',
                         'access_sha256': self.proof['tfa_access_sha256'], 'master_sha256': 'sha256:' + 'f' * 64,
                         'access_relative_path': self.proof['tfa_access_relative_path']}
        payloads = [
            {'source': self.source, 'result': result, 'record_key': 'FEB-fixture',
             'content': {'features': {'sift': {'sha256': self.proof['sift']['source_npz_sha256']}}}},
            {'metadata': self.metadata},
            {'source': self.source, 'view_key': figure_key, 'input': {
                'path': result['path'], 'member': result['archive_member'], 'sha256': result['sha256'],
                'member_sha256': result['member_sha256']}},
            {'source': {'sha256': 'f' * 64}, 'view_key': photo_key, 'object_key': photo_key,
             'input': {'path': 'units/tfa/export/photo.jpg', 'sha256': 'e' * 64}},
        ]
        self.records = {key: self.record(key, payload) for key, payload in zip(self.endpoint_keys, payloads)}
        self.ocr = self.record(_key('feb', 'extract.ocr', 'fixture-ocr'), {
            'source': self.source, 'text': caption + '\n12 34 567',
            'content': {'captions': [{'text': caption, 'proposed_figure_ids': [result['key']]}]},
        })

    @staticmethod
    def record(key, payload):
        unit, kind, _ = key.split(':', 2)
        return {'key': key, 'unit': unit, 'kind': kind, 'text': '', 'payload': payload}

    def investigate(self, rows):
        with (patch.object(reproduction, '_rows', return_value=rows) as select,
              patch.object(reproduction, 'lookup', side_effect=self.records.get) as lookup,
              patch.object(reproduction, 'text_hits', return_value=[]) as text_hits):
            trail = reproduction.investigate(self.proof, 'Gerät')
        self.assertEqual(select.call_args.args[2], [self.source['path'], '2', self.source['sha256']])
        self.assertIn("kind = 'extract.ocr'", select.call_args.args[1])
        self.assertEqual([call.args[0] for call in lookup.call_args_list[:4]], self.endpoint_keys[:4])
        if trail:
            text_hits.assert_called_once_with('Gerät')
        else:
            text_hits.assert_not_called()
        return trail

    def test_exact_endpoints_with_confirmed_or_uncertain_inventory_reading(self):
        self.assertTrue(self.investigate([self.ocr])['reading_agrees'])
        for reading in ('Demonstration', 'Demonstration\n12 3? 567'):
            with self.subTest(reading=reading):
                self.ocr['payload']['text'] = reading
                trail = self.investigate([self.ocr])
                self.assertFalse(trail['reading_agrees'])
                html = render_to_string('research_web/research_trail.html', {'trail': trail})
                self.assertIn('Lesung der handschriftlichen Inventarnummer bleibt offen', html)
                self.assertIn('Geometrischer Bildvergleich', html)
        del self.proof['visible_photo_number']
        self.assertFalse(self.investigate([self.ocr])['reading_agrees'])

    def test_competing_number_or_duplicated_ocr_fails_closed(self):
        self.assertIsNone(self.investigate([self.ocr, self.ocr]))
        for competing in ('76 54 321', 'TFA-1234567-02', 'OTHER-1234567'):
            with self.subTest(competing=competing):
                self.ocr['payload']['text'] = '12 34 567\n' + competing
                self.assertIsNone(self.investigate([self.ocr]))

    def test_stale_catalogue_source_or_geometry_fails_closed(self):
        for target, key, stale in (
            (self.metadata, 'inventory', 'TFA-7654321'),
            (self.ocr['payload'], 'source', {**self.source, 'page': 3}),
            (self.proof['sift'], 'source_npz_sha256', '0' * 64),
        ):
            with self.subTest(key=key):
                original = target[key]
                target[key] = stale
                self.assertIsNone(self.investigate([self.ocr]))
                target[key] = original
