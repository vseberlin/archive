"""Freeze and replay the same corpus adapter used by the private offline runner."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from django.test import SimpleTestCase

from benchmarks import baseline_checks as checks
from archive_research.web.research import evidence_search, question_search
from .test_offline_baseline import fixture_search, row, topic


class OfflineInputsTests(SimpleTestCase):
    def setUp(self):
        self.store = Mock()
        self.store.iter_transcriptions.return_value = []
        self.store.iter_page_hits.return_value = []
        self.enterContext(patch.object(checks.caption_review, 'configured_store', return_value=self.store))
        self.original_text_hits = evidence_search.archive_search.text_hits
        self.search = self.enterContext(patch.object(evidence_search.archive_search, 'text_hits'))
        self.lookup = self.enterContext(patch.object(evidence_search.archive_search, 'lookup'))
        self.enterContext(patch.object(evidence_search.archive_search, 'documents',
                                       side_effect=lambda keys: {key: self.lookup(key) for key in keys}))
        self.enterContext(patch.object(evidence_search.workbench_records, 'passage_batch',
                                       side_effect=lambda rows: {r['key']: r for r in rows}))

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
        corpus = evidence_search.Corpus(self.store)
        with patch.object(evidence_search.workbench_records, 'get_passage', return_value=raw):
            self.store.transcription.return_value = dict(current=dict(text='Horst Rindfleisch', revision=3))
            result = question_search.research(topic('Horst Rindfleisch'), corpus, {})
            self.assertEqual([(r['text'], r['correction']) for r in result['direct']], [('Horst Rindfleisch', 3)])
            self.store.transcription.return_value['stale'] = True
            self.assertFalse(question_search.research(topic('Horst Rindfleisch'), corpus, {})['direct'])
        self.store.match.assert_not_called()
        self.store.baseline.assert_not_called()

    def test_dismissed_copy_cross_unit_and_seed_owner_exclusion_before_expansion(self):
        def photo(key):
            return row(key, 'Empfänger', unit='tfa', kind='catalogue.objects',
                       metadata=dict(master_relative_path='master.jpg', master_sha256='a'*64))
        seed = 'tfa:catalogue.objects:seed'
        self.enterContext(patch.object(evidence_search.workbench_records, 'get_photo', side_effect=photo))
        duplicate = row('photo-ocr', 'Empfänger', unit='tfa', object_key='tfa:catalogue.objects:copy')
        original = row('original', 'Empfänger', source=dict(sha256='b'*64, member=1, page=2))
        self.lookup.return_value = original
        copy = row('copy', 'Empfänger', unit='feb', source=dict(sha256='b'*64, page=2, member=3))
        other = row('other', 'Empfänger', unit='feb', source=dict(sha256='b'*64, page=3))
        derived = row('derived', 'Empfänger', kind='extract.regional_comparison', source=dict(path='data'))
        crop_key = 'wf-sender:region:dismissed'
        crop = row(crop_key, '', crop=dict(member_sha256='f'*64))
        get_crop = self.enterContext(patch.object(evidence_search.workbench_records, 'get_crop', return_value=crop))
        crop_copy = row('other-crop', 'Empfänger', crop=dict(member_sha256='f'*64))
        corpus = evidence_search.Corpus(self.store, dismissed={seed: {'original': 'r1', crop_key: 'r1'}})
        self.search.side_effect = fixture_search({'Empfänger': [derived, duplicate, original, copy, crop_copy, other]})
        result = question_search.research(topic('Empfänger', seeds=[seed]), corpus, {})
        self.assertEqual([r['key'] for r in result['direct']], ['other'])
        get_crop.return_value = None
        question_search.research(topic('Empfänger', seeds=[seed]), corpus, {}, replay=result)
        get_crop.return_value = crop
        question_search.research(topic('Empfänger', seeds=[seed]), corpus, {}, replay=result)
        self.assertTrue(question_search.research(topic('Empfänger'), corpus, {})['direct'])

    def test_alternate_index_terms_search_verified_corrections_literally(self):
        raw = row('line', 'Fehlstelle', method='caption')
        self.store.iter_transcriptions.side_effect = lambda term: (
            [dict(passage_key='line')] if term == 'Friedrichshain' else [])
        self.lookup.return_value = raw
        self.search.return_value = []
        self.store.transcription.return_value = dict(current=dict(
            text='Die Modellbahnausstellung in Friedrichshain.', revision=7))
        with patch.object(evidence_search.workbench_records, 'get_passage', return_value=raw):
            result = question_search.research(topic('Modellbahnausstellung in Friedrichshain für Besucher'),
                                              evidence_search.Corpus(self.store), {})
        self.assertEqual([(r['key'], r['correction']) for r in result['direct']], [('line', 7)])

    def test_locator_service_and_unbound_ocr_cannot_seed_or_expand_a_question(self):
        corpus = evidence_search.Corpus(self.store)
        for kind in ('extract.catalogue_paths', 'extract.directory_candidate', 'extract.technical_inspection',
                     'extract.prior_test_prediction', 'extract.ocr'):
            with self.subTest(kind=kind):
                item = row('service', 'Kollektiv Beispiel', kind=kind, source={'path': 'metadata/service.json'})
                self.assertIsNone(corpus.resolve(item))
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
        # The synthetic test uses SQLite. Measure both logical connections
        # on that fixture without opening a production connection.
        connection = checks.connections['default']
        self.enterContext(patch.object(checks, 'connections', {'default': connection, 'workbench': connection}))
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
        self.assertEqual(set(report['profiles']), set(report['traces']))
        for key, trace in report['traces'].items():
            self.assertEqual(len(report['profiles'][key]), len(trace['trace']))
            for timing in report['profiles'][key]:
                self.assertGreaterEqual(timing['seconds'], timing['sql_seconds'])
                self.assertGreaterEqual(timing['sql_seconds'], timing['ranked_seconds'])
                self.assertNotIn('seconds', trace['trace'][0])
        self.assertTrue(report['complete'])
        self.assertFalse(report['scored'])
        self.assertEqual(report['probe'], report['traces']['Q41'])

    def test_comparison_rejects_missing_timings_even_if_traces_match(self):
        ids = [f'Q{i:02}' for i in range(1, 96)]
        report = dict(complete=True, scored=False, pins=dict(topics=[dict(id=k) for k in ids]),
                      profiles={k: [{}] for k in ids}, group_lead=True, probe={},
                      traces={k: dict(trace=[{}], budget=dict(lookups=1)) for k in ids})
        changed = dict(report, profiles={**report['profiles'], 'Q41': []})
        with self.assertRaisesRegex(ValueError, 'Missing lookup measurement'):
            checks.compare(dict(report, checksum=checks._digest(report)),
                           dict(changed, checksum=checks._digest(changed)))

    def test_empty_page_and_replay_return_same_corrected_and_late_evidence(self):
        query = 'Versuch im Werkstattgebäude in Dresden'
        corrected = row('correction', 'Unleserlich', method='caption', page_key='a')
        stale = row('stale', 'Versuch im Werkstattgebäude Dresden', method='caption', page_key='s')
        unrelated = [row('other'+str(i), 'Dresden', page_key=str(i)) for i in range(321)]
        late = row('late', 'Versuch in Dresden im Werkstattgebäude.', page_key='b')
        duplicate = dict(late, key='copy')
        self.store.iter_transcriptions.return_value = [dict(passage_key='correction')]
        self.lookup.return_value = corrected
        self.store.transcription.side_effect = lambda passage: dict(
            current=dict(text='Versuch im Werkstattgebäude in Dresden.', revision=7),
            stale=passage['key'] == 'stale')
        self.enterContext(patch.object(evidence_search.workbench_records, 'get_passage',
                                      side_effect={'correction': corrected, 'stale': stale}.get))
        self.enterContext(patch.object(question_search.wf_directory, 'snapshot', return_value=None))
        # Substitute only the ordered DB rows. Both callers use the real text
        # stream, exclusions, retry expressions, passages, and correction store.
        connection = checks.connections['default']
        self.enterContext(patch.object(checks, 'connections', {'default': connection, 'workbench': connection}))
        timings = []
        def ranked(expression, unit, resources, **options):
            self.assertEqual(unit, 'wf-sender')
            return [stale, *unrelated, late, duplicate]
        with (patch.object(evidence_search.archive_search, 'text_hits', self.original_text_hits),
              patch.object(evidence_search.archive_search, '_ranked_text_rows', side_effect=ranked),
              patch.object(evidence_search.archive_search, '_compound_rows', return_value=[])):
            hits = question_search.related_hits(query, 'wf-sender')
            trace = question_search.research(topic(query), evidence_search.Corpus(self.store, unit='wf-sender'),
                                             {}, alternatives_only=True, hops=0, observe=checks._observe(timings))
        self.assertEqual([r['key'] for r in hits], ['correction', 'late'])
        self.assertEqual([(r['key'], r['revision_hash'], r.get('correction', ''), r['text']) for r in hits],
                         [(e['key'], e['revision'], e['correction'], e['text']) for e in trace['direct']])
        self.assertEqual(len(timings), len(trace['trace']))
        self.assertGreater(trace['trace'][0]['examined'], 320)
        self.assertEqual(trace['additional'], [])

    def test_full_staff_handler_matches_independent_measured_replay(self):
        from types import SimpleNamespace
        from django.test import RequestFactory
        from django.db import DatabaseError
        from django.http import Http404
        from django.core.exceptions import PermissionDenied
        from archive_research.web.ui import archive_view

        query = 'Empfänger'
        seed = 'tfa:catalogue.objects:seed'
        question = dict(id='Q11', query=query, kind='photo', seeds=[seed])
        routes = {query: [row('a', 'Empfänger SRS 461 in der Erprobung.', page_key='A')],
                  '"Empfänger" "SRS 461"': [row('b', 'Empfänger SRS461 mit TT 9.', page_key='B')],
                  '"Empfänger" "TT 9"': [row('c', 'Empfänger TT9 für den Messplatz.', page_key='C')]}
        self.search.side_effect = fixture_search(routes)
        principal = SimpleNamespace(is_authenticated=True, is_staff=True)
        names = {'test': []}
        self.enterContext(patch.object(archive_view, 'shell_context', return_value={'workbench_enabled': True}))
        self.enterContext(patch.object(archive_view, 'transaction'))
        self.enterContext(patch.object(archive_view, 'connections'))
        self.enterContext(patch.object(archive_view.wf_directory, 'snapshot', return_value=({}, names)))
        self.enterContext(patch.object(archive_view.authored.Journal, 'read', return_value=b''))
        self.enterContext(patch.object(evidence_search.workbench_records, 'get_photo', return_value=row(
            seed, '', unit='tfa', kind='catalogue.objects', metadata=dict(master_relative_path='masters/a.jpg'))))
        shared = self.enterContext(patch.object(question_search, 'research', wraps=question_search.research))
        rendered = self.enterContext(patch.object(archive_view, 'render', wraps=archive_view.render))
        connection = checks.connections['default']
        self.enterContext(patch.object(checks, 'connections', {'default': connection, 'workbench': connection}))

        def request(**options):
            params = dict(q=query, scope='full', question_id='Q11', seed=[seed])
            req = RequestFactory().get('/recherche/', {**params, **options})
            req.user = principal
            return archive_view.research(req)

        principal.is_staff = False
        with self.assertRaises(PermissionDenied):
            request()
        principal.is_staff = True
        for invalid in (dict(page='1'), dict(seed=[seed, seed]), dict(hops='1'), dict(q=''),
                        dict(scope=['full', '']), dict(seed=['unknown:catalogue.objects:x'])):
            with self.assertRaises(Http404):
                request(**invalid)
        shared.assert_not_called()
        response = request()
        self.assertEqual(response.status_code, 200)
        context = rendered.call_args.args[2]
        self.assertEqual(shared.call_count, 1)
        self.assertEqual(shared.call_args.args[0], question)
        lookups = [call.args for call in self.search.call_args_list]
        self.search.reset_mock()
        corpus = evidence_search.Corpus(self.store, dismissed=checks._audit(b'')[1])
        replay = checks.measured_question(question, corpus, names, [])
        self.assertEqual(shared.call_count, 2)
        self.assertIsNot(shared.call_args_list[0].args[1], corpus)
        self.assertEqual(lookups, [call.args for call in self.search.call_args_list])
        self.assertEqual(context['full_result'], replay)
        self.assertEqual([x['hop'] for x in replay['additional']], [1, 2])
        self.assertEqual([e['key'] for e in replay['additional'][-1]['path']], ['a', 'b', 'c'])
        html = response.content.decode()
        self.assertIn('name="question_id" value="Q11"', html)
        for item in context['direct'] + context['further']:
            self.assertIn(item['evidence']['text'], html)
            self.assertIn(item['hit']['url'], html)
        self.assertEqual([html.index('item=' + key) for key in 'abc'], sorted(
            html.index('item=' + key) for key in 'abc'))
        for state in ('57014', '08006'):
            error = DatabaseError('test')
            error.__cause__ = Exception()
            error.__cause__.sqlstate = state
            self.search.side_effect = [routes[query], error]
            failed = request()
            self.assertEqual(failed.status_code, 503)
            self.assertNotIn('full_result', rendered.call_args.args[2])
            self.assertEqual('item=a' in failed.content.decode(), state == '57014')
            self.search.side_effect = [routes[query], routes['"Empfänger" "SRS 461"'], error]
            interrupted = request()
            self.assertEqual(interrupted.status_code, 503)
            self.assertEqual('item=b' in interrupted.content.decode(), state == '57014')
            self.assertNotIn('item=c', interrupted.content.decode())
        self.search.side_effect = fixture_search({})
        self.assertEqual(request(q='A ').status_code, 200)
        self.assertEqual(rendered.call_args.args[2]['full_result']['topic']['query'], 'A ')
        self.assertEqual(rendered.call_args.args[2]['full_result']['direct'], [])

    def test_staff_and_replay_share_retry_order_and_stop_at_ten_sources(self):
        query = 'Versuch im Werkstattgebäude in Dresden'
        self.enterContext(patch.object(question_search.wf_directory, 'snapshot', return_value=None))
        first, second = question_search.fallbacks(query, *question_search.question_terms(query, {}))
        rows = [row(str(i), query, page_key=str(i)) for i in range(12)]
        for count in (0, 3, 10):
            with self.subTest(first_batch=count):
                calls = []
                def lookup(expression, unit, **options):
                    self.assertEqual(unit, 'wf-sender')
                    calls.append(expression)
                    return fixture_search({first: rows[:count], second: rows})(expression, **options)
                self.search.side_effect = lookup
                hits = question_search.related_hits(query + '?', 'wf-sender')
                trace = question_search.retry_empty_page(query + '?', 'wf-sender')
                expected = [first] if count == 10 else [first, second]
                self.assertEqual(calls, expected * 2)
                self.assertEqual([step['query'] for step in trace['trace']], expected)
                self.assertEqual([e['key'] for e in trace['direct']], [str(i) for i in range(10)])
                self.assertEqual([hit['key'] for hit in hits], [e['key'] for e in trace['direct']])
                self.assertEqual(trace['budget']['hops'], 0)
                self.assertEqual(trace['topic']['query'], query)

    def test_retry_replay_skips_ineligible_queries_like_staff(self):
        for query in ('Werk Berlin', 'Werk OR Gebäude', 'Werk -Berlin Montage'):
            self.assertIsNone(question_search.retry_empty_page(query, ''))
            self.assertEqual(question_search.related_hits(query, ''), [])
        self.search.assert_not_called()

    def test_corrected_only_terms_can_be_separated_but_quoted_phrase_stays_whole(self):
        raw = row('line', 'Fehlstelle', method='caption')
        self.store.iter_transcriptions.side_effect = lambda term: (
            [dict(passage_key='line')] if term in ('Musterfeld', 'Prüfrolle') else [])
        self.lookup.return_value = raw
        self.search.return_value = []
        self.store.transcription.return_value = dict(current=dict(
            text='Musterfeld prüfte die Prüfrolle.', revision=7))
        corpus = evidence_search.Corpus(self.store)
        trace = question_search.research(topic('Musterfeld Prüfrolle'), corpus, {})
        self.assertEqual([r['key'] for r in trace['direct']], ['line'])
        self.assertFalse(corpus.search('"Musterfeld Prüfrolle"', limit=40, exclude=lambda row: False))

    def test_scattered_correction_terms_keep_index_order_and_fill_missing_sources(self):
        query = 'Musterfeld Prüfrolle'
        first = row('native', query, page_key='one')
        caption = row('caption', query, page_key='one', method='caption')
        missing = row('missing', 'Fehlstelle', page_key='two', method='caption')
        self.store.iter_transcriptions.side_effect = lambda term: (
            [dict(passage_key=k) for k in ('caption', 'missing')] if term in query.split() else [])
        self.lookup.side_effect = {'caption': caption, 'missing': missing}.get
        self.store.transcription.return_value = dict(current=dict(
            text='Musterfeld prüfte die Prüfrolle.', revision=7))
        self.enterContext(patch.object(evidence_search.workbench_records, 'get_passage',
                                      side_effect={'caption': caption, 'missing': missing}.get))
        self.search.side_effect = fixture_search({query: [first, caption]})
        trace = question_search.research(topic(query), evidence_search.Corpus(self.store), {})
        self.assertEqual([(r['key'], r['correction']) for r in trace['direct']],
                         [('native', ''), ('missing', 7)])
        self.assertEqual(trace['trace'][0]['examined'], 3)

    def test_only_eligible_ranked_sources_take_the_last_correction_slot(self):
        query = '"Hans Musterfeld" Prüfrolle OR Werkstatt'
        first = row('native', 'Hans Musterfeld Prüfrolle', page_key='one')
        caption = row('caption', 'Fehlstelle', page_key='one', method='caption')
        matches = {'Hans Musterfeld': ['partial', 'caption'], 'Prüfrolle': ['caption']}
        self.store.iter_transcriptions.side_effect = lambda term: [
            dict(passage_key=k) for k in matches.get(term, [])]
        self.lookup.side_effect = {'caption': caption}.__getitem__
        self.store.transcription.return_value = dict(current=dict(
            text='Hans Musterfeld prüfte die Prüfrolle.', revision=7))
        self.search.side_effect = fixture_search({query: [first]})
        corpus = evidence_search.Corpus(self.store)
        for reject, expected in [(False, 'native'), (True, 'caption')]:
            result = corpus.search(query, limit=1, exclude=lambda r: reject and r['key'] == 'native')
            self.assertEqual([r['key'] for r in result], [expected])
