"""Cross-collection clues are suggestions, scoped to a specific displayed source."""
from types import SimpleNamespace
from unittest.mock import patch

from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.test import RequestFactory, SimpleTestCase, override_settings

from archive_research.web.research import description_leads, research_links, wf_directory as wf
from archive_research.web.ui import reviewed_discovery as reviewed


class ResearchLinkTests(SimpleTestCase):
    def test_external_mentions_need_names_not_surnames_or_photo_credits(self):
        names = {'beispiel': []}
        for text in ('Kollege Beispiel', 'Beispiel', 'Foto: Anna Beispiel',
                     '© Anna Beispiel', 'Foto von Anna Beispiel', 'Fotograf Anna Beispiel', 'Dr. Beispiel'):
            with self.subTest(text=text):
                self.assertEqual(list(wf.external_names(text, 'Beispiel', names)), [])
        self.assertEqual(list(wf.external_names('Mit Anna Beispiel. Foto: Eva Beispiel', '', names)),
                         ['Anna Beispiel'])
        self.assertEqual(wf.mentions('Foto: Anna Beispiel', 'Beispiel', names), [])

    def test_trafo_anchor_uses_actual_source_and_never_treats_the_credit_as_subject(self):
        self.assertIn('PE', wf._support(dict(unit='PE', dept=''), 'Abteilung PE'))
        self.assertFalse(wf._support(dict(unit='PE', dept=''), 'Abteilung PEL'))
        with patch.object(wf, 'bindings', return_value={}):
            directory = wf.Directory({}, {'beispiel': [], 'schwarz': []})
        hit = dict(unit='trafo', kind='extract.native_text', snippet='Heute mit Anna Beispiel',
                   payload={'source': {'path': 'units/trafo/export/access/TRO-1973-012.pdf'}})
        with patch.object(directory, 'group', return_value={'rows': []}) as lookup:
            directory.attach_hit(hit, 'Anna Beispiel')
            self.assertEqual(lookup.call_args.args[1], 1973)
            self.assertEqual(hit['directory'][0]['origin'], 'Der Trafo')
            self.assertTrue(hit['directory'][0]['external'])
            self.assertIn('unit=wf-sender', hit['directory'][0]['search'])
            lookup.reset_mock()
            for source, kind, text in [('kurt-schwarz', 'extract.ocr', 'Kurt Schwarz'),
                                       ('trafo', 'extract.faces', 'Anna Beispiel')]:
                directory.attach_hit(dict(unit=source, kind=kind, snippet=text, payload={}), '')
            lookup.assert_not_called()

    def test_cross_collection_citation_requires_printed_number_and_matching_source(self):
        phrase = '„WF-Sender“ Nr. 14/1972, 2. Aprilausgabe, S. 7'
        source = dict(root='holdings', representation='preservation_master_pdf',
                      path='units/wf-sender/masters/WFS-1972-14/WFS-1972-14.pdf', page=7)
        row = dict(text='Seite 7 WF-Sender Nr. 14/72 Überschrift',
                   payload=dict(page_key='WFS-1972-14-p007', source=source))
        with (patch.object(description_leads.transaction, 'atomic'),
              patch.object(description_leads.archive_search, 'lookup', return_value=row)):
            page = research_links._citation(phrase)
            self.assertIn('WFS-1972-14-p007', page['url'])
            for header in ('Seite 6 WF-Sender Nr. 14/72', 'Seite 7 WF-Sender Nr. 15/72',
                           'Seiten 7/8 WF-Sender Nr. 14/72', ''):
                with patch.dict(row, text=header):
                    self.assertIsNone(research_links._citation(phrase))
            with patch.dict(source, path='units/wf-sender/masters/WFS-1972-15/WFS-1972-15.pdf'):
                self.assertIsNone(research_links._citation(phrase))
            self.assertIsNone(research_links._citation(phrase + ' ' + phrase))

    def test_reviewed_link_needs_exact_crop_or_visible_offer(self):
        cases = [dict(case='A01', subject='Anna Beispiel', crop='crop',
                      candidates=[dict(key='crop'), dict(key='other-crop')],
                      offers=[dict(key='passage', anchors=['Beispiel'], text='Anna Beispiel')])]
        for key, text in [('other-crop', 'Anna Beispiel'), ('passage', 'Ein anderer Absatz über Beispiel')]:
            self.assertEqual(research_links.case_links(cases, key, text), [])
        for key, text in [('crop', ''), ('passage', 'Anna\nBeispiel')]:
            self.assertIn('case=A01', research_links.case_links(cases, key, text)[0]['url'])

    def test_reviewed_sample_fails_closed_on_changed_layout_or_geometry(self):
        page = dict(key=reviewed.search._key('wf-sender', 'page', 'leaf'), digest='cur',
                    payload=dict(page_key='leaf', source=dict(sha256='pdf', page=4),
                                 result=dict(sha256='layout')))
        reviewed._page_bound(page, page['key'], 'pdf', 4, 'layout')
        for args in [('other', 'pdf', 4, 'layout'), (page['key'], 'other', 4, 'layout'),
                     (page['key'], 'pdf', 5, 'layout'), (page['key'], 'pdf', 4, 'other')]:
            with self.assertRaises(ValueError):
                reviewed._page_bound(page, *args)
        for rect in ([.3, .9, .2, .3], [0, 0, float('nan'), .3], [0, .1, 0, .3]):
            with self.assertRaises(ValueError):
                reviewed._box(rect)

    def test_staff_only_and_known_questions_only(self):
        request = RequestFactory().get('/', {'case': 'not-a-case'})
        request.user = SimpleNamespace(is_staff=False, is_authenticated=True)
        with self.assertRaises(PermissionDenied):
            reviewed.reviewed(request)
        request.user.is_staff = True
        with (patch.object(reviewed, 'shell_context', return_value={'workbench_enabled': True}),
              patch.object(reviewed, 'load_report', return_value={'cases': [dict(case='F03', offers=[])]})):
            with self.assertRaises(Http404):
                reviewed.reviewed(request)

    @override_settings(PROJECT={'mode': 'synthetic'})
    def test_optional_modules_leave_ordinary_search_intact(self):
        item = dict(id='trafo:extract.ocr:test', text='Anna Beispiel', title='Titel')
        research_links.study([item])
        self.assertNotIn('research_links', item)
