"""Private-sandbox graph semantics using invented directory observations."""
from copy import deepcopy
from unittest import TestCase

from archive_research.web.research.wf_graph import DirectoryGraph, plan_revision


class DirectoryGraphTests(TestCase):
    def setUp(self):
        self.books = {i: dict(key='Edition', source=i+'.pdf', sha256=i*64, pages=8, title='Book '+i)
                      for i in ('1', '2')}
        self.verified = {i: dict(key='pdf'+i, revision='v'+i, source=i+'.pdf', sha256=i*64, pages=8)
                         for i in self.books}
        self.plans = {'1/1': dict(page='1/1', sha='1'*64, year=1965, points={'B': [.25, .6]})}
        self.plan_revisions = {k: plan_revision(v) for k, v in self.plans.items()}
        self.records = []
        self.current = {'pdf1': 'v1', 'pdf2': 'v2'}
        self.add('R1', 'Prüffeld', 'PF', '0412', 'B', '317', person='F. Beispiel')
        self.add('R2', 'Messlabor', 'ML', '0425', 'B', '318')
        self.add('R3', 'Werkstatt', 'WS', '0782', 'C', '412', person='F. Beispiel', floor='I')
        self.add('R4', 'Prüffeld', 'PF', '0579', 'D', '526', year=1972, floor='I')
        self.add('R5', 'Versand', 'VS', '0412', 'C', '317', year=1972, floor='I')
        self.add('R6', 'Messlabor', 'ML', '042S', 'E', '', checked=False, floor='')

    def add(self, key, dept, unit, kst, building, phone, **values):
        row = dict(dept=dept, unit=unit, kst=kst, building=building, phone=phone, person='',
                   floor='II', year=1965, page='2/5', sha='2'*64, leaf=5, checked=True, plan='1/1',
                   side='', pair='', box=[.1, len(self.records)*.01, .6, .01], raw='printed line')
        row.update(values)
        self.records.append(dict(key=key, revision='rev'+key, row=row))
        self.current[key] = 'rev'+key

    def graph(self):
        return DirectoryGraph(self.records, self.books, self.verified, self.plans,
                              plan_revisions=self.plan_revisions)

    def lookup(self, fields, **options):
        return self.graph().lookup(fields, current=self.current, **options)

    def keys(self, fields, **options):
        return [r['key'] for r in self.lookup(fields, **options)['matches']]

    def test_building_to_units_and_back_without_person_transfer(self):
        hits = self.lookup(dict(building='B', floor='II'), year=1965)['matches']
        self.assertEqual([(h['observation']['unit'], h['observation']['person']) for h in hits],
                         [('PF', 'F. Beispiel'), ('ML', '')])
        self.assertEqual([h['observation']['building'] for h in
                          self.lookup(dict(dept='Prüffeld'))['matches']], ['B', 'D'])
        self.assertEqual(self.keys(dict(person='F. Beispiel', unit='ML')), [])

    def test_exact_string_fields_and_reuse(self):
        self.assertEqual(self.keys(dict(kst='0412'), year=1965), ['R1'])
        self.assertEqual(self.keys(dict(kst='412')), [])
        self.assertEqual(self.keys(dict(phone='412')), ['R3'])
        self.assertEqual(self.keys(dict(phone='317', kst='0412')), ['R1', 'R5'])
        self.assertEqual(self.keys(dict(phone='317', person='F. Beispiel')), ['R1'])
        for fields in ({}, {'phone': 412}, {'kst': ' '}, {'name': 'Beispiel'}):
            with self.assertRaises(ValueError):
                self.lookup(fields)

    def test_person_context_keeps_alternatives_and_original_question(self):
        question = dict(query='Undated equipment PF', direct=['photo'])
        before = deepcopy(question)
        self.assertEqual(self.keys(dict(person='F. Beispiel'), prefer=dict(dept='Werkstatt')), ['R3', 'R1'])
        self.assertEqual(self.keys(dict(person='F. Beispiel'), prefer=dict(dept='Prüffeld')), ['R1', 'R3'])
        self.assertEqual(self.keys(dict(unit=question['query'].split()[-1])), ['R1', 'R4'])
        self.assertEqual(question, before)

    def test_gap_is_not_an_assignment(self):
        result = self.lookup(dict(dept='Prüffeld'), year=1968)
        self.assertEqual(result['matches'], [])
        self.assertEqual([r['key'] for r in result['nearby']], ['R1', 'R4'])
        self.assertEqual(self.lookup(dict(unit='PF'), year=1965)['nearby'], [])

    def test_uncertain_reading_and_independent_result_objects(self):
        graph = self.graph()
        def find():
            return graph.lookup(dict(kst='042S'), current=self.current)['matches'][0]
        self.assertEqual(find()['review'], 'unchecked')
        find()['observation']['building'] = 'B'
        self.assertEqual(find()['observation']['building'], 'E')
        self.assertEqual(self.keys(dict(kst='0425', building='E')), [])

    def test_same_edition_split_volume_and_stale_plan(self):
        def hit():
            return self.lookup(dict(unit='PF'), year=1965)['matches'][0]
        self.assertEqual(hit()['source']['key'], 'pdf2')
        self.assertEqual(hit()['plan']['key'], 'pdf1')
        self.assertEqual(hit()['plan']['point'], (.25, .6))
        self.assertNotIn('plan', self.lookup(dict(unit='PF'), year=1972)['matches'][0])
        self.current['pdf1'] = 'replacement'
        self.assertNotIn('plan', hit())
        self.current['pdf1'] = 'v1'
        self.books['1']['key'] = 'Different'
        self.assertNotIn('plan', hit())
        self.books['1']['key'] = 'Edition'
        self.plans['1/1']['sha'] = 'changed'
        self.assertNotIn('plan', hit())

    def test_both_directions_require_current_eligible_proof(self):
        graph = self.graph()
        for fields in (dict(unit='PF'), dict(building='B')):
            for blocked in ('R1', 'pdf2', '2'*64):
                for kwargs in (dict(excluded={blocked}),) if len(blocked) == 64 else (
                        dict(excluded={blocked}), dict(current={**self.current, blocked: 'changed'})):
                    options = dict(current=self.current, year=1965)
                    options.update(kwargs)
                    hits = graph.lookup(fields, **options)['matches']
                    self.assertNotIn('R1', [h['key'] for h in hits])
        self.verified['2']['source'] = 'redirect'
        self.assertEqual(len(self.graph()), 0)

    def test_revised_marker_keeps_directory_evidence_only(self):
        self.plans['1/1']['points']['B'][0] = .7
        hit, = self.lookup(dict(unit='PF'), year=1965)['matches']
        self.assertNotIn('plan', hit)
        self.assertEqual(hit['source']['leaf'], 5)

    def test_bridge_distinguishes_edition_from_effective_date(self):
        for side, year, unit in [('alt', 1979, 'AA'), ('neu', 1980, 'AB')]:
            self.add(side, 'Energie', unit, '72210', '', '', year=year, side=side,
                     publication_year=1979, pair='list', box=[0, .8, .5, .04])
        first, = self.lookup(dict(kst='72210'), year=1979)['matches']
        self.assertNotIn('comparison', first)
        second, = self.lookup(dict(kst='72210'), year=1980)['matches']
        self.assertEqual(second['observation']['publication_year'], 1979)
        self.assertEqual(second['comparison']['unit'], 'AA')
        self.assertTrue(second['comparison']['printed_only'])
        self.assertIsNone(second['comparison']['effective_year'])
        self.assertEqual(self.lookup(dict(unit='AA'))['matches'][0]['comparison']['unit'], 'AB')

    def test_same_printed_side_uses_current_checked_reading_once(self):
        original = self.records[0]
        for key in ('ocr', 'copy'):
            alias = deepcopy(original)
            alias.update(key=key, revision='alias')
            self.current[key] = 'alias'
            self.records.append(alias)
        self.records[-2]['row'].update(checked=False, unit='PX')
        self.current.pop('ocr')
        self.assertEqual(self.keys(dict(unit='PF'), year=1965), ['R1'])
        self.assertEqual(self.keys(dict(unit='PX')), [])
        self.assertEqual(self.keys(dict(unit='PF'), excluded={'copy'}), ['R4'])
        self.records[-1]['row']['unit'] = 'PY'
        with self.assertRaises(ValueError):
            self.graph()

    def test_current_checked_copy_supplies_its_own_revision_on_either_side(self):
        for side, unit in [('alt', 'AA'), ('neu', 'AB')]:
            self.add(side, 'Energie', unit, '72210', '', '', side=side,
                     pair='list', box=[0, .8, .5, .04])
            self.records.append(dict(self.records[-1], key='z'+side, revision='copy'+side))
            self.current['z'+side] = 'copy'+side
            self.current[side] = 'stale'
        for unit, side, partner in [('AA', 'alt', 'neu'), ('AB', 'neu', 'alt')]:
            hit, = self.lookup(dict(unit=unit))['matches']
            self.assertEqual((hit['key'], hit['revision']), ('z'+side, 'copy'+side))
            other = hit['comparison']
            self.assertEqual((other['key'], other['revision']), ('z'+partner, 'copy'+partner))
            self.assertEqual(self.keys(dict(unit=unit), excluded={partner}), [])
        self.current.pop('zneu')
        self.assertEqual(self.keys(dict(kst='72210')), [])

    def test_filters_before_limit_and_stable_order(self):
        self.records = self.records[:1]
        for n in range(39):
            self.add('E'+str(n), 'Hof', 'H', '012', 'B', '', year=1972)
        self.assertEqual(self.keys(dict(building='B'), year=1965), ['R1'])
        self.add('E39', 'Hof', 'H', '012', 'B', '', year=1972)
        self.records.reverse()
        self.assertEqual(self.keys(dict(building='B'), year=1965), ['R1'])
        self.assertEqual(self.lookup(dict(building='B'))['truncated'], 1)
        self.assertEqual(self.lookup(dict(building='B'), excluded={'R1'})['truncated'], 0)
        first = self.keys(dict(building='B'))
        self.records.reverse()
        self.assertEqual(first, self.keys(dict(building='B')))

    def test_explicit_conversion_requires_same_region_and_visible_sides(self):
        for side, code in [('alt', '0412'), ('neu', '0579')]:
            self.add(side, 'Prüffeld', 'PF', code, '', '', year=1970, pair='list',
                     side=side, effective_year=1970, box=[0, .6, .5, .04])
        for old, new in [('0412', '0579'), ('0579', '0412')]:
            hit, = self.lookup(dict(kst=old, unit='PF'), year=1970)['matches']
            self.assertEqual(hit['comparison']['kst'], new)
            self.assertEqual(hit['comparison']['effective_year'], 1970)
            for field in ('person', 'floor', 'phone', 'building'):
                self.assertNotIn(field, hit['comparison'])
        self.assertEqual(self.keys(dict(kst='0412'), excluded={'neu'}), ['R1', 'R5'])
        self.assertNotIn('comparison', self.lookup(dict(kst='0579'), year=1968)['nearby'][0])
        self.records[-1]['row']['box'][1] = .7
        self.assertNotIn('comparison', self.lookup(dict(kst='0412'), year=1970)['matches'][0])

    def test_repeated_record_is_one_source_conflicting_revision_fails_closed(self):
        self.records.append(deepcopy(self.records[0]))
        self.assertEqual(len(self.graph()), 6)
        self.records[-1]['revision'] = 'different'
        with self.assertRaises(ValueError):
            self.graph()

    def test_out_of_bounds_page_or_region(self):
        self.records[0]['row'].update(page='2/9', leaf=9)
        self.assertEqual(len(self.graph()), 5)
        self.records[0]['row'].update(box=[0, 0, 1, 1.1])
        with self.assertRaises(ValueError):
            self.graph()
