"""Verify the frozen question set and replay study bindings on a restored index."""
from collections import Counter
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import platform
import re
from tempfile import NamedTemporaryFile
from zipfile import ZipFile

import django
from django.conf import settings
from django.db import connections

from ..history import authored, caption_review, study_findings
from ..search import archive_search, historical, text_evidence, workbench_records
from . import offline_baseline, page_readings, photo_study, photo_suggestions, wf_directory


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


def _source(row):
    """Collapse scans across units and keep different pages of one PDF separate."""
    payload = row['payload']
    src = archive_search.source_of(row)
    if row['unit'] == 'trafo' and payload.get('related_source_map'):
        src = payload.get('related_source') or src
    if row['unit'] == 'tfa' and row['kind'] == 'catalogue.objects':
        src = dict(sha256=payload['metadata'].get('master_sha256'))
    digest = (src.get('sha256') or '').removeprefix('sha256:')
    if len(digest) == 64:
        return 'bytes', digest, src.get('page'), src.get('frame') or 0
    return photo_suggestions._leaf(dict(row, path=src.get('path'), page=src.get('page')))


class Corpus:
    """Expose document text only. No link, assertion or old output is a retrieval input."""

    def __init__(self, names, dismissed):
        self.names = names
        self.dismissed = dismissed
        self.store = caption_review.configured_store()
        _require(self.store is not None, 'Review history unavailable')
        self.photos = {}

    def photo(self, key):
        if key not in self.photos:
            self.photos[key] = workbench_records.get_photo(key)
        return self.photos[key]

    def _resolve(self, row):
        if row['kind'] not in DOCUMENTS:
            return None
        if row['kind'] in page_readings.KINDS:
            try:
                source = page_readings.source(row)
            except (ValueError, KeyError, TypeError):
                return None
            if not self.store.has_page_reading(row['unit'], source):
                return row
        return photo_suggestions._current(row, self.store)

    def identity(self, row):
        key = row['payload'].get('object_key')
        if row['unit'] == 'tfa' and key and (owner := self.photo(key)):
            return _source(dict(owner, unit='tfa', kind='catalogue.objects'))
        return _source(row)

    def policy(self, topic):
        filters, blocked, keys, crops = [], set(), set(), set()
        for seed in topic['seeds']:
            filters.append(archive_search._photo_filter(seed, seed=self.photo(seed)))
            for key in self.dismissed.get(seed, {}):
                keys.add(key)
                if key.startswith('wf-sender:region:'):
                    crop = workbench_records.get_crop(key)
                    _require(crop, 'Dismissed crop missing from frozen archive')
                    crops.add(crop['payload']['crop']['member_sha256'])
                elif row := archive_search.lookup(key):
                    blocked.add(self.identity(row))
                    if archive_search.photo_eligible(row):
                        filters.append(archive_search._photo_filter(key, seed=row))

        def exclude(row):
            payload = row['payload']
            if keys.intersection((row['key'], payload.get('prior_record'), payload.get('region_key'),
                                  payload.get('object_key'), payload.get('page_key'))):
                return True
            if crops and (payload.get('crop') or {}).get('member_sha256') in crops:
                return True
            if blocked and self.identity(row) in blocked:
                return True
            if not filters:
                return False
            owner = payload.get('object_key')
            photo = self.photo(owner) if row['unit'] == 'tfa' and owner else None
            return any(test(row) or (photo and test(dict(photo, unit='tfa', kind='catalogue.objects')))
                       for test in filters)
        return exclude

    def _search(self, query, *, limit, exclude):
        # A corrected name may be wholly absent from the raw index. Use the
        # reading keys only, then validate each source and revision in _resolve.
        keys = {}
        # The correction journal does literal lookups, unlike the index.
        # Check each generated OR branch, keeping quoted names indivisible.
        for term in re.findall(r'"([^"]+)"', query) or query.split(' OR '):
            code = text_evidence.full_code(term)
            for form in text_evidence.code_forms(code) if code else (term,):
                for line in self.store.iter_transcriptions(form):
                    keys[line['passage_key']] = None
                for page in self.store.iter_page_hits(form):
                    keys[page['evidence']['key']] = None
        corrected = {}
        for key in keys:
            raw = archive_search.lookup(key)
            current = self._resolve(raw) if raw else None
            if current and current.get('correction') and not exclude(raw):
                corrected[key] = raw
                if len(corrected) == limit:
                    break
        remaining = limit - len(corrected)
        rows = archive_search.text_hits(query, limit=remaining,
                                        exclude=lambda r: r['kind'] not in DOCUMENTS or r['key'] in corrected or exclude(r))
        return [*corrected.values(), *rows]

    def run(self, topic, replay=None):
        return offline_baseline.run_topic(topic, search=self._search, names=self.names, resolve=self._resolve,
                                          identity=self.identity, exclude=self.policy(topic), replay=replay)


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
                 ('workbench-recovery.py', 'workbench-baseline.py', 'workbench_offline.py'))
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
    corpus = Corpus(directory[1], dismissed)
    for topic in topics:
        corpus.policy(topic)  # Check every source photograph even in verification mode.
    pins = dict(panel=panel_info, environment=environment, journals=histories,
                code_sha256=fingerprint, topics=topics, audit=audit)
    report = _resume(output, pins)
    # N8 maps to Q41 in the pinned panel. Only check the expected phrase after retrieval.
    probe = topics[40]
    result = corpus.run(probe, replay=report.get('probe'))
    corpus.run(probe, replay=result)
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
                report['traces'][key] = result if topic == probe else corpus.run(topic)
                _save(output, report)
                print('Collected', key, flush=True)
        _require(set(report['traces']) == {t['id'] for t in topics}, 'Incomplete run')
        report['complete'] = True
    _require(_code() == pins['code_sha256'] and histories == _scan()[0], 'Inputs changed during verification')
    _save(output, report)
    print('Verified', len(topics), 'groups, unscored full-run traces', len(report['traces']), flush=True)
