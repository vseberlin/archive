"""Verify the frozen question set and replay study bindings on a restored index."""
from collections import Counter
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import platform
from tempfile import NamedTemporaryFile
from time import perf_counter
from zipfile import ZipFile

import django
from django.conf import settings
from django.db import connections

from ..history import authored, caption_review, study_findings
from ..search import historical
from . import evidence_search, photo_study, question_search, wf_directory


PANEL = 'efd0939ca780a7d923c03acfba7bc30b2f83923ed6eb7ed0fe80ea0ba04ff4ce'
ARCHIVE = 'def6be9eca00332a2b9062d5bd063a68e515f00264093da360a6de008124c536'
# Canonical JSON of both original 95-question exports from bacc238's grouping.
GROUPS = 'cefb26ae0680ea6c1d727793440febfd0815ed41b8d48d3b8a78a5417a28bccf'
STATUS = ('current', 'compatible', 'changed', 'ambiguous', 'missing')
FIELDS = {'sources': 'citations', 'ignored': 'dismissals'}
DOCUMENTS = historical.DOCUMENTS


def _require(condition, error):
    if not condition:
        raise ValueError(error)


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _digest(obj):
    return _sha(json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode())


def _group(questions):
    groups = {}
    for case in questions:
        kind = 'newspaper' if case['cohort'] == 'fresh' else 'photo'
        topic = groups.setdefault(case['query'], dict(
            id=f'Q{len(groups)+1:02d}', query=case['query'], kind=kind,
            goal='Welche weitere Einzelheit ist für dieses Motiv oder Thema zuverlässig belegt?',
            cases=[], seeds=[]))
        _require(kind == topic['kind'], 'Mixed cohorts in a single question')
        topic['cases'].append(case['inventory'])
        if kind == 'photo':
            topic['seeds'].append(case['source'])
    return list(groups.values())


def _topics(path):
    with path.open('rb') as handle:
        _require(hashlib.file_digest(handle, 'sha256').hexdigest() == ARCHIVE, 'Wrong evidence archive')
        with ZipFile(handle) as archive:
            manifest = json.loads(archive.read('manifest.json'))
            files = manifest['sha256']
            names = archive.namelist()
            _require(len(names) == len(set(names)) and set(names) == set(files) | {'manifest.json'}
                     and files['panel.json'] == PANEL, 'Wrong panel or member list')
            for name, digest in files.items():
                _require(_sha(archive.read(name)) == digest, 'Manifest checksum mismatch')
            panel = json.loads(archive.read('panel.json'))
    _require(manifest['snapshot'] == panel['snapshot']['fingerprint'], 'Panel snapshot mismatch')
    cases = panel['questions']
    groups = _group(cases)
    _require(len(cases) == 98 and len(groups) == 95 and _digest(groups) == GROUPS
             and Counter(t['kind'] for t in groups) == {'photo': 35, 'newspaper': 60},
             'Historical questions, order or seeds differ')
    topics = [{k: t[k] for k in ('id', 'kind', 'query', 'seeds')} for t in groups]
    return topics, dict(archive_sha256=ARCHIVE, panel_sha256=PANEL, groups_sha256=GROUPS,
                        snapshot=manifest['snapshot'], cases=len(cases), members=len(files),
                        original_heads=panel['snapshot']['heads'], original_units=panel['snapshot']['units'],
                        groups=len(topics), photo=35, newspaper=60, seeds=sum(len(t['seeds']) for t in topics))


def _journals():
    return {k: bytes(authored.Journal(k).read()) for k in ('entities', 'reviews', 'assertions')}


def _counts():
    return {field: dict.fromkeys(STATUS, 0) for field in FIELDS.values()}


def _audit(data):
    records = [r for r in map(json.loads, data.splitlines()) if r.get('kind') == 'study']
    studies = {}
    for row in records:
        studies.setdefault(row['entity'], row.get('source'))
    counts = {scope: {'before': _counts(), 'after': _counts()} for scope in ('all', 'latest')}
    unresolved, dismissed = [], {}
    checked = 0
    for entity, case in studies.items():
        rows = study_findings.history(data, case)
        _require(rows and rows[0]['entity'] == entity, 'Study could not be reopened')
        resolve = photo_study.current_evidence(case)
        for i, row in enumerate(rows):
            latest = i == len(rows) - 1
            checked += 1
            for field, label in FIELDS.items():
                for key in row['state'].get(field, {}):
                    status, revision = study_findings.binding_status(rows, i, field, key, resolve)
                    # Strict revision comparison, with the same reason for each failure.
                    strict = 'changed' if status == 'compatible' else status
                    for scope in (('all', 'latest') if latest else ('all',)):
                        counts[scope]['before'][label][strict] += 1
                        counts[scope]['after'][label][status] += 1
                    if status not in ('current', 'compatible'):
                        unresolved.append(dict(study=entity, revision=row['revision'], field=field,
                                               key=key, status=status, latest=latest))
                    elif latest and field == 'ignored':
                        seed = (case or study_findings.plan())['photos'][0]['key']
                        dismissed.setdefault(seed, {})[key] = revision
    _require(checked == len(records), 'Not every saved revision was audited')
    for field, label in FIELDS.items():
        total = sum(len(r['state'].get(field, {})) for r in records)
        for phase in ('before', 'after'):
            _require(sum(counts['all'][phase][label].values()) == total, 'Unreconciled journal totals')
    return dict(studies=len(studies), revisions=checked, counts=counts, unresolved=unresolved), dismissed


