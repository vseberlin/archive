"""Compare two installed builds in a private sandbox with one frozen search panel.

Run with -I -B and the corrected interpreter. The vector interpreter receives
the checksum of the completed corrected replay. Neither process uses a live
socket, an editable installation or a second search implementation.
"""
import argparse
from hashlib import file_digest
import json
import os
from pathlib import Path
import runpy
import signal
import subprocess
import sys
import threading
from time import perf_counter
import tomllib

FOCUS = [f'Q{i}/archive' for i in (40, 67, 48, 61, 63, 68, 79)] + [
    f'Q{i}/seed1/study-Lokal' for i in (15, 17, 18, 23)]
DUMP = 'pregraph-20261222-index.dump'
PANEL = 'search-expansion-20261221-evidence.zip'
CASES = 'obsolete-20261222-pilot.sqlite3'


def check(condition, message):
    if not condition:
        raise ValueError(message)


def sha(path):
    with path.open('rb') as handle:
        return file_digest(handle, 'sha256').hexdigest()


def validate(root, arm):
    check(sys.flags.isolated and os.geteuid() and '/issarchive.slice/' in Path('/proc/self/cgroup').read_text(),
          'Use the archive guard and isolated Python')
    check(root.is_absolute() and root.resolve() == root and root.parent == Path.home() / 'archive-local/sandbox',
          'Select a direct child of the private sandbox')
    for path in (root, root / 'runtime', root / 'retained'):
        check(path.is_dir() and path.resolve() == path and path.stat().st_uid == os.geteuid()
              and path.stat().st_mode & 0o077 == 0, 'Unsafe trial directory')
    import archive_research
    prefix = root / arm / 'env'
    check(prefix == Path(sys.prefix) == prefix.resolve()
          and Path(archive_research.__file__).resolve().is_relative_to(prefix),
          'Use the installed build for this arm')
    runtime = root / 'runtime'
    machine = tomllib.loads((runtime / 'machine.toml').read_text())
    db = machine['workbench']
    check(machine['runtime_root'] == db['django_runtime'] == str(runtime)
          and db['review_root'] == str(runtime / 'workbench-reviews')
          and db['socket_directory'] == str(root / 'never-connect') and not (root / 'never-connect').exists()
          and db['database'] == 'archive_workbench_test_unbound' and db['port'] == 55437,
          'The private runtime must have an unbound test database')
    for key in ('records', 'exports', 'cache', 'sample', 'workbench-reviews'):
        path = runtime / key
        check(path.is_dir() and path.resolve() == path, 'Redirected trial directory')
    for file in ('machine.toml', 'project.toml'):
        check((runtime / file).resolve() == runtime / file, 'Redirected trial settings')
    return runtime


def install_projection(db, restore, listing, *, vector):
    """Only invoked after the recovery guard verifies its new, empty PG17 target."""
    if vector:
        lines = listing.read_text().splitlines()
        indexes = [line for line in lines if ' INDEX workbench record_german_text ' in line]
        check(len(indexes) == 1, 'Expected exactly one expression index')
        listing.write_text(''.join(line + '\n' for line in lines if line not in indexes))
    restore('--section=pre-data')
    if vector:
        db.execute("""ALTER TABLE workbench.record ADD COLUMN search_vector tsvector
                      GENERATED ALWAYS AS (to_tsvector('german'::regconfig, search_text)) STORED""")
    restore('--section=data')
    restore('--section=post-data')
    if vector:
        db.execute("""CREATE INDEX record_german_text ON workbench.record
                      USING gin (search_vector) WHERE search_text <> ''""")
    index, valid = db.execute("""SELECT pg_get_indexdef(indexrelid), indisvalid FROM pg_index
                                 WHERE indexrelid='workbench.record_german_text'::regclass
                                 AND indrelid='workbench.record'::regclass""").fetchone()
    check(valid and 'USING gin' in index and "search_text <> ''" in index, 'Wrong GIN definition')
    if vector:
        definition = db.execute("""SELECT attgenerated,pg_get_expr(adbin,adrelid)
            FROM pg_attribute JOIN pg_attrdef ON (attrelid,attnum)=(adrelid,adnum)
            WHERE attrelid='workbench.record'::regclass AND attname='search_vector'""").fetchone()
        check('USING gin (search_vector)' in index and definition ==
              ('s', "to_tsvector('german'::regconfig, search_text)"), 'Wrong generated vector')
    else:
        check("to_tsvector('german'::regconfig, search_text)" in index, 'Missing expression index')


