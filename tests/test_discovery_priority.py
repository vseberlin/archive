"""Synthetic tests for display priority. No holdings or database access."""
from collections import Counter
from pathlib import Path
import runpy
import unittest

policy = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'tools' / 'workbench-discovery-priority.py'))


def lead(term='place', hint='name or phrase', relation=None):
    return dict(term=term, hint=hint, relation=relation)


class PriorityTests(unittest.TestCase):
    def test_multiple_spans_do_not_inflate_reference_counts(self):
        docs = [dict(leaf='a', text='a a b'), dict(leaf='a', text='a c'), dict(leaf='b', text='b')]
        self.assertEqual(policy['frequencies'](docs, str.split), (2, Counter(a=1, b=2, c=1)))

    def test_strictly_less_than_one_percent(self):
        counts = 200, Counter(rare=1, edge=2)
        why = policy['reasons'](lead(), {'rare', 'edge', 'unseen'}, counts)
        self.assertEqual(why, [('rare', 'rare'), ('rare', 'unseen')])

    def test_relation_and_root_each_qualify(self):
        self.assertEqual(policy['reasons'](lead(relation={'label': 'works in'}), set(), (50, Counter())),
                         [('relation', 'place')])
        self.assertEqual(policy['reasons'](lead('amp', 'technical stem'), set(), (50, Counter())),
                         [('stem', 'amp')])

    def test_no_second_step(self):
        with self.assertRaises(ValueError):
            policy['reasons'](dict(lead(), previous=lead()), {'term'}, (100, Counter()))

    def test_partition_covers_every_offer_and_preserves_relative_rank(self):
        engine = dict(significant=lambda s: set(s.split()), WEAK={'weak'}, tokens=str.split, excerpt=str)
        ranked = [dict(lead=lead(), doc=word) for word in ('weak', 'rare', 'shared', 'rare')]
        groups = policy['partition']('rare weak shared', ranked, (200, Counter(shared=2)), engine)
        self.assertEqual([x['rank'] for x in groups['priority']], [2, 4])
        self.assertEqual([x['rank'] for x in groups['additional']], [1, 3])
        self.assertEqual(policy['partition']('', [], (200,Counter()), engine),
                         dict(priority=[], additional=[]))
