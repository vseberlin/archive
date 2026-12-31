from copy import deepcopy
import json
from pathlib import Path
from unittest import TestCase, SkipTest, main
from unittest.mock import patch

if __name__ == '__main__':
    # Only the standalone test process owns its Django settings.
    import django
    from django.conf import settings
    settings.configure(INSTALLED_APPS=['django.contrib.auth', 'django.contrib.contenttypes',
                                       'archive_research.web.apps.ResearchWebConfig'])
    django.setup()



class GraphComparisonTests(TestCase):
    def test_number_abbreviation_preserves_the_identifier_in_scope(self):
        search = self.comparison.search
        text = 'Vorher. Zeichnung Nr. 4711. Andere Quelle.'
        for word in ('Zeichnung', '4711'):
            (scope, match), = search.scopes(text, [word], [])
            self.assertEqual(text[slice(*scope)], 'Zeichnung Nr. 4711')
            self.assertEqual(text[slice(*match)], word)
        self.assertTrue(list(search.scopes(text, ['4711'], [], 'Zeichnung')))
        self.assertFalse(list(search.scopes('Zeichnung Nr. Ende.', ['Ende'], [], 'Zeichnung')))

    def numeric_search(self, query, rows, *, first=False, resolve=None):
        search = self.comparison.search
        calls = []

        def candidates(expression, *, limit, exclude):
            calls.append(expression)
            if not first and expression == query:
                return []
            return [row for row in rows if not exclude(row)][:limit]

        topic = dict(id='numeric', query=query, kind='text', seeds=[])
        result = search.run_topic(topic, search=candidates, identity=lambda row: row['key'],
                                  hops=0, resolve=resolve)
        self.assertEqual(result['topic'], topic)
        self.assertTrue(all(step['anchor'] == query for step in result['trace']))
        return calls, result['direct']

    @staticmethod
    def passage(text, key='a', page=None):
        payload = dict(metadata={'year': 1961})
        if page:
            payload['page_key'] = page
        return dict(unit='wf-sender', kind='passage', key=key, revision_hash='a' * 64,
                    payload=payload, text=text)

    def test_numeric_directory_retry_keeps_identifier_and_year(self):
        for label, alias, number, year in (('Kostenstelle', 'KSt.', '0412', '1965'),
                                          ('KSt.', 'Kostenstelle', '682', '1961'),
                                          ('Gebäude', 'Geb.', '12', '1961')):
            query = f'{label} {number} {year}'
            with self.subTest(query=query):
                bad = [f'{label} unbekannt', f'{label} 987 im Jahr {year}',
                       f'{label} {number} im Jahr 1984', f'{label} {number}',
                       f'{alias} {number}8 im Jahr {year}', f'{label} {number}/1 im Jahr {year}',
                       f'{label} {number}a im Jahr {year}', f'{label} {number} im Jahr {year}/62',
                       f'{label} {number} im Jahr {year} und 1972',
                       f'{label} {number} bis 999 im Jahr {year}',
                       f'{label} {number} im Jahr {year}‑62',
                       f'{label} {number} fertigte {year} Geräte',
                       f'{label} {number} gewährte Rabatt ab {year} Stück',
                       f'{label} {number}, Inventar Nr. {year}',
                       f'{label} {number}. Getrennt im Jahr {year}.']
                text = f'Vorher. {alias} {number} im Jahr {year}. Danach.'
                calls, hits = self.numeric_search(query, [self.passage(t, str(i)) for i, t in enumerate(bad)]
                                                 + [self.passage(text)])
                self.assertGreater(len(calls), 1)
                self.assertTrue(all(number in c for c in calls))
                # The number always decides. The year only orders the pages that have it.
                self.assertEqual({h['key'] for h in hits}, {'a', '2', '3', '7', '8', '10', '11', '12', '13', '14'})
                self.assertEqual([h['year']['basis'] for h in hits], ['text'] * 7 + ['undated'] * 2 + ['other'])
                self.assertEqual(hits[-1]['key'], '2')
                hit, = [h for h in hits if h['key'] == 'a']
                self.assertEqual(hit['match'], f'{alias} {number}')
                self.assertEqual(text[slice(*hit['scope_span'])], f'{alias} {number} im Jahr {year}')

    def test_numeric_first_pass_checks_current_passage(self):
        q = 'Was geschah in der Kostenstelle 682 1961?'
        rows = [self.passage('Kostenstelle 987. Im Jahr 1961 wurden 682 Geräte geprüft.', 'wrong'),
                self.passage('Kostenstelle 682 im Jahr 1961.', 'changed'),
                self.passage('Kostenstelle 682, Durchwahl 4711, im Jahr 1961.', 'ok'),
                self.passage('Kostenstelle 682 wurde im Mai 1961 eröffnet.', 'month')]

        def resolve(row):
            if row['key'] == 'changed':
                return dict(row, text='Kostenstelle 682 im Jahr 1969.', correction='r1')
            return row

        _, hits = self.numeric_search(q, rows, first=True, resolve=resolve)
        self.assertEqual([(h['key'], h['year']['basis']) for h in hits],
                         [('ok', 'text'), ('month', 'text'), ('changed', 'other')])
        _, exact = self.numeric_search('Kostenstelle 682 1961', [self.passage('Kostenstelle 682 1961.')],
                                       first=True)
        self.assertEqual(len(exact), 1)
        # The number itself never counts as the year.
        for text in ('Kostenstelle 1961', 'KSt. 1961, KSt. 1961'):
            hit, = self.numeric_search('Kostenstelle 1961 1961', [self.passage(text)], first=True)[1]
            self.assertEqual(hit['year']['basis'], 'undated')

    def test_numeric_issue_date_and_quick_retry(self):
        search = self.comparison.search
        query = 'Kostenstelle 534 1974'
        rows = [self.passage('Kostenstelle 534', 'missing'),
                self.passage('Kostenstelle 534', 'wrong', 'WFS-1975-99-p099'),
                self.passage('Kostenstelle 534 im Jahr 1975', 'conflict', 'WFS-1974-99-p099'),
                self.passage('Kostenstelle 534', 'ok', 'WFS-1974-99-p099')]
        _, hits = self.numeric_search(query, rows)
        self.assertEqual([(h['key'], h['year']['basis']) for h in hits],
                         [('ok', 'issue'), ('missing', 'undated'), ('wrong', 'other'), ('conflict', 'other')])
        with patch.object(search.wf_directory, 'snapshot', return_value=({}, {})):
            self.assertIsNone(search.retry_empty_page(query, ''))
        long_form = 'Was geschah in der Kostenstelle 534 1974'
        with patch.object(search.wf_directory, 'snapshot', return_value=({}, {})), \
             patch.object(search.caption_review, 'configured_store', return_value=None), \
             patch.object(search.evidence_search.Corpus, 'question_candidates', return_value=[]):
            retry = search.retry_empty_page(long_form + '?', '')
            self.assertEqual(retry['topic']['query'], long_form)
            self.assertEqual(retry['budget']['hops'], 0)
            self.assertTrue(retry['trace'])
            self.assertTrue(all('534' in step['query'] for step in retry['trace']))
        self.assertEqual(search.question_terms('EF 89', {}), (['EF 89'], []))
        self.assertEqual(search.fallbacks('Kostenstelle 682', [], ['Kostenstelle']), [])

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        try:
            from django.apps import apps
        except ModuleNotFoundError as exc:
            if exc.name != 'django':
                raise
            raise SkipTest('Requires the web dependencies') from exc
        if not apps.ready:
            raise SkipTest('Run python -m tests.test_graph_comparison in a standalone process')
        from benchmarks import graph_comparison
        cls.comparison = graph_comparison

    def setUp(self):
        self.units = self.comparison.UNITS14
        self.limits = self.comparison.LIMITS
        self.history = dict(created_from_scratch=True, initial=sorted(set(self.units) - {self.comparison.BRIGADE}), imported=['brigadebuecher'],
                            rebuilt=False, repeated_extraction=[], repeat_records=0,
                            repeat_links=0, repeat_reviews=0, rollback_verified=True)
        self.runs = [self.report(mode) for mode in ('G0', 'full', 'incremental')]

        self.frozen = json.dumps(self.runs[0]).encode()
        self.enterContext(patch.object(self.comparison, 'FROZEN', self.comparison.baseline._sha(self.frozen)))

    def compare(self, *runs):
        return self.comparison.compare(*runs, frozen_replay=self.frozen)

    def report(self, mode):
        history = dict(created_from_scratch=True) if mode == 'full' else {}
        run = self.comparison.pinned_inputs(mode, mode, self.units, graph=self.comparison.OFF if mode == 'G0' else 'a' * 64,
                                       policy='b' * 64, projection='e' * 64,
                                       budget=self.limits, **(self.history if mode == 'incremental' else history))
        topics = [dict(id=f'Q{i:02d}', query=str(i), seeds=[]) for i in range(1, 96)]
        pins = dict(panel={'cases': 98}, journals={}, comparison=run, topics=topics, code_sha256='c' * 64,
                    environment=dict(database=mode, units={u: dict(imported=mode, rows=1) for u in self.units}))
        traces = {t['id']: dict(topic=t, direct=[dict(key='a', score=1), dict(key='b', score=2)],
                                additional=[], trace=[{}], budget=dict(self.limits, lookups=1)) for t in topics}
        return self.seal(dict(pins=pins, traces=traces, profiles={k: [{}] for k in traces},
                              complete=True, scored=False, probe=traces['Q41'], group_lead=True))

    def seal(self, report):
        report.pop('checksum', None)
        report['staff'] = {key: dict(status=200, complete=True, response='a' * 64, result=deepcopy(row))
                           for key, row in report['traces'].items()}
        report['checksum'] = self.comparison.baseline._digest(report)
        return report

    def test_comparison(self):
        self.assertEqual(self.compare(*self.runs), dict(identical_g1=95, unreviewed_deltas={},
                         changed_imports={'G0':[],'full':[],'incremental':[]}))

    def test_delta(self):
        for run in self.runs[1:]:
            run['traces']['Q01']['direct'] = [dict(key='b', score=3), dict(key='c', score=1)]
            self.seal(run)
        delta = self.compare(*self.runs)['unreviewed_deltas']['Q01']
        self.assertEqual((delta['added'], delta['lost'], delta['changed']), (['c'], ['a'], ['b']))

    def test_first_difference(self):
        run = self.runs[-1]
        for key in ('Q04', 'Q02'):
            run['traces'][key]['additional'].append(dict(path=[dict(key='x', span=[1, 2])]))
        self.seal(run)
        with self.assertRaisesRegex(ValueError, 'Q02 in additional'):
            self.compare(*self.runs)

    def test_resume(self):
        pins = self.runs[1]['pins']
        with patch.object(self.comparison.baseline, '_resume', return_value={'traces': {}}) as saved:
            for field in ('graph', 'policy', 'projection'):
                for value in (None, '', 'd' * 64):
                    live = deepcopy(pins)
                    live['comparison'][field] = value
                    with self.assertRaises(ValueError):
                        self.comparison.resume(Path('synthetic'), pins, lambda: live, frozen_replay=self.frozen)
            saved.assert_not_called()
            self.assertEqual(self.comparison.resume(Path('synthetic'), pins, lambda: pins, frozen_replay=self.frozen)['staff'], {})

    def test_invalid_history(self):
        for key, value in (('created_from_scratch', False), ('repeat_records', 1), ('repeat_links', 1),
                           ('repeat_reviews', 1), ('rollback_verified', False), ('rebuilt', True), ('repeated_extraction', ['unit1']), ('initial', self.units)):
            with self.assertRaises(ValueError):
                self.comparison.pinned_inputs('incremental', 'I', self.units, graph='a' * 64, policy='b' * 64, projection='e' * 64,
                                         budget=self.limits, **dict(self.history, **{key: value}))

    def test_wrong_inputs(self):
        for field, value in (('projection', 'd' * 64), ('policy', 'e' * 64), ('graph', 'f' * 64), ('build', 'full'),
                             ('budget', dict(self.limits, hops=3))):
            run = deepcopy(self.runs[2])
            run['pins']['comparison'][field] = value
            with self.assertRaises(ValueError):
                self.compare(*self.runs[:2], self.seal(run))

    def test_staff_drift(self):
        run = self.runs[0]
        run['staff']['Q03']['result']['direct'].reverse()
        run.pop('checksum')
        run['checksum'] = self.comparison.baseline._digest(run)
        with self.assertRaisesRegex(ValueError, 'staff/replay mismatch at Q03'):
            self.compare(*self.runs)

    def test_fake_panel(self):
        with self.assertRaisesRegex(ValueError, 'panel units'):
            self.comparison.pinned_inputs('G0', 'control', ['brigadebuecher'] + [f'unit{i}' for i in range(13)],
                                     graph=self.comparison.OFF, policy='b' * 64, projection='e' * 64, budget=self.limits)
        for field, value in (('topics', []), ('panel', {}), ('journals', {'extra': 1})):
            runs = deepcopy(self.runs)
            for run in runs:
                run['pins'][field] = value
                self.seal(run)
            with self.assertRaisesRegex(ValueError, 'Different frozen'):
                self.compare(*runs)

    def test_frozen_identity(self):
        with self.assertRaisesRegex(ValueError, 'Wrong frozen'):
            self.comparison.compare(*self.runs, frozen_replay=self.frozen + b' ')
        self.runs[0]['traces']['Q01']['direct'].reverse()
        self.seal(self.runs[0])
        with self.assertRaisesRegex(ValueError, 'Frozen G0 drift'):
            self.compare(*self.runs)

    def test_capture(self):
        proof = dict(key='A', score=1, text='Text')
        result = dict(direct=[proof], additional=[])
        context = dict(full_result=result, direct=[dict(evidence=proof, hit=dict(url='/A'))], further=[])
        response = dict({'Cache-Control': 'no-store'})
        class Response(dict):
            status_code = 200
            content = b'Recherche abgeschlossen<section><article class="rs-hit"><h3><a href="/A">Text</a></h3></article></section>'
        page = Response(response)
        capture = self.comparison.capture_staff(page, context)
        proof['score'] = 2
        self.assertEqual(capture['result']['direct'][0]['score'], 1)
        for flag in ('offline', 'warnings', 'cancelled', 'directory_unavailable', 'history_unavailable'):
            with self.assertRaises(ValueError):
                self.comparison.capture_staff(page, dict(context, **{flag: True}))
        page.content = b'Recherche unterbrochen'
        with self.assertRaisesRegex(ValueError, 'Incomplete staff rendering'):
            self.comparison.capture_staff(page, context)

    def test_citations_belong_to_their_own_card(self):
        def proof(key, **extra):
            return dict(key=key, score=1, text=key, **extra)

        first = proof('A')
        row = proof('B', observation=dict(building='12', dept='F & E', kst='77'), citation=dict(year=1960))
        report = proof('C', citation=dict(year=1961, proof=True))
        linked = proof('D')
        steps = [dict(path=path, scope=scope, hop=len(path)) for path, scope in (
            ([row], 'directory_context'), ([row, report], 'directory_context'),
            ([first, report, linked], 'approved_link'))]
        hits = {p['key']: dict(url='/' + p['key']) for p in (first, row, report, linked)}
        context = dict(full_result=dict(direct=[first], additional=steps),
                       direct=[dict(evidence=first, hit=hits['A'])],
                       further=[dict(evidence=s['path'][-1], hit=hits[s['path'][-1]['key']],
                                     parents=[hits[p['key']] for p in s['path'][:-1]]) for s in steps])

        class Response(dict):
            status_code = 200

        page = Response({'Cache-Control': 'no-store'})
        fields = '<p>Geprüfter Verzeichniseintrag 1960 · Gebäude 12 · F &amp; E · KSt 77</p>'
        warning = '<p>Hinweis aus einem Bericht von 1961. Der Ort der Tätigkeit ist unbekannt.</p>'
        notice = ('<small>Über eine geprüfte Verknüpfung gefunden. '
                  'Die Textstelle muss die Suchbegriffe nicht enthalten.</small>')
        parent = '<a href="/B">B</a>'
        pair = '<a href="/A">A</a><a href="/C">C</a>'
        body = 'Recherche abgeschlossen' + ''.join(
            f'<section>{prefix}<article class="rs-hit"><h3><a href="/{key}">{key}</a></h3></article></section>'
            for key, prefix in zip('ABCD', ['', fields, warning + parent, pair + notice]))
        page.content = body.encode()
        self.comparison.capture_staff(page, context)
        for fragment in (fields, warning, notice, parent, pair):
            with self.subTest(fragment=fragment), self.assertRaises(ValueError):
                page.content = body.replace(fragment, '').replace('<section>', '<section>' + fragment, 1).encode()
                self.comparison.capture_staff(page, context)
        with self.assertRaisesRegex(ValueError, 'rendered parents'):
            page.content = body.replace(pair, '<a href="/C">C</a><a href="/A">A</a>').encode()
            self.comparison.capture_staff(page, context)

    def test_incomplete_staff(self):
        run = self.runs[0]
        for capture in (run['traces']['Q03'], dict(run['staff']['Q03'], complete=False)):
            run['staff']['Q03'] = capture
            run.pop('checksum')
            run['checksum'] = self.comparison.baseline._digest(run)
            with self.assertRaisesRegex(ValueError, 'staff/replay mismatch at Q03'):
                self.compare(*self.runs)

    def test_import_clocks_are_reported_but_holdings_still_pinned(self):
        incremental=self.runs[2]
        incremental['pins']['panel']['changed_imports']=['brigadebuecher']
        self.seal(incremental)
        self.assertEqual(self.compare(*self.runs)['changed_imports']['incremental'],['brigadebuecher'])
        incremental['pins']['comparison']['projection']='1'*64
        self.seal(incremental)
        with self.assertRaisesRegex(ValueError,'Comparison inputs differ'):
            self.compare(*self.runs)

    def test_current_registry_cannot_replace_frozen_collection(self):
        new=sorted(self.units[:-1]+['new-other'])
        self.assertNotEqual(self.units,new)
        with patch.object(self.comparison,'UNITS14',new):
            pins=self.runs[0]['pins']
            pins['comparison']['units']=new
            pins['environment']['units']={u:{} for u in new}
            with self.assertRaisesRegex(ValueError,'Unit scope differs'):
                self.comparison.resume(Path('synthetic'),pins,lambda:pins,frozen_replay=self.frozen)


if __name__ == '__main__':
    main()
