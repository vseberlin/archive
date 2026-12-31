"""Approved links to differently worded sources, and review keys that survive unrelated changes."""
import os
import unittest
from unittest.mock import patch

# Unconfigured discovery must not import Django models or bind a database.
if not os.environ.get('ARCHIVE_WORKBENCH_TEST_DATABASE'):
    raise unittest.SkipTest('Requires the isolated PostgreSQL workbench fixture')

from django.test import override_settings

from archive_research.web.ingest.import_graph import _digest, review_token
from archive_research.web.research import evidence_search as es, question_search as qs
from archive_research.web.research.graph_search import GraphSearch
from tests import test_g1_search as search
from tests import test_graph_policy as policy
from tests.test_g1_import import digest

FIRST, SECOND, QUERY, NAMES = search.FIRST, search.SECOND, search.QUERY, search.NAMES


class ApprovedLinkTests(unittest.TestCase):
    setUp = search.SearchTests.setUp
    add = search.SearchTests.add
    reader = search.SearchTests.reader
    apply = search.SearchTests.apply
    resolve = search.SearchTests.resolve
    index = search.SearchTests.index
    pair = search.SearchTests.pair

    def run_search(self, enabled=True, unit=None, **kw):
        with override_settings(ARCHIVE_GRAPH=(lambda _: self.graph) if enabled else None):
            return qs.research(search.topic(), es.Corpus(None, unit=unit), NAMES, **kw)

    def fixture(self):
        """Neither linked source repeats the question. Nothing else can reach them."""
        self.a = self.add('archiv-wf', ('Prüfstand '*7)+FIRST+' im Labor', 'a')
        self.b = self.add('brigadebuecher', 'Besuch beim '+FIRST+' und '+SECOND, 'b')
        self.c = self.add('aeb', 'Montage im '+SECOND, 'c')
        for n in range(18):
            self.add(('archiv-wf', 'aeb', 'brigadebuecher')[n % 3], ('Prüfstand '*3)+'Notiz '+str(n), 'other'+str(n))
        self.index()

    def paths(self, trace):
        return [[e['key'] for e in step['path']] for step in trace['additional']]

    def test_target_need_not_repeat_the_question_on_either_hop(self):
        self.fixture()
        base = self.run_search(False)
        self.assertEqual(base, self.run_search())  # Pending links are never followed.
        ab, bc = self.pair(self.a, self.b), self.pair(self.b, self.c)
        live = self.run_search()
        a, b, c = self.a[2], self.b[2], self.c[2]
        self.assertEqual(live['direct'], base['direct'])
        self.assertEqual(live['trace'][:len(base['trace'])], base['trace'])
        self.assertEqual(self.paths(live), [[a, b], [a, b, c]])
        self.assertEqual({s['scope'] for s in live['additional']}, {'approved_link'})
        self.assertEqual([s['question'] for s in live['additional']], [QUERY]*2)
        self.assertEqual([link['target']['link'] for link in live['additional'][1]['links']], [ab, bc])
        self.assertEqual([s['relation'] for s in live['trace'][len(base['trace']):]], ['approved_link']*2)
        self.assertLessEqual(live['budget']['lookups'], 15)
        self.assertEqual(live, self.run_search(replay=live))
        self.assertFalse(self.run_search(hops=0)['additional'])
        self.assertEqual(self.paths(self.run_search(hops=1)), [[a, b]])
        self.assertFalse(self.run_search(unit='archiv-wf')['additional'])

    def test_every_hop_is_still_checked(self):
        self.fixture()
        self.pair(self.a, self.b)
        bc = self.pair(self.b, self.c)
        base = self.run_search(False)
        for key in (self.a[2], self.b[2]):
            self.denied.add(key)
            self.assertEqual(self.run_search(), base)
            self.denied.clear()
        self.denied.add(self.c[2])
        self.assertEqual(self.paths(self.run_search()), [[self.a[2], self.b[2]]])
        self.denied.clear()
        self.copies.add(frozenset([self.a[2], self.b[2]]))
        self.assertEqual(self.run_search(), base)
        self.copies.clear()
        original = GraphSearch.check

        def withdraw(provider, parent, row):
            if row['key'] == self.c[2]:
                self.allowed.discard(bc)
            return original(provider, parent, row)
        with patch.object(GraphSearch, 'check', withdraw):
            self.assertEqual(self.paths(self.run_search()), [[self.a[2], self.b[2]]])
        self.add('brigadebuecher', 'Besuch beim '+FIRST+' im Dezember', 'b')
        self.apply('brigadebuecher')
        self.assertEqual(self.run_search(), base)

    def test_sources_that_repeat_the_question_keep_priority(self):
        a = self.add('archiv-wf', ('Prüfstand '*7)+FIRST+' im Labor', 'a')
        # The earlier key would win if both were ranked together.
        other = self.add('aeb', 'Besuch beim '+FIRST, 'a-other')
        same = self.add('brigadebuecher', QUERY+' beim '+FIRST, 'z-same')
        for n in range(18):
            self.add(('archiv-wf', 'aeb', 'brigadebuecher')[n % 3], ('Prüfstand '*3)+'Notiz '+str(n), 'other'+str(n))
        self.index()
        self.pair(a, other)
        self.pair(a, same)
        live = self.run_search()
        self.assertEqual(self.paths(live), [[a[2], same[2]], [a[2], other[2]]])
        self.assertEqual([s['scope'] for s in live['additional']], ['question', 'approved_link'])

    def test_unlinked_text_followups_still_need_the_question(self):
        self.add('archiv-wf', ('Prüfstand '*7)+'SRS 461 im Labor', 'a')
        self.add('brigadebuecher', 'Lieferung SRS 461 an das Lager', 'b')
        for n in range(18):
            self.add(('archiv-wf', 'aeb', 'brigadebuecher')[n % 3], ('Prüfstand '*3)+'Notiz '+str(n), 'other'+str(n))
        self.index()
        self.assertFalse(self.run_search()['additional'])


