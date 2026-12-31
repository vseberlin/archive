"""Dated building and cost-centre questions against ordinary German wording."""
from django.test import SimpleTestCase

from archive_research.web.research import directory_evidence, question_search as search

COST, BUILDING = 'Kostenstelle 682 1961', 'Gebäude 12 1961'
ISSUE = 'WFS-{}-99-p099'


def found(query, text, issue=None):
    payload = dict(page_key=ISSUE.format(issue)) if issue else {}
    row = dict(unit='wf-sender', kind='passage', payload=payload)
    strong, words = search.question_terms(query, {})
    return [(text[slice(*scope)], text[slice(*match)])
            for scope, match in search.scopes(text, strong, words, row=row)]


class DatedSearchTests(SimpleTestCase):
    def check(self, query, texts, expected, issue=None):
        for text in texts:
            with self.subTest(query=query, text=text, issue=issue):
                self.assertEqual(bool(found(query, text, issue)), expected)

    def test_ordinary_dates_are_accepted(self):
        self.check(COST, (
            '1961 wurde die Kostenstelle 682 gegründet.',
            '1961 wurden in der Kostenstelle 682 Geräte gebaut.',
            'In der Kostenstelle 682 wurde 1961 neu gebaut.',
            'Am 15.05.1961 übernahm die Kostenstelle 682 die Montage.',
            'Die Kostenstelle 682 begann am 15. 5. 1961 mit der Montage.',
            'Die Kostenstelle 682 begann 5/1961.',
            'Im Planjahr 1961 Umzug der Kostenstelle 682.',
            'Kostenstelle 682 (gegr. 1961)',
            'Kostenstelle 682, Stand 1961'), True)
        self.check(BUILDING, (
            'Gebäude 12 wurde im Mai 1961 eröffnet.',
            'Gebäude 12 wurde am 15. Mai 1961 eröffnet.',
            'Am 15. Mai 1961 wurde Gebäude 12 eröffnet.',
            'Gebäude 12 wurde am 15.05.1961 eröffnet.',
            'Gebäude 12 (1961) mit Montagehalle.',
            'Gebäude 12, 1961',
            'Gebäude 12, Okt. 1961',
            'Im Sommer 1961 zog Gebäude 12 um.',
            'Gebäude 12 im I. Quartal 1961 fertiggestellt.',
            'Gebäude 12 wird seit 1961 genutzt.'), True)

    def test_quantities_are_neither_dates_nor_conflicts(self):
        self.check(COST, (
            'Die Kostenstelle 682 produzierte pro Jahr 1961 Geräte.',
            'Die Kostenstelle 682 meldete am Ende 1961 Geräte.',
            'Die Kostenstelle 682 fertigte 1961 neue Geräte.',
            'Die Kostenstelle 682 verbrauchte 1961 kg Draht.',
            'Die Kostenstelle 682 sparte 1961 % ein.',
            'Die Kostenstelle 682 zahlte 1961,50 Mark.',
            'Die Kostenstelle 682 fertigte insgesamt 1961.',
            'Kostenstelle 682, Raum 1961.',
            'kostenstelle 682 fertigte 1961 geräte'), False)
        self.check(BUILDING, (
            'Gebäude 12 fertigte im Mai 1961 insgesamt 1500 Geräte.',
            'Gebäude 12 fertigte im Mai 1961 insgesamt 1960 Geräte.',
            'Gebäude 12 fertigte im Mai 1961 etwa 1900 bis 2000 Geräte.'), True)

    def test_other_and_open_dates_are_rejected(self):
        self.check(COST, (
            'Kostenstelle 682', 'Kostenstelle 682 im Jahr 1972.',
            'Kostenstelle 682 im Jahr 1961 und 1972.', 'Kostenstelle 682 in den Jahren 1960 und 1961.',
            'Kostenstelle 682 von 1959 bis 1961.', 'Kostenstelle 682 im Jahr 1961/62.',
            'Kostenstelle 682 am 15.05.1972, Plan 1961.',
            'Kostenstelle 682. Getrennt im Jahr 1961.', 'Kostenstelle 682.\nIm Jahr 1961 zog die Abteilung um.'), False)

    def test_a_stated_year_outranks_the_issue_year(self):
        history = 'Die Kostenstelle 682 wurde im Jahr 1961 gegründet.'
        self.check(COST, [history], True, 1974)
        self.check('Kostenstelle 682 1974', [history], False, 1974)
        self.check(BUILDING, ['Gebäude 12 wird am 15. Mai 1962 eröffnet.'], False, 1961)
        undated = ['Die Kostenstelle 682 fertigte 1961 Geräte.', 'Die Kostenstelle 682 zog um.']
        self.check(COST, undated, True, 1961)
        self.check(COST, undated, False, 1962)

    def test_printed_labels_and_citation_offsets(self):
        for printed in ('Kostenstelle 682', 'KSt. 682', 'KSt.682', 'KSt: 682', 'Kostenstelle Nr. 682',
                        'KSt.-Nr. 682', 'KSt.\u00a0682', 'Kostenstelle\n682'):
            text = f'Vorher. {printed} wurde am 15. Mai 1961 verlegt. Danach.'
            with self.subTest(printed=printed):
                self.assertEqual(found(COST, text), [(f'{printed} wurde am 15. Mai 1961 verlegt', printed)])
        self.check(BUILDING, ['Geb. 12 – Montagehalle, im Jahr 1961 errichtet.'], True)
        # The number may belong to a neighbouring column.
        self.check(COST, ['Kostenstelle\n682 Geräte im Jahr 1961.', 'Kostenstelle 12\n682 Geräte im Jahr 1961.'], False)

    def test_direct_search_and_directory_share_number_boundaries(self):
        for code, exact in (('0412', True), ('0412-A', False), ('0412–A', False), ('0412 - A', False),
                            ('0412 / 1', False), ('0412/1', False), ('0412 bis 0414', False), ('0412,1', False),
                            ('0412.1', False), ('04120', False), ('0412a', False), ('0412 – Montage', True)):
            text = f'Prüffeld, KSt {code} im Jahr 1965.'
            with self.subTest(code=code):
                self.assertEqual(bool(found('Kostenstelle 0412 1965', text)), exact)
                self.assertEqual([m[1] for m in directory_evidence.CODE.finditer(text)], ['0412'] if exact else
                                 ['04120'] if code == '04120' else [])
        self.check('Kostenstelle 0412 1965', ['KSt 412 im Jahr 1965.'], False)

    def test_question_wording_cannot_drop_the_number_or_year(self):
        wrong = ('Kostenstelle 999 im Jahr 1961.', 'Kostenstelle 682 im Jahr 1975.')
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
                self.check(query, ['KSt. 682 im Mai 1961.'], True)
                self.check(query, wrong, False)
        longer = 'Was machte die Kostenstelle 682 1961 mit Röhren?'
        self.check(longer, ['KSt. 682 im Mai 1961.'], True)
        self.check(longer, wrong, False)
        # Several years form no single constraint, but the number still applies.
        self.check('Kostenstelle 682 von 1961 bis 1963', ['Kostenstelle 999 im Jahr 1961.'], False)
        self.check('Kostenstelle 682-684 1961', ['Kostenstelle 999 im Jahr 1961.'], False)
        self.check('Gebäude 12 und Gebäude 14 1961', ['Gebäude 12 im Jahr 1961.'], False)
        self.check('Gebäude 12 und Gebäude 14 1961', ['Von Gebäude 12 nach Gebäude 14 im Mai 1961.'], True)

    def test_questions_without_a_labelled_number_are_unchanged(self):
        for query in ('EF 89', 'Prüfstand', 'Röhrenfertigung im Jahr 1961', 'Prüfung Zeichnung 4711', 'Gebäude B 1965'):
            with self.subTest(query=query):
                self.assertEqual(search.question_terms(query, {}), search._literal_terms(query, {}))