def _scan():
    streams = _journals()
    histories = {name: dict(sha256=_sha(data), events=len(data.splitlines())) for name, data in streams.items()}
    audit, dismissed = _audit(streams['entities'])
    _require((audit, dismissed) == _audit(_journals()['entities']) and streams == _journals(),
             'Inconsistent study replay or authored history changed')
    print('Study replay', audit['studies'], audit['revisions'], audit['counts']['all'], histories, flush=True)
    return histories, audit, dismissed


def _observe(profile):
    def instrument(search):
        def timed_search(query, **options):
            # Keep volatile measurements out of deterministic evidence and replay.
            timing = dict(sql_seconds=0.0, statements=0, ranked=0, ranked_seconds=0.0, rank_fetches=0)

            def measure(execute, sql, params, many, context):
                start = perf_counter()
                try:
                    return execute(sql, params, many, context)
                finally:
                    elapsed = perf_counter() - start
                    timing['sql_seconds'] += elapsed
                    timing['statements'] += 1
                    if 'ts_rank_cd' in str(sql):
                        timing['ranked'] += 1
                        timing['ranked_seconds'] += elapsed
                    elif str(sql).startswith('FETCH FORWARD 80 FROM rank_'):
                        timing['rank_fetches'] += 1
                        timing['ranked_seconds'] += elapsed

            start = perf_counter()
            with (connections['workbench'].execute_wrapper(measure),
                  connections['default'].execute_wrapper(measure)):
                rows = search(query, **options)
            profile.append(dict(timing, seconds=perf_counter() - start))
            return rows

        return timed_search
    return instrument


def _environment(info):
    for alias in ('default', 'workbench'):
        with connections[alias].cursor() as cur:
            cur.execute("""SELECT current_database(), current_setting('transaction_read_only'),
                                  current_setting('server_version'), current_setting('listen_addresses')""")
            name, readonly, version, listen = cur.fetchone()
            _require(name == info['database'] and readonly == 'on' and not listen, 'Unsafe offline target')
            cur.execute("SET LOCAL statement_timeout = '90s'")
    with connections['workbench'].cursor() as cur:
        cur.execute("SET LOCAL statement_timeout = '300s'")
        cur.execute("""SELECT u.unit, u.imported_at, u.source_counts::text, n.total
                       FROM workbench.unit_import u FULL JOIN
                         (SELECT unit, count(*) AS total FROM workbench.record GROUP BY unit) n USING(unit)
                       ORDER BY u.unit""")
        units = {unit: dict(imported=stamp.isoformat(), counts=json.loads(counts), rows=total)
                 for unit, stamp, counts, total in cur.fetchall()}
        cur.execute("SET LOCAL statement_timeout = '90s'")
    _require(len(units) == 14 and all(u and r['rows'] for u, r in units.items()), 'Incomplete archive')
    print('Archive rows', sum(r['rows'] for r in units.values()), 'units', len(units), flush=True)
    return dict(**info, units=units, postgresql=version, python=platform.python_version(),
                django=django.get_version(), models=[], ranking='German text search, no relationship candidates',
                directory_sha256=settings.PROJECT['wf_directory']['report_sha256'],
                documents=sorted(DOCUMENTS))


def _code():
    package = Path(__file__).resolve().parents[2]
    base = package.parents[1]
    files = [p for p in package.rglob('*.py') if not p.name.startswith('test_')]
    files.extend(package.rglob('*.toml'))
    files.extend(base / 'tools' / name for name in
                 ('workbench-recovery.py', 'workbench-baseline.py', 'workbench_offline.py',
                  'workbench-search-requests.py'))
    return _digest({str(p.relative_to(base)): _sha(p.read_bytes()) for p in files})


