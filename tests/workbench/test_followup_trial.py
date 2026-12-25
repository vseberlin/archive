"""Synthetic graph and graph-free proposals, using the same ranked fixtures."""
from pathlib import Path
from tempfile import TemporaryDirectory

from django.test import SimpleTestCase

from experiments import followup_trial as trial, trial_graph
from .test_offline_baseline import fixture_search, row, topic


class CompoundTrialTests(SimpleTestCase):
    def setUp(self):
        self.topic = topic('Brigade 5. September Abteilung Pumpe im Musterwerk')
        text = 'Brigade 5. September arbeitet an der Muster¬ pumpe.'
        self.lookup = fixture_search({
            self.topic['query']: [row('parent', text)],
            '"Musterpumpe"': [row('child', 'Die Brigade 5. September baut die Musterpumpe.')],
        })
        self.base = trial.search.run_topic(self.topic, search=self.lookup)
        self.parent = self.base['direct'][0]
        self.mention = dict(revision=self.parent['revision'], label='Brigade 5. September',
                            span=(0, 20), field='search_text')

    def test_graph_free_control_and_screened_anchor_reach_same_source(self):
        original = trial.search._leads
        for mentions in (None, {'parent': [self.mention]}):
            plan = trial.proposals(self.topic, self.base['direct'], {}, mentions=mentions)
            with trial.proposed_leads(plan):
                result = trial.search.run_topic(self.topic, search=self.lookup)
            self.assertIs(trial.search._leads, original)
            self.assertEqual(trial.additions(self.base, result), ['child'])
            a, b = result['additional'][0]['lead']['span']
            self.assertEqual(self.parent['text'][a:b], 'Muster¬ pumpe')
            with self.assertRaises(ValueError):
                trial.additions(result, self.base)

    def test_empty_stale_outside_or_wrong_field_does_not_trigger_graph_lookup(self):
        for changes in (dict(revision='other'), dict(span=(1, 21)), dict(field='title'), dict(label='Other')):
            mentions = {'parent': [dict(self.mention, **changes)]}
            self.assertEqual(trial.proposals(self.topic, [self.parent], {}, mentions=mentions), {})
        self.assertEqual(trial.proposals(self.topic, [self.parent], {}, mentions={}), {})
        self.assertEqual(trial.proposals(self.topic, [self.parent], {}, repair=False), {})

    def test_repair_cannot_cross_a_line_or_overlap_the_anchor(self):
        for text, span in [('Muster¬\npumpe', (0, 0)), ('Muster¬ pumpe', (0, 6))]:
            self.assertEqual(list(trial.variants(text, span, ['Pumpe'], repair=True)), [])


class GraphOutputTests(SimpleTestCase):
    def test_existing_or_concurrent_output_is_preserved(self):
        with TemporaryDirectory() as root:
            directory = Path(root) / 'graph'
            directory.mkdir(mode=0o700)
            output = directory / 'nodes.jsonl'
            trial_graph._save(output, ['original'])
            with self.assertRaises(FileExistsError):
                trial_graph.run(Path(root), {})
            with self.assertRaises(FileExistsError):
                trial_graph._save(output, ['replacement'])
            self.assertEqual(list(directory.iterdir()), [output])
            self.assertEqual(output.read_text(), 'original\n')
