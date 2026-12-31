"""Building and cost-centre questions: the number decides, the year labels and orders."""
from unittest.mock import patch

from django.test import SimpleTestCase

from archive_research.web.research import directory_evidence, question_search as search

COST, BUILDING = 'Kostenstelle 682 1961', 'Gebäude 12 1961'
ISSUE = 'WFS-{}-99-p099'


def record(text, issue=None, key='a'):
    payload = dict(page_key=ISSUE.format(issue)) if issue else {}
    return dict(unit='wf-sender', kind='passage', key=key, revision_hash='a' * 64, payload=payload, text=text)


def ask(query, *rows, **kw):
    """Every row matches the index. Screening and ordering do the rest."""
    def candidates(expression, *, limit, exclude):
        return [row for row in rows if not exclude(row)][:limit]
    return search.run_topic(dict(id='dated', query=query, kind='text', seeds=[]), search=candidates,
                            identity=lambda row: row['key'], **dict(dict(hops=0), **kw))


class DatedSearchTests(SimpleTestCase):
    def check(self, query, texts, basis, issue=None):
        for text in texts:
            with self.subTest(query=query, text=text, issue=issue):
                direct = ask(query, record(text, issue))['direct']
                self.assertEqual([hit['year']['basis'] for hit in direct], [basis] if basis else [])

    def test_ordinary_dates(self):
        self.check(COST, (
            '1961 wurde die Kostenstelle 682 gegründet.', 'In der Kostenstelle 682 wurde 1961 neu gebaut.',
            'Am 15.05.1961 übernahm die Kostenstelle 682 die Montage.', 'Die Kostenstelle 682 begann 5/1961.',
            'Kostenstelle 682, Stand 1961', 'Kostenstelle 682 von 1959 bis 1961.',
            'kostenstelle 682 wurde 1961 gegründet'), 'text')
        self.check(BUILDING, (
            'Gebäude 12 wurde am 15. Mai 1961 eröffnet.', 'Gebäude 12 wurde am 15. 5. 1961 eröffnet.',
            'Gebäude 12 (1961) mit Montagehalle.', 'Gebäude 12, Okt. 1961', 'Im Sommer 1961 zog Gebäude 12 um.',
            'Gebäude 12 fertigte im Mai 1961 insgesamt 1500 Geräte.'), 'text')

    def test_other_years_and_undated_pages_stay_visible_and_labelled(self):
        self.check(COST, ('Kostenstelle 682 im Jahr 1972.', 'Kostenstelle 682 am 15.05.1972.'), 'other')
        self.check(COST, ('Kostenstelle 682 zog um.', 'Kostenstelle 682 fertigte 1500 Geräte.',
                          'Kostenstelle 682 zahlte 1961,50 Mark.', 'Kostenstelle 682. Getrennt im Jahr 1961.'), 'undated')
        # A known limit of this simple rule: a quantity can look like the asked year.
        self.check(COST, ('Die Kostenstelle 682 fertigte pro Jahr 1961 Geräte.',), 'text')

    def test_the_text_outranks_the_issue(self):
        history = ['Die Kostenstelle 682 wurde im Jahr 1961 gegründet.']
        self.check(COST, history, 'text', 1974)
        self.check('Kostenstelle 682 1974', history, 'other', 1974)
        self.check(BUILDING, ['Gebäude 12 wird am 15. Mai 1962 eröffnet.'], 'other', 1961)
        self.check(COST, ['Vor zehn Jahren begann die Kostenstelle 682.'], 'issue', 1961)
        self.check(COST, ['Die Kostenstelle 682 zog um.'], 'other', 1962)

    def test_order_limit_and_best_passage(self):
        rows = [record('Kostenstelle 682 im Jahr 1972.', key=f'other-{n}') for n in range(12)]
        rows += [record('Kostenstelle 682 zog um.', key='undated'), record('Kostenstelle 682 zog um.', 1961, 'issue'),
                 record('Kostenstelle 682 im Jahr 1972. Dagegen zog die KSt. 682 im Mai 1961 um.', key='text')]
        result = ask(COST, *rows)
        self.assertEqual([hit['key'] for hit in result['direct'][:4]], ['text', 'issue', 'undated', 'other-0'])
        self.assertEqual(len(result['direct']), search.DIRECT_LIMIT)
        self.assertLessEqual(len(result['trace']), search.DIRECT_LOOKUPS)
        self.assertIn('Mai 1961', result['direct'][0]['text'])
        self.assertEqual([search.year_note(hit) for hit in result['direct'][:4]],
                         ['Jahr 1961 im Text', 'Jahr 1961 nur aus der Ausgabe', 'Ohne Jahresangabe', 'Anderes Jahr als 1961'])

    def test_only_pages_dated_as_asked_start_a_follow_up(self):
        start = 'Kostenstelle 682 prüfte im Mai {} die SRS 461.'
        target = record('Die Kostenstelle 682 lieferte 1961 die SRS 461.', key='target')

        def run(year):
            def candidates(expression, *, limit, exclude):
                rows = [target] if 'SRS' in expression else [record(start.format(year), key='start')]
                return [row for row in rows if not exclude(row)][:limit]
            return search.run_topic(dict(id='dated', query=COST, kind='text', seeds=[]), search=candidates,
                                    identity=lambda row: row['key'], hops=1)
        self.assertEqual([step['path'][-1]['key'] for step in run(1961)['additional']], ['target'])
        other = run(1972)
        self.assertEqual([hit['key'] for hit in other['direct']], ['start'])
        self.assertFalse(other['additional'])
        target['text'] = 'Die Kostenstelle 682 lieferte 1972 die SRS 461.'
        self.assertFalse(run(1961)['additional'])

    def test_printed_labels_and_citation_offsets(self):
        for printed in ('Kostenstelle 682', 'KSt. 682', 'KSt.682', 'KSt: 682', 'Kostenstelle Nr. 682',
                        'KSt.-Nr. 682', 'KSt.\u00a0682', 'Kostenstelle\n682'):
            text = f'Vorher. {printed} wurde am 15. Mai 1961 verlegt. Danach.'
            with self.subTest(printed=printed):
                hit, = ask(COST, record(text))['direct']
                self.assertEqual(text[slice(*hit['scope_span'])], f'{printed} wurde am 15. Mai 1961 verlegt')
                self.assertEqual(text[slice(*hit['match_span'])], printed)
        self.check(BUILDING, ['Geb. 12 – Montagehalle, im Jahr 1961 errichtet.'], 'text')
        # The number may belong to a neighbouring column.
        self.check(COST, ['Kostenstelle\n682 Geräte im Jahr 1961.', 'Kostenstelle 12\n682 Geräte im Jahr 1961.'], None)

    def test_direct_search_and_directory_share_number_boundaries(self):
        for code, exact in (('0412', True), ('0412-A', False), ('0412–A', False), ('0412 - A', False),
                            ('0412 / 1', False), ('0412/1', False), ('0412 bis 0414', False), ('0412,1', False),
                            ('0412.1', False), ('04120', False), ('0412a', False), ('0412 – Montage', True)):
            text = f'Prüffeld, KSt {code} im Jahr 1965.'
            with self.subTest(code=code):
                self.assertEqual(bool(ask('Kostenstelle 0412 1965', record(text))['direct']), exact)
                self.assertEqual([m[1] for m in directory_evidence.CODE.finditer(text)], ['0412'] if exact else
                                 ['04120'] if code == '04120' else [])
        self.check('Kostenstelle 0412 1965', ['KSt 412 im Jahr 1965.'], None)

    def test_question_wording_cannot_drop_the_number_or_year(self):
        for query in ('Kostenstelle 682 1961', 'Kostenstelle 682, 1961', 'Kostenstelle 682,1961',
                      'Kostenstelle 682 (1961)', 'Kostenstelle 682 im Jahr 1961', 'Kostenstelle 682 in 1961',
                      'KSt.682 1961', 'KST 682 1961', 'Kostenstelle Nr. 682 1961',
                      'Was geschah in der Kostenstelle 682 im Jahr 1961?'):
            with self.subTest(query=query):
                self.assertEqual(directory_evidence.question(query), ('kst', '682', 1961))
                strong, words = search.question_terms(query, {})
                self.assertEqual((strong, words), (['Kostenstelle 682 1961'], []))
                retry, = search.fallbacks(query, strong, words)
                self.assertTrue(all('682' in part for part in retry.split(' OR ')))
        wrong = record('Kostenstelle 999 im Jahr 1961.')
        for query in ('Kostenstelle 682 (1961)', 'Was machte die Kostenstelle 682 1961 mit Röhren?',
                      'Kostenstelle 682 von 1961 bis 1963', 'Kostenstelle 682-684 1961', 'Kostenstelle 682'):
            with self.subTest(query=query):
                self.assertFalse(ask(query, wrong)['direct'])
        both = 'Gebäude 12 und Gebäude 14 1961'
        self.check(both, ['Gebäude 12 im Jahr 1961.'], None)
        self.check(both, ['Von Gebäude 12 nach Gebäude 14 im Mai 1961.'], 'text')

    def test_questions_without_a_labelled_number_and_year_are_unchanged(self):
        for query in ('EF 89', 'Prüfstand', 'Röhrenfertigung im Jahr 1961', 'Prüfung Zeichnung 4711', 'Gebäude B 1965'):
            with self.subTest(query=query):
                self.assertEqual(search.question_terms(query, {}), search._literal_terms(query, {}))
        for query, text in (('EF 89', 'Die EF 89 von 1955.'), ('Kostenstelle 682', 'Die Kostenstelle 682 im Jahr 1972.')):
            result = ask(query, record(text))
            self.assertNotIn('year', result['direct'][0])
            self.assertTrue(all('dated' not in step for step in result['trace']))

    def test_quick_retry_carries_the_label(self):
        query = 'Was geschah in der Kostenstelle 682 1961'
        found = record('Die KSt. 682 zog um.', 1961)
        with patch.object(search.wf_directory, 'snapshot', return_value=({}, {})), \
             patch.object(search.caption_review, 'configured_store', return_value=None), \
             patch.object(search.evidence_search.Corpus, 'question_candidates',
                          lambda self, expression, *, limit, exclude: [r for r in [found] if not exclude(r)][:limit]), \
             patch.object(search.evidence_search.Corpus, 'resolve', lambda self, row: row), \
             patch.object(search.evidence_search, 'located', lambda row: row), \
             patch.object(search.evidence_search.Corpus, 'identity', lambda self, row: row['key']), \
             patch.object(search.archive_search, 'describe', lambda row, match, focus: dict(key=row['key'])):
            self.assertEqual(search.related_hits(query, ''), [dict(key='a', year_note='Jahr 1961 nur aus der Ausgabe')])
