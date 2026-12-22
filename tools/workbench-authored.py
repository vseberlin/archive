"""One-time M2 cutover and isolated restore checks. Run in the guarded Django shell."""
from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import runpy
import subprocess
from types import SimpleNamespace
from unittest.mock import patch
import tomllib

from django.conf import settings
from django.db import connections, transaction
from django.test import override_settings

from archive_research.common import ReviewError, atomic_write, file_lock, plain_file, require
from archive_research.web.history import authored, caption_review, entity_findings, records
from archive_research.web.ui import baseline
from archive_research.web.research import entities
from archive_research.web.history import workbench_reviews as reviews

recovery = runpy.run_path(str(Path(__file__).with_name('workbench-recovery.py')))
REQUEST = SimpleNamespace(user=SimpleNamespace(is_staff=True))
DB = 'workbench'


def sources():
    require(not authored.enabled(), 'Already switched')
    store = caption_review.configured_store()
    require(store and store.backend is None, 'Expected legacy review files')
    assertions = records._record_bytes()
    records.validate_records(*assertions)
    data = store._read()
    reviews._load_history(data)
    with transaction.atomic(using=DB), connections[DB].cursor() as cur:
        cur.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        seeds = entity_findings.initial_entities(REQUEST)
    return dict(assertions=assertions[1], reviews=data, entities=seeds)


def new_config(name, dest):
    return dict(cutover=datetime.now(timezone.utc).isoformat(), database=name, backup=str(dest))


def snapshot():
    return {name: authored.Journal(name).read() for name in ('assertions', 'reviews', 'entities')}


def verify(expected):
    require(snapshot() == expected, 'History differs from original bytes')
    records.validate_records((settings.RUNTIME_ROOT / 'records/evidence.json').read_bytes(), expected['assertions'])
    reviews._load_history(expected['reviews'])
    with connections[DB].cursor() as cur:
        cur.execute('SELECT stream,legacy_count,legacy_size,legacy_sha256 FROM workbench.authored_stream')
        headers = cur.fetchall()
        require(len(headers) == 3, 'Unexpected source count')
        for stream, count, size, checksum in headers:
            data = expected[stream][:size]
            require(len(data.splitlines()) == count and sha256(data).hexdigest() == checksum,
                    'Lost legacy position or digest')


@contextmanager
def temporary_connection(root, name, config):
    previous = connections[DB]
    test = recovery['connect_test'](root, name)
    try:
        connections[DB] = test
        with override_settings(PROJECT=dict(settings.PROJECT, authored_history=dict(config, database=name))):
            yield test
    finally:
        connections[DB] = previous
        recovery['detach'](test)


def restore(root, cfg, dump, expected):
    with temporary_connection(root, recovery['RESTORE'], cfg) as db:
        with db.cursor() as cur:
            cur.execute("SELECT to_regnamespace('workbench')")
            require(cur.fetchone()[0] is None, 'Restore target already populated')
            cur.execute('CREATE SCHEMA workbench')
        subprocess.run(authored.pg_command('pg_restore', db.settings_dict)
                       + ['--no-owner', '--no-acl', '--exit-on-error', '--single-transaction', str(dump)],
                       check=True, timeout=60)
        verify(expected)
        require(records._record_bytes()[1] == expected['assertions']
                and caption_review.configured_store()._read() == expected['reviews'], 'Wrong read path')
        print('Verified restored decisions', {k: len(v.splitlines()) for k, v in expected.items()}, flush=True)


def initialize(data, cfg):
    with transaction.atomic(using=DB), connections[DB].cursor() as cur:
        cur.execute("SELECT pg_advisory_xact_lock(hashtext('iss_archive_workbench_import'))")
        authored.initialize(cur, data, cfg['cutover'])
        verify(data)


