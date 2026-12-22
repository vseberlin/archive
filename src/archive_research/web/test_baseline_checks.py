"""Freeze and replay the same corpus adapter used by the private offline runner."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from django.test import SimpleTestCase

from .research import baseline_checks as checks
from .test_offline_baseline import fixture_search, row, topic


class OfflineInputsTests(SimpleTestCase):
    def setUp(self):
        self.store = Mock()
        self.store.iter_transcriptions.return_value = []
        self.store.iter_page_hits.return_value = []
        self.enterContext(patch.object(checks.caption_review, 'configured_store', return_value=self.store))
        self.search = self.enterContext(patch.object(checks.archive_search, 'text_hits'))
        self.lookup = self.enterContext(patch.object(checks.archive_search, 'lookup'))

    def test_group_only_by_exact_query_preserve_seeds_and_drop_newspaper_keys(self):
        cases = [dict(cohort=kind, inventory=str(i), source=src, query=query, target='hidden', clue='old answer')
                 for i, (kind, src, query) in enumerate([
                     ('extra', 'seed1', 'A'), ('fresh', 'page', 'A '), ('pilot', 'seed2', 'A')])]
        groups = checks._group(cases)
        self.assertEqual([g['seeds'] for g in groups], [['seed1', 'seed2'], []])
        self.assertEqual([g['cases'] for g in groups], [['0', '2'], ['1']])
        self.assertNotIn('hidden', str(groups))
        self.assertNotIn('page', str(groups))
        self.assertNotIn('old answer', str(groups))

    def test_verified_correction_found_without_raw_match_and_stale_text_withheld(self):
        raw = row('line', 'Horst Ende', method='caption')
        self.store.iter_transcriptions.return_value = [dict(passage_key='line')]
        self.lookup.return_value = raw
        self.search.return_value = []
        corpus = checks.Corpus({}, {})
        with patch.object(checks.workbench_records, 'get_passage', return_value=raw):
            self.store.transcription.return_value = dict(current=dict(text='Horst Rindfleisch', revision=3))
            result = corpus.run(topic('Horst Rindfleisch'))
            self.assertEqual([(r['text'], r['correction']) for r in result['direct']], [('Horst Rindfleisch', 3)])
            self.store.transcription.return_value['stale'] = True
            self.assertFalse(corpus.run(topic('Horst Rindfleisch'))['direct'])
        self.store.match.assert_not_called()
        self.store.baseline.assert_not_called()

    def test_dismissed_copy_cross_unit_and_seed_owner_exclusion_before_expansion(self):
        def photo(key):
            return row(key, 'Empfänger', unit='tfa', kind='catalogue.objects',
                       metadata=dict(master_relative_path='master.jpg', master_sha256='a'*64))
        seed = 'tfa:catalogue.objects:seed'
        self.enterContext(patch.object(checks.workbench_records, 'get_photo', side_effect=photo))
        duplicate = row('photo-ocr', 'Empfänger', unit='tfa', object_key='tfa:catalogue.objects:copy')
        original = row('original', 'Empfänger', source=dict(sha256='b'*64, member=1, page=2))
        self.lookup.return_value = original
        copy = row('copy', 'Empfänger', unit='feb', source=dict(sha256='b'*64, page=2, member=3))
        other = row('other', 'Empfänger', unit='feb', source=dict(sha256='b'*64, page=3))
        derived = row('derived', 'Empfänger', kind='extract.regional_comparison', source=dict(path='data'))
        crop_key = 'wf-sender:region:dismissed'
        crop = row(crop_key, '', crop=dict(member_sha256='f'*64))
        self.enterContext(patch.object(checks.workbench_records, 'get_crop', return_value=crop))
        crop_copy = row('other-crop', 'Empfänger', crop=dict(member_sha256='f'*64))
        corpus = checks.Corpus({}, {seed: {'original': 'r1', crop_key: 'r1'}})
        self.search.side_effect = fixture_search({'Empfänger': [derived, duplicate, original, copy, crop_copy, other]})
        result = corpus.run(topic('Empfänger', seeds=[seed]))
        self.assertEqual([r['key'] for r in result['direct']], ['other'])
        self.assertTrue(corpus.run(topic('Empfänger'))['direct'])

    def test_alternate_index_terms_search_verified_corrections_literally(self):
        raw = row('line', 'Fehlstelle', method='caption')
        self.store.iter_transcriptions.side_effect = lambda term: (
            [dict(passage_key='line')] if term == 'Friedrichshain' else [])
        self.lookup.return_value = raw
        self.search.return_value = []
        self.store.transcription.return_value = dict(current=dict(
            text='Die Modellbahnausstellung in Friedrichshain.', revision=7))
        with patch.object(checks.workbench_records, 'get_passage', return_value=raw):
            result = checks.Corpus({}, {}).run(topic('Modellbahnausstellung in Friedrichshain für Besucher'))
        self.assertEqual([(r['key'], r['correction']) for r in result['direct']], [('line', 7)])

    def test_locator_service_and_unbound_ocr_cannot_seed_or_expand_a_question(self):
        corpus = checks.Corpus({}, {})
        for kind in ('extract.catalogue_paths', 'extract.directory_candidate', 'extract.technical_inspection',
                     'extract.prior_test_prediction', 'extract.ocr'):
            with self.subTest(kind=kind):
                item = row('service', 'Kollektiv Beispiel', kind=kind, source={'path': 'metadata/service.json'})
                self.assertIsNone(corpus._resolve(item))
        self.assertIn('extract.catalogue_record', checks.DOCUMENTS)

    def test_snapshot_rejects_tampering_and_changed_inputs(self):
        folder = self.enterContext(TemporaryDirectory())
        path = Path(folder) / 'private.json'
        pins = dict(topics=[topic('Empfänger')])
        report = checks._resume(path, pins)
        checks._save(path, report)
        self.assertEqual(checks._resume(path, pins), report)
        with self.assertRaisesRegex(ValueError, 'Different baseline'):
            checks._resume(path, dict(topics=[]))
        changed = json.loads(path.read_text())
        changed['complete'] = True
        path.write_text(json.dumps(changed))
        with self.assertRaisesRegex(ValueError, 'Damaged'):
            checks._resume(path, pins)

    def test_fixed_study_uses_seed_key_and_only_current_dismissals_apply(self):
        example = dict(kind='study', entity='fixed', revision=1, source=dict(photos=[dict(key='photo')]),
                       state=dict(ignored={key: dict(revision='saved') for key in ('active', 'stale')}))
        with patch.object(checks.study_findings, 'history', return_value=[example]), \
             patch.object(checks.photo_study, 'current_evidence', return_value=lambda key: dict(
                 revision='saved' if key == 'active' else 'changed')):
            audit, dismissed = checks._audit(json.dumps(example).encode())
        self.assertEqual(dismissed, {'photo': {'active': 'saved'}})
        self.assertEqual(audit['counts']['latest']['after']['dismissals']['changed'], 1)
        self.assertEqual(audit['unresolved'][0]['key'], 'stale')

    def test_interrupted_run_resumes_only_the_remaining_questions(self):
        path = Path(self.enterContext(TemporaryDirectory())) / 'private.json'
        topics = [topic('Sender', id=f'Q{i:02d}') for i in range(1, 96)]
        topics[40]['query'] = 'Hans Müller im Kollektiv mit Horst Rindfleisch'
        caption = row('line', 'Hans Müller und Horst Rindfleisch des Kollektivs „Götz Kilian".')
        group = row('independent', 'Kollektiv Götz Kilian arbeitet im Labor.')
        search = fixture_search({'"Hans Müller"': [caption], '"Kollektiv Götz Kilian"': [group]})
        self.enterContext(patch.object(checks, '_topics', return_value=(
            topics, dict(original_heads=[], original_units=[]))))
        self.enterContext(patch.object(checks, '_scan', return_value=({}, {}, {})))
        self.enterContext(patch.object(checks, '_environment', return_value={}))
        self.enterContext(patch.object(checks.wf_directory, 'snapshot', return_value=({}, {'test': []})))
        self.enterContext(patch('builtins.print'))
        # Simulate interruption just after storing the second topic.
        def interrupt(query, **options):
            if query == 'Sender' and len(json.loads(path.read_text())['traces']) == 2:
                raise InterruptedError
            return search(query, **options)
        self.search.side_effect = interrupt
        with self.assertRaises(InterruptedError):
            checks.verify(None, path, {}, run=True)
        self.assertEqual(list(json.loads(path.read_text())['traces']), ['Q01', 'Q02'])
        self.search.reset_mock()
        self.search.side_effect = search
        checks.verify(None, path, {}, run=True)
        self.assertEqual(sum(call.args[0] == 'Sender' for call in self.search.call_args_list), 92)
        report = json.loads(path.read_text())
        self.assertEqual(len(report['traces']), 95)
        self.assertTrue(report['complete'])
        self.assertFalse(report['scored'])
        self.assertEqual(report['probe'], report['traces']['Q41'])
