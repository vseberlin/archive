"""Reusing a cited decision must preserve its exact scope in either direction."""
from contextlib import nullcontext
from hashlib import sha256
import json
from unittest.mock import patch

from django.template.loader import render_to_string
from django.test import SimpleTestCase

from archive_research.common import ReviewError
from archive_research.web.ui import baseline, archive_view as research
from archive_research.web.research import entities, reproduction
from archive_research.web.history import entity_findings
from archive_research.web.history.workbench_reviews import ReviewConflict


class EquipmentTests(SimpleTestCase):
    def setUp(self):
        self.example = dict(source='report.pdf', sha256='pdf', views=[
            dict(kind='source', page=2), dict(kind='photo', key='one', sha256='image')])
        self.case = dict(id=4, assignment=['Compare', 'Same photo?'], example=self.example)
        binding = baseline.comparison_version(self.case)
        self.review = dict(revision=1, status='bearbeitet', citation='Page 2', author='Researcher',
                           comparison=dict(binding=binding, verdict='yes'))
        self.state = dict(current=self.review, history=[self.review], stale=False)
        self.config = dict(entity_key='equipment:sample', review_case=4, review_binding=binding,
                           photo_revision='v1', alternative_revision='v2', catalogue_term='Scanner',
                           sha256='fixture-receipt')
        self.other = dict(unit='tfa', kind='catalogue.objects', key='two', revision_hash='v2',
                          title='TFA-7654321', payload={'metadata': {'title': 'Scanner Modell B'}})
        self.pair = dict(term='Scanner', term_url='/type', meta={'access_sha256': 'sha256:image'},
                         ocr={'key': 'report', 'payload': {'source': dict(path='report.pdf', sha256='pdf', page=2)}},
                         photo=dict(key='one', title='TFA-1234567', revision_hash='v1'),
                         caption='Trommel', alternative=self.other,
                         figure={'payload': {'view_key': 'figure'}}, documents=[])
        self.enterContext(self.settings(PROJECT={'reproduction_example': self.config}))
        self.enterContext(patch.object(baseline, '_assignments', return_value=[self.case]))
        self.enterContext(patch.object(baseline, '_evidence', return_value={'source': 'report.pdf'}))
        store = self.enterContext(patch.object(entities.caption_review, 'configured_store'))
        store.return_value.baseline.return_value = self.state

    def test_reverse_lookup_preserves_the_original_pair(self):
        proof = dict(visual_query={'feb_figure': 'figure', 'tfa_ranks': [{'key': 'one'}]},
                     visible_photo_number='12 34 567', printed_caption='Trommel',
                     feb_page_geometry={'record_key': 'report'})
        with (patch.object(reproduction, 'receipt', return_value=proof),
              patch.object(reproduction, 'investigate', return_value=self.pair)):
            for query, row in [('TFA-7654321', None), ('', self.other)]:
                context = reproduction.trail(query, row, [self.other])
                self.assertNotIn('trail', context)
                card = entities.equipment(None, context)
                self.assertEqual(card['key'], entities.equipment(None, {'trail': self.pair})['key'])
                html = render_to_string('research_web/research_entity.html', {'equipment': card})
                self.assertIn('dieselbe Aufnahme wie TFA-1234567', html)
                self.assertNotIn('dieselbe Aufnahme wie TFA-7654321', html)
                self.assertIn('Für dieses Foto ist kein Abdruck', html)
            self.assertFalse(reproduction.trail('TFA-7654321', None, []))
            self.assertFalse(reproduction.trail('TFA-7654321', None, [self.other, self.other]))

    def test_changed_evidence_blocks_reuse(self):
        for record, key, value in [(self.state, 'stale', True), (self.review, 'status', 'offen'),
                                   (self.review['comparison'], 'binding', 'old'),
                                   (self.pair['photo'], 'revision_hash', 'v3'),
                                   (self.pair['meta'], 'access_sha256', 'other'),
                                   (self.pair['ocr']['payload']['source'], 'page', 3),
                                   (self.pair['ocr']['payload']['source'], 'sha256', 'changed'),
                                   (self.case, 'assignment', ['Different question'])]:
            with self.subTest(key=key), patch.dict(record, {key: value}):
                self.assertIsNone(entities.equipment(None, {'trail': self.pair}))

    def test_only_latest_review_can_support_reproduction(self):
        for verdict in ['no', 'partial', 'unsure']:
            self.state['current'] = dict(self.review, revision=2,
                                         comparison=dict(self.review['comparison'], verdict=verdict))
            self.state['history'] = [self.review, self.state['current']]
            card = entities.equipment(None, {'trail': self.pair})
            self.assertFalse(card['review']['accepted'])
            self.assertEqual(len(card['review']['history']), 2)
            html = render_to_string('research_web/research_entity.html', {'equipment': card})
            self.assertNotIn('dieselbe Aufnahme wie TFA-1234567', html)

    def test_other_titles_are_leads_only(self):
        self.other['revision_hash'] = 'changed'
        self.assertIsNone(entities.equipment(None, {'trail': self.pair})['other'])
        self.assertFalse(reproduction.mentions({'kind': 'extract.ocr', 'text': 'Scannertest'}, 'Scanner'))
        self.assertTrue(reproduction.mentions({'kind': 'extract.ocr', 'text': 'Ein Scanner.'}, 'Scanner'))

    def test_saved_finding_reopens_on_reverse_record_with_original_scope(self):
        proof = dict(visual_query={'feb_figure': 'figure', 'tfa_ranks': [{'key': 'one'}]},
                     visible_photo_number='12 34 567', printed_caption='Trommel',
                     feb_page_geometry={'record_key': 'report'})
        self.enterContext(patch.object(reproduction, 'receipt', return_value=proof))
        self.enterContext(patch.object(reproduction, 'investigate', return_value=self.pair))
        self.enterContext(patch.object(entity_findings, 'connections'))
        self.enterContext(patch.object(entity_findings.transaction, 'atomic', return_value=nullcontext()))
        journal = self.enterContext(patch.object(entity_findings.authored, 'Journal', autospec=True)).return_value
        data = entity_findings.initial_entities(None)
        legacy = json.loads(data)
        self.assertNotIn('aliases', legacy['source'])
        legacy['source']['aliases'] = ['Old name']
        data = entity_findings.line(legacy)

        def append(before, suffix):
            nonlocal data
            self.assertEqual(before, data)
            data += suffix

        journal.read.side_effect = lambda: data
        journal.append.side_effect = append

        def reopen():
            context = reproduction.trail('', self.other)
            self.assertNotIn('trail', context)
            card = entities.equipment(None, context)
            finding = entity_findings.attach(card, journal.read())
            return finding, render_to_string('research_web/research_entity.html', {'equipment': card})

        key = self.config['entity_key']
        seed, _ = reopen()
        entity_findings.save(None, key, seed['revision'], seed['binding'], 'Original pair verified.',
                             'supported', 'First author')

        def packet(query):
            notes = list(entity_findings.matching_notes(None, query, data, {}))
            prompt = research.evidence_prompt(dict(notes=notes))
            return json.loads(prompt.split('\n\n', 1)[1]) if prompt else {}

        first, html = reopen()
        first_note, = packet('pair verified')['Belegte Befunde']
        self.assertEqual((first_note['author'], first_note['revision']), ('First author', 1))
        self.assertIn('Belegt · First author', html)
        self.assertIn('Original pair verified.<br>Page 2 · Testfall 4, Stand 1', html)
        self.assertIn('dieselbe Aufnahme wie TFA-1234567', html)
        self.assertNotIn('dieselbe Aufnahme wie TFA-7654321', html)
        self.assertIn('Für dieses Foto ist kein Abdruck im Bericht bestätigt.', html)

        entity_findings.save(None, key, first['revision'], first['binding'], 'Date remains open.',
                             'open', 'Second author')
        updated, html = reopen()
        expected = sha256(entity_findings.line([legacy['source'], updated['origin']])).hexdigest()
        self.assertEqual(updated['binding'], expected)
        with patch.dict(self.config, aliases=['Abtastgerät']):
            context = reproduction.trail('Abtastgerät', None)
            card = entities.equipment(None, context)
            self.assertEqual(entity_findings.attach(card, data), updated)
            self.assertEqual(reopen()[0], updated)
            self.assertEqual(packet('remains open')['Offene Fragen'][0]['revision'], 2)
        with patch.dict(self.config, sha256='different receipt'):
            with self.assertRaisesMessage(ReviewError, 'Changed equipment evidence'):
                reopen()
        self.assertFalse(packet('pair verified'))
        revised = packet('remains open')
        self.assertFalse(revised['Belegte Befunde'])
        self.assertEqual(revised['Offene Fragen'][0]['citation'], 'Page 2')
        self.assertEqual(updated['revision'], 2)
        self.assertEqual(updated['latest']['supersedes'], 1)
        self.assertIn('Offen · Second author', html)
        self.assertIn('Date remains open.<br>Page 2 · Testfall 4, Stand 1', html)
        self.assertIn('Stand 1 · First author', html)
        self.assertTrue(first_note['url'].endswith('#befund-1'))
        self.assertIn('id="befund-1"', html)
        self.assertIn('Original pair verified.<br>Page 2 · Testfall 4, Stand 1', html)
        with self.assertRaisesMessage(ReviewConflict, 'Newer finding'):
            entity_findings.save(None, key, first['revision'], first['binding'], 'Stale edit.', 'open', 'Editor')

        revised_review = dict(self.review, revision=2, citation='Revised page 2 citation')
        with patch.dict(self.state, current=revised_review, history=[self.review, revised_review]):
            changed, html = reopen()
            self.assertTrue(changed['latest']['stale'])
            self.assertFalse(packet('remains open'))
            self.assertEqual(changed['latest']['citation'], 'Page 2')
            self.assertIn('Die Fundstelle hat sich geändert.', html)
            self.assertIn('Revised page 2 citation · Testfall 4, Stand 2', html)
            with self.assertRaisesMessage(ReviewConflict, 'Citation changed'):
                entity_findings.save(None, key, updated['revision'], updated['binding'], 'Outdated citation.',
                                     'open', 'Editor')

        with patch.dict(self.other, revision_hash='changed'):
            changed, html = reopen()
            self.assertTrue(changed['blocked'])
            self.assertTrue(changed['latest']['stale'])
            self.assertFalse(packet('remains open'))
            self.assertNotIn('Befund speichern', html)
            with self.assertRaisesMessage(ReviewConflict, 'Citation changed'):
                entity_findings.save(None, key, changed['revision'], changed['binding'], 'Blocked edit.',
                                     'open', 'Editor')
        self.assertEqual(journal.append.call_count, 2)