def _save(path, report):
    with NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as handle:
        temp = Path(handle.name)
        try:
            json.dump(dict(report, checksum=_digest(report)), handle, ensure_ascii=False, sort_keys=True, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def _resume(output, pins):
    if not output.exists():
        return dict(pins=pins, traces={}, scored=False, complete=False)
    stat = output.stat()
    _require(not output.is_symlink() and output.is_file() and stat.st_nlink == 1
             and stat.st_uid == os.geteuid() and not stat.st_mode & 0o077, 'Unsafe resume file')
    report = json.loads(output.read_text())
    _require(report['pins'] == pins and report['scored'] is False, 'Different baseline inputs')
    _require(report.pop('checksum') == _digest(report), 'Damaged baseline evidence')
    ids = [t['id'] for t in pins['topics']]
    traces = report['traces']
    _require(set(traces) == set(ids[:len(traces)]) and
             all(traces[t['id']]['topic'] == t for t in pins['topics'][:len(traces)]),
             'Invalid saved trace sequence')
    return report


def verify(panel, output, info, *, run=False):
    """Freeze and check A. Optional full traces stay unscored and resume only on identical inputs."""
    fingerprint = _code()
    topics, panel_info = _topics(panel)
    environment = _environment(info)
    histories, audit, dismissed = _scan()
    panel_info['changed_journals'] = [key for key, count, sha in panel_info['original_heads']
                                      if histories[key] != dict(events=count, sha256=sha)]
    panel_info['changed_imports'] = [
        unit for unit, stamp, counts in panel_info['original_units']
        if datetime.fromisoformat(environment['units'][unit]['imported']) != datetime.fromisoformat(stamp)
        or environment['units'][unit]['counts'] != json.loads(counts)]
    print('Changed since panel', panel_info['changed_journals'], panel_info['changed_imports'], flush=True)
    directory = wf_directory.snapshot()
    _require(directory and directory[1], 'Missing validated directory')
    store = caption_review.configured_store()
    _require(store is not None, 'Review history unavailable')
    corpus = evidence_search.Corpus(store, dismissed=dismissed)
    for topic in topics:
        corpus.policy(topic)  # Check every source photograph even in verification mode.
    pins = dict(panel=panel_info, environment=environment, journals=histories,
                code_sha256=fingerprint, topics=topics, audit=audit)
    report = _resume(output, pins)
    profiles = report.setdefault('profiles', {})
    # N8 maps to Q41 in the pinned panel. Only check the expected phrase after retrieval.
    probe = topics[40]
    probe_profile = []
    result = question_search.research(probe, corpus, directory[1], replay=report.get('probe'),
                                      observe=_observe(probe_profile))
    question_search.research(probe, corpus, directory[1], replay=result)
    report['probe'] = result
    report['group_lead'] = any(item['hop'] == 1 and item['scope'] == 'named_group_context'
                               and item['lead']['phrase'] == 'Kollektiv Götz Kilian'
                               for item in result['additional'])
    print('N8 direct', len(result['direct']), 'lookups', len(result['trace']),
          'named group', report['group_lead'], flush=True)
    _require(_code() == pins['code_sha256'], 'Runner changed during verification')
    _save(output, report)
    _require(report['group_lead'], 'Missing N8 group follow-up')
    if run:
        for topic in topics:
            key = topic['id']
            if key not in report['traces']:
                timings = probe_profile if topic == probe else []
                trace = result if topic == probe else question_search.research(
                    topic, corpus, directory[1], observe=_observe(timings))
                _require(len(trace['trace']) == len(timings), 'Missing lookup measurement')
                profiles[key] = timings
                report['traces'][key] = trace
                _save(output, report)
                print('Collected', key, flush=True)
        _require(set(report['traces']) == {t['id'] for t in topics}, 'Incomplete run')
        report['complete'] = True
    _require(_code() == pins['code_sha256'] and histories == _scan()[0], 'Inputs changed during verification')
    _save(output, report)
    print('Verified', len(topics), 'groups, unscored full-run traces', len(report['traces']), flush=True)


def compare(reference, candidate):
    """Only timings and the source fingerprint can differ in an optimization run."""
    for report in (reference, candidate):
        body = {k: v for k, v in report.items() if k != 'checksum'}
        _require(report['checksum'] == _digest(body), 'Damaged comparison evidence')
        _require(report['complete'] and report['scored'] is False, 'Incomplete or scored trace')
        ids = [topic['id'] for topic in report['pins']['topics']]
        _require(len(ids) == 95 and list(report['traces']) == list(report['profiles']) == ids,
                 'Missing or out-of-order traces or profiles')
        for key in ids:
            trace = report['traces'][key]
            _require(len(trace['trace']) == len(report['profiles'][key]) == trace['budget']['lookups'],
                     'Missing lookup measurement')
    def inputs(report):
        return {k: v for k, v in report['pins'].items() if k != 'code_sha256'}

    _require(inputs(reference) == inputs(candidate), 'Comparison inputs differ')
    changed = [key for key in ids if reference['traces'][key] != candidate['traces'][key]]
    _require(not changed, f'Ordered evidence differs on {changed}')
    _require(reference['probe'] == candidate['probe'] and reference['group_lead'] and candidate['group_lead'],
             'Named group probe differs')
    print('Identical ordered question evidence', len(ids), flush=True)
