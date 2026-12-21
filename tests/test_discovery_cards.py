"""Synthetic offline review binding and scoring checks."""

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import runpy
import unittest


CARDS = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'tools' / 'workbench-discovery-cards.py'))


def fixture():
    source = {'title': 'OCR <clip>', 'key': 'item/1', 'revision': 'r1',
              'url': 'http://127.0.0.1:8785/source/?k=1&n=2',
              'text': 'Earlier & later <word>.', 'quote': '& later'}
    return {'id': 'opaque-old', 'question': 'Was?', 'answer': 'Bisher <Text>',
            'baseline': [source], 'left': {'text': 'Mehr & neu', 'evidence': [source]},
            'right': None}


def assignment(arm, alias, label, new=False):
    return {'arm': arm, 'alias': alias, 'label': label, 'new': new,
            'proposal_id': None if alias is None else 'proposal-' + alias}


class DiscoveryCardsTests(unittest.TestCase):
    def setUp(self):
        card = fixture()
        card['right'] = deepcopy(card['left'])
        card['right']['text'] = 'Zweite Ergänzung'
        empty_side = fixture()
        empty_side['id'] = 'second-old'
        self.cards = [card, empty_side]
        self.mapping = {'seed': 'sampling-seed', 'cards': {
            card['id']: {'topic': 'private-topic-one', 'group': 'ties',
                         'left': assignment('ordinary', 'P2', 'K'),
                         'right': assignment('discovery', 'P8', 'N', True)},
            empty_side['id']: {'topic': 'private-topic-two', 'group': 'ordinary',
                               'left': assignment('ordinary', 'P1', '?'),
                               'right': assignment('discovery', None, '?')},
        }}
        self.html, self.key = CARDS['render_bound'](self.cards, self.mapping, 'run-one')
        # Exercise the actual JSON round-trip, both for the private key and the
        # publicly downloadable decisions.
        self.key = json.loads(json.dumps(self.key))
        self.first, self.second = self.key['cards']

    def export(self, *answers):
        return json.loads(json.dumps({'version': 2, 'binding': self.key['binding'], 'answers': answers}))

    def score(self, *answers):
        return CARDS['score_bound'](self.key, self.export(*answers))

    def test_legacy_html_is_byte_identical(self):
        expected = {
            'empty': '4cd8f28b488ee20408e803b2f8c90c92e6f0c8a8e5a542f1f9627ece8ecf8a42',
            'one': '3be12c8f70e8843f8efcb0d23140c6fdb0ce0e4c3dc80f6b879f437e78dab432',
        }
        for name, cards in [('empty', []), ('one', [fixture()])]:
            self.assertEqual(sha256(CARDS['render'](cards).encode()).hexdigest(), expected[name])

    def test_bound_html_preserves_anonymity_and_independent_choices(self):
        for secret in ('private-topic-one', 'private-topic-two', 'ordinary', 'discovery',
                       'proposal-P2', 'opaque-old', 'second-old', 'run-one', 'sampling-seed'):
            self.assertNotIn(secret, self.html)
        for token in (self.first, self.second):
            self.assertIn(f'data-id="{token}"', self.html)
        self.assertIn(f'data-binding="{self.key["binding"]}"', self.html)
        self.assertIn('<mark>&amp; later</mark>', self.html)
        self.assertEqual(self.html.count('class="save-choice"'), 2)
        self.assertEqual(self.html.count('data-side="left"'), 12)
        self.assertEqual(self.html.count('data-side="right"'), 6)
        self.assertIn('name="fact-0-left"', self.html)
        self.assertIn('name="choice-0"', self.html)
        self.assertIn('value="skip"', self.html)
        self.assertIn('value="unsure"', self.html)
        self.assertIn('class="clear"', self.html)
        self.assertIn('binding: document.querySelector', self.html)
        self.assertIn("fact.dataset.side", self.html)

    def test_save_corroboration_separately_from_factual_agreement(self):
        result = self.score({'id': self.first, 'decision': 'left', 'facts': {'left': 'K', 'right': 'C'}})
        self.assertEqual(result['counts']['ordinary_saved'], 1)
        self.assertEqual(result['counts']['discovery_rejected'], 1)
        self.assertEqual(result['counts']['agreements'], 1)
        self.assertEqual(result['counts']['disagreements'], 1)
        self.assertEqual(result['factual']['ordinary'], {'agreements': 1, 'disagreements': 0})
        self.assertEqual(result['factual']['discovery'], {'agreements': 0, 'disagreements': 1})
        self.assertEqual(result['unreviewed'], 1)

    def test_omitted_or_uncertain_fact_does_not_count_as_disagreement(self):
        result = self.score({'id': self.first, 'decision': 'both', 'facts': {'right': '?'}},
                            {'id': self.second, 'facts': {'left': 'N'}})
        self.assertEqual(result['counts']['ordinary_saved'], 1)
        self.assertEqual(result['counts']['discovery_saved'], 1)
        self.assertEqual(result['counts']['agreements'], 0)
        self.assertEqual(result['counts']['disagreements'], 0)
        self.assertEqual(result['unreviewed'], 0)

    def test_factual_review_without_save_decision_and_explicit_skip(self):
        result = self.score({'id': self.first, 'facts': {'left': 'D', 'right': 'N'}},
                            {'id': self.second, 'decision': 'skip'})
        self.assertEqual(result['counts']['agreements'], 1)
        self.assertEqual(result['counts']['disagreements'], 1)
        self.assertEqual(result['counts']['skipped'], 1)
        self.assertTrue(all(result['counts'][arm + suffix] == 0
                            for arm in ('ordinary', 'discovery') for suffix in ('_saved', '_rejected')))
        result = self.score({'id': self.first, 'decision': 'unsure'})
        self.assertEqual(result['counts']['unsure'], 1)
        self.assertEqual(result['counts']['disagreements'], 0)

    def test_refuses_cross_run_and_changed_card_content(self):
        export = self.export({'id': self.first, 'decision': 'both'})
        _, later = CARDS['render_bound'](self.cards, self.mapping, 'run-two')
        with self.assertRaises(ValueError):
            CARDS['score_bound'](later, export)
        changed = deepcopy(self.cards)
        changed[0]['left']['evidence'][0]['revision'] = 'r2'
        _, version = CARDS['render_bound'](changed, self.mapping, 'run-one')
        with self.assertRaises(ValueError):
            CARDS['score_bound'](version, export)
        self.assertNotEqual(self.first, next(iter(version['cards'])))
        # Mixing a single card token with the matching packet binding also fails.
        with self.assertRaises(ValueError):
            self.score({'id': next(iter(later['cards'])), 'decision': 'both'})

    def test_refuses_swapped_sides_and_rehashed_tampered_key(self):
        export = self.export({'id': self.first, 'decision': 'left'})
        swapped = deepcopy(self.mapping)
        sides = swapped['cards']['opaque-old']
        sides['left'], sides['right'] = sides['right'], sides['left']
        _, swapped_key = CARDS['render_bound'](self.cards, swapped, 'run-one')
        with self.assertRaises(ValueError):
            CARDS['score_bound'](swapped_key, export)
        edited = deepcopy(self.key)
        sides = edited['cards'][self.first]
        sides['left'], sides['right'] = sides['right'], sides['left']
        with self.assertRaises(ValueError):
            CARDS['score_bound'](edited, export)
        # Even if the packet digest is recalculated, the old card tokens no
        # longer bind to the edited content or method assignments.
        edited.pop('binding')
        edited['binding'] = CARDS['_digest'](edited)
        export['binding'] = edited['binding']
        with self.assertRaises(ValueError):
            CARDS['score_bound'](edited, export)

    def test_refuses_invalid_or_old_exports(self):
        for answers in ([{'id': self.first}], [{'decision': 'left'}],
                        [{'id': self.first, 'decision': 'invalid'}],
                        [{'id': self.first, 'decision': 'left'}, {'id': self.first, 'decision': 'right'}],
                        [{'id': self.second, 'decision': 'both'}],
                        [{'id': self.second, 'facts': {'right': 'N'}}],
                        [{'id': self.first, 'facts': {'center': 'N'}}],
                        [{'id': self.first, 'facts': {'left': 'invalid'}}]):
            with self.subTest(answers=answers), self.assertRaises(ValueError):
                self.score(*answers)
        old = {'answers': [{'id': 'opaque-old', 'decision': 'left'}]}
        with self.assertRaises(ValueError):
            CARDS['score_bound'](self.key, old)
        with self.assertRaises(ValueError):
            CARDS['score_bound'](self.mapping, self.export())
        missing_binding = self.export()
        del missing_binding['binding']
        with self.assertRaises(ValueError):
            CARDS['score_bound'](self.key, missing_binding)
        self.assertEqual(self.score()['unreviewed'], 2)

    def test_refuses_mapping_omission(self):
        del self.mapping['cards']['second-old']
        with self.assertRaises(ValueError):
            CARDS['render_bound'](self.cards, self.mapping, 'run-one')


if __name__ == '__main__':
    unittest.main()
