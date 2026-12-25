"""The offline staff probe distinguishes response success from evidence completion."""
from pathlib import Path
import runpy
import unittest


probe = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'tools/workbench-search-requests.py'))


def entry(key, seconds, *, warnings=(), errors=0, status=200, error=None, links=()):
    return dict(request={'id': key, 'mode': 'archive', 'url': '/'}, seconds=seconds,
                warnings=list(warnings), status=status, error=error, results={},
                follow=[], links=list(links), text_sha256='text', sha256='body', sql={
                    'statement': dict(calls=1, seconds=seconds, errors=errors,
                                      error_states={'57014': errors} if errors else {})})


def receipt(entries):
    pins = dict.fromkeys(('project', 'machine', 'evidence', 'journals', 'imports', 'directory',
                          'panel', 'topics', 'route_plan', 'postgresql', 'django'), 'same')
    pins['case_projection'] = {'rows': 1, 'sha256': 'case', 'revision': 'one'}
    report = dict(pins=pins, complete=True, entries=entries)
    return dict(report, checksum=probe['digest'](report))


class SearchRequestOutcomeTests(unittest.TestCase):
    def test_http_success_with_cancelled_retry_is_partial(self):
        rows = {'Q1': entry('Q1', 42, warnings=['retry_error'], errors=1),
                'Q2': entry('Q2', 2, warnings=['Keine kompatiblen CLIP-Treffer.']),
                'Q3': entry('Q3', 9, status=503, error='HTTP 503'),
                'Q4': entry('Q4', 15, errors=1),
                'Q5': entry('Q5', 1, error='Busy')}
        report = probe['summarize'](rows)['archive']
        self.assertEqual((report['requests'], report['http_successes'], report['complete'],
                          report['partial'], report['failures']), (5, 4, 1, 2, 2))
        self.assertEqual(report['warnings'], 1)
        self.assertEqual(report['median_seconds'], 2)
        self.assertEqual(report['p95_seconds'], 2)
        self.assertEqual(report['incomplete_reasons']['SQL 57014'], 2)

    def test_comparison_uses_only_complete_pairs_and_reports_links(self):
        before = receipt({'Q1': entry('Q1', 4, links=['/lost', '/same']),
                          'Q2': entry('Q2', 42, warnings=['retry_error'], errors=1),
                          'Q3': entry('Q3', 20)})
        after = receipt({'Q1': entry('Q1', 2, links=['/same', '/new']),
                         'Q2': entry('Q2', 1), 'Q4': entry('Q4', 15)})
        report = probe['compare_reports'](before, after)
        self.assertEqual(report['complete_pairs'], 1)
        self.assertEqual(report['changed_complete_pairs'], 1)
        self.assertEqual(report['modes']['archive']['incomplete_pairs'], 3)
        self.assertEqual(report['modes']['archive']['reference']['median_seconds'], 4)
        self.assertEqual(report['modes']['archive']['candidate']['median_seconds'], 2)
        self.assertEqual(report['changes']['Q1']['dropped_links'], ['/lost'])
        self.assertEqual(report['changes']['Q1']['added_links'], ['/new'])
        self.assertEqual(report['incomplete']['Q2']['reference'], 'partial')
        self.assertEqual(set(report['unpaired']), {'Q3', 'Q4'})

    def test_capture_includes_manual_notes_vocabulary_and_single_candidate(self):
        row = dict(id='one', revision='rev', citation='Page 1', text='Reading', url='/record')
        results = probe['result_rows'](dict(case_findings=[row], other_notes=[row], vocabulary={'hits': [row]}))
        self.assertEqual(set(results), {'case_findings', 'other_notes', 'vocabulary.hits'})
        candidate, = probe['result_rows'](row, single=True)['candidate']
        self.assertEqual(candidate['key'], 'one')
        self.assertEqual(candidate['revision'], 'rev')
        self.assertEqual(candidate['citation'], 'Page 1')
        self.assertEqual(candidate['destinations'], ['/record'])
