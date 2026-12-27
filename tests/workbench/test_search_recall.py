"""Recall and adjacency regressions for the archive-wide text search."""
from unittest.mock import patch

from django.test import SimpleTestCase

from archive_research.web.search import archive_search, text_evidence
from archive_research.web.research import photo_suggestions


class SearchRecallTests(SimpleTestCase):
    def test_long_word_prefix_hits_share_first_page_and_preserve_pagination(self):
        exact = [dict(unit='wf-sender', kind='passage', key=f'exact{i}',
                      text='Pumpgestell', payload={}) for i in range(5)]
        compound = dict(unit='wf-sender', kind='passage', key='WFS-1974-30-p004',
                        text='Die Pumpgestellnummern je Schicht', payload={})

        def query_rows(alias, sql, params, **options):
            if "to_tsquery('german', value)" in sql and params[0].endswith(' & !Pumpgestell'):
                self.assertIn('search_vector @@ q', sql)
                self.assertIn('ts_rank_cd(search_vector,q,32)', sql)
                self.assertNotIn('to_tsvector(', sql)
                self.assertIn("search_text ~* pattern", sql)
                self.assertEqual(params[1:4], [r'\mPumpgestell[[:alpha:]]+', 'wf-sender', 'wf-sender'])
                return [compound]
            if "ILIKE" in sql:
                return []
            return exact

        with patch.object(archive_search.search, '_rows', side_effect=query_rows):
            first = archive_search.text_hits('Pumpgestell', 'wf-sender', limit=3)
            later = archive_search.text_hits('Pumpgestell', 'wf-sender', limit=10)
        self.assertEqual([row['key'] for row in first], ['exact0', 'exact1', compound['key']])
        self.assertEqual([row['key'] for row in first], [row['key'] for row in later[:3]])
        self.assertEqual(len({row['key'] for row in later}), 6)
        self.assertEqual(text_evidence.spans(compound['text'], 'Pumpgestell'), [(4, 15)])

    def test_all_spelling_variants_share_the_same_adjacency_checks(self):
        clauses = text_evidence.code_queries('"G 944" "TAM 2"')
        self.assertEqual(clauses, text_evidence.code_queries('G944 TAM2'))
        term, regex = clauses[0]
        self.assertEqual(term, 'G 944 TAM 2 OR G 944 TAM2 OR G944 TAM 2 OR G944 TAM2')
        self.assertEqual(regex, r'^(?=.*\mG[[:space:]]*944\M)(?=.*\mTAM[[:space:]]*2\M)')
        text = 'G944 und TAM 2, AG944 und TAM23, G und 944, TAM und dann 2'
        self.assertEqual([text[a:b] for a, b in text_evidence.spans(text, '"G 944" "TAM 2"')], ['G944', 'TAM 2'])

    def test_mixed_and_or_clauses_each_have_their_own_checks(self):
        clauses = text_evidence.code_queries('Pumpgestell "G 944" OR "TAM 2" OR Kolben')
        self.assertEqual([term for term, _ in clauses], ['Pumpgestell G 944 OR Pumpgestell G944',
                                                        'TAM 2 OR TAM2', 'Kolben'])
        self.assertEqual(clauses[-1][1], '')
        self.assertIn(r'\mG[[:space:]]*944\M', clauses[0][1])
        self.assertIn(r'\mTAM[[:space:]]*2\M', clauses[1][1])
        with patch.object(archive_search.search, '_rows', return_value=[]) as rows:
            archive_search.text_hits('Pumpgestell "G 944" OR TAM2 OR Kolben')
        sql, params = rows.call_args.args[1:]
        self.assertIn('GROUP BY unit, kind, record_key', sql)
        self.assertEqual(params[:6], [value for clause in clauses for value in clause])

    def test_code_variants_share_index_catalogue_and_suggestion_patterns(self):
        for spaced, compact in [('TT 9', 'TT9'), ('SRS 461', 'SRS461'), ('Z 573 S', 'Z573S')]:
            with self.subTest(spaced=spaced):
                clauses = text_evidence.code_queries(spaced)
                self.assertEqual(clauses, text_evidence.code_queries(compact))
                self.assertEqual(clauses, text_evidence.code_queries(f'"{spaced}"'))
                self.assertEqual(text_evidence.catalogue_pattern(spaced), clauses[0][1])
                query, pattern, forms = photo_suggestions._forms(spaced, 'Kennung im Text')
                self.assertEqual(clauses, text_evidence.code_queries(query))
                self.assertIn(compact, forms)
                self.assertTrue(pattern.fullmatch(compact))
                self.assertTrue(pattern.fullmatch(spaced))
                self.assertEqual(photo_suggestions._identity(spaced), photo_suggestions._identity(compact))
        self.assertEqual(text_evidence.code_queries('G 944 Z 573 S'),
                         text_evidence.code_queries('"G944" "Z573S"'))
        _, pattern, _ = photo_suggestions._forms('Z 573 S', 'Kennung im Text')
        self.assertFalse(pattern.search('Z 573 C mit Anschluss S'))
        self.assertNotEqual(photo_suggestions._identity('Z 573 S'), photo_suggestions._identity('Z 573 C'))
        self.assertTrue(photo_suggestions._focused_match('SRS461 und Z573S', pattern, 'SRS 461'))
        with patch.object(archive_search.search, '_rows', return_value=[]) as rows:
            archive_search.text_hits('Z 573 S')
        _, params = rows.call_args.args[1:]
        self.assertEqual(params[:2], list(text_evidence.code_queries('Z573S')[0]))

    def test_organisation_year_query_keeps_unquoted_words_independent(self):
        for query in ('WF 1949', 'wf 1949'):
            self.assertEqual(text_evidence.code_queries(query), [])
            self.assertEqual(text_evidence.terms(query), (query, ''))
            self.assertEqual(text_evidence.catalogue_pattern(query),
                             r'^(?=.*\m' + query.split()[0] + r'\M)(?=.*\m1949\M)')
        for query in ('WF1949', '"WF 1949"'):
            self.assertIn(r'\mWF[[:space:]]*1949\M', text_evidence.code_queries(query)[0][1])
            self.assertFalse(text_evidence.spans('WF im April 1949', query))

    def test_inventory_spellings_share_full_text_and_exact_lookup(self):
        from archive_research.web.search.inventory import inventory_pattern
        variants = ('TFA 495878', 'TFA495878', 'TFA-495878')
        for query in variants:
            self.assertEqual(archive_search._terms(query), archive_search._terms(variants[0]))
            with patch.object(archive_search.search, '_rows', return_value=[]) as rows:
                archive_search.text_hits(query)
            exact, = [c.args[2] for c in rows.call_args_list if 'FROM distinct_hits hit' in c.args[1]]
            self.assertEqual(exact[:4], ['', '', 'TFA-495878', 'TFA-495878'])
            self.assertEqual(exact[4], '^' + inventory_pattern(query, postgres=True) + '$')
            self.assertEqual(rows.call_args_list[-1].args[2], ['', '', '%TFA-495878%', 'TFA-495878'])
        text = 'TFA495878, TFA 495878, TFA-495878-01, TFA-495878-010, TFA-495878'
        self.assertEqual([text[a:b] for a,b in text_evidence.spans(text, variants[0])],
                         ['TFA495878', 'TFA 495878', 'TFA-495878'])
        self.assertEqual([text[a:b] for a,b in text_evidence.spans(text, 'TFA 495878-01')],
                         ['TFA-495878-01'])
        self.assertTrue(inventory_pattern('12 34 567'))
        self.assertFalse(inventory_pattern('TFA 1963'))

    def test_other_websearch_syntax_remains_available(self):
        for query in ('Pumpgestell OR Kolben', 'TFA-7328944', 'G944 -TAM2', '"Haupttechnologie Werk"'):
            self.assertEqual(text_evidence.code_queries(query), [])