class BuildingTests(SimpleTestCase):
    def setUp(self):
        config = dict(entity_key='building:example', aliases=['Teststraße 5', 'Architect'],
                      report_sha256='report', sheet_sha256='sheet',
                      context_units=['trafo'])
        self.config = config
        self.enterContext(self.settings(PROJECT={'image_enquiries': {'test': config}}))
        review = dict(confirmed_fields=['photo_address', 'object_type', 'note_date_reading'],
                      photo_address='Teststraße 5', object_type='Postkarte', object_date={'from': 1900},
                      note_date_reading='1988-01-01', note_date_role='writing')
        meta = dict(photo_address='Teststraße 5', note_date='1988-01-01', object_date={'from': 1900},
                    note_date_interpretation='writing', object_date_label='Um 1900',
                    note_date_label='1. Januar 1988', note_date_role='Niederschrift')
        self.report = dict(metadata=meta, review=review, sources=[dict(key='street', label='Blatt 4')],
                           pins={'street': 'hash'}, origin='Test')
        self.enterContext(patch.object(entities.incoming, 'bound_report', return_value=self.report))
        self.records = self.enterContext(patch.object(entities.incoming, '_records',
                                                      return_value={'street': {'url': '/street'}}))

    def test_alias_change_keeps_old_and_new_building_bindings_but_not_changed_sources(self):
        source = entity_findings.building_source('test')
        self.assertNotIn('aliases', source)
        for seed in [source, dict(source, aliases=self.config['aliases'])]:
            data = entity_findings.line(dict(kind='entity', source=seed, metadata_adopted=False))
            before = entity_findings.attach(entities.building('Architect', None), data)
            with patch.dict(self.config, aliases=['Architekt']):
                self.assertIsNone(entities.building('Architect', None))
                card = entities.building('Architekt', None)
                self.assertEqual(entity_findings.attach(card, data), before)
            with patch.dict(self.report['pins'], street='changed'):
                with self.assertRaisesMessage(ReviewError, 'Changed building evidence'):
                    entity_findings.attach(card, data)

    def test_address_architect_and_street_keep_distinct_roles(self):
        for query, row in [('Teststr. 5', None), ('Architect', None), ('', dict(unit='trafo', key='street'))]:
            card = entities.building(query, row)
            self.assertEqual(card['key'], 'building:example')
            html = render_to_string('research_web/research_entity.html', {'building': card})
            for text in ['Postkarte · Um 1900', 'Notiz · 1. Januar 1988', 'Zur Straße · Hausnummer offen']:
                self.assertIn(text, html)
        self.assertIsNone(entities.building('Teststraße 7', None))
        self.assertIsNone(entities.building('', dict(unit='trafo', key='different')))

    def test_missing_street_and_inconsistent_date_do_not_propagate(self):
        self.records.return_value = {}
        self.assertEqual(entities.building('Teststraße 5', None)['links'], [])
        with self.assertRaises(ValueError):
            entities.building('', dict(unit='trafo', key='street'))
        self.report['metadata']['note_date'] = '1900'
        with self.assertRaises(ValueError):
            entities.building('Architect', None)