def stage(data, latest, fixed):
    """Resume a pre-activation interruption only if both locked journals still match."""
    db = connections[DB]
    require(not any(p.is_symlink() for p in (fixed, latest)), 'Unsafe backup target')
    with db.cursor() as cur:
        cur.execute("SELECT to_regclass('workbench.authored_stream'), to_regclass('workbench.authored_entry')")
        tables = cur.fetchone()
        if not any(tables):
            require(not (fixed.exists() or latest.exists()), 'Unexpected existing backup')
            cfg = new_config(db.settings_dict['NAME'], latest)
        else:
            require(all(tables), 'Incomplete authored tables')
            cur.execute("SELECT DISTINCT cutover FROM workbench.authored_stream")
            times = cur.fetchall()
            require(len(times)==1, 'Invalid cutover time')
            cfg = new_config(db.settings_dict['NAME'], latest)
            cfg['cutover'] = times[0][0].isoformat()
    with override_settings(PROJECT=dict(settings.PROJECT, authored_history=cfg)):
        if not any(tables):
            initialize(data, cfg)
        verify(data)
        if fixed.exists():
            require(fixed.is_file() and fixed.stat().st_mode & 0o077 == 0, 'Unsafe backup')
            digest = sha256(fixed.read_bytes()).hexdigest()
        else:
            require(not latest.exists(), 'No initial backup')
            digest = authored.backup(fixed)
        if latest.exists():
            require(latest.is_file() and latest.stat().st_mode & 0o077 == 0
                    and sha256(latest.read_bytes()).hexdigest()==digest, 'Divergent backup')
    return cfg, digest


def rehearse():
    data = sources()
    old_store = caption_review.configured_store()
    cfg = settings.PROJECT['reproduction_example']
    sample = recovery['evidence'](cfg)
    with recovery['isolated']() as root:
        dest = root / 'decisions.dump'
        conf = new_config(recovery['SOURCE'], dest)
        with temporary_connection(root, recovery['SOURCE'], conf) as test:
            with test.cursor() as cur:
                cur.execute('CREATE SCHEMA workbench')
                cur.execute('CREATE EXTENSION vector')
                from archive_research.web.ingest.postgres_projection import initialize as init_records
                init_records(cur)
                for row in sample['rows'].values():
                    cur.execute("""INSERT INTO workbench.record
                                 (unit,kind,record_key,payload,search_text,embedding,vector_space,content_sha256)
                                 VALUES (%s,%s,%s,%s::jsonb,%s,%s::vector,%s,%s)""", row)
            fixed = root / 'initial.dump'
            conf, first = stage(data, dest, fixed)
            resumed, second = stage(data, dest, fixed)
            require(first == second and conf == resumed, 'Inconsistent interrupted cutover')
            # A process which predates activation must recheck the switch inside its lock.
            tmp_marker = root / 'activation.json'
            atomic_write(tmp_marker, entity_findings.line(conf))
            legacy_config = {k:v for k,v in settings.PROJECT.items() if k != 'authored_history'}
            with override_settings(PROJECT=legacy_config), patch.object(authored, 'marker', return_value=tmp_marker):
                verify(data)
                try:
                    old_store._read()
                except ReviewError:
                    pass
                else:
                    raise RuntimeError('Previously opened legacy store remained active')
            settings.PROJECT['authored_history'] = conf
            authority = records._record_bytes()
            _, _, current, token = records.validate_records(*authority)
            original = next(row for row in current if row['relation']=='research_assessment')
            modified = dict(original, review='unresolved', reviewer='rehearsal',
                            reviewed_at=datetime.now(timezone.utc).isoformat(),
                            change_kind='review', supersedes_revision=original['revision'],
                            revision=original['revision']+1, based_on_revision=token)
            with patch.object(records, '_project') as projection:
                records._append_record(authority, modified)
                projection.assert_called_once()
            require(records._record_bytes()[1].startswith(data['assertions']), 'Assertion prefix lost')
            require(records.snapshot()[1][-1] == modified, 'Wrong assertion source')
            store = caption_review.configured_store()
            require(store.backend is not None, 'Legacy writer selected')
            evidence = sample['review']['evidence']
            state = store.baseline(evidence)
            old = state['current']
            args = dict(author='rehearsal', binding=state['binding'], revision=state['revision'],
                        status=old['status'], finding='Disposable correction', citation=old['citation'],
                        comparison=old['comparison'])
            saved = store.save_baseline(evidence, **args)
            require(saved['revision'] == state['revision']+1 and dest.is_file(), 'No correction or backup')
            require(store.save_baseline(evidence, **args) == saved, 'Retry changed decision')
            try:
                store.save_baseline(evidence, **dict(args, author='other'))
            except reviews.ReviewConflict:
                pass
            else:
                raise RuntimeError('Stale save accepted')
            from archive_research.web.research import reproduction
            pair = reproduction.investigate(sample_proof(cfg), cfg['catalogue_term'])
            card = entities.equipment(REQUEST, {'trail': pair})
            entry = entity_findings.attach(card, data['entities'])
            for n in range(2):
                fields = (REQUEST, card['key'], n, entry['binding'], 'Test ' + str(n), 'open', 'rehearsal')
                entity_findings.save(*fields)
                entity_findings.save(*fields)
            with test.cursor() as cur:
                cur.execute("UPDATE workbench.record SET content_sha256=repeat('0',64) WHERE record_key=%s",
                            [sample['keys']['control']])
            try:
                entity_findings.save(REQUEST, card['key'], 2, entry['binding'], 'Stale', 'supported', 'second')
            except reviews.ReviewConflict:
                pass
            else:
                raise RuntimeError('Changed comparison evidence was accepted')
            expected = snapshot()
            require(len(expected['entities'].splitlines()) == len(data['entities'].splitlines())+2,
                    'Duplicate or missing notes')
            try:
                entity_findings.save(REQUEST, card['key'], 0, entry['binding'], 'Stale', 'open', 'second')
            except reviews.ReviewConflict:
                pass
            else:
                raise RuntimeError('Stale note accepted')
            verify(expected)
        restore(root, conf, dest, expected)
    require(sources() == data, 'Pilot changed during test')
    print('Isolated writer test passed. No legacy bytes changed.')