def profile(report):
    rows = [(step, timer) for key, trace in report['traces'].items()
            for step, timer in zip(trace['trace'], report['profiles'][key], strict=True)]
    broad = [(s, t) for s, t in rows if ' OR ' in s['query']]
    result = dict(lookups=len(rows), seconds=sum(t['seconds'] for s, t in rows),
                  broad=len(broad), broad_seconds=sum(t['seconds'] for s, t in broad),
                  examined=sum(s['examined'] for s, t in broad),
                  eligible=sum(s['screening'].get('eligible', 0) for s, t in broad),
                  accepted=sum(len(s['accepted']) for s, t in broad),
                  ranked_rows=sum(t.get('raw_rank_rows', 0) for s, t in broad),
                  decode_seconds=sum(t.get('decode_seconds', 0) for s, t in broad), stages={})
    for _, timer in broad:
        for name, stats in timer.get('stages', {}).items():
            bucket = result['stages'].setdefault(name, {})
            for key, value in stats.items():
                bucket[key] = bucket.get(key, 0) + value
    return result


def compare_correction(checks, original, fixed):
    """Preserve every delta. Only diagnostic changes may pass unattended."""
    checks.compare(original, original)
    checks.compare(fixed, fixed)
    for key, value in original['pins'].items():
        if key != 'code_sha256':
            check(fixed['pins'][key] == value, 'Changed replay input ' + key)
    def evidence(trace):
        # The new trace also records the list of independently checked parents.
        # All actual paths, lookups, screening counts and budgets remain significant.
        return dict(trace, trace=[{k: v for k, v in step.items()
                                  if k not in ('parents', 'accepted_parent_indexes')}
                                 for step in trace['trace']])

    changes = {}
    for key, before in original['traces'].items():
        after = fixed['traces'][key]
        if before != after:
            changes[key] = dict(fields=[f for f in before if before[f] != after[f]],
                                evidence_changed=evidence(before) != evidence(after),
                                before=before, after=after)
    return changes


def monitor(directory, stop, metrics):
    while not stop.is_set():
        size = 0
        for parent, _, names in os.walk(directory):
            for name in names:
                try:
                    size += (Path(parent) / name).stat().st_blocks * 512
                except FileNotFoundError:
                    pass
        metrics['peak_sampled_bytes'] = max(metrics.get('peak_sampled_bytes', 0), size)
        stop.wait(10)


def vector_run(command):
    # The recovery context handles TERM and stops its socket-only PostgreSQL.
    with subprocess.Popen(command, start_new_session=True) as child:
        try:
            status = child.wait(timeout=21600)
        except BaseException:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=90)
                except subprocess.TimeoutExpired:
                    os.killpg(child.pid, signal.SIGKILL)
                    child.wait()
            raise
        check(status == 0, f'Vector run exited with status {status}')


def assessment(diff):
    return dict(changed=list(diff['changes']), missing=[k for k, pair in diff['unpaired'].items()
                                                      if pair['candidate'] is None],
                regressed=[k for k, pair in diff['incomplete'].items()
                           if pair['reference'] == 'complete' and pair['candidate'] != 'complete'],
                incomplete=[k for k, pair in diff['incomplete'].items() if pair['candidate'] != 'complete'])


