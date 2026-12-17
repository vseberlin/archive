"""M3 keeps file contents, source revisions and speculative leads separate."""
from contextlib import nullcontext
import hashlib
import json
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.core.exceptions import PermissionDenied
from django.db import DatabaseError
from django.http import Http404
from django.template.loader import render_to_string
from django.test import Client, RequestFactory, SimpleTestCase, override_settings
from django.urls import reverse

from . import archive_neighbors, case_preparation as cp, intake


def hit(key, text, page='one'):
    return dict(unit='wf-sender', kind='passage', key=key, text=text,
                url='/source', title=page, payload={'page_key': page, 'method': 'native'})


@override_settings(PROJECT={'mode': 'local_review'}, MACHINE={})
class PrepareTests(SimpleTestCase):
    def request(self, data=None, item='', staff=True):
        url = reverse('intake') + ('?item=' + item if item else '')
        factory = RequestFactory()
        request = factory.get(url) if data is None else factory.post(
            url, data, content_type='application/octet-stream')
        request.user = SimpleNamespace(is_staff=staff, is_authenticated=True)
        return request

    def test_staff_and_local_only(self):
        with self.assertRaises(PermissionDenied):
            intake.intake(self.request(staff=False))
        with patch.object(intake, 'shell_context', return_value={'workbench_enabled': False}):
            with self.assertRaises(Http404):
                intake.intake(self.request(b'photo'))

    def test_multipart_is_rejected_before_temporary_uploads_or_csrf_parsing(self):
        client = Client(enforce_csrf_checks=True)
        with patch('django.http.request.HttpRequest.parse_file_upload', side_effect=AssertionError):
            self.assertEqual(client.post(reverse('intake'), {'file': 'bytes'}).status_code, 400)
            self.assertEqual(client.post(reverse('intake'), b'raw', content_type='application/octet-stream').status_code, 403)

    @patch.object(intake, 'shell_context', return_value={'workbench_enabled': True})
    @patch.object(intake, '_tools', return_value=('processor', 'bundle'))
    def test_one_input_only_and_no_filesystem_paths(self, tools, shell):
        with self.assertRaises(Http404):
            intake.intake(self.request(item='/etc/passwd'))
        with patch.object(intake, '_LIMIT', 5):
            self.assertEqual(intake.intake(self.request(b'123456')).status_code, 413)
        self.assertEqual(intake.intake(self.request(b'')).status_code, 400)
        self.assertEqual(intake.intake(self.request(b'file', 'tfa:catalogue.objects:1')).status_code, 400)
        self.assertContains(intake.intake(self.request()), 'Eigenes Foto')
        with patch.object(intake, '_process', side_effect=ValueError):
            resp = intake.intake(self.request(b'bad'))
            events = [json.loads(chunk) for chunk in resp.streaming_content]
            self.assertIn('error', events[-1])
            self.assertFalse(intake._BUSY.locked())

    @patch.object(intake, '_tools', return_value=('/local/python', '/local/runner.zip'))
    @patch.object(intake.subprocess, 'run')
    def test_file_only_via_stdin_and_digest_bound(self, run, tools):
        run.return_value.stdout = b'{"sha256":"stale"}'
        with self.assertRaises(ValueError):
            intake._process(b'photo')
        self.assertEqual(run.call_args.kwargs['input'], b'photo')
        self.assertNotIn('secret_key', run.call_args.kwargs['env'])
        run.return_value.stdout = json.dumps({'sha256': hashlib.sha256(b'photo').hexdigest()})
        self.assertTrue(intake._process(b'photo'))

    def test_interrupted_stream_and_simultaneous_requests(self):
        first = intake._stream('', b'image', '')
        try:
            self.assertIn('progress', json.loads(next(first)))
            self.assertIn('error', json.loads(next(intake._stream('', b'other', ''))))
        finally:
            first.close()
        self.assertFalse(intake._BUSY.locked())

    @patch.object(archive_neighbors, '_rows', return_value=[])
    def test_incoming_query_is_finite_normalized_in_one_space(self, rows):
        for v in ([0]*384, [1]*383, [float('nan')]*384, [True]+[0]*383, None):
            with self.assertRaises(ValueError):
                archive_neighbors.incoming_neighbors(v)
        rows.assert_not_called()
        archive_neighbors.incoming_neighbors([1]+[0]*383)
        self.assertEqual(rows.call_args.args[2][0], archive_neighbors.BATCH_SPACE)
        self.assertIn('vector_space', rows.call_args.args[1])

    @patch.object(cp.search, 'text_hits')
    def test_follow_up_only_once_skips_input_and_repeated_pages(self, query):
        query.side_effect = [
            [hit('p1', 'GAZ 17 und TT 1'), hit('copy', 'GAZ 17 und TT 1')],
            [hit('p1', 'TT 1'), hit('p2', 'TT 1 und TT 2', 'two')]]
        case = {}
        with (patch.object(cp.caption_review, 'configured_store', return_value=None),
              patch.object(cp.transaction, 'atomic', side_effect=lambda **kw: nullcontext())):
            list(cp.prepare(case, '', {'ocr': 'GAZ 17', 'vector': None}, 'GAZ 17'))
        self.assertEqual([call.args[0] for call in query.call_args_list], ['"GAZ 17"', '"TT 1"'])
        self.assertEqual(len(case['groups'][0]['hits']), 1)
        self.assertEqual(case['follow']['origin']['key'], 'p1')
        self.assertEqual([r['key'] for r in case['follow']['hits']], ['p2'])
        self.assertIn('Einmalige Folgesuche', render_to_string('research_web/intake_case.html', case))

    @patch.object(cp.search, 'text_hits')
    def test_object_and_its_ocr_are_not_independent(self, query):
        query.return_value = [dict(hit('ocr', 'TT 1'), unit='tfa', payload={'object_key': 'seed'}),
                              hit('near', 'TT 14'), hit('other', 'TT 1', 'two')]
        self.assertEqual([h['key'] for h in cp._hits('TT 1', None, {'seed'})], ['other'])

    @patch.object(cp.workbench_search, 'get_passage', return_value={'key': 'cap'})
    @patch.object(cp.search, 'text_hits')
    def test_correction_replaces_obsolete_code_or_suppresses_stale_line(self, query, passage):
        store = Mock()
        store.iter_transcriptions.return_value = store.iter_page_hits.return_value = []
        row = hit('cap', 'Gerät TT 1')
        row['payload']['method'] = 'caption'
        query.return_value = [row]
        store.transcription.return_value = dict(current=dict(text='Gerät TT 2', revision=3))
        self.assertFalse(cp._hits('TT 1', store, set()))
        hits = cp._hits('Gerät', store, set())
        self.assertEqual(cp._branch([dict(hits=hits)], set())[0], 'TT 2')
        self.assertEqual(hits[0]['original_text'], 'Gerät TT 1')
        store.transcription.return_value['stale'] = True
        self.assertFalse(cp._hits('Gerät', store, set()))

    @patch.object(cp.transaction, 'atomic', return_value=nullcontext())
    def test_timeout_preserves_other_steps(self, atomic):
        seen, warnings = {'seed'}, []
        with patch.object(cp, '_hits', side_effect=DatabaseError('timeout')):
            result = cp._search('AA 1', 'OCR', seen, None, warnings)
        self.assertFalse(result['hits'])
        self.assertEqual(seen, {'seed'})
        self.assertTrue(warnings)

    def test_inventory_heading_cannot_trigger_a_return_to_the_same_source(self):
        row = dict(hit('t', ''), title='TFA-1234567', excerpt='TFA-1234567 Messgerät')
        self.assertIsNone(cp._branch([dict(hits=[row])], set()))

    @patch.object(cp.vocabulary, 'terms', return_value={'messgerät': [dict(source='iss')]})
    def test_ocr_can_supply_a_technical_term_without_a_code(self, terms):
        leads = list(cp._phrases(None, [dict(text='Das Messgerät')]))
        self.assertEqual(leads, [('Lesung · ungeprüft · ISS', 'Messgerät')])

    def test_raw_text_is_escaped_in_stream_fragment(self):
        html = render_to_string('research_web/intake_case.html', {
            'upload': {'width': 1}, 'readings': [{'text': '<script>alert(1)</script>'}]})
        self.assertNotIn('<script>', html)
        self.assertIn('&lt;script&gt;', html)
