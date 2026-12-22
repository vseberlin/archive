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

from .search import archive_neighbors
from .research import photo_suggestions as cp
from .ui import intake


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
        with (patch('archive_research.web.ui.workbench_catalogue._units',return_value=[]),
              patch.object(intake.authored.Journal, 'read', return_value=b'')):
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

    def test_resume_only_offers_saved_studies(self):
        with (patch.object(intake, 'shell_context', return_value={'workbench_enabled':True}),
              patch('archive_research.web.ui.workbench_catalogue._units',return_value=[]),
              patch.object(intake.authored,'enabled',return_value=True),
              patch.object(intake.authored.Journal,'read',return_value=b''),
              patch.object(intake.study_findings,'plan',side_effect=AssertionError)):
            response = intake.intake(self.request())
            self.assertContains(response,'Keine gespeicherten Recherchen verfügbar.')
            self.assertNotContains(response,reverse('study'))
        with (patch.object(intake, 'shell_context', return_value={'workbench_enabled':True}),
              patch('archive_research.web.ui.workbench_catalogue._units',return_value=[]),
              patch.object(intake.authored,'enabled',return_value=True),
              patch.object(intake.authored.Journal,'read',side_effect=OSError)):
            response = intake.intake(self.request())
            self.assertContains(response,'Gespeicherte Recherchen konnten nicht geladen werden.')
            self.assertNotContains(response,reverse('study'))

    @patch.object(archive_neighbors, '_rows', return_value=[])
    def test_incoming_query_is_finite_normalized_in_one_space(self, rows):
        for v in ([0]*384, [1]*383, [float('nan')]*384, [True]+[0]*383, None):
            with self.assertRaises(ValueError):
                archive_neighbors.incoming_neighbors(v)
        rows.assert_not_called()
        with patch.object(archive_neighbors.vector_index, 'ranked', return_value=[]) as ann:
            archive_neighbors.incoming_neighbors([1]+[0]*383)
        self.assertIn('vector(384)', ann.call_args.args[1])
        self.assertEqual(rows.call_args.args[2][0], archive_neighbors.BATCH_SPACE)
        self.assertIn('vector_space', rows.call_args.args[1])

    @patch.object(cp.search, 'text_hits')
    def test_follow_up_only_once_skips_input_and_repeated_pages(self, query):
        query.side_effect = [
            [hit('p1', 'GAZ 17 und TT 1'), hit('copy', 'GAZ 17 und TT 1')],
            [hit('p1', 'GAZ 17 und TT 1'), hit('p2', 'TT 1 und GAZ 17', 'two'),
             hit('p3', 'TT 1 und TT 2', 'three'), hit('p4', 'GAZ 17. Andere Spalte TT 1', 'four')]]
        case = {}
        with (patch.object(cp.caption_review, 'configured_store', return_value=None),
              patch.object(cp.transaction, 'atomic', side_effect=lambda **kw: nullcontext())):
            list(cp.prepare(case, '', {'ocr': 'GAZ 17', 'vector': None}, 'GAZ 17'))
        self.assertEqual([call.args[0] for call in query.call_args_list], ['"GAZ 17"', '"GAZ 17" "TT 1"'])
        self.assertEqual(case['follow']['anchor'], 'GAZ 17')
        self.assertEqual(len(case['groups'][0]['hits']), 1)
        self.assertEqual(case['follow']['origin']['key'], 'p1')
        self.assertEqual([r['key'] for r in case['follow']['hits']], ['p2'])
        self.assertIn('Einmalige Folgesuche', render_to_string('research_web/temporary_results.html', case))

    @patch.object(cp.search, 'text_hits')
    def test_object_and_its_ocr_are_not_independent(self, query):
        query.return_value = [dict(hit('ocr', 'TT 1'), unit='tfa', payload={'object_key': 'seed'}),
                              hit('near', 'TT 14'), hit('other', 'TT 1', 'two')]
        self.assertEqual([h['key'] for h in cp._hits('TT 1', None, {'seed'})], ['other'])

    @patch.object(cp.workbench_records, 'get_passage', return_value={'key': 'cap'})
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
        html = render_to_string('research_web/temporary_results.html', {
            'upload': {'width': 1}, 'readings': [{'text': '<script>alert(1)</script>'}]})
        self.assertNotIn('<script>', html)
        self.assertIn('&lt;script&gt;', html)

    def test_select_by_question_from_uncapped_candidates(self):
        leads = [('Textanfang','Eine sehr lange Beschreibung von mehreren Geräten'),
                 ('Kennung im Text','XX 032'), ('Kennung im Text','XX032'),
                 ('Besteller','Winter'), ('Motiv vor Kennung','Messbrücke'),
                 ('Abteilung','BK2'), ('Tätigkeit','Drehen der Spule')]
        panel = dict(leads=[],candidates=[dict(role=r,phrase=v) for r,v in leads] + [
            dict(role='Abteilung',phrase='Unsicher',uncertain=True)])
        candidates = list(cp._phrases(panel,[]))
        self.assertEqual(candidates,leads)
        for purpose, expected in [('compare',['XX 032','Messbrücke','Winter']),
                                  ('use',['Messbrücke','Drehen der Spule','XX 032']),
                                  ('people',['Winter','BK2','XX 032'])]:
            self.assertEqual([v for _,v in cp._select(candidates,purpose)],expected)
        manual = list(cp._select([('Eigener Suchbegriff','XY'),*leads],'use'))
        self.assertEqual(manual[0][1],'XY')
        self.assertEqual(len(manual),3)

    def test_code_spacing_and_compounds_do_not_change_operator_literal(self):
        for phrase, variant, other in [('G 944','G944','G 9441'),('M1215','M 1215','M 01215'),
                                        ('Z 572 S','Z572S','Z572C'),('XX 012','XX012','XX12')]:
            _, pattern, forms = cp._forms(phrase,'Kennung im Text')
            self.assertIn(variant, forms)
            self.assertTrue(pattern.search(variant))
            self.assertFalse(pattern.search('A'+variant))
            self.assertFalse(pattern.search(other))
            self.assertFalse(cp._forms(phrase,'Eigener Suchbegriff')[1].search(variant))
        with patch.object(cp.search,'text_hits',return_value=[hit('a','Messbrückennummern')]) as lookup:
            item, = cp._hits('Messbrücke',None,set(),'Motiv vor Kennung')
            lookup.assert_called_once_with('Messbrücke',limit=40)
            self.assertEqual(item['matched'],'Messbrückennummern')
            self.assertFalse(cp._hits('Messbrücke',None,set(),'Eigener Suchbegriff'))

    def test_late_series_hit_and_other_matches_survive_before_display_limit(self):
        def photo(i, subject, day=''):
            return dict(key=str(i),title=str(i),unit='tfa',kind='catalogue.objects',
                        text='Messer Winter',payload={'metadata':dict(description=subject,date_text=day)})
        seed = cp.photo_ranking.subject(dict(description='Messgerät. Besteller: Winter.',date_text='01.01.1960'))
        rows = [photo(i,'Werkstatt und Tische.') for i in range(25)]
        rows.append(photo(25,'Messgerät. Besteller: Winter.', '01.01.1960'))
        with patch.object(cp.search,'text_hits',return_value=rows):
            groups = [dict(phrase=t,role='Besteller',hits=cp._hits(t,None,set(),'Besteller',seed))
                      for t in ('Winter','Messer')]
        cp._choose(groups,set(),'compare')
        top = groups[0]['hits'][0]
        self.assertEqual(top['key'],'25')
        self.assertEqual(top['also'],['Messer'])
        self.assertIn('01.01.1960',top['reasons'])
        self.assertEqual(len({h['key'] for g in groups for h in g['hits']}),6)

    def test_follow_up_skips_unrelated_sentence_year_and_code_alias(self):
        item = dict(hit('p',''),excerpt='XX 12 und XX12. DDR 1984. Neue Notiz AB 44.',
                    matched='XX 12',before='')
        self.assertIsNone(cp._branch([dict(hits=[item])],{cp._identity('XX 12')}))
        item['excerpt']='XX 12 und TT 1. Neue Notiz AB 44.'
        self.assertEqual(cp._branch([dict(hits=[item])],{cp._identity('XX 12')})[0],'TT 1')

    def test_follow_up_retains_the_original_clue_at_the_new_match(self):
        pattern = cp._literal('TT 1')
        text = 'TT 1 am Eingang. Bildtext zu Beispiel und TT 1'
        self.assertEqual(cp._focused_match(text, pattern, 'Beispiel').start(), text.rindex('TT 1'))
        self.assertIsNone(cp._focused_match('TT 1 ' + 'x ' * 90 + 'Beispiel', pattern, 'Beispiel'))
        self.assertIsNone(cp._focused_match('TT 1 ' + 'x ' * 65 + '  Beispielwort', pattern, 'Beispiel'))