def run(root, dump_sha, vector_reference=None):
    arm = 'vector' if vector_reference else 'corrected'
    runtime = validate(root, arm)
    retained = root / 'retained'
    build = root / arm
    sys.path[:0] = [str(build / 'tools'), str(build)]
    from archive_research.config import Configuration
    Configuration.load(runtime / 'project.toml', runtime / 'machine.toml').activate()
    os.environ['DJANGO_SETTINGS_MODULE'] = 'archive_research.web.settings'
    import django
    django.setup()
    from django.db import connections
    from benchmarks import baseline_checks as checks
    from workbench_offline import restored_index, read_snapshot

    probe = runpy.run_path(str(build / 'tools/workbench-search-requests.py'))
    def receipt(name):
        return retained / (name + '.json')

    def read(name):
        path = receipt(name)
        probe['private_file'](path)
        return json.loads(path.read_bytes())

    def save(name, value):
        probe['save'](receipt(name), value)

    def inputs():
        paths = [runtime / name for name in ('project.toml', 'machine.toml', 'records/evidence.json')]
        paths += [retained / CASES, retained / PANEL, retained / 'archive-manual-baseline-20261212.xlsx']
        return {str(p.relative_to(root)): sha(p) for p in paths}

    frozen = inputs()
    code = checks._code()
    metrics = dict(arm=arm, dump=dump_sha, code=code, inputs=frozen, script=sha(Path(__file__)))
    reference = read('pregraph-20261223-profile')
    check(reference['checksum'] == probe['REFERENCE'], 'Unexpected historical reference')
    original = read('original')
    checks.compare(reference, original)
    if vector_reference:
        corrected = read('corrected')
        check(corrected['checksum'] == vector_reference, 'Corrected reference changed')
        checks.compare(corrected, corrected)
    stop = threading.Event()

    def load(db, restore, listing):
        threading.Thread(target=monitor, args=(listing.parent, stop, metrics), daemon=True).start()
        install_projection(db, restore, listing, vector=bool(vector_reference))

    started = perf_counter()
    print('Restoring', arm, flush=True)
    with restored_index(retained / DUMP, dump_sha, request_transactions=True, load=load) as info:
        stop.set()
        metrics['restore_seconds'] = perf_counter() - started
        with connections['workbench'].cursor() as cur:
            cur.execute("""SELECT pg_relation_size(oid),pg_total_relation_size(reltoastrelid),
                           pg_indexes_size(oid),pg_relation_size('workbench.record_german_text'),
                           pg_total_relation_size(oid) FROM pg_class WHERE oid='workbench.record'::regclass""")
            metrics['bytes'] = dict(zip(('heap', 'toast', 'indexes', 'gin', 'total'), cur.fetchone()))
        save(arm + '-build', metrics)
        def staff(suffix, selected=None):
            check(inputs() == frozen and checks._code() == code, 'Trial inputs changed')
            report = probe['run'](runtime, receipt('corrected'), receipt(arm + '-' + suffix),
                                  retained / CASES, reference_checksum=corrected['checksum'],
                                  dump_checksum=info['dump_sha256'], selected=selected)
            check(report['pins']['case_projection']['verified'] and report['complete']
                  and report['base_requests'] == (len(selected) if selected else 646),
                  'Incomplete staff panel or unverified case snapshot')
            print(arm, suffix, report['coverage'], flush=True)
        with read_snapshot():
            checks.verify(retained / PANEL, receipt(arm), info, run=True)
        trace = read(arm)
        save(arm + '-timings', profile(trace))
        if vector_reference:
            checks.compare(corrected, trace)
        else:
            changes = compare_correction(checks, original, trace)
            save('evidence-diff', dict(changes=changes, original=original['checksum'], corrected=trace['checksum']))
            check(not any(item['evidence_changed'] for item in changes.values()),
                  'Changed evidence needs review before timing the vector')
            corrected = trace
            receipt('corrected').chmod(0o400)

        # A, B, B, A. Caches are never flushed on this shared machine.
        staff('first', FOCUS)
        if not vector_reference:
            vector_run([root / 'vector/env/bin/python', '-IBu', Path(__file__).resolve(),
                            '--root', root, '--dump-sha256', dump_sha,
                            '--vector-reference', corrected['checksum']])
        staff('repeat', FOCUS)
        staff('requests')
        check(inputs() == frozen and checks._code() == code, 'Trial inputs changed')
        if not vector_reference:
            results = {}
            for suffix in ('first', 'repeat', 'requests'):
                diff = probe['compare_reports'](read('corrected-' + suffix), read('vector-' + suffix))
                save(suffix + '-diff', diff)
                results[suffix] = assessment(diff)
            staff_diff = probe['compare_reports'](read('original-requests'), read('corrected-requests'))
            save('staff-diff', staff_diff)
            results['staff'] = assessment(staff_diff)
            original_size, trial_size = (read(name + '-build')['bytes'] for name in ('corrected', 'vector'))
            delta = {key: trial_size[key] - size for key, size in original_size.items()}
            review = any(any(r.values()) for r in results.values())
            save('outcome', dict(status='review' if review else 'measured', deployment=False,
                                 storage_delta_bytes=delta, checks=results,
                                 limitations=['RequestFactory, no HNSW, no cache flush, no live changes',
                                              'First and repeat are observations, not controlled cold starts']))
    if not vector_reference and review:
        print('Measured. Evidence or coverage differences require review. No deployment.', flush=True)
        raise SystemExit(2)
    print('Removed disposable database', arm, flush=True)


if __name__ == '__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--dump-sha256', required=True)
    parser.add_argument('--vector-reference')
    args = parser.parse_args()
    run(args.root, args.dump_sha256, args.vector_reference)
