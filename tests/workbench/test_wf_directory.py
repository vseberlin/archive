"""A newspaper lead can point to an edition, never establish an identity."""
from types import SimpleNamespace
from unittest.mock import patch

from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.template.loader import render_to_string
from django.test import RequestFactory, SimpleTestCase, override_settings

from archive_research.web.research import wf_directory as wf
from archive_research.web.ui import workbench


class DirectoryTests(SimpleTestCase):
    def setUp(self):
        self.row = dict(person='F. Beispiel', page='2/5', year=1965, leaf=5, doc='Book · Teil 2',
                        dept='Werkstatt', unit='XY 1', building='B', sha='part2', checked=False,
                        box=[.1, .2, .4, .05], plan='1/2', raw='<OCR>')
        self.plan = dict(page='1/2', year=1965, sha='part1', legend='B · Hof', note='Nord',
                         points={'B': [.23, .6]})
        self.packet = dict(plans={'1/2': self.plan}, sizes={'1/2': [1, 2], '2/5': [1, 2]},
                           books={i: dict(key='Book', source=f'{i}.pdf', sha256='part'+i,
                                          title='Buch', pages=6) for i in ('1', '2')})
        self.bound = {i: dict(key='key'+i, digest=i*64) for i in ('1', '2')}
        self.names = {'beispiel': [self.row]}

    def directory(self):
        with patch.object(wf, 'bindings', return_value=self.bound):
            return wf.Directory(self.packet, self.names)

    def test_surname_set_preserves_namesakes(self):
        self.assertEqual(wf.mentions('Hans Müller und Karl Müller diskutierten.', 'Probe', {'müller'}),
                         ['Hans Müller', 'Karl Müller'])

    def test_exact_tokens_titles_initials_and_focus(self):
        self.assertEqual(wf.mentions('Genosse Beispiel spricht.', 'spricht', self.names), ['Beispiel'])
        self.assertEqual(wf.mentions('Mit Fritz Beispiel.', 'Beispiel', self.names), ['Fritz Beispiel'])
        self.assertEqual(wf.mentions('Ein Beispiel für Druck.', 'Druck', self.names), [])
        self.assertEqual(wf.mentions('Fritz Beispielmann', 'Beispiel', self.names), [])
        self.assertEqual(wf.mentions('Genosse Beispiel und Herr Zweiter', 'Zweiter',
                                     {**self.names, 'zweiter': []}), ['Zweiter'])
        self.assertIsNone(self.directory().group('Karl Beispiel'))
        self.assertIsNotNone(self.directory().group('fritz beispiel'))
        self.assertEqual(wf.surname('Dr.Müller'), 'müller')
        self.assertNotEqual(wf.surname('Weiss'), wf.surname('Weiß'))

    def test_namesakes_multiple_mentions_and_independent_context(self):
        text = 'Hans Müller und Karl Müller diskutierten. Heinz Müller arbeitet. Hans Müller sprach.'
        self.names['müller'] = [dict(self.row, person=name, dept='Werkstatt')
                               for name in ('Hans Müller', 'Karl Müller', 'Heinz Müller', 'H. Müller')]
        extracted = wf.mention_spans(text, self.names)
        expected = ['Hans Müller', 'Karl Müller', 'Heinz Müller', 'Hans Müller']
        self.assertEqual([m['name'] for m in extracted], expected)
        self.assertEqual([text[s:e] for s, e in (m['span'] for m in extracted)], expected)
        self.assertEqual(wf.mentions(text, '', self.names), expected[:2])
        directory = self.directory()
        full = directory.group('Hans Müller', expanded=True)
        self.assertEqual({row['person'] for row in full['rows']}, {'Hans Müller', 'H. Müller'})
        initial = directory.group('H. Müller', expanded=True)
        self.assertEqual({row['person'] for row in initial['rows']}, {'Hans Müller', 'Heinz Müller', 'H. Müller'})
        target = {}
        directory.attach(target, 'Hans Müller und Karl Müller in der Werkstatt.', '', 'WFS-1965-01')
        self.assertEqual([g['name'] for g in target['directory']], expected[:2])
        self.assertFalse(any('Werkstatt' in row['reason'] for g in target['directory'] for row in g['rows']))
        directory.attach(target, 'Hans Müller arbeitet in der Werkstatt. Karl Müller diskutiert.', '', 'WFS-1965-01')
        self.assertTrue(any('Werkstatt' in row['reason'] for row in target['directory'][0]['rows']))
        self.assertFalse(any('Werkstatt' in row['reason'] for row in target['directory'][1]['rows']))

    def test_only_exact_edition_and_building_supply_a_marker(self):
        directory = self.directory()
        item = directory.group('Beispiel', 1966)['rows'][0]
        self.assertIn('key2', item['scan'])
        self.assertIn('key1', item['legend']['scan'])
        self.assertEqual(item['legend']['point'], dict(left=23, top=60))
        self.row['building'] = 'Z'
        self.assertNotIn('point', directory.display(self.row, '')['legend'])
        for field, wrong in [('year', 1964), ('sha', 'other'), ('page', '2/5')]:
            with patch.dict(self.plan, {field: wrong}):
                self.assertNotIn('legend', directory.display(self.row, ''))
        self.packet['books']['1']['key'] = 'Another edition'
        self.assertNotIn('legend', directory.display(self.row, ''))
        del self.bound['2']
        self.assertIsNone(directory.group('Beispiel'))

    def test_dated_ranking_and_all_editions_preserve_alternatives(self):
        self.names['beispiel'] += [dict(self.row, year=year, plan='', unit='Z')
                                   for year in (1960, 1965, 1970, 1980)]
        d = self.directory()
        result = d.group('Beispiel', 1965, 'im Bereich XY 1')
        self.assertEqual(result['total'], 5)
        self.assertEqual(len(result['rows']), 3)
        self.assertIn('XY 1', result['rows'][0]['reason'])
        self.assertIn('unit=archiv-wf', result['more'])
        self.assertEqual([r['year'] for r in d.group('Beispiel', expanded=True)['rows']],
                         [1960, 1965, 1965, 1970, 1980])
        html = render_to_string('research_web/wf_directory.html', {'groups': [result]})
        self.assertIn('WF-Sender 1965', html)
        self.assertIn('B · Hof', html)
        self.assertIn('&lt;OCR&gt;', html)
        self.assertIn('left:23.0%', html)

    def test_only_selected_corrected_caption_or_visible_hit_supplies_names(self):
        with (patch.object(wf, 'snapshot', return_value=(self.packet, self.names)),
              patch.object(wf, 'bindings', return_value=self.bound)):
            context = dict(text_query='Beispiel', review_crop={'payload': {'page_key': 'WFS-1965-01-p001'}},
                           review_line=dict(display='Etwas anderes', raw='Beispiel', role='caption'))
            wf.enrich(context, comparison=True)
            self.assertFalse(context['directory'])
            context['review_line'].update(display='Fritz Beispiel', role='unrelated')
            wf.enrich(context, comparison=True)
            self.assertFalse(context['directory'])
            other = dict(unit='tfa', snippet='Fritz Beispiel')
            hit = dict(unit='wf-sender', snippet='Nur Text', text='Genosse Beispiel', payload={})
            wf.enrich(dict(hits=[other, hit], q='Text'))
            self.assertNotIn('directory', other)
            self.assertFalse(hit['directory'])

    def test_dating_uses_source_never_extraction_timestamp(self):
        for content in ({'source_identity': {'path': 'wf/WFS-1967-04.pdf'}},
                        {'result': {'page': {'source': {'path': 'wf/WFS-1967-04.pdf'}}}}):
            self.assertEqual(wf.year_of(wf.source_issue({'payload': {'content': content}})), 1967)
        self.assertIsNone(wf.year_of('wf-1967-1968-extractions-20261201'))

    def test_editable_citations_and_nonperson_queries_are_not_sources(self):
        readings = [dict(text='Fritz Beispiel', citation='WFS-1974-01-p001', wf_source=source)
                    for source in ('', 'units/wf-sender/export/access/WFS-1965-09.pdf')]
        context = dict(q='Gebäude Beispiel', readings=readings)
        with (patch.object(wf, 'snapshot', return_value=(self.packet, self.names)),
              patch.object(wf, 'bindings', return_value=self.bound)):
            wf.enrich(context)
        self.assertNotIn('directory', context)
        self.assertNotIn('directory', readings[0])
        self.assertEqual(readings[1]['directory'][0]['year'], 1965)
        for phrase in ('Gebäude Beispiel', 'Werk', '1963 Beispiel', 'TM 4'):
            self.assertFalse(wf.name_query(phrase))
        for phrase in ('Müller', 'F. Beispiel', 'Fritz Beispiel', 'Dr. Beispiel'):
            self.assertTrue(wf.name_query(phrase))
        self.assertFalse(wf.mentions('Hans Beispiel', 'Fritz Beispiel', self.names))
        self.assertFalse(wf.mentions('Werk', 'Werk', {'werk': []}))
        self.assertEqual(wf.mentions('Kollege Dietmar Beispiel', '', self.names), ['Dietmar Beispiel'])

    def test_staff_revision_and_page_restrictions(self):
        request = RequestFactory().get('/', {'key': 'key2'})
        request.user = SimpleNamespace(is_staff=False, is_authenticated=True)
        with self.assertRaises(PermissionDenied):
            workbench.media(request, 'wf-directory')
        request.user.is_staff = True
        with patch.object(workbench, 'shell_context', return_value={'workbench_enabled': True}):
            with self.assertRaises(Http404):
                workbench.media(request, 'wf-directory')
        with (patch.object(wf, 'snapshot', return_value=(self.packet, self.names)),
              patch.object(wf, 'bindings', return_value=self.bound)):
            for leaf in ('../1', '2/6', '1/2', '2/-1'):
                with self.assertRaises(Http404):
                    wf.scan('key2', leaf)

    @override_settings(PROJECT={'mode': 'synthetic', 'wf_directory': {'report': 'x'}})
    def test_no_private_index_in_synthetic_and_changed_snapshot_is_nonfatal(self):
        self.assertIsNone(wf.snapshot())
        context = {'q': 'Beispiel'}
        with patch.object(wf, 'snapshot', side_effect=Http404):
            wf.enrich(context)
        self.assertTrue(context['directory_unavailable'])
        self.assertNotIn('directory', context)
