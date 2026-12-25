"""Measure the local predicate patch on a new disposable projection only.

Run from the private run directory with tuned/env/bin/python -IBu
tuned/experiments/predicate_trial.py. Requires the checked prior receipts.
"""
from datetime import datetime
import json
import os
from pathlib import Path
import runpy
import sys
import threading
from time import perf_counter


def run(root):
    build = root / 'tuned'
    retained = root / 'retained'
    sys.path[:0] = [str(build / 'tools'), str(build)]
    from experiments import search_trial as trial
    from experiments.search_trial import check, sha
    runtime = trial.validate(root, 'tuned')
    check(Path(__file__).resolve() == build / 'experiments/predicate_trial.py', 'Unexpected runner')
    check(not list(retained.glob('tuned*')), 'Preserve prior trials')
    from archive_research.config import Configuration
    Configuration.load(runtime / 'project.toml', runtime / 'machine.toml').activate()
    os.environ['DJANGO_SETTINGS_MODULE'] = 'archive_research.web.settings'
    import django
    django.setup()
    from django.db import connections
    from benchmarks import baseline_checks as checks
    from workbench_offline import restored_index, read_snapshot

    probe = runpy.run_path(str(build / 'tools/workbench-search-requests.py'))

    def path(name):
        return retained / (name + '.json')

    def read(name):
        probe['private_file'](path(name))
        return json.loads(path(name).read_bytes())

    def checked(name):
        report = read(name)
        check(report['checksum'] == probe['digest']({k: v for k, v in report.items() if k != 'checksum'}),
              'Damaged receipt ' + name)
        return report

    def save(name, value):
        probe['save'](path('tuned-' + name), value)

    reference = read('corrected')
    checks.compare(reference, read('vector'))
    previous = checked('vector-build')
    check(previous['dump'] == reference['pins']['environment']['dump_sha256'], 'Different dump')
    check(set(previous['inputs']) == {'runtime/records/evidence.json', 'runtime/project.toml',
          'runtime/machine.toml', 'retained/' + trial.CASES, 'retained/' + trial.PANEL,
          'retained/archive-manual-baseline-20261212.xlsx'}, 'Unexpected inputs')
    code = checks._code()

    def verify():
        check(all(sha(root / p) == digest for p, digest in previous['inputs'].items())
              and checks._code() == code, 'Trial inputs changed')

    verify()
    before = checked('vector-checked')
    control = checked('corrected-checked')
    probe['compare_reports'](control, before)
    photos = [spec['id'] for spec in probe['requests'](reference['pins']['topics']) if spec['mode'] == 'compare']
    check(len(photos) == 38, 'Unexpected photo count')
    metrics = dict(arm='tuned', dump=previous['dump'], inputs=previous['inputs'], code=code,
                   script=sha(Path(__file__)), projection=sha(Path(trial.__file__)))
    stop = threading.Event()

    def load(db, restore, listing):
        threading.Thread(target=trial.monitor, args=(listing.parent, stop, metrics), daemon=True).start()
        trial.install_projection(db, restore, listing, vector=True)

    def staff(suffix, selected=None):
        verify()
        name = 'tuned-' + suffix
        probe['run'](runtime, path('corrected'), path(name), retained / trial.CASES,
                     reference_checksum=reference['checksum'], dump_checksum=previous['dump'], selected=selected)
        report = checked(name)
        check(report['pins']['case_projection']['verified'] and report['complete']
              and report['base_requests'] == (len(selected) if selected else 646)
              and report['coverage']['attempted_base'] == report['base_requests'], 'Unfinished staff plan')
        print(suffix, report['coverage'], flush=True)
        return report

    started = perf_counter()
    print('Restoring isolated projection', flush=True)
    with restored_index(retained / trial.DUMP, previous['dump'], request_transactions=True, load=load) as info:
        stop.set()
        metrics['restore_seconds'] = perf_counter() - started
        with connections['workbench'].cursor() as cur:
            cur.execute("""SELECT pg_relation_size(oid),pg_total_relation_size(reltoastrelid),
                           pg_indexes_size(oid),pg_relation_size('workbench.record_german_text'),
                           pg_total_relation_size(oid) FROM pg_class WHERE oid='workbench.record'::regclass""")
            metrics['bytes'] = dict(zip(('heap', 'toast', 'indexes', 'gin', 'total'), cur.fetchone()))
        save('build', metrics)
        print('Restore verified', metrics['restore_seconds'], flush=True)
        initial = staff('photos-first', photos)
        with read_snapshot():
            checks.verify(retained / trial.PANEL, path('tuned'), info, run=True)
        replay = read('tuned')
        timing = trial.profile(replay)
        save('timings', timing)
        focus = [staff(name, trial.FOCUS) for name in ('first', 'repeat')]
        full = staff('requests')
        final = staff('photos-repeat', photos)
        verify()

    check(not list(retained.glob('iss-m2-*')), 'Disposable database remains')
    print('Removed disposable database', flush=True)
    checks.compare(reference, replay)
    diffs = {}
    for suffix, old, new in (('first', checked('vector-first'), focus[0]),
                             ('repeat', checked('vector-repeat'), focus[1]),
                             ('photos', initial, final), ('vector', before, full), ('corrected', control, full)):
        diff = probe['compare_reports'](old, new)
        save(suffix + '-diff', diff)
        diffs[suffix] = diff

    # Compare every fixed request with the corresponding complete vector sweep
    # as well. A previous timeout in a focus pass cannot count as a matched pair.
    mismatches = {}
    for name, report in zip(('first', 'repeat', 'photos-first', 'photos-repeat'), [*focus, initial, final]):
        for key, entry in report['entries'].items():
            old = before['entries'][key]
            fields = [k for k in ('request', 'type', 'sha256', 'text_sha256', 'links', 'results', 'follow')
                      if entry.get(k) != old.get(k)]
            if fields or probe['outcome'](entry) != 'complete':
                mismatches[name + '/' + key] = dict(fields=fields, outcome=probe['outcome'](entry))

    runs = [initial, full, final]
    def photo_p95(report):
        return report['summary']['compare']['p95_seconds']

    def seconds(n):
        return 'unavailable' if n is None else f'{n:.2f} s'

    def observation(report, key):
        entry = report['entries'][key + '/archive']
        return probe['outcome'](entry) + ' in ' + seconds(entry['seconds'])

    def coverage(report):
        c = report['coverage']
        return f"{c['complete']}/{c['requests']}"

    problems = {name: trial.assessment(diff) for name, diff in diffs.items()}
    review = bool(mismatches or any(any(item.values()) for item in problems.values())
                  or any(photo_p95(r) is None or photo_p95(r) > photo_p95(control) for r in runs))
    save('outcome', dict(completed=True, deployment=False, review=review, checks=problems,
                         observations=mismatches, seconds=perf_counter() - started,
                         receipts={p.name: sha(p) for p in sorted(retained.glob('tuned*.json'))}))
    diff = diffs['vector']
    control_time = checked('corrected-timings')['seconds']
    vector_time = checked('vector-timings')['seconds']
    verdict = ('Review the differences or remaining slow requests before considering adoption.'
               if review else 'The measured checks passed. Live-equivalent testing is still needed before adoption.')
    report = f"""# Isolated search follow-up

Completed {datetime.now().astimezone().isoformat(timespec='seconds')}. {verdict} No deployment.

The tuned build computes access checks that depend only on a single row during import.
The same search still checks current photo ownership, selected Paragon masters and crop
revisions at query time. Exact cosine ranking, the 12-second staff statement limit and
the broadening policy remain unchanged.

All 95 ordered traces matched. The {timing['lookups']} lookups took {seconds(timing['seconds'])}
against {seconds(vector_time)} with the stored vector alone and {seconds(control_time)} with
the corrected expression index. The {timing['broad']} broad retries took {seconds(timing['broad_seconds'])}.

| Check | First | Repeat | Full sweep |
|---|---|---|---|
| Q40 | {observation(focus[0], 'Q40')} | {observation(focus[1], 'Q40')} | {observation(full, 'Q40')} |
| Q79 | {observation(focus[0], 'Q79')} | {observation(focus[1], 'Q79')} | {observation(full, 'Q79')} |
| Requests completed | {coverage(focus[0])} | {coverage(focus[1])} | {coverage(full)} |
| Photo p95 | {seconds(photo_p95(initial))} | {seconds(photo_p95(final))} | {seconds(photo_p95(full))} |

The two photo passes completed {coverage(initial)} and {coverage(final)} requests.
The earlier sweep measured {seconds(photo_p95(control))} for the corrected application and
{seconds(photo_p95(before))} for the stored vector. The full sweep attempted 646 base requests
plus the links exposed by the views. Against the stored vector, {diff['complete_pairs']} pairs
completed, {len(diff['changes'])} changed, {len(diff['incomplete'])} were incomplete and
{len(diff['unpaired'])} were unpaired. The focused and photo passes had {len(mismatches)}
incomplete or different observations against the earlier full sweep.

The fresh projection took {seconds(metrics['restore_seconds'])} to restore. The record table,
TOAST and indexes totalled {metrics['bytes']['total']:,} bytes, a change of
{metrics['bytes']['total'] - previous['bytes']['total']:+,} bytes from the stored vector.
The socket-only database stopped and its temporary directory was removed.

The controls are retained measurements on the same frozen inputs. The operating system
cache was not flushed. The staff probe uses RequestFactory and omits HNSW, real login,
browser transport and real writes. Timings are observations on this machine.
Review [the outcome](tuned-outcome.json), [all staff differences](tuned-vector-diff.json),
[the corrected comparison](tuned-corrected-diff.json) and [the measurements](tuned-timings.json).
"""
    with (retained / 'tuned-review.md').open('x') as handle:
        handle.write(report)
        handle.flush()
        os.fsync(handle.fileno())
    print('Completed offline measurements', flush=True)


if __name__ == '__main__':
    os.umask(0o077)
    run(Path.cwd())
