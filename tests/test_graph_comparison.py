from copy import deepcopy
import json
from pathlib import Path
from unittest import TestCase, SkipTest, main
from unittest.mock import patch

if __name__ == '__main__':
    # Only the standalone test process owns its Django settings.
    import django
    from django.conf import settings
    settings.configure(INSTALLED_APPS=['django.contrib.auth', 'django.contrib.contenttypes',
                                       'archive_research.web.apps.ResearchWebConfig'])
    django.setup()



class GraphComparisonTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        try:
            from django.apps import apps
        except ModuleNotFoundError as exc:
            if exc.name != 'django':
                raise
            raise SkipTest('Requires the web dependencies') from exc
        if not apps.ready:
            raise SkipTest('Run python -m tests.test_graph_comparison in a standalone process')
        from benchmarks import graph_comparison
        cls.comparison = graph_comparison

    def setUp(self):
        self.units = self.comparison.UNITS14
        self.limits = self.comparison.LIMITS
        self.history = dict(created_from_scratch=True, initial=sorted(set(self.units) - {self.comparison.BRIGADE}), imported=['brigadebuecher'],
                            rebuilt=False, repeated_extraction=[], repeat_records=0,
                            repeat_links=0, repeat_reviews=0, rollback_verified=True)
        self.runs = [self.report(mode) for mode in ('G0', 'full', 'incremental')]

        self.frozen = json.dumps(self.runs[0]).encode()
        self.enterContext(patch.object(self.comparison, 'FROZEN', self.comparison.baseline._sha(self.frozen)))

    def compare(self, *runs):
        return self.comparison.compare(*runs, frozen_replay=self.frozen)

    def report(self, mode):
        history = dict(created_from_scratch=True) if mode == 'full' else {}
        run = self.comparison.pinned_inputs(mode, mode, self.units, graph=self.comparison.OFF if mode == 'G0' else 'a' * 64,
                                       policy='b' * 64, projection='e' * 64,
                                       budget=self.limits, **(self.history if mode == 'incremental' else history))
        topics = [dict(id=f'Q{i:02d}', query=str(i), seeds=[]) for i in range(1, 96)]
        pins = dict(panel={'cases': 98}, journals={}, comparison=run, topics=topics, code_sha256='c' * 64,
                    environment=dict(database=mode, units={u: dict(imported=mode, rows=1) for u in self.units}))
        traces = {t['id']: dict(topic=t, direct=[dict(key='a', score=1), dict(key='b', score=2)],
                                additional=[], trace=[{}], budget=dict(self.limits, lookups=1)) for t in topics}
        return self.seal(dict(pins=pins, traces=traces, profiles={k: [{}] for k in traces},
                              complete=True, scored=False, probe=traces['Q41'], group_lead=True))

    def seal(self, report):
        report.pop('checksum', None)
        report['staff'] = {key: dict(status=200, complete=True, response='a' * 64, result=deepcopy(row))
                           for key, row in report['traces'].items()}
        report['checksum'] = self.comparison.baseline._digest(report)
        return report

    def test_comparison(self):
        self.assertEqual(self.compare(*self.runs), dict(identical_g1=95, unreviewed_deltas={},
                         changed_imports={'G0':[],'full':[],'incremental':[]}))

    def test_delta(self):
        for run in self.runs[1:]:
            run['traces']['Q01']['direct'] = [dict(key='b', score=3), dict(key='c', score=1)]
            self.seal(run)
        delta = self.compare(*self.runs)['unreviewed_deltas']['Q01']
        self.assertEqual((delta['added'], delta['lost'], delta['changed']), (['c'], ['a'], ['b']))

    def test_first_difference(self):
        run = self.runs[-1]
        for key in ('Q04', 'Q02'):
            run['traces'][key]['additional'].append(dict(path=[dict(key='x', span=[1, 2])]))
        self.seal(run)
        with self.assertRaisesRegex(ValueError, 'Q02 in additional'):
            self.compare(*self.runs)

    def test_resume(self):
        pins = self.runs[1]['pins']
        with patch.object(self.comparison.baseline, '_resume', return_value={'traces': {}}) as saved:
            for field in ('graph', 'policy', 'projection'):
                for value in (None, '', 'd' * 64):
                    live = deepcopy(pins)
                    live['comparison'][field] = value
                    with self.assertRaises(ValueError):
                        self.comparison.resume(Path('synthetic'), pins, lambda: live, frozen_replay=self.frozen)
            saved.assert_not_called()
            self.assertEqual(self.comparison.resume(Path('synthetic'), pins, lambda: pins, frozen_replay=self.frozen)['staff'], {})

    def test_invalid_history(self):
        for key, value in (('created_from_scratch', False), ('repeat_records', 1), ('repeat_links', 1),
                           ('repeat_reviews', 1), ('rollback_verified', False), ('rebuilt', True), ('repeated_extraction', ['unit1']), ('initial', self.units)):
            with self.assertRaises(ValueError):
                self.comparison.pinned_inputs('incremental', 'I', self.units, graph='a' * 64, policy='b' * 64, projection='e' * 64,
                                         budget=self.limits, **dict(self.history, **{key: value}))

    def test_wrong_inputs(self):
        for field, value in (('projection', 'd' * 64), ('policy', 'e' * 64), ('graph', 'f' * 64), ('build', 'full'),
                             ('budget', dict(self.limits, hops=3))):
            run = deepcopy(self.runs[2])
            run['pins']['comparison'][field] = value
            with self.assertRaises(ValueError):
                self.compare(*self.runs[:2], self.seal(run))

    def test_staff_drift(self):
        run = self.runs[0]
        run['staff']['Q03']['result']['direct'].reverse()
        run.pop('checksum')
        run['checksum'] = self.comparison.baseline._digest(run)
        with self.assertRaisesRegex(ValueError, 'staff/replay mismatch at Q03'):
            self.compare(*self.runs)

    def test_fake_panel(self):
        with self.assertRaisesRegex(ValueError, 'panel units'):
            self.comparison.pinned_inputs('G0', 'control', ['brigadebuecher'] + [f'unit{i}' for i in range(13)],
                                     graph=self.comparison.OFF, policy='b' * 64, projection='e' * 64, budget=self.limits)
        for field, value in (('topics', []), ('panel', {}), ('journals', {'extra': 1})):
            runs = deepcopy(self.runs)
            for run in runs:
                run['pins'][field] = value
                self.seal(run)
            with self.assertRaisesRegex(ValueError, 'Different frozen'):
                self.compare(*runs)

    def test_frozen_identity(self):
        with self.assertRaisesRegex(ValueError, 'Wrong frozen'):
            self.comparison.compare(*self.runs, frozen_replay=self.frozen + b' ')
        self.runs[0]['traces']['Q01']['direct'].reverse()
        self.seal(self.runs[0])
        with self.assertRaisesRegex(ValueError, 'Frozen G0 drift'):
            self.compare(*self.runs)

    def test_capture(self):
        proof = dict(key='A', score=1, text='Text')
        result = dict(direct=[proof], additional=[])
        context = dict(full_result=result, direct=[dict(evidence=proof, hit=dict(url='/A'))], further=[])
        response = dict({'Cache-Control': 'no-store'})
        class Response(dict):
            status_code = 200
            content = b'Recherche abgeschlossen<article class="rs-hit"><a href="/A">Text</a>'
        page = Response(response)
        capture = self.comparison.capture_staff(page, context)
        proof['score'] = 2
        self.assertEqual(capture['result']['direct'][0]['score'], 1)
        for flag in ('offline', 'warnings', 'cancelled', 'directory_unavailable', 'history_unavailable'):
            with self.assertRaises(ValueError):
                self.comparison.capture_staff(page, dict(context, **{flag: True}))
        page.content = b'Recherche unterbrochen'
        with self.assertRaisesRegex(ValueError, 'Incomplete staff rendering'):
            self.comparison.capture_staff(page, context)

    def test_incomplete_staff(self):
        run = self.runs[0]
        for capture in (run['traces']['Q03'], dict(run['staff']['Q03'], complete=False)):
            run['staff']['Q03'] = capture
            run.pop('checksum')
            run['checksum'] = self.comparison.baseline._digest(run)
            with self.assertRaisesRegex(ValueError, 'staff/replay mismatch at Q03'):
                self.compare(*self.runs)

    def test_import_clocks_are_reported_but_holdings_still_pinned(self):
        incremental=self.runs[2]
        incremental['pins']['panel']['changed_imports']=['brigadebuecher']
        self.seal(incremental)
        self.assertEqual(self.compare(*self.runs)['changed_imports']['incremental'],['brigadebuecher'])
        incremental['pins']['comparison']['projection']='1'*64
        self.seal(incremental)
        with self.assertRaisesRegex(ValueError,'Comparison inputs differ'):
            self.compare(*self.runs)

    def test_current_registry_cannot_replace_frozen_collection(self):
        new=sorted(self.units[:-1]+['new-other'])
        self.assertNotEqual(self.units,new)
        with patch.object(self.comparison,'UNITS14',new):
            pins=self.runs[0]['pins']
            pins['comparison']['units']=new
            pins['environment']['units']={u:{} for u in new}
            with self.assertRaisesRegex(ValueError,'Unit scope differs'):
                self.comparison.resume(Path('synthetic'),pins,lambda:pins,frozen_replay=self.frozen)


if __name__ == '__main__':
    main()