class ReviewKeyTests(unittest.TestCase):
    setUp = policy.PolicyTests.setUp
    add = policy.PolicyTests.add
    reader = policy.PolicyTests.reader
    apply = policy.PolicyTests.apply
    resolve = policy.PolicyTests.resolve
    native = policy.PolicyTests.native
    verify = policy.PolicyTests.verify
    edges = policy.PolicyTests.edges

    def pair(self, **kw):
        self.a = self.add('archiv-wf', QUERY+' am '+FIRST, 'a', **kw)
        self.b = self.add('brigadebuecher', QUERY+' im '+FIRST, 'b')
        self.native(self.a, self.b)

    def renew(self, identity):
        for purpose in (policy.STAFF, policy.ANALYSIS):
            grant = self.policy.grants[identity[0], identity[2], purpose]
            grant.update(reviewer='Second reviewer', evidence_sha256=digest('renewed'))
        self.graph.rebind(self.cur, [identity])

    def earlier(self):
        """The key issued before this change, from both complete stored proofs."""
        self.cur.execute("SELECT proof FROM workbench.graph_fact WHERE record_key=ANY(%s)", [[self.a[2], self.b[2]]])
        proofs = sorted(p for p, in self.cur.fetchall())
        self.assertEqual(len(proofs), 2)
        return _digest(proofs)

    def test_renewed_grant_keeps_the_review(self):
        self.pair()
        token = self.verify(self.a, self.b)
        self.renew(self.b)
        self.assertEqual([e['token'] for e in self.edges(self.a)], [token])
        self.assertEqual([e['token'] for e in self.edges(self.b)], [token])
        self.policy.grants[self.b[0], self.b[2], policy.ANALYSIS]['decision'] = 'denied'
        self.assertFalse(self.edges(self.a))

    def test_changed_source_year_withdraws_the_review(self):
        self.pair(metadata=dict(year=1965))
        self.verify(self.a, self.b)
        self.assertEqual(len(self.edges(self.a)), 1)
        self.committed = True  # The graph exists now, so the import has to maintain it.
        self.a = self.add('archiv-wf', QUERY+' am '+FIRST, 'a', metadata=dict(year=1966))
        self.native(self.a, self.b)
        self.assertFalse(self.edges(self.a))
        self.assertEqual([e['status'] for e in self.graph.neighbours(self.cur, self.a, review=True)], ['pending'])

    def test_metadata_year_stays_out_of_the_proof(self):
        self.pair(metadata=dict(year=1965))
        field = self.graph.current[self.a[2]]
        self.assertEqual(field['metadata_year'], 1965)
        self.assertNotIn('metadata_year', self.policy.permits(field))

    def test_earlier_review_is_honoured_and_can_be_reissued(self):
        self.pair(metadata=dict(year=1965))
        old = self.earlier()
        self.policy.reviews[old] = dict(pair=old, reviewer='Independent synthetic review', decision='same')
        edge, = self.edges(self.a)
        self.assertEqual(edge['earlier_token'], old)
        self.assertNotEqual(edge['token'], old)
        # Reissued first, the judgment outlives the grants it was made under.
        self.policy.reviews[edge['token']] = dict(self.policy.reviews[old], pair=edge['token'])
        self.assertNotIn('earlier_token', self.edges(self.a)[0])
        self.renew(self.b)
        self.assertEqual(len(self.edges(self.a)), 1)
        # Left under its earlier key, it lapses instead of moving silently.
        del self.policy.reviews[edge['token']]
        self.assertFalse(self.edges(self.a))

    def test_a_refusal_under_either_key_blocks_the_pair(self):
        self.pair()
        token = self.verify(self.a, self.b)
        old = self.earlier()
        self.policy.reviews[old] = dict(pair=old, reviewer='Independent synthetic review', decision='different')
        self.assertFalse(self.edges(self.a))
        self.policy.reviews[old]['decision'] = 'same'
        self.assertEqual(len(self.edges(self.a)), 1)
        self.policy.reviews[token]['decision'] = 'different'
        self.assertFalse(self.edges(self.a))

    def test_key_covers_the_evidence_and_nothing_else(self):
        a = dict(unit='x', kind='k', key='one', revision='1', field='search_text', type='Organisation',
                 match='m', label='M', start=0, end=1, text_hash='t', source_sha='s', path='p', page=3)
        b = dict(a, key='two')
        token = review_token(a, b)
        self.assertEqual(token, review_token(b, a))
        for name, value in (('rule_id', 'r'), ('decisions', 'd'), ('site', 'Site1'), ('future', 1), ('year', 1965)):
            self.assertEqual(token, review_token(dict(a, **{name: value}), b), name)
        for name in ('revision', 'correction', 'field', 'start', 'end', 'text_hash', 'source_sha', 'path', 'page', 'locator'):
            self.assertNotEqual(token, review_token(dict(a, **{name: 'changed'}), b), name)
        person, other = dict(a, type='Person', year=1965), dict(b, type='Person', year=1965)
        self.assertNotEqual(review_token(person, other), review_token(dict(person, year=1970), other))