@override_settings(PROJECT={'mode': 'local_review'}, MACHINE={})
class PhotoEntryTests(SimpleTestCase):
    def setUp(self):
        from .ui import workbench_catalogue
        self.enterContext(patch.object(intake, 'shell_context',return_value={'workbench_enabled':True}))
        self.enterContext(patch.object(workbench_catalogue,'_units',return_value=[]))
        self.enterContext(patch.object(intake.authored, 'enabled',return_value=True))
        self.journal = self.enterContext(patch.object(intake.authored,'Journal')).return_value
        self.journal.read.return_value = b''
        self.key = 'tfa:catalogue.objects:["test-a"]'
        self.user = SimpleNamespace(is_staff=True,is_authenticated=True,username='Anna')

    @override_settings(PROJECT={'mode':'local_review'})
    def test_bookmarked_queries_all_open_the_same_search(self):
        from .ui import workbench_catalogue, extract_detail, views, workbench
        q = {'q':'Bild & Gerät', 'unit':'paragon'}
        for view in (workbench_catalogue.workbench_home, intake.intake, workbench_catalogue.workbench_catalogue,
                     extract_detail.workbench_extracts, views.page_search):
            request = RequestFactory().get('/', q)
            request.user = self.user
            with (self.subTest(view=view.__name__),
                  patch.object(workbench_catalogue, 'shell_context',return_value={'workbench_enabled':True}),
                  patch.object(workbench, 'shell_context',return_value={'workbench_enabled':True}),
                  patch.object(extract_detail, 'shell_context',return_value={'workbench_enabled':True})):
                response = view(request)
                self.assertEqual(response.status_code, 302)
                self.assertEqual(response.url, reverse('archive_research') + '?q=Bild+%26+Ger%C3%A4t&unit=paragon')
        self.journal.append.assert_not_called()

    def test_archive_photo_keeps_direct_study_link_and_thumbnail(self):
        photo = dict(unit='tfa', kind='catalogue.objects', key=self.key, revision_hash='abc', text='Messgerät',
                     payload={'metadata':dict(inventory='F-7',title='Messgerät',master_relative_path='a.tif')})
        html = render_to_string('research_web/research_hit.html', {'hit':intake.archive_search.describe(photo)})
        self.assertIn('photo-thumb', html)
        self.assertIn(reverse('intake')+'?item=tfa%3A', html)
        self.assertIn('Messgerät', html)

    def test_obsolete_catalogue_stream_is_rejected(self):
        request = RequestFactory().post(reverse('intake')+'?item='+self.key,b'',content_type='application/octet-stream')
        request.user = self.user
        with patch.object(intake,'_stream',side_effect=AssertionError):
            self.assertEqual(intake.intake(request).status_code,409)
        self.journal.append.assert_not_called()

    def test_bookmarked_home_and_picker_share_one_entry_screen(self):
        from .ui import workbench_catalogue
        for view in (workbench_catalogue.workbench_home, intake.intake):
            request = RequestFactory().get('/')
            request.user = self.user
            with patch.object(workbench_catalogue, 'shell_context',return_value={'workbench_enabled':True}):
                response = view(request)
            self.assertContains(response,'Weiterarbeiten')
            self.assertContains(response,'id="archive-query"',count=1)
            self.assertContains(response,'action="' + reverse('archive_research') + '"')
            self.assertContains(response,'Gesamtes Archiv')
            self.assertContains(response,'href="#wb-main"')
            self.assertNotContains(response,'Aktuelle Testfälle öffnen')
        self.journal.append.assert_not_called()
