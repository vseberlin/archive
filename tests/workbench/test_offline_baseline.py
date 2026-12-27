"""Synthetic, source-bound fixtures for the offline recursive search path."""
from copy import deepcopy
from unittest.mock import patch

from django.test import SimpleTestCase

from archive_research.web.research import question_search as baseline, wf_directory
from archive_research.web.search import archive_search


def row(key, text, *, unit='wf-sender', revision='r1', kind='passage', **payload):
    return dict(key=key, unit=unit, text=text, revision_hash=revision,
                kind=kind, payload=payload)


def topic(query, *, seeds=(), id='question'):
    return dict(id=id, query=query, kind='newspaper', seeds=list(seeds))


def fixture_search(routes):
    """Use the production exclude-before-limit contract on ranked fixtures."""
    def search(query, *, limit, exclude, prepare=None, defer_readings=False):
        return [r for r in routes.get(query, []) if not exclude(r)][:limit]
    return search


class OfflineBaselineTests(SimpleTestCase):
    def test_followup_needs_question_evidence_outside_the_entire_lead(self):
        for query, text, phrase in [
                ('VTX wählt neue Leitung im Labor', 'Neue Leitung der XYZ 1', 'XYZ 1'),
                ('Sommer und Walter am Präsidium begrüßt', 'Walter Musterfeld wird begrüßt', 'Walter Musterfeld'),
                ('hanna sommer geehrt im Prüffeld', 'Hanna Sommer, Hanna Sommer', 'Hanna Sommer')]:
            with self.subTest(query=query):
                result = baseline.run_topic(topic(query), search=fixture_search({
                    query: [row('parent', text)], f'"{phrase}"': [row('repeat', text)]}),
                    names={'sommer': [{'person': 'Hanna Sommer'}]})
                self.assertEqual(len(result['direct']), 1)
                self.assertFalse([s for s in result['trace'] if s['hop']])
                self.assertFalse(result['additional'])

    def test_followup_preserves_shared_event_terms_in_both_passages(self):
        query = 'VTX wählt neue Leitung im Labor'
        parent = row('parent', 'VTX wählt neue Leitung mit SRS 461.')
        wrong = row('wrong', 'Neue Leitung mit SRS 461.')
        drift = row('drift', 'VTX im Labor mit SRS 461.')
        right = row('right', 'Neue Leitung mit SRS 461. VTX wählt mit SRS 461.')
        result = baseline.run_topic(topic(query), search=fixture_search({
            query: [parent], '"SRS 461"': [wrong, drift, right]}))
        self.assertEqual([x['path'][-1]['key'] for x in result['additional']], ['right'])
        self.assertEqual(baseline._scope_text(result['additional'][0]['path'][-1]), 'VTX wählt mit SRS 461')

    def test_event_compound_can_corroborate_after_independent_passage_checks(self):
        query = 'Eröffnung der Probebühne in der Beispielstraße'
        parent = row('parent', 'Hans Werkmann vor der Probebühne in der Beispielstraße zur Bühneneröffnung.')
        right = row('right', 'Hans Werkmann spricht bei der Eröffnung in der Beispielstraße.')
        other = row('other', 'Hans Werkmann bei der Eröffnung im Wald.')
        result = baseline.run_topic(topic(query), search=fixture_search({
            query: [parent], '"Hans Werkmann"': [other, right]}))
        self.assertEqual([x['path'][-1]['key'] for x in result['additional']], ['right'])

    def test_shared_lead_is_question_scoped_at_both_hops_and_replay(self):
        a = row('a', 'Empfänger SRS 461 in der Erprobung.')
        b = row('b', 'Sender SRS 461 in der Erprobung.')
        a1 = row('a1', 'Empfänger SRS461 mit TT 9.')
        b1 = row('b1', 'Sender SRS461 mit TT 9.')
        a2 = row('a2', 'Empfänger TT9 für den Messplatz.')
        b2 = row('b2', 'Sender TT9 für den Prüfstand.')
        shared = [a1, b1]
        second = [a2, b2]
        search = fixture_search({'Empfänger': [a], 'Sender': [b],
                                 '"Empfänger" "SRS 461"': shared,
                                 '"Sender" "SRS 461"': shared,
                                 '"Empfänger" "TT 9"': second,
                                 '"Sender" "TT 9"': second})
        for query, expected in [('Empfänger', ['a1', 'a2']), ('Sender', ['b1', 'b2'])]:
            with self.subTest(query=query):
                question = topic(query, id=query)
                result = baseline.run_topic(question, search=search)
                self.assertEqual([x['path'][-1]['key'] for x in result['additional']], expected)
                self.assertEqual([x['hop'] for x in result['additional']], [1, 2])
                for item in result['additional']:
                    self.assertEqual(item['question'], query)
                    self.assertTrue(all(query in part['text'] and part['revision'] == 'r1'
                                        for part in item['path']))
                self.assertEqual(baseline.run_topic(question, search=search, replay=result), result)
                altered = deepcopy(result)
                altered['additional'][0]['path'][-1]['text'] += ' verändert'
                with self.assertRaisesRegex(ValueError, 'replay'):
                    baseline.run_topic(question, search=search, replay=altered)
                with self.assertRaisesRegex(ValueError, 'replay'):
                    baseline.run_topic(topic('Sender' if query == 'Empfänger' else 'Empfänger'),
                                       search=search, replay=result)

    def test_full_names_and_third_mention_are_distinct(self):
        names = {'müller': [{'person': n} for n in ('Hans Müller', 'Karl Müller', 'Heinz Müller')],
                 'ende': [{'person': 'Horst Ende'}], 'rindfleisch': [{'person': 'Horst Rindfleisch'}]}
        people = row('people', 'Werkstatt Hans Müller, Karl Müller und Heinz Müller.')
        namesakes = [row('hans', 'Werkstatt Hans Müller repariert.'),
                     row('karl', 'Werkstatt Karl Müller prüft.'),
                     row('heinz', 'Werkstatt Heinz Müller montiert.')]
        search = fixture_search({'Werkstatt': [people], **{
            f'"Werkstatt" "{name}"': namesakes for name in ('Hans Müller', 'Karl Müller', 'Heinz Müller')},
            'Horst Rindfleisch': [row('wrong', 'Horst Ende in der Werkstatt.'),
                                  row('right', 'Horst Rindfleisch in der Werkstatt.')]})
        result = baseline.run_topic(topic('Werkstatt'), search=search, names=names)
        self.assertEqual([x['path'][-1]['key'] for x in result['additional']], ['hans', 'karl', 'heinz'])
        self.assertEqual([x['name'] for x in wf_directory.mention_spans(people['text'], names)],
                         ['Hans Müller', 'Karl Müller', 'Heinz Müller'])
        result = baseline.run_topic(topic('Horst Rindfleisch'), search=search, names=names)
        self.assertEqual([x['key'] for x in result['direct']], ['right'])
        self.assertFalse(result['additional'])

    def test_multiword_question_fallback_and_two_hop_scope(self):
        a = row('a', 'Empfänger und Messplatz SRS 461 in der Erprobung.')
        b = row('b', 'Sender und Prüfstand SRS 461 in der Erprobung.')
        a1 = row('a1', 'Empfänger Messplatz SRS461 mit TT 9.')
        b1 = row('b1', 'Sender Prüfstand SRS461 mit TT 9.')
        a2 = row('a2', 'Empfänger Messplatz TT9 im Labor.')
        b2 = row('b2', 'Sender Prüfstand TT9 in der Halle.')
        search = fixture_search({'Empfänger Messplatz': [a], 'Prüfstand Sender': [b],
                                 '"SRS 461"': [a1, b1], '"TT 9"': [a2, b2]})
        questions = [('Empfänger Messplatz im Versuch für Archiv', ['a1', 'a2']),
                     ('Sender Prüfstand aus dem Werk Foto', ['b1', 'b2'])]
        for query, expected in questions:
            with self.subTest(query=query):
                result = baseline.run_topic(topic(query), search=search)
                self.assertEqual(len(result['direct']), 1)
                self.assertEqual(result['trace'][0]['accepted'], [])
                self.assertEqual([e for t in result['trace'] if not t['hop'] for e in t['accepted']],
                                 result['direct'])
                for step in result['trace']:
                    self.assertEqual(sum(step['screening'].values()), step['examined'])
                self.assertEqual([x['path'][-1]['key'] for x in result['additional']], expected)
                self.assertEqual(result['additional'][-1]['hop'], 2)
                self.assertEqual(baseline.run_topic(topic(query), search=search, replay=result), result)

    def test_code_variants_and_revisions_in_real_text_hits(self):
        # Exercise the actual archive-wide text_hits path with a ranked index
        # fixture. No catalogue or production database is opened.
        variants = [row('wrong-variant', 'Z573C', unit='feb', kind='extract.ocr',
                        source={'path': 'feb.pdf', 'page': 3}),
                    row('trafo', 'Z 573 S und SRS461', unit='trafo', kind='extract.ocr',
                        source={'path': 'trafo.tif', 'page': 1}),
                    row('feb', 'Z573S und TT9', unit='feb', kind='extract.ocr',
                        source={'path': 'feb.pdf', 'page': 2})]
        def ranked(query, unit, resources, **kwargs):
            return variants
        with patch.object(archive_search, '_ranked_text_rows', side_effect=ranked), \
             patch.object(archive_search, '_compound_rows', return_value=iter(())):
            for query, expected in [('Z 573 S', ['trafo', 'feb']), ('Z573S', ['trafo', 'feb']),
                                    ('Z 573 C', ['wrong-variant']), ('SRS 461', ['trafo']),
                                    ('SRS461', ['trafo']), ('TT9', ['feb']), ('TT 9', ['feb'])]:
                result = baseline.run_topic(topic(query))
                self.assertEqual([x['key'] for x in result['direct']], expected)
                self.assertTrue(all(x['revision'] == 'r1' for x in result['direct']))
        question = topic('Z 573 S')
        search = fixture_search({'Z 573 S': variants})
        result = baseline.run_topic(question, search=search)
        variants[1]['revision_hash'] = 'r2'
        with self.assertRaisesRegex(ValueError, 'replay'):
            baseline.run_topic(question, search=search, replay=result)

    def test_named_group_does_not_replace_an_independent_question_anchor(self):
        group = 'Kollektiv Götz Kilian'
        specific = row('only', 'Empfänger im Kollektiv Götz Kilian')
        for query in ('Empfänger', 'Sender'):
            direct = row('first', f'{query} im {group}')
            search = fixture_search({query: [direct], f'"{query}" "{group}"': [specific],
                                     f'"{group}"': [specific]})
            result = baseline.run_topic(topic(query), search=search)
            self.assertEqual(len(result['additional']), int(query == 'Empfänger'))

    def test_group_identity_survives_ordinal_punctuation_and_both_hops(self):
        for name, printed in [('8. März', '„8. März“'), ('IX Parteitag', 'IX. Parteitag'),
                              ('Frieden', 'der sozialistischen Arbeit „Frieden“'),
                              ('Fidel Castro', '„Fidel Castro“')]:
            with self.subTest(name=name):
                query = f'Brigade {name} überreicht einen Blumenstrauß'
                first = row('first', f'Brigade {printed} überreicht einen Blumenstrauß am SRS 461.')
                unrelated = row('unrelated', 'Brigade Süd überreicht einen Blumenstrauß am SRS 461.')
                next_hit = row('next', f'SRS 461 der Brigade {printed} überreicht TT 9.')
                drift = row('drift', 'Brigade Süd überreicht einen Blumenstrauß am TT 9.')
                last = row('last', f'Brigade {printed} überreicht TT 9 im Werk.')
                search = fixture_search({query: [unrelated, first], '"SRS 461"': [unrelated, next_hit],
                                         '"TT 9"': [drift, last]})
                result = baseline.run_topic(topic(query), search=search)
                self.assertEqual([r['key'] for r in result['direct']], ['first'])
                self.assertEqual([r['path'][-1]['key'] for r in result['additional']], ['next', 'last'])

    def test_printed_group_variants_in_question_are_identity_constraints(self):
        for label, printed in [('Brigade der sozialistischen Arbeit „Frieden“', 'Brigade Frieden'),
                               ('Fidel-Castro-Brigade', 'Brigade „Fidel Castro“')]:
            query = f'{label} überreicht einen Blumenstrauß'
            wrong = row('wrong', 'Brigade Süd überreicht einen Blumenstrauß.')
            right = row('right', f'{printed} überreicht einen Blumenstrauß.')
            result = baseline.run_topic(topic(query), search=fixture_search({query: [wrong, right]}))
            self.assertEqual([r['key'] for r in result['direct']], ['right'])

    def test_group_only_corroboration_is_distinguished_from_question_evidence(self):
        query = 'Brigade Frieden im Labor'
        first = row('first', 'Brigade Frieden im Labor mit Hans Werkmann.')
        context = row('context', 'Hans Werkmann bei der Brigade „Frieden“.')
        wrong = row('wrong', 'Hans Werkmann bei der Brigade Süd im Labor.')
        search = fixture_search({query: [first], '"Hans Werkmann"': [wrong, context]})
        result = baseline.run_topic(topic(query), search=search)
        self.assertEqual([(x['path'][-1]['key'], x['scope']) for x in result['additional']],
                         [('context', 'named_group_context')])

    def test_discarded_paddle_messages_never_reserve_a_valid_reading(self):
        source = dict(path='page.jpg', sha256='a'*64)
        message = 'Sender ' + 'x'*15
        paddle = row('paddle', message, kind='extract.paddle', unit='kurt-schwarz', source=source,
                     content=dict(record=dict(candidates=[dict(text=message)])))
        good = row('good', 'Sender im Prüffeld', kind='extract.ocr', unit='kurt-schwarz', source=source)
        with (patch.object(archive_search, '_ranked_text_rows', return_value=[paddle, good]),
              patch.object(archive_search, '_compound_rows', return_value=iter(()))):
            result = baseline.run_topic(topic('Sender'), identity=lambda r: r['payload']['source']['sha256'])
        self.assertEqual([r['key'] for r in result['direct']], ['good'])

    def test_repeated_leads_consume_one_lookup_and_stop_when_all_slots_are_full(self):
        first = row('a', 'Empfänger SRS 461 und SRS461.')
        other = row('b', 'Empfänger SRS 461.')
        third = row('c', 'Empfänger TT 9.')
        extras = [row(str(i), 'Empfänger TT 9 und SRS 461.') for i in range(3)]
        search = fixture_search({'Empfänger': [first, other, third], '"Empfänger" "TT 9"': extras})
        result = baseline.run_topic(topic('Empfänger'), search=search)
        self.assertEqual(len(result['additional']), 3)
        self.assertEqual([s['lead'] for s in result['trace'] if s['hop']], ['SRS 461', 'TT 9'])

    def test_printed_full_name_without_directory_entry_is_a_lead_not_a_credit(self):
        first = row('first', 'Empfänger von Hans Werkmann, Foto: Karl Lichtmann')
        added = row('extra', 'Empfänger Hans Werkmann in der Werkstatt.')
        search = fixture_search({'Empfänger': [first], '"Empfänger" "Hans Werkmann"': [added]})
        result = baseline.run_topic(topic('Empfänger'), search=search)
        self.assertEqual([s['lead'] for s in result['trace'] if s['hop']], ['Hans Werkmann'])
        self.assertEqual([x['path'][-1]['key'] for x in result['additional']], ['extra'])

    def test_group_lead_preserves_printed_evidence_without_membership(self):
        caption = row('caption', 'Hans Müller und Horst Rindfleisch des Kollektivs „Götz Kilian". Foto 1982.')
        group = row('group', 'Kollektiv Götz Kilian probt im Kulturhaus.')
        person = row('person', 'Götz Kilian besucht 1982 das Kulturhaus.')
        competing = row('competing', 'Horst Ende im Kollektiv Götz Kilian.')
        search = fixture_search({'"Hans Müller"': [caption],
                                 '"Kollektiv Götz Kilian"': [person, competing, group]})
        question = topic('Hans Müller im Kollektiv mit Horst Rindfleisch', id='N8')
        result = baseline.run_topic(question, search=search)
        self.assertEqual(len(result['additional']), 1)
        item = result['additional'][0]
        self.assertEqual(item['lead']['role'], 'named_group')
        self.assertEqual(item['path'][-1]['key'], 'group')
        self.assertEqual(item['path'][0]['text'], caption['text'])
        self.assertEqual(baseline._scope_text(item['path'][0]), caption['text'].split('. Foto')[0])
        self.assertEqual(item['scope'], 'named_group_context')
        self.assertEqual(item['question'], question['query'])
        self.assertNotIn('membership', item)

    def test_caption_context_does_not_add_people_or_codes_to_the_search(self):
        body = '„Karl Lehmann am TT 9.“ Die Montage gelingt mit SRS 461.“ Hans Müller prüft den Sender.'
        first = row('first', body, method='caption')
        added = row('added', 'Die Montage am SRS461.')
        result = baseline.run_topic(topic('Montage'), search=fixture_search({
            'Montage': [first], '"Montage" "SRS 461"': [added]}))
        self.assertEqual([x['lead'] for x in result['trace']], [None, 'SRS 461'])
        step = result['additional'][0]
        self.assertEqual(step['path'][0]['text'], body)
        self.assertEqual(body[slice(*step['lead']['span'])], 'SRS 461')
        self.assertEqual(baseline._scope_text(step['path'][0]), 'Die Montage gelingt mit SRS 461')

    def test_long_record_keeps_absolute_match_and_lead_offsets(self):
        body = 'Weiteres Material. ' * 60 + 'Montage mit SRS 461. ' + 'Weitere Nachricht. ' * 80
        result = baseline.run_topic(topic('Montage'), search=fixture_search({
            'Montage': [row('direct', body)], '"Montage" "SRS 461"': [row('next', 'Montage am SRS461')]}))
        hit = result['direct'][0]
        self.assertGreater(hit['span'][0], 0)
        self.assertEqual(body[slice(*hit['span'])], hit['text'])
        self.assertLessEqual(len(hit['text']), 640)
        self.assertEqual(body[slice(*hit['match_span'])], 'Montage')
        self.assertEqual(body[slice(*result['additional'][0]['lead']['span'])], 'SRS 461')

    def test_alternate_terms_and_split_ocr_keep_independent_anchors(self):
        query = 'Forschungsinstitut besucht Straßenbahndepot in Grünwald'
        strong, words = baseline.question_terms(query, {})
        retries = baseline.fallbacks(query, strong, words)
        self.assertEqual(len(retries), 2)
        self.assertIn('Straßenbahndepot', retries[-1])
        first = row('one', 'Ein Straßenbahndepot. Grünwald liegt woanders.')
        hit = row('two', 'Ein Straßenbahn¬ depot in Grünwald.')
        result = baseline.run_topic(topic(query), search=fixture_search({retries[-1]: [first, hit]}))
        self.assertEqual([d['key'] for d in result['direct']], ['two'])
        self.assertEqual(result['direct'][0]['match'], 'Straßenbahn¬ depot')
        self.assertFalse(list(baseline.scopes('Die Werkstätten', [], ['Werkstätten', 'Werkstätte'])))
        self.assertTrue(list(baseline.scopes('Die Maschine in Dresden', [], ['Maschinen', 'Dresden'])))

    def test_questions_and_group_eponyms_are_not_asserted_person_leads(self):
        names = {'luxemburg': [{'person': 'Rosa Luxemburg'}]}
        for text in ('Die Montage leitet Hans Müller am TT 9?',
                     'Die Montage der Brigade der sozialistischen Arbeit „Rosa Luxemburg“.'):
            result = baseline.run_topic(topic('Montage'), names=names,
                                        search=fixture_search({'Montage': [row('a', text)]}))
            self.assertEqual(len(result['trace']), 1)

    def test_punctuated_identifiers_are_required_whole(self):
        query = 'Montage und Prüfung von HKR-303'
        fixtures = [row('other', 'Montage und Prüfung von HKR-304'),
                    row('suffix', 'Montage und Prüfung von HKR-303-4'),
                    row('correct', 'Montage und Prüfung von HKR-303')]
        result = baseline.run_topic(topic(query), search=fixture_search({query: fixtures}))
        self.assertEqual([x['key'] for x in result['direct']], ['correct'])

    def test_empty_ui_search_retries_keep_the_unit_and_skip_explicit_operators(self):
        with patch.object(archive_search, 'text_hits', return_value=[]) as search:
            for query in ('Stadt OR Land', '"Altes Haus" am Markt', 'Sender -Antenne im Werk',
                          'Hans Müller', 'SRS 461', 'Arbeit AND Werk'):
                self.assertEqual(baseline.related_hits(query, 'wf-sender'), [])
            search.assert_not_called()
            hit = row('a', 'Versuch im Werkstattgebäude in Dresden.', page_key='leaf')
            search.return_value = [hit, dict(hit, key='copy'), row('b', 'Versuch in Berlin.')]
            hits = baseline.related_hits('Versuch im Werkstattgebäude in Dresden?', 'wf-sender')
            self.assertEqual([r['key'] for r in hits], ['a'])
            self.assertTrue(all(call.args[1] == 'wf-sender' for call in search.call_args_list))
            self.assertLessEqual(search.call_count, 2)

    def test_exclude_seeds_copies_dismissals_and_refill_before_expansion(self):
        seed = row('seed', 'Empfänger SRS461')
        seed_reading = row('reading', 'Empfänger SRS461', object_key='seed')
        copy = row('copy', 'Empfänger SRS461')
        dismissed = row('dismissed', 'Empfänger SRS461')
        stale = row('stale', 'Empfänger SRS461')
        direct = [row(f'direct-{n}', 'Empfänger SRS 461') for n in range(10)]
        duplicate_views = [row(f'view-{n}', 'Empfänger SRS 461') for n in range(45)]
        extra = row('extra', 'Empfänger SRS461')
        search = fixture_search({'Empfänger': [seed, seed_reading, copy, dismissed, stale,
                                               direct[0], *duplicate_views, *direct[1:]],
                                 '"Empfänger" "SRS 461"': [seed, copy, dismissed, stale, extra]})
        result = baseline.run_topic(topic('Empfänger', seeds=['seed']), search=search,
                                    exclude=lambda r: r['key'] in ('copy', 'dismissed'),
                                    identity=lambda r: 'direct-0' if r['key'].startswith('view-') else r['key'],
                                    resolve=lambda r: None if r['key'] == 'stale' else r)
        self.assertEqual([x['key'] for x in result['direct']], [r['key'] for r in direct])
        self.assertEqual([x['path'][-1]['key'] for x in result['additional']], ['extra'])
        self.assertLessEqual(result['budget']['lookups'], baseline.DIRECT_LOOKUPS + baseline.HOPS * baseline.LOOKUPS_PER_HOP)
        with self.assertRaisesRegex(ValueError, 'sanitized'):
            baseline.run_topic(dict(topic('Empfänger'), targets=['forbidden']), search=search)