def sample_proof(cfg):
    from archive_research.web.research.reproduction import receipt
    return receipt(cfg)


def cutover():
    """Stop the prior loopback writer first. Activate only after a fresh independent restore."""
    import socket
    import os
    require('/issarchive.slice/' in Path('/proc/self/cgroup').read_text() and os.geteuid()!=0,
            'Guarded operator process required')
    db = connections[DB]
    require(db.settings_dict['NAME']=='archive_workbench' and not authored.enabled(), 'Wrong database or active writer')
    root = settings.RUNTIME_ROOT
    project = plain_file(Path(settings.PROJECT_FILE))
    require(project == root/'project.toml' and root.name=='runtime', 'Unexpected project file')
    before = project.read_bytes()
    require(tomllib.loads(before.decode()) == settings.PROJECT, 'Project changed')
    store = caption_review.configured_store()
    folder = root.parent/'retained'
    fixed = folder/'archive-authored-cutover-20261216.dump'
    latest = folder/'archive-authored-latest.dump'
    with socket.socket() as sock, file_lock(root/'records/.research.lock'), file_lock(store.root/(reviews.HISTORY_NAME+'.lock')):
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(('127.0.0.1',8785))
        data = sources()
        cfg, digest = stage(data, latest, fixed)
        with recovery['isolated']() as temp:
            restore(temp, cfg, fixed, data)
        require(sources() == data and project.read_bytes()==before, 'Sources changed before activation')
        require(sha256(fixed.read_bytes()).hexdigest()==digest, 'Backup changed')
        with override_settings(PROJECT=dict(settings.PROJECT, authored_history=cfg)):
            verify(data)
        if not latest.exists():
            atomic_write(latest, fixed.read_bytes())
        require(sha256(latest.read_bytes()).hexdigest()==digest, 'Latest backup differs')
        require(not authored.enabled(), 'Unexpected writer activation')
        atomic_write(authored.marker(), entity_findings.line(cfg))
        verify(data)
    print('Activated',cfg['cutover'],digest,flush=True)
