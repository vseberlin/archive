"""Private enquiry scope, revision checks and bounded image navigation."""
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.test import RequestFactory, SimpleTestCase, override_settings

from archive_research.web.ui import incoming


class IncomingTests(SimpleTestCase):
    def test_description_uses_review_and_sources_without_recycling_output(self):
        review = dict(photo_address='Haus A', object_date={'from': 1910, 'certainty': 'probable'},
                      note_date_reading='1980-05-02', note_house_number_confirmed=False)
        metadata = dict(note_address_de='Haus B [?]', photo_description_de='OLD DRAFT',
                        pairs=[dict(finding='Tor', images=[dict(label='Tor', url='ref', data='PIXELS')])])
        report = dict(metadata=metadata, origin='Blatt 1', observed='Person am Tor',
                      sources=[dict(label='Zeitung', finding='Straße')], analysis='OLD REQUEST')
        self.assertEqual(incoming._description_prompt(report), '')
        report['review'] = review
        prompt = incoming._description_prompt(report)
        data = json.loads(prompt.split('\n\n', 1)[1])
        self.assertEqual(data['Prüfung'], review)
        self.assertEqual(data['Notiz']['note_address_de'], 'Haus B [?]')
        self.assertIsNone(data['Bild']['Aufnahmejahr'])
        self.assertIsNone(data['Bild']['Fotografie von'])
        self.assertEqual(data['Vergleich'][0]['Quellen'], [['Tor', 'ref']])
        self.assertEqual(data['Kontext'][0]['Befund'], 'Straße')
        for value in ('OLD DRAFT', 'OLD REQUEST', 'PIXELS'):
            self.assertNotIn(value, prompt)

    @patch.object(incoming, '_records', return_value={})
    def test_stale_evidence_suppresses_description_prompt(self, _records):
        report = dict(metadata={'photo_description_de': 'draft'}, review={'object_type': 'Karte'},
                      views=[dict(matches=[])], photos=[], sources=[dict(key='doc')], pins={'doc': 'a'})
        self.assertEqual(incoming._context(report, '1')['description_prompt'], '')

    def request(self, staff=True, **params):
        request = RequestFactory().get('/recherche/bild/', params)
        request.user = SimpleNamespace(is_authenticated=True, is_staff=staff)
        return request

    @override_settings(PROJECT={'mode': 'synthetic'})
    def test_staff_and_local_only(self):
        for endpoint in (incoming.incoming_sheet, incoming.incoming):
            with self.assertRaises(PermissionDenied):
                endpoint(self.request(False))
            with self.assertRaises(Http404):
                endpoint(self.request())

    def test_wrong_method(self):
        request = RequestFactory().post('/')
        request.user = self.request().user
        self.assertEqual(incoming.incoming(request).status_code, 405)

    @patch.object(incoming, 'shell_context', return_value={'workbench_enabled': True, 'incoming_cases': {}})
    def test_unknown_case_cannot_fall_back_to_default_or_open_a_path(self, _shell):
        with patch.object(incoming, '_bound') as bound:
            for case in ('../../image', 'other'):
                with self.assertRaises(Http404):
                    incoming.incoming_sheet(self.request(case=case))
            bound.assert_not_called()

    @patch.object(incoming, 'shell_context', return_value={'workbench_enabled': True, 'incoming_cases': {
        'second': {'sheet': 'sample/b.jpg', 'sheet_sha256': 'b' * 64}}})
    def test_explicit_case_uses_its_own_image_and_digest(self, _shell):
        with patch.object(incoming, '_bound', return_value=b'\xff\xd8\xffimage') as bound:
            response = incoming.incoming_sheet(self.request(case='second', revision='b' * 64))
            bound.assert_called_once_with('sample/b.jpg', 'b' * 64)
            self.assertEqual(response.content, b'\xff\xd8\xffimage')
            with self.assertRaises(Http404):
                incoming.incoming_sheet(self.request(case='second', revision='a' * 64))

    @patch.object(incoming, 'shell_context', return_value={'workbench_enabled': True, 'incoming_cases': {}})
    def test_only_bound_sheet_and_report(self, _shell):
        with TemporaryDirectory() as temp:
            folder = Path(temp) / 'sample'
            folder.mkdir()
            image = folder / 'image.jpg'
            image.write_bytes(b'\xff\xd8\xffimage')
            digest = sha256(image.read_bytes()).hexdigest()
            report = folder / 'report.json'
            report.write_text(json.dumps(dict(sheet_sha256=digest, title='A', views=[{}])))
            cfg = dict(title='A', sheet='sample/image.jpg', sheet_sha256=digest,
                       report='sample/report.json', report_sha256=sha256(report.read_bytes()).hexdigest())
            with override_settings(RUNTIME_ROOT=Path(temp), PROJECT={'incoming_image': cfg}):
                request = self.request(revision=digest)
                self.assertEqual(incoming.incoming_sheet(request).content, image.read_bytes())
                self.assertEqual(incoming._load(request)['title'], 'A')
                with self.assertRaises(Http404):
                    incoming.incoming_sheet(self.request(revision='0' * 64))
                report.write_text('{}')
                with self.assertRaises(Http404):
                    incoming._load(request)
                image.write_bytes(b'\xff\xd8\xffchanged')
                with self.assertRaises(Http404):
                    incoming.incoming_sheet(request)

    @patch.object(incoming, '_records')
    def test_unknown_view_never_queries(self, records):
        for value in ('0', '2', '-1', '../', '1.0'):
            with self.assertRaises(Http404):
                incoming._context({'views': [{}]}, value)
        records.assert_not_called()

    @patch.object(incoming, '_records', return_value={'img': {'kind': 'embedding', 'image': '?i', 'thumb': '?t'}})
    def test_stale_catalogue_hides_paired_image_and_detail(self, records):
        report = dict(views=[dict(matches=[])], photos=[dict(key='cat', visual='img')], sources=[],
                      detail=dict(reference='cat'), pins={'cat': 'a', 'img': 'b'})
        context = incoming._context(report, '1')
        self.assertTrue(context['stale'])
        self.assertIsNone(context['detail_image'])
        self.assertNotIn('record', report['photos'][0])

    @patch.object(incoming, '_records', return_value={'img': {'kind': 'embedding', 'image': '?i', 'thumb': '?t'}})
    def test_ranked_media_carry_revision(self, records):
        report = dict(views=[dict(matches=[dict(key='img')])], photos=[], sources=[], pins={'img': 'b'})
        context = incoming._context(report, '1')
        self.assertFalse(context['stale'])
        row = context['selected']['matches'][0]['record']
        self.assertEqual(row['thumb'], '?t&revision=b')
        self.assertEqual(row['image'], '?i&revision=b')
