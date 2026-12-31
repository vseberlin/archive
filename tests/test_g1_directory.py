"""Invented, question-only directory discovery on the disposable staff database."""
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

if not os.environ.get('ARCHIVE_WORKBENCH_TEST_DATABASE'):
    raise unittest.SkipTest('Requires the isolated PostgreSQL workbench fixture')

from django.contrib.auth.models import User
from django.db import transaction
from django.test import RequestFactory, override_settings
from django.urls import resolve, reverse

from archive_research.web.history.workbench_reviews import ReviewStore
from archive_research.web.research import evidence_search as es, question_search as qs
from archive_research.web.ui import archive_view
from archive_research.web.ui.views import PrivateResponseMiddleware
from benchmarks import baseline_checks as checks
from benchmarks import graph_comparison as comparison
from tests import test_g1_search as search
from tests import test_graph_policy as policy

QUERY = 'Gebäude B 1965'
PAGE = 'Prüffeld, KSt 0412. Messplatz M7 erprobt.'


class DirectoryTests(unittest.TestCase):
    committed = True
    setUp = policy.StaffTests.setUp
    add = policy.StaffTests.add
    reader = policy.StaffTests.reader
    apply = policy.StaffTests.apply
    resolve = policy.StaffTests.resolve
    native = policy.StaffTests.native

    def staff_and_replay(self, root, enabled=True, query=QUERY):
        self.conn.close()
        handler = PrivateResponseMiddleware(resolve(reverse('archive_research')).func)
        with override_settings(ARCHIVE_GRAPH=self.policy if enabled else None), \
             patch.object(archive_view.caption_review, 'configured_store', side_effect=lambda: ReviewStore(root)), \
             patch.object(archive_view.wf_directory, 'snapshot', return_value=({}, search.NAMES)), \
             patch.object(archive_view, 'render', wraps=archive_view.render) as rendered:
            params = dict(q=query, scope='full', question_id='Q19')
            request = RequestFactory().get(reverse('archive_research'), params, HTTP_HOST='localhost')
            request.user = User(username='sandbox', is_staff=True)
            start = time.monotonic()
            response = handler(request)
            try:
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response['Cache-Control'], 'no-store')
                actual = comparison.capture_staff(response, rendered.call_args.args[2])['result']
                html = response.content.decode()
            finally:
                response.close()
            staff_ms = (time.monotonic() - start) * 1000
            self.conn.close()
            with transaction.atomic(using=self.alias), self.conn.cursor() as cur:
                cur.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
                cur.execute(qs.FULL_TIMEOUT_SQL)
                start = time.monotonic()
                expected = checks.measured_question(search.topic(query), es.Corpus(ReviewStore(root)), search.NAMES, [])
                print('Directory enabled, hits, staff ms, replay ms', enabled, len(actual['additional']),
                      round(staff_ms, 1), round((time.monotonic()-start)*1000, 1), flush=True)
            self.assertEqual(actual, expected)
            if query == QUERY:
                self.assertFalse(actual['direct'])
            return actual, html

    def directory_row(self, label, dept, kst, year, building, top):
        import json
        from archive_research.research_supplement import _directory

        source = f"units/{policy.UNITS['archiv-wf'].folder}/masters/book{year}.pdf"
        sha = policy.digest(source)
        doc = dict(index=0, pages=8, source=source, sha256=sha, key=str(year))
        entry = dict(building=building, dept=dept, kst=kst, checked=True, year=year,
                     box=[-0.0 if label == 'conflict' else 0, top, .3, .04], leaf=3, page='0/3', sha=sha,
                     raw=f'{dept}, KSt {kst}', unit='', person='', floor='', phone='')

        ordinal = {'R2': 1, 'R1': 2, 'R5': 3, 'conflict': 4, 'fourth': 5}[label]

        class Archive:
            def read(self, name):
                return json.dumps([doc])

            def open(self, name):
                return [json.dumps(entry)] * ordinal

        def result(name, **locator):
            return dict(root='research', path='synthetic.zip', sha256=policy.digest('fixture'),
                        member=name, member_sha256=policy.digest(json.dumps(entry)), **locator)

        row = list(_directory(Archive(), result, {(source, sha)}))[-1]
        key = (row.unit, row.kind, row.key)
        self.data[key] = row
        return key

    def rebuild(self):
        with transaction.atomic(using=self.alias), self.conn.cursor() as self.cur:
            self.native(*self.data)
            for identity, row in self.data.items():
                field = self.graph.current[identity[2]]
                reading = row.payload.get('content')
                context = dict(site='Site1', year=reading['year'] if reading else row.payload['metadata']['year'],
                               decisions=self.policy.permits(field)['decisions'])
                if reading:
                    context['directory'] = dict(field['reading'], checked=True, pages=8)
                self.policy.contexts[policy.field_binding(field)] = context
            self.graph.rebind(self.cur, list(self.data))

    def test_z_staff_and_independent_replay(self):
        self.directory_row('R2', 'Messlabor', '0425', 1965, 'B', .1)
        r1 = self.directory_row('R1', 'Prüffeld', '0412', 1965, 'B', .2)
        self.directory_row('R5', 'Versand', '0412', 1972, 'C', .3)
        page = self.add(comparison.BRIGADE, PAGE, 'diary', metadata=dict(year=1965))
        self.rebuild()
        with tempfile.TemporaryDirectory(dir=Path.cwd()/'scratch') as sd:
            root = Path(sd)
            base, _ = self.staff_and_replay(root, False)
            self.assertFalse(base['additional'])

            def check(supported):
                live, html = self.staff_and_replay(root)
                paths = [[item['key'] for item in step['path']]
                         for step in live['additional'] if step['hop'] == 2]
                self.assertEqual(paths, [[r1[2], page[2]]] if supported else [])
                if supported:
                    self.assertIn('Prüffeld', html)
                    self.assertIn('0412', html)
                    self.assertIn(PAGE, html)
                    self.assertIn('Ort der Tätigkeit ist unbekannt', html)
                    self.assertNotIn('Versand', html)
                else:
                    self.assertNotIn('Messplatz M7', html)

            check(True)
            # The report is listed without a stated year. The checked route still
            # explains it, and each card says where its year comes from.
            query = 'Kostenstelle 0412 1965'
            for enabled in (False, True):
                live, html = self.staff_and_replay(root, enabled, query)
                self.assertEqual([(hit['key'], hit['year']['basis']) for hit in live['direct']], [(page[2], 'undated')])
                self.assertEqual(html.count('<strong>Ohne Jahresangabe</strong>'), 1)
                self.assertEqual([[item['key'] for item in step['path']] for step in live['additional']],
                                 [[r1[2]], [r1[2], page[2]]] if enabled else [])
            self.add(comparison.BRIGADE, PAGE, 'diary', metadata=dict(year=1972))
            self.rebuild()
            check(False)
            self.add(comparison.BRIGADE, PAGE, 'diary', metadata=dict(year=1965))
            self.rebuild()
            check(True)
            for unit, _, key in (r1, page):
                for purpose in (policy.STAFF, policy.ANALYSIS):
                    grant_key = unit, key, purpose
                    saved = self.policy.grants.pop(grant_key)
                    check(False)
                    self.policy.grants[grant_key] = saved
            conflict = self.directory_row('conflict', 'Prüffeld', '0412', 1965, 'D', .2)
            self.rebuild()
            check(False)
            del self.data[conflict]
            self.rebuild()
            check(True)
            original = self.data.pop(r1)
            self.rebuild()
            check(False)
            self.data[r1] = original
            self.rebuild()
            check(True)

            # A complete path outranks the second standalone row. Keep the
            # original scan order among the rows that actually fit.
            extra = self.directory_row('R5', 'Fertigung', '0732', 1965, 'B', .15)
            fourth = self.directory_row('fourth', 'Versand', '0888', 1965, 'B', .4)
            self.rebuild()
            trace, html = self.staff_and_replay(root)
            self.assertEqual([s['hop'] for s in trace['additional']], [1, 1, 2])
            self.assertEqual(trace['additional'][-1]['path'][0]['key'], r1[2])
            self.assertNotIn('Fertigung', html)
            self.assertEqual(sum(s.get('omitted', 0) for s in trace['trace']), 2)
            del self.data[extra]
            del self.data[fourth]
            self.directory_row('conflict', 'Fertigung', '0732', 1965, 'B', .1)
            self.rebuild()
            original_batches = type(self.graph).directory_batches

            def split_batches(graph, *args):
                for batch in original_batches(graph, *args):
                    for fact in batch:
                        yield [fact]

            for batches in (original_batches, split_batches):
                with patch.object(type(self.graph), 'directory_batches', batches):
                    trace, html = self.staff_and_replay(root)
                    self.assertEqual([s['hop'] for s in trace['additional']], [1, 2])
                    self.assertIn('Messplatz M7', html)
                    self.assertNotIn('Messlabor', html)
                    self.assertNotIn('Fertigung', html)


