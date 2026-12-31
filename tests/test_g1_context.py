"""Current, independently supplied context on disposable native records."""
import os
import unittest

if not os.environ.get('ARCHIVE_WORKBENCH_TEST_DATABASE'):
    raise unittest.SkipTest('Requires the isolated PostgreSQL workbench fixture')

from tests import test_graph_policy as fixture


class ContextTests(unittest.TestCase):
    setUp = fixture.PolicyTests.setUp
    add = fixture.PolicyTests.add
    reader = fixture.PolicyTests.reader
    apply = fixture.PolicyTests.apply
    resolve = fixture.PolicyTests.resolve
    native = fixture.PolicyTests.native

    def test_current_checked_row_and_report(self):
        row = self.add('archiv-wf', 'Prüffeld, KSt 0412', 'row', site='Injected', year=1965)
        report = self.add('brigadebuecher', 'Versuch der KSt 0412', 'report')
        self.native(row, report)

        def keys(clue):
            return [f['key'] for _, _, f in self.graph.directory_facts(self.cur, clue)]

        clue = ('building', 'b', 1965)
        link = ('report', '0412', 1965, 'Site1')
        self.assertEqual(keys(('report', '0412', 1965, 'Injected')), [])
        fields = self.graph.current
        for _, _, key in (row, report):
            field = fields[key]
            context = dict(site='Site1', year=1965, decisions=self.policy.permits(field)['decisions'])
            self.policy.contexts[fixture.field_binding(field)] = context
            if key == row[2]:
                reading = dict(building='B', dept='Prüffeld', kst='0412', checked=True,
                               year=1965, box=[.1, .2, .3, .04], leaf=field['page'], pages=4,
                               sha=field['source_sha'], raw=field['text'])
                context['directory'] = reading
        self.graph.rebind(self.cur, [row, report])
        self.assertEqual(keys(clue), [row[2]])
        self.assertEqual(keys(link), [report[2]])
        pin = self.policy.snapshot()
        for change in (dict(checked=False), dict(pages=2), dict(leaf=4), dict(raw='other'),
                       dict(sha='0'*64), dict(year=1964), dict(box=[.9, .2, .3, .04])):
            with self.subTest(change=change):
                original = reading.copy()
                reading.update(change)
                self.assertNotEqual(pin, self.policy.snapshot())
                self.assertEqual(keys(clue), [])
                self.graph.rebind(self.cur, [row])
                self.assertEqual(keys(link), [report[2]])
                reading.update(original)
                self.graph.rebind(self.cur, [row])
        for unit, _, key in (row, report):
            for purpose in (fixture.STAFF, fixture.ANALYSIS):
                grant = self.policy.grants[unit, key, purpose]
                original = grant.copy()
                grant.update(reviewer='Replacement')
                self.assertFalse(self.policy.permits(fields[key]).get('site'))
                grant.update(decision='denied')
                self.assertEqual(keys(clue if key == row[2] else link), [])
                grant.update(original)
            selected = self.policy.masters.pop((unit, key))
            self.assertEqual(keys(clue if key == row[2] else link), [])
            self.policy.masters[unit, key] = selected
        report_context = self.policy.contexts[fixture.field_binding(fields[report[2]])]
        for site in ('', None, 'Site2'):
            report_context['site'] = site
            self.assertEqual(keys(link), [])
        report_context['site'] = 'Site1'
        self.assertEqual(keys(link), [report[2]])
        self.policy.contexts.clear()
        self.assertEqual(keys(clue), [])
        self.assertEqual(keys(link), [])
