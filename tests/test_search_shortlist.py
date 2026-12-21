"""Synthetic checks for the shared search shortlist and excerpt policy."""

import math
from unittest import TestCase

from archive_research.web.search_shortlist import BM25, previews, shortlist, tokens


class SearchShortlistTests(TestCase):
    def test_bm25_scoring_and_tokenization(self):
        docs = [
            {'leaf': 'a', 'text': 'Werk Fernmelde-\n wesen'},
            {'leaf': 'a', 'text': 'Werk Werk Werk'},
            {'leaf': 'b', 'text': 'Werk Fernmeldewesen'},
            {'leaf': 'c', 'text': 'anderer Text'},
        ]
        self.assertEqual(tokens(docs[0]['text']), ['werk', 'fernmeldewesen'])
        index = BM25(docs)
        result = index.search('WERK Werk Fernmeldewesen')
        self.assertEqual([idx for idx, _ in result], [0, 2])
        mean = 9 / 4
        expected = sum(math.log(1 + (4 - n + 0.5) / (n + 0.5)) * 2.2 /
                       (1 + 1.2 * (0.25 + 0.75 * 2 / mean)) for n in (3, 2))
        self.assertAlmostEqual(result[0][1], expected)
        self.assertEqual(result[0][1], result[1][1])
        self.assertEqual(index.search('unbekannt'), [])
        self.assertEqual(BM25([]).search('Werk'), [])
        self.assertEqual(BM25([{'leaf': 'd', 'text': ''}]).search('Werk'), [])

    def test_bm25_leaf_limit(self):
        docs = [{'leaf': i // 2, 'text': 'Werk'} for i in range(220)]
        self.assertEqual([idx for idx, _ in BM25(docs).search('Werk')], list(range(0, 200, 2)))

    def test_shortlist_keeps_first_excerpt_and_only_first_three_bm25_hits(self):
        docs = [{'leaf': i} for i in range(15)] + [{'leaf': 2}]
        fused_ids = [0, 1, 15, 2, 3, 4, 5, 6, 7, 8, 9]
        self.assertEqual(shortlist(docs, fused_ids, [2, 11, 12, 13]),
                         [0, 1, 15, 3, 4, 5, 6, 11, 12, 7])
        self.assertEqual(shortlist(docs, [0, 15, 2], []), [0, 15])
        self.assertEqual(shortlist(docs, [], [2, 11, 12, 13]), [2, 11, 12])

    def test_previews_choose_dense_excerpts_and_preserve_second_page_excerpt(self):
        docs = [{'leaf': leaf} for leaf in ('a', 'a', 'a', 'b', 'b', 'c')]
        ranked = [0, 3, 5]
        dense = [0.1, 0.8, 0.8, 0.2, 0.9, 0.4]
        self.assertEqual(previews(docs, ranked, dense), [1, 2, 3])
        self.assertEqual(previews(docs, ranked, dict(enumerate(dense))), [1, 2, 3])
        self.assertEqual(previews(docs, ranked, None), ranked)
        self.assertEqual(previews(docs, ranked, []), ranked)
        self.assertEqual(previews(docs, ranked, {0: 0.1}), ranked)

    def test_previews_use_third_page_if_first_has_one_excerpt(self):
        docs = [{'leaf': leaf} for leaf in ('a', 'b', 'c', 'c')]
        dense = [0.1, 0.2, 0.3, 0.9]
        self.assertEqual(previews(docs, [0, 1, 2], dense), [0, 1, 2])
        self.assertEqual(previews(docs, [3, 1], dense), [3, 2, 1])
        self.assertEqual(previews(docs, [0], dense), [0])
        self.assertEqual(previews(docs, [], dense), [])

    def test_photo_previews_do_not_hide_the_third_page(self):
        docs = [{'leaf': key} for key in ('a', 'a', 'b', 'c')]
        scores = [0.1, 0.9, 0.8, 0.5]
        self.assertEqual(previews(docs, [0, 1, 2, 3], scores, subject="photo"), [0, 2, 3])
        self.assertEqual(previews(docs, [0, 1, 2, 3], scores, subject="newspaper"), [1, 0, 2])
        with self.assertRaises(ValueError):
            previews(docs, [0], scores, subject="unknown")