class DirectoryImportTests(unittest.TestCase):
    setUp = policy.PolicyTests.setUp
    add = policy.PolicyTests.add
    apply = policy.PolicyTests.apply
    native = policy.PolicyTests.native
    reader = policy.PolicyTests.reader
    resolve = policy.PolicyTests.resolve

    def test_numeric_question_retries_on_exact_label_and_number(self):
        cost = self.add('archiv-wf', 'KSt. 0412 im Jahr 1965.', 'cost')
        building = self.add('archiv-wf', 'Geb. 12 im Jahr 1961.', 'building')
        other = self.add('archiv-wf', 'Kostenstelle 0412 im Jahr 1972.', 'wrong-year')
        self.add('archiv-wf', 'Kostenstelle 412 im Jahr 1965.', 'lost-zero')
        self.add('archiv-wf', 'Gebäude 12/1 im Jahr 1961.', 'other-building')
        self.add('archiv-wf', 'Kostenstelle 999. Vorrat 0412 im Jahr 1965.', 'split')
        self.apply('archiv-wf')
        for query, expected in (('Kostenstelle 0412 1965', [cost, other]), ('Gebäude 12 1961', [building])):
            for graph in (None, self.policy):
                with self.subTest(query=query, graph=bool(graph)), override_settings(ARCHIVE_GRAPH=graph):
                    trace = qs.research(search.topic(query), es.Corpus(self.store), search.NAMES)
                    self.assertEqual([hit['key'] for hit in trace['direct']], [e[2] for e in expected])
                    self.assertFalse(trace['trace'][0]['accepted'])
                    self.assertEqual(trace['trace'][1]['accepted'], trace['direct'][:1])
                    self.assertEqual(trace['trace'][2]['accepted'], trace['direct'][1:])

    def test_every_form_of_the_question_puts_the_asked_year_first(self):
        texts = dict(text=('1961 wurde die Kostenstelle 682 gegründet', 'In der Kostenstelle 682 wurde 1961 neu gebaut',
                           'Am 15.05.1961 übernahm die KSt.682 die Montage', 'Kostenstelle Nr.682 begann am 15. Mai 1961',
                           'Die Kostenstelle 682 arbeitet seit 1961 hier',
                           'Die KSt. 682 fertigte im Mai 1961 insgesamt 1500 Geräte'),
                     undated=('Die Kostenstelle 682 zog um',), other=('Die Kostenstelle 682 im Jahr 1972',))
        expected = {self.add('archiv-wf', text, f'{basis}-{n}')[2]: basis
                    for basis, group in texts.items() for n, text in enumerate(group)}
        for n, text in enumerate(('Die Kostenstelle 999 im Jahr 1961', 'Jede Kostenstelle plant das Jahr',
                                  'Die Kostenstelle 0682 im Jahr 1961')):
            self.add('archiv-wf', text, f'wrong-{n}')
        self.apply('archiv-wf')
        for query in ('Kostenstelle 682 1961', 'Kostenstelle 682, 1961', 'Kostenstelle 682 im Jahr 1961',
                      'Was geschah in der Kostenstelle 682 im Jahr 1961?'):
            with self.subTest(query=query):
                trace = qs.research(search.topic(query), es.Corpus(self.store), search.NAMES)
                self.assertEqual({hit['key']: hit['year']['basis'] for hit in trace['direct']}, expected)
                self.assertEqual([hit['year']['basis'] for hit in trace['direct']], ['text'] * 6 + ['undated', 'other'])
                self.assertLessEqual(len([s for s in trace['trace'] if not s['hop']]), qs.DIRECT_LOOKUPS)

    def test_full_page_of_dated_results_precedes_better_ranked_other_years(self):
        # The other years rank first in the index and would fill the page.
        for n in range(45):
            self.add('archiv-wf', 'Kostenstelle 682 ' * 5 + f'im Jahr 1972 Blatt {n}', f'other-{n}')
        dated = {self.add('archiv-wf', f'Bericht {n} zur Lage: im Mai 1961 zog die KSt. 682 um', f'dated-{n}')[2]
                 for n in range(3)}
        self.apply('archiv-wf')
        trace = qs.research(search.topic('Kostenstelle 682 1961'), es.Corpus(self.store), search.NAMES)
        self.assertEqual(len(trace['direct']), qs.DIRECT_LIMIT)
        self.assertEqual({hit['key'] for hit in trace['direct'][:3]}, dated)
        self.assertEqual({hit['year']['basis'] for hit in trace['direct'][3:]}, {'other'})

    def test_builds_and_controls(self):
        source = self.add('archiv-wf', 'Prüffeld, KSt 0412', 'R1')
        target = self.add(comparison.BRIGADE, PAGE, 'diary')
        self.add('aeb', 'Messlabor, KSt 0412. Unrelated.', 'different')
        stale = self.add('aeb', PAGE, 'later')
        elsewhere = self.add('aeb', PAGE, 'another')
        self.add('aeb', 'KSt 0412 ohne Abteilung', 'bare')
        self.add('aeb', 'Prüffeld, KSt 412. Falsch.', 'short')
        self.add('aeb', 'Prüffeld, KSt 0412-A. Anderes.', 'variant')
        self.add('aeb', 'Prüffeld, KSt 0412–A. Anderes.', 'dash')
        for n, code in enumerate(('0412 - A', '0412 / 1', '0412 bis 0414', '0412,1')):
            self.add('aeb', f'Prüffeld, KSt {code}. Anderes.', f'boundary-{n}')
        self.add('aeb', 'Anderes Prüffeld, KSt 0412. Anderes.', 'suffix')
        # A complete page of ineligible neighbours must not hide a later hit.
        for n in range(129):
            self.add('aeb', 'Anderes Labor, KSt 0412', f'wrong-{n}')
        keys = list(self.data)
        for unit in comparison.UNITS14:
            self.add(unit, 'Unrelated ' + unit, 'unrelated')
        with transaction.atomic(using=self.alias):
            self.native(*keys)
            for identity in keys:
                field = self.graph.current[identity[2]]
                context = dict(site='Site2' if identity == elsewhere else 'Site1',
                               year=1972 if identity == stale else 1965,
                               decisions=self.policy.permits(field)['decisions'])
                if identity == source:
                    context['directory'] = dict(building='B', dept='Prüffeld', kst='0412',
                        checked=True, year=1965, box=[.1,.2,.3,.04], leaf=3, pages=8,
                        sha=field['source_sha'], raw=field['text'])
                self.policy.contexts[policy.field_binding(field)] = context
            transaction.set_rollback(True, using=self.alias)

        def replay(query=QUERY, unit=None, hops=2):
            with override_settings(ARCHIVE_GRAPH=self.policy):
                return qs.research(search.topic(query), es.Corpus(self.store, unit=unit), search.NAMES, hops=hops)

        def paths(trace):
            return [[e['key'] for e in step['path']] for step in trace['additional'] if step['hop'] == 2]

        with transaction.atomic(using=self.alias):
            self.assertTrue(self.apply(*comparison.UNITS14)['graph']['initial'])
            full = replay()
            self.assertEqual(paths(full), [[source[2], target[2]]])
            self.assertEqual(paths(replay('Kostenstelle 0412 1965')), paths(full))
            self.assertEqual(paths(replay('Was geschah im Gebäude B 1965?')), paths(full))
            self.assertFalse(paths(replay('Gebäude B 1965 oder Gebäude C 1972?')))
            self.assertFalse(replay(hops=0)['additional'])
            self.assertFalse(paths(replay(unit=source[0])))
            self.assertFalse(paths(replay(unit=target[0])))
            self.assertFalse(paths(replay('Gebäude B 1972')))
            with override_settings(ARCHIVE_GRAPH=None):
                empty = qs.research(search.topic('Gebäude Z 1965'), es.Corpus(self.store), search.NAMES)
            self.assertEqual(empty, replay('Gebäude Z 1965'))
            with patch.object(self.policy, 'copied', return_value=True):
                self.assertFalse(paths(replay()))
            for u, _, key in (source, target):
                for purpose in (policy.STAFF, policy.ANALYSIS):
                    decision = self.policy.grants.pop((u, key, purpose))
                    self.assertFalse(paths(replay()))
                    self.policy.grants[u, key, purpose] = decision
            self.policy.held.add(target[2])
            self.assertFalse(paths(replay()))
            self.policy.held.clear()
            def revoke(row, evidence):
                if row['key'] == target[2]:
                    self.policy.held.add(source[2])
            with override_settings(ARCHIVE_GRAPH=self.policy), self.assertRaisesRegex(ValueError, 'observation changed'):
                qs.research(search.topic(QUERY), es.Corpus(self.store), search.NAMES, on_evidence=revoke)
            self.policy.held.clear()
            transaction.set_rollback(True, using=self.alias)
        self.assertTrue(self.apply(*(u for u in comparison.UNITS14 if u != comparison.BRIGADE))['graph']['initial'])
        self.assertFalse(paths(replay()))
        self.apply(comparison.BRIGADE)
        self.assertEqual(full, replay())
        self.assertEqual(self.apply(comparison.BRIGADE)['graph']['written'], 0)
        self.assertEqual(full, replay())
