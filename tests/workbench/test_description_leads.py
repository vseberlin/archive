"""Description clues stay local to the cited revision and separate from findings."""
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.template.loader import render_to_string
from django.test import SimpleTestCase, override_settings

from archive_research import unit_config
from archive_research.web.research import description_leads as dl
from archive_research.web.ui import archive_view as research


def photo(text, revision='a' * 64):
    return dict(unit='tfa', kind='catalogue.objects', key='test-photo', text=text, revision_hash=revision,
                payload={'metadata': dict(description=text, title='Another record', date_text='1970')})


@override_settings(PROJECT={}, MACHINE={})
class DescriptionTests(SimpleTestCase):
    def test_order_unit_and_requester_have_distinct_roles(self):
        text = ('Sender G836.Die Fotobestellung kam aus der Abt. EV1, Maschinen und Anlagen. '
                'Besteller: Wolf, Abteilung: TT.')
        panel = dl.panel(photo(text))
        leads = {l['role']: l for l in panel['leads']}
        self.assertEqual(leads['Textanfang']['phrase'], 'Sender G836')
        self.assertEqual(leads['Besteller']['phrase'], 'Wolf')
        self.assertEqual(leads['Abteilung']['phrase'], 'TT')
        self.assertEqual(parse_qs(urlsplit(leads['Fotobestellung']['url']).query), {'q': ['"Abt. EV1"']})
        self.assertFalse(research.evidence_prompt(dict(description=panel)))

    def test_order_keeps_unit_qualifier_and_stops_before_other_organisations(self):
        for wording, expected in [
                ('der Abt. Prüffeld/ Epitaxie-Planar-Diode', 'Abt. Prüffeld/ Epitaxie-Planar-Diode'),
                ('dem Bereich Haupttechnologie', 'Bereich Haupttechnologie'),
                ('der Abt. Forschung im Werkteil Süd', 'Abt. Forschung'),
                ('der Abt. Labor 3 im Bereich Technik', 'Abt. Labor 3')]:
            text = 'Die Fotobestellung kam aus ' + wording + '.'
            self.assertEqual(list(dl.candidates(text, {})), [('Fotobestellung', expected)])

    def test_finding_aid_uses_the_complete_literal_label_once(self):
        for sentence in ['im Findbuch mit "Kontrollpult G 1" bezeichnet',
                         "im Findbuch lediglich 'Kontrollpult G 1' bezeichnet",
                         'im Findbuch als „Kontrollpult G 1“ bezeichnet',
                         'im Findbuch bezeichnet als „Kontrollpult G 1“']:
            panel = dl.panel(photo('Technische Sachaufnahme; ' + sentence + '.'))
            item, = [l for l in panel['leads'] if l['phrase'] == 'Kontrollpult G 1']
            self.assertEqual(item['role'], 'Findbuch')
            self.assertEqual(parse_qs(urlsplit(item['url']).query), {'q': ['"Kontrollpult G 1"']})
        row = photo('Technische Sachaufnahme; im Findbuch bezeichnet als „Impulsmodulation“.')
        item, = dl.panel(row)['leads']
        self.assertEqual(item['role'], 'Findbuch')
        self.assertEqual(parse_qs(urlsplit(item['url']).query), {'q': ['Impulsmodulation']})

    def test_both_clues_survive_together_and_follow_current_description(self):
        text = ('Messplatz, im Findbuch mit "Messplatz Versuchsmuster" bezeichnet. '
                'Die Fotobestellung kam aus der Abt. EV2.')
        panel = dl.panel(photo(text))
        self.assertEqual([l['role'] for l in panel['leads']], ['Textanfang', 'Fotobestellung', 'Findbuch'])
        updated = dl.panel(photo('Messplatz.', 'c' * 64))
        self.assertNotIn('Versuchsmuster', str(updated))
        self.assertNotIn('EV2', str(updated))

    def test_ambiguous_malformed_or_generic_clues_stay_in_source(self):
        for text in ['Die Fotobestellung kam aus der Abt. unbekannt.',
                     'Die Fotobestellung kam vermutlich aus der Abt. EV2.',
                     'Die Fotobestellung kam aus der Abt. k.A.',
                     'Bild, im Findbuch mit "RS" bezeichnet.',
                     'Bild, nicht im Findbuch mit "Kamera links" bezeichnet.',
                     'Bild, im Findbuch mit "1234 5678" bezeichnet.',
                     'Bild, im Findbuch mit "Kamera links" nicht bezeichnet.',
                     'Bild, im Findbuch mit „Kamera links" bezeichnet.',
                     'Bild, im Findbuch bezeichnet als „Kamera? links“.',
                     'Bild, im Findbuch bezeichnet als „Kurven“.']:
            panel = dl.panel(photo(text))
            self.assertEqual(text, panel['text'])
            self.assertFalse({'Fotobestellung', 'Findbuch'} & {l['role'] for l in panel['leads']}, text)

    def test_exact_type_serial_commission_photographer_and_subject_are_distinct(self):
        text = ('Kamera FSTK 1, Fabr.- Nr E3, links. Besteller: Wolf, Abteilung: EGTD. '
                'Fotograf: Braun. Abgebildet: Frau Meyer. Foto, 4. Dezember 1958.')
        panel = dl.panel(photo(text))
        first = panel['leads'][0]
        self.assertEqual(parse_qs(urlsplit(first['url']).query), dict(q=['"FSTK 1"']))
        roles = {r['role']: r['phrase'] for r in panel['leads']}
        self.assertEqual(roles['Fabr.- Nr'], 'E3')
        self.assertEqual(roles['Abteilung'], 'EGTD')
        self.assertEqual(roles['Besteller'], 'Wolf')
        self.assertEqual(roles['Fotograf'], 'Braun')
        self.assertEqual(roles['Abgebildet'], 'Frau Meyer')
        self.assertEqual(roles['Fotodatierung laut Text'], '4. Dezember 1958')
        self.assertEqual(list(dl.candidates('Besteller: Dr. Wolf.', {})), [('Besteller', 'Wolf')])
        self.assertTrue(all(v in text for v in roles.values()))
        self.assertFalse(research.evidence_prompt(dict(description=panel)))

    def test_background_dates_negation_and_unlabelled_people_are_not_fields(self):
        text = ('Auf dem Tisch liegt die Zeitung „Der Trafo“ vom 7. Juli 1965. '
                'Regal K 21, Jahr 1971. Besteller: nicht Wolf. Abteilung: k.A. '
                'Bestellung vom 4. April 1960. Abzug vom 8. Mai 1961. Aufnahmedatum unbekannt.')
        self.assertEqual(list(dl.candidates(text, {})), [('Zeitung erwähnt', 'Der Trafo')])
        self.assertNotIn('Zeitung erwähnt', dict(dl.candidates('Der Trafo ist eingeschaltet. Eine Zeitung liegt daneben.', {})))
        self.assertFalse(list(dl.candidates('Vermutlich FSTK 1. Besteller: unbekannt.', {})))

    def test_occurrence_and_report_use_verbatim_spans(self):
        text = ('Frau beim Spulenwickeln. Veröffentlicht in HF-Sender Nr. 9 im November 1951. '
                'Siehe LKVO-Bericht Nr. 4 „Über neue Spulen.“ Foto, 1951')
        self.assertEqual(dict(dl.candidates(text, {})), {'Tätigkeit': 'Spulenwickeln',
                         'Zeitung erwähnt': 'HF-Sender Nr. 9', 'Berichtstitel': 'Über neue Spulen',
                         'Fotodatierung laut Text': '1951'})
        self.assertIn(('Textanfang', 'Brigade "8. März"'), list(dl.candidates('Neun Frauen der Brigade "8. März", im Werk.', {})))
        self.assertIn(('Kennung im Text', 'LU18340 (1)'), list(dl.candidates('Gerät LU18340 (1).', {})))

    def test_configured_newspaper_title_alias_and_issue(self):
        paper = unit_config.Unit(slug='fixture', label='Der Morgen', folder='fixture', type='newspaper',
                                 catalogue='issue', aliases=('Morgenblatt',), requires_context=True)
        with patch.dict(unit_config.UNITS, {'fixture': paper}):
            for text in ('Der Morgen beginnt früh.', 'Morgenblatt liegt auf dem Tisch.'):
                self.assertEqual(list(dl.candidates(text, {})), [])
            expected = [('Zeitung erwähnt', 'Morgenblatt Nr. 12/1960')]
            self.assertEqual(list(dl.candidates('Auf dem Tisch liegt die Ausgabe „Morgenblatt Nr. 12/1960“.', {})),
                             expected)
            leads = dl.panel(photo('Auf dem Tisch liegt die Zeitung „Der Morgen“.'))['leads']
            self.assertEqual([(item['role'], item['phrase']) for item in leads],
                             [('Zeitung erwähnt', 'Der Morgen')])
            self.assertEqual(parse_qs(urlsplit(leads[0]['url']).query), {'q': ['"Der Morgen"']})
            with patch.object(dl.archive_search, 'lookup') as lookup:
                self.assertIsNone(dl._page('Morgenblatt Nr. 12 im November 1960 auf S. 5'))
                lookup.assert_not_called()
        with patch.dict(unit_config.UNITS, {'fixture': replace(paper, catalogue='')}):
            self.assertEqual(list(dl.candidates('Auf dem Tisch liegt die Ausgabe Morgenblatt Nr. 12/1960.', {})),
                             [('Zeitung erwähnt', 'Morgenblatt')])

    def test_panel_accepts_configured_photo_catalogue(self):
        collection = unit_config.Unit(slug='fixture-photo', label='Testfotos', folder='fixture-photo',
                                      type='photographs', catalogue='photo')
        with patch.dict(unit_config.UNITS, {'fixture-photo': collection}):
            panel = dl.panel(dict(photo('Messgerät XY12.'), unit='fixture-photo'))
            self.assertEqual(panel['leads'][0]['phrase'], 'XY12')

    def test_use_only_technical_or_iss_anchors_in_subject(self):
        terms = {w: [dict(source=s)] for w, s in [('schaltbild', 'iss'), ('gehäuse', 'technik'),
                 ('prüfung', 'open'), ('spandau', 'places'), ('kamera', 'technik')]}
        text = 'Schaltbild zur Prüfung in Spandau mit Gehäuse. Im Hintergrund eine Kamera.'
        self.assertEqual(list(dl.candidates(text, terms)), [('Textanfang', 'Schaltbild zur Prüfung'),
                                                            ('ISS', 'Schaltbild')])
        self.assertNotIn('ISS', dict(dl.candidates(text, {'schaltbild': 123})))

    def test_explicit_citation_checks_issue_and_page_before_linking(self):
        phrase = 'HF-Sender Nr. 9 im November 1951 auf S. 5'
        src = dict(page=5, path='units/wf-sender/export/access/WFS-1951-09.pdf')
        row = dict(payload=dict(source=src, page_key='WFS-1951-09-p005'))
        with (patch.object(dl.transaction, 'atomic'),
              patch.object(dl.archive_search, 'lookup', return_value=row) as lookup):
            self.assertIsNone(dl._page('HF-Sender Nr. 9. Foto, 1951.'))
            self.assertIsNone(dl._page(phrase + ' ' + phrase))
            lookup.assert_not_called()
            page = dl._page(phrase)
            self.assertIn('WFS-1951-09-p005', page['url'])
            self.assertEqual(page['phrase'], phrase)
            with patch.dict(src, page=4):
                self.assertIsNone(dl._page(phrase))
            with patch.dict(src, path='another.pdf'):
                self.assertIsNone(dl._page(phrase))
            lookup.side_effect = dl.DatabaseError('timeout')
            self.assertIsNone(dl._page(phrase))

    def test_do_not_split_ordinals_or_return_an_incomplete_opening(self):
        self.assertIn(('Textanfang', 'Album zum 60. Geburtstag'),
                      list(dl.candidates('Album zum 60. Geburtstag. Besteller: Wolf.', {})))
        self.assertIn(('Tätigkeit', 'Drehen der Spule'),
                      list(dl.candidates('Frau beim Drehen der Spule.', {})))
        self.assertIn(('Textanfang', 'Antenne'), list(dl.candidates('Antenne des auf dem Feld stehenden Geräts.', {})))
        self.assertEqual(list(dl.candidates('Frau im Hintergrund.', {})), [])

    def test_current_record_only_no_stale_text_or_untrusted_markup(self):
        row = photo('Messgerät XY12. <script>alert(1)</script>')
        a = dl.panel(row)
        context = dict(item=row['key'], record=row, description=a)
        html = render_to_string('research_web/research.html', context)
        self.assertIn('Suchspuren aus der Beschreibung', html)
        self.assertIn('&lt;script&gt;', html)
        self.assertNotIn('<script>alert', html)
        self.assertIn(a['revision'], html)
        b = dl.panel(photo('Messgerät XY13.', 'b' * 64))
        self.assertNotIn('XY12', str(b))
        self.assertNotEqual(a['revision'], b['revision'])
        for change in (dict(unit='wf-sender'), dict(kind='extract.ocr'), dict(revision_hash=None)):
            self.assertIsNone(dl.panel(dict(row, **change)))
        self.assertIsNone(dl.panel(photo(None)))

    def test_no_hidden_search_or_finding_from_description(self):
        row = photo('Spannungsmessgerät XY12.')
        ctx = dict(item=row['key'], q='', bild='', unit='', after='')
        with (patch.object(research.search, 'lookup', return_value=row),
              patch.object(research.search, 'coverage', return_value=[]),
              patch.object(research.search, 'related_images', return_value=[]),
              patch.object(research.search, 'photo_matches', return_value=[]),
              patch.object(research.caption_review, 'configured_store', return_value=None),
              patch.object(research, 'trail', return_value={}),
              patch.object(research.entities, 'equipment', return_value=None),
              patch.object(research.entities, 'building', return_value=None),
              patch.object(research.authored, 'enabled', return_value=False),
              patch.object(research.search, 'text_hits') as search):
            research._results(SimpleNamespace(GET={}), ctx)
            search.assert_not_called()
        self.assertEqual(ctx['description']['leads'][0]['phrase'], 'XY12')
        self.assertEqual(ctx['evidence_prompt'], '')

    def test_explicit_list_and_separate_series_with_uncertain_name(self):
        text = 'Drei Röhren, v.l.n.r. 2C40 (A); EC56 (B); EC560 (C). Besteller: Wolf.'
        codes = [v for k, v in dl.candidates(text, {}) if k.startswith('Kennung')]
        self.assertEqual(codes, ['2C40', 'EC56', 'EC560'])
        self.assertEqual(list(dl.candidates('Portrait De[???]rsch für die Reihe "Frau der Woche".', {})),
                         [('Reihe', 'Frau der Woche')])
        leads = dl.panel(photo('Messgerät ZDK/X3, Fabr.- Nr. 001. Besteller: Wolf. Fotograf: Wolf.'))['leads']
        self.assertEqual(leads[0]['phrase'], 'ZDK/X3')
        self.assertEqual([x['role'] for x in leads if x['phrase'] == 'Wolf'], ['Besteller', 'Fotograf'])
        self.assertNotIn('001', [x['phrase'] for x in leads])

    def test_surname_collision_and_full_model_spans(self):
        terms = {'müller': [dict(source='technik')]}
        for text in ['Portrait von Paul Müller.', 'Frau Müller mit einer Kamera.']:
            self.assertNotIn('Technikthesaurus', dict(dl.candidates(text, terms)))
        for code in ('SFW 200x600', '6 AC 7 (K)', '6 F 6 WF'):
            self.assertEqual(next(dl.candidates('Gerät ' + code + '.', {})), ('Kennung im Text', code))
        self.assertEqual(list(dl.candidates('6 F 6.', {})), [])
        self.assertIn(('Textanfang', 'Gruppe'), list(dl.candidates('Gruppe (rechts, links).', {})))
        self.assertIn(('Tätigkeit', 'Montieren'), list(dl.candidates('Frauen beim „Montieren“ im Werk.', {})))

    def test_expanded_fields_and_unasserted_slash_qualifier(self):
        text = ('Gerät XY12.) Besteller: TM5/Gärtner/Frank (Abteilung: TT9). '
                'Fotograf: Dr. Wolf.')
        candidates = dl.panel(photo(text))['candidates']
        self.assertIn(('Abteilung', 'TT9'), [(x['role'], x['phrase']) for x in candidates])
        names = {x['phrase'] for x in candidates if x['role'] == 'Besteller'}
        self.assertEqual(names, {'Gärtner', 'Frank'})
        qualifier, = [x for x in candidates if x['phrase'] == 'TM5']
        self.assertFalse(qualifier['asserted'])
        self.assertTrue(qualifier['uncertain'])
        self.assertIn('TM5/Gärtner/Frank (Abteilung: TT9)', qualifier['quote'])

    def test_later_codes_report_context_and_device_noun(self):
        text = ('Technische Sachaufnahme. Pumpgestell G 944, Typ: Skz 27585, '
                'FMG 1, Z 572 S. Bericht „Entwicklung der Röhre SRS 461“. '
                'Inventar TFA 12345, Regal AB12, Jahr 1971, DDR 1984.')
        self.assertIn(('Kennung im Text','Z 573 S'),list(dl.candidates('Röhren Z 573 S und Z 573 C.',{})))
        panel = dl.panel(photo(text))
        candidates = {(x['role'], x['phrase']) for x in panel['candidates']}
        self.assertIn(('Motiv vor Kennung', 'Pumpgestell'), candidates)
        for code in ('G 944', 'Skz 27585', 'FMG 1', 'Z 572 S'):
            self.assertIn(('Kennung im Beschreibungstext', code), candidates)
        self.assertIn(('Kennung im Bericht', 'SRS 461'), candidates)
        self.assertFalse({'TFA 12345', 'DDR 1984', 'AB12', 'Z 572'} & {v for _, v in candidates})
        self.assertLessEqual(len(panel['leads']), 8)

    def test_complete_compact_and_spaced_variants_in_running_text(self):
        text = 'TT9 TT 9 SRS461 SRS 461 G 944 Z 573 S mit Z573S und Z 573 C.'
        self.assertEqual([m[0] for m in dl.CODE.finditer(text)],
                         ['TT9', 'TT 9', 'SRS461', 'SRS 461', 'G 944', 'Z 573 S', 'Z573S', 'Z 573 C'])

    def test_prose_hedges_and_sources(self):
        text = ('Gerät XY12 hergestellt vom VEB Funkwerk Köpenick. '
                'Der Besteller dürfte in der Abt. Technische Stelle gearbeitet haben. '
                'Besteller: Wolf.')
        panel = dl.panel(dict(photo(text), payload={'metadata': dict(
            description=text, title='Messbrücke Q 321', department='ER')}))
        clues = panel['candidates']
        department, = [x for x in clues if x['role'] == 'Abteilung (Text)']
        self.assertEqual(department['phrase'], 'Technische Stelle')
        self.assertTrue(department['uncertain'])
        self.assertFalse(department['asserted'])
        self.assertIn('dürfte', department['quote'])
        self.assertIn(('Hersteller', 'VEB Funkwerk Köpenick'), [(x['role'], x['phrase']) for x in clues])
        self.assertIn(('title', 'Q 321'), [(x['field'], x['phrase']) for x in clues])
        self.assertIn(('department', 'ER'), [(x['field'], x['phrase']) for x in clues])
