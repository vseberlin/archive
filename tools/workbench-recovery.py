"""M2 rehearsal only. Never creates objects in the configured workbench database."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import threading
import time
from types import SimpleNamespace

import psycopg
from django.conf import settings
from django.db import connections, transaction

from archive_research.extract_import import iter_extract_rows
from archive_research.workbench_inputs import _Holdings, _catalogue
from archive_research.web.ui import baseline
from archive_research.web.research import baseline_evidence, entities, reproduction
from archive_research.web.history import caption_review
from archive_research.web.ingest import postgres_projection
from archive_research.web.ui import workbench_media
from archive_research.web.history.workbench_reviews import ReviewConflict

BIN = Path('/usr/lib/postgresql/17/bin')
SOURCE = 'archive_workbench_test_finding'
RESTORE = 'archive_workbench_test_recovered'
PORT = 55437
ALIAS = 'workbench_test'
COLUMNS = 'unit,kind,record_key,payload::text,search_text,embedding::text,vector_space,content_sha256'


def check(ok, message):
    if not ok:
        raise RuntimeError(message)


def digest(data):
    return sha256(data).hexdigest()


def pg(name, *args, **kwargs):
    return subprocess.run([BIN / name, *args], check=True, timeout=90, **kwargs)


def target(root, name):
    check(name in ('postgres', SOURCE, RESTORE), 'Unexpected rehearsal database')
    return dict(host=str(root), port=PORT, dbname=name, connect_timeout=3)


def verify_target(conn, root, name):
    with conn.cursor() as cur:
        cur.execute("""SELECT current_database(), current_setting('data_directory'),
                          current_setting('listen_addresses'), inet_server_addr(), current_setting('server_version_num')""")
        db, data, listen, address, version = cur.fetchone()
        check((db, data, listen, address) == (name, str(root / 'data'), '', None)
              and 170000 <= int(version) < 180000, 'Wrong database, server or socket')


@contextmanager
def isolated(*, directory='/tmp'):
    """Private, non-networked child process. Exit before removing its exclusive temporary tree."""
    check(os.geteuid() != 0 and '/issarchive.slice/' in Path('/proc/self/cgroup').read_text(),
          'Launch as the operator via the archive guard')
    check(not any(k.startswith('PG') for k in os.environ), 'Remove PostgreSQL environment overrides')
    def terminate(signum, frame):
        raise SystemExit(128 + signum)

    temp = tempfile.TemporaryDirectory(prefix='iss-m2-', dir=directory, delete=False)
    tmp = temp.name
    server = None
    previous = signal.signal(signal.SIGTERM, terminate)
    try:
        root = Path(tmp)
        check(root.stat().st_mode & 0o777 == 0o700, 'Temporary socket directory is not private')
        data = root / 'data'
        pg('initdb', '-D', data, '--auth-local=peer', '--auth-host=reject', '--locale=C.UTF-8',
           '--no-instructions', stdout=subprocess.DEVNULL)
        with (root / 'server.log').open('wb') as log:
            server = subprocess.Popen([BIN / 'postgres', '-D', data, '-k', tmp, '-h', '',
                                       '-p', str(PORT), '-c', 'shared_buffers=32MB'],
                                      stdout=log, stderr=subprocess.STDOUT)
            try:
                for _ in range(150):
                    check(server.poll() is None, 'Temporary PostgreSQL exited unexpectedly')
                    try:
                        admin = psycopg.connect(**target(root, 'postgres'), autocommit=True)
                        break
                    except psycopg.OperationalError:
                        time.sleep(.1)
                else:
                    raise RuntimeError('Temporary PostgreSQL unavailable')
                with admin:
                    verify_target(admin, root, 'postgres')
                    for db in (SOURCE, RESTORE):
                        admin.execute(psycopg.sql.SQL('CREATE DATABASE {} TEMPLATE template0').format(
                            psycopg.sql.Identifier(db)))
                yield root
            finally:
                signal.signal(signal.SIGTERM, signal.SIG_IGN)
                try:
                    connections.close_all()
                finally:
                    if server.poll() is None:
                        server.send_signal(signal.SIGINT)
                    try:
                        status = server.wait(timeout=20)
                    except subprocess.TimeoutExpired:
                        server.send_signal(signal.SIGQUIT)
                        server.wait(timeout=10)
                        raise
                    check(status == 0, 'Temporary PostgreSQL failed to stop cleanly')
    finally:
        try:
            if server is None or server.poll() is not None:
                temp.cleanup()
        finally:
            signal.signal(signal.SIGTERM, previous)
    check(not root.exists(), 'Temporary database files remain')


def connect_test(root, name):
    opts = target(root, name)
    check(name in (SOURCE, RESTORE) and name != settings.DATABASES['workbench']['NAME'],
          'Refusing configured database')
    connections.databases[ALIAS] = dict(connections['workbench'].settings_dict,
                                       NAME=name, HOST=opts['host'], PORT=PORT,
                                       USER='', PASSWORD='', OPTIONS={})
    conn = connections[ALIAS]
    verify_target(conn, root, name)
    return conn


def evidence(config):
    """Use one read-only projection snapshot and the actual, unchanged review revision."""
    with transaction.atomic(using='workbench'), connections['workbench'].cursor() as cur:
        cur.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        proof = reproduction.receipt(config)
        pair = reproduction.investigate(proof, config['catalogue_term'])
        request = SimpleNamespace(user=SimpleNamespace(is_staff=True))
        card = entities.equipment(request, {'trail': pair})
        check(card and card['review']['accepted'] and card['other'], 'Changed or unresolved source pair')
        review = card['review']['current']
        src = pair['ocr']['payload']['source']
        cur.execute("""SELECT record_key FROM workbench.record WHERE unit='feb'
                       AND kind='extract.catalogue_paths' AND payload->'content'->>'source_path'=%s""",
                    [src['path']])
        (catalogue,) = cur.fetchall()
        keys = dict(catalogue=catalogue[0], page=pair['ocr']['key'], figure=proof['visual_query']['feb_figure'],
                    photo=pair['photo']['key'], control=card['other']['key'],
                    figure_view=pair['figure']['key'], photo_view=pair['photograph']['key'])
        rows = selected(cur, keys)
        refs = {label: dict(key=key, revision=rows[key][-1]) for label, key in keys.items()}
        binding = dict(records=refs, source=src, receipt_sha256=config['sha256'],
                       figure_sha256=pair['figure']['payload']['input']['member_sha256'],
                       photo_sha256=pair['photograph']['payload']['input']['sha256'])
        return dict(keys=keys, rows=rows, binding=binding, review=review)


def selected(cur, keys):
    cur.execute(f'SELECT {COLUMNS} FROM workbench.record WHERE record_key=ANY(%s)', [list(keys.values())])
    rows = cur.fetchall()
    check(len(rows) == len(keys) and {r[2] for r in rows} == set(keys.values()), 'Evidence missing or ambiguous')
    return {r[2]: r for r in rows}


def catalogue(unit, *, holdings_root, research_root):
    check(unit == 'tfa', 'Unexpected catalogue unit')
    yield from _catalogue(unit, _Holdings(holdings_root, unit), objects_only=True)


def refresh(unit):
    roots = settings.MACHINE
    feb = unit == 'feb'
    result = postgres_projection.refresh([unit], Path(roots['source_roots']['archive']),
                                         Path(roots['workbench']['research_root']), alias=ALIAS,
                                         reader=iter_extract_rows if feb else catalogue, extracts=feb)
    check(result[unit]['status'] == 'online', 'Input unavailable')
    return result['changes']


def prepare(conn, sample):
    with conn.cursor() as cur:
        cur.execute('CREATE EXTENSION vector')
        cur.execute('CREATE EXTENSION pg_trgm')
        cur.execute('CREATE SCHEMA workbench')
        cur.execute('CREATE SCHEMA research')
        cur.execute("""CREATE TABLE research.finding_revision (
                        subject text NOT NULL, revision integer NOT NULL CHECK (revision > 0),
                        supersedes integer, author text NOT NULL, recorded_at timestamptz NOT NULL,
                        evidence jsonb NOT NULL, finding jsonb NOT NULL,
                        PRIMARY KEY(subject,revision),
                        FOREIGN KEY(subject,supersedes) REFERENCES research.finding_revision(subject,revision),
                        CHECK (supersedes IS NOT DISTINCT FROM NULLIF(revision-1,0)))""")
    counts = {unit: refresh(unit)['added'] for unit in ('feb', 'tfa')}
    # Exact retained pgvector rows only. Preserve their producer revisions without re-encoding floats.
    with conn.cursor() as cur:
        for role in ('photo_view', 'figure_view'):
            row = sample['rows'][sample['keys'][role]]
            check(row[1] == 'embedding', 'Unexpected view kind')
            cur.execute("""INSERT INTO workbench.record
                           (unit,kind,record_key,payload,search_text,embedding,vector_space,content_sha256)
                           VALUES (%s,%s,%s,%s::jsonb,%s,%s::vector,%s,%s)""", row)
        check(selected(cur, sample['keys']) == sample['rows'], 'Imported evidence differs from live projection')
    return counts


def history(conn):
    with conn.cursor() as cur:
        cur.execute("""SELECT subject, revision, supersedes, author, recorded_at, evidence::text, finding::text
                       FROM research.finding_revision ORDER BY subject, revision""")
        return cur.fetchall()


def save(conn, subject, expected, author, binding, finding, recorded_at):
    """Test-only append. Serialize competing saves for one finding, including the first."""
    with conn.transaction(), conn.cursor() as cur:
        # Match the importer's exclusive lock. Independent findings may still save in parallel.
        cur.execute("SELECT pg_advisory_xact_lock_shared(hashtext('iss_archive_workbench_import'))")
        cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (subject,))
        cur.execute("""SELECT revision,author,evidence,finding FROM research.finding_revision
                       WHERE subject=%s ORDER BY revision DESC LIMIT 1""", (subject,))
        latest = cur.fetchone()
        if latest and latest == (expected + 1, author, binding, finding):
            return 'retry'
        if expected != (latest[0] if latest else 0):
            raise ReviewConflict('Newer revision')
        refs = binding['records']
        rows = selected(cur, {role: ref['key'] for role, ref in refs.items()})
        if any(rows[ref['key']][-1] != ref['revision'] for ref in refs.values()):
            raise ReviewConflict('Evidence changed')
        cur.execute("""INSERT INTO research.finding_revision
                       VALUES (%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb)""",
                    (subject, expected + 1, expected or None, author, recorded_at,
                     json.dumps(binding), json.dumps(finding)))
        return 'saved'


def revise(root, conn, sample, config):
    original = sample['review']
    binding = sample['binding']
    subject = sample['keys']['figure']
    origin = dict(kind='same_photograph', photo=sample['keys']['photo'], legacy=original)
    args = (subject, 0, original['author'], binding, origin, original['created_at'])
    with psycopg.connect(**target(root, SOURCE), autocommit=True) as db:
        verify_target(db, root, SOURCE)
        check(save(db, *args) == 'saved', 'Initial save failed')
        check(save(db, *args) == 'retry', 'Exact retry failed')
    gate = threading.Barrier(2, timeout=15)

    def revise_once(author):
        correction = dict(kind=origin['kind'], photo=origin['photo'], rehearsal_only=True,
                          legacy_revision=original['revision'], citation=original['citation'],
                          type_key=config['entity_key'], type_label=config['catalogue_term'],
                          individual_machine='unresolved', physical_inventory_is_uid=False)
        update = (subject, 1, author, binding, correction, datetime.now(timezone.utc))
        with psycopg.connect(**target(root, SOURCE), autocommit=True) as db:
            verify_target(db, root, SOURCE)
            gate.wait()
            try:
                status = save(db, *update)
            except ReviewConflict as exc:
                check(str(exc) == 'Newer revision', 'Unexpected conflict')
                return 'conflict'
            check(status == 'saved' and save(db, *update) == 'retry', 'Retry duplicated correction')
            return 'saved'

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(revise_once, ('rehearsal-A', 'rehearsal-B')))
    check(sorted(results) == ['conflict', 'saved'], 'Lost update or duplicate revision')
    revisions = history(conn)
    check(len(revisions) == 2, 'Wrong revision count')
    first, second = revisions
    check(first[:5] == (subject, 1, None, original['author'], datetime.fromisoformat(original['created_at']))
          and json.loads(first[6]) == origin, 'Legacy revision lost')
    check(second[:3] == (subject, 2, 1) and second[3] in ('rehearsal-A', 'rehearsal-B')
          and json.loads(second[6])['rehearsal_only'] and all(json.loads(r[5]) == binding for r in revisions),
          'Correction lost its predecessor or binding')
    return revisions


def reimport(root, conn, sample, revisions):
    """Force an actual replacement in each import scope, then interrupt after UPDATE."""
    for unit, name in [('feb', 'page'), ('tfa', 'control')]:
        key = sample['keys'][name]
        with conn.cursor() as cur:
            cur.execute("""UPDATE workbench.record SET search_text='M2 disposable stale row',
                           content_sha256=repeat('0',64) WHERE record_key=%s""", (key,))
            check(cur.rowcount == 1, 'Expected one test record')
            before = selected(cur, sample['keys'])
        with psycopg.connect(**target(root, SOURCE), autocommit=True) as db:
            verify_target(db, root, SOURCE)
            try:
                save(db, sample['keys']['figure'], 2, 'rehearsal-stale', sample['binding'],
                     {'rehearsal_only': True}, datetime.now(timezone.utc))
            except ReviewConflict as exc:
                check(str(exc) == 'Evidence changed', 'Wrong stale save conflict')
            else:
                raise RuntimeError('Stale save accepted')

            def interrupt(execute, sql, params, many, context):
                result = execute(sql, params, many, context)
                if sql.lstrip().startswith('UPDATE workbench.record r SET'):
                    with db.cursor() as observer:
                        check(selected(observer, sample['keys']) == before, 'Uncommitted changes visible')
                    raise InterruptedError('Injected test interruption')
                return result

            try:
                with conn.execute_wrapper(interrupt):
                    refresh(unit)
            except InterruptedError as exc:
                check(str(exc) == 'Injected test interruption', 'Unexpected interruption')
            else:
                raise RuntimeError('Did not interrupt import')
            with db.cursor() as observer:
                check(selected(observer, sample['keys']) == before, 'Rollback failed')
        check(history(conn) == revisions, 'Interrupted refresh changed decisions')
        check(refresh(unit) == {'added': 0, 'updated': 1, 'deleted': 0}, 'Unexpected refresh changes')
        with conn.cursor() as cur:
            check(selected(cur, sample['keys']) == sample['rows'], 'Catalogue values changed')
        check(history(conn) == revisions, 'Successful refresh changed decisions')


def reopen(conn, expected_rows, config):
    """Navigate from the persisted revisions back to the original files."""
    first, last = history(conn)
    legacy = json.loads(first[6])['legacy']
    binding = json.loads(last[5])
    keys = {role: ref['key'] for role, ref in binding['records'].items()}
    check(binding['receipt_sha256'] == config['sha256'], 'Comparison receipt changed')
    proof = reproduction.receipt(config)
    request = SimpleNamespace(user=SimpleNamespace(is_staff=True))
    case = baseline._case(baseline._assignments(request), legacy['evidence']['id'])
    check(legacy['evidence'] == baseline._evidence(case) and not baseline.stale_example(case, legacy),
          'Legacy evidence changed')
    with conn.cursor() as cur:
        check(selected(cur, keys) == expected_rows, 'Restored rows differ from original')
    live = connections['workbench']
    connections['workbench'] = conn
    try:
        pair = reproduction.investigate(proof, config['catalogue_term'])
        check(pair and pair['photo']['key'] == keys['photo']
              and pair['ocr']['key'] == keys['page']
              and pair['alternative']['key'] != pair['photo']['key'], 'Restored reproduction changed')
        results = {}
        for role in ('figure', 'photo'):
            key = keys[role + '_view']
            response = workbench_media.open_media('archive-image', key, alias=ALIAS)
            try:
                data = b''.join(response.streaming_content) if response.streaming else response.content
            finally:
                response.close()
            results[role] = digest(data)
            check(results[role] == binding[role + '_sha256'], 'Image digest changed')
        page = baseline_evidence.detail_image(case, baseline._evidence(case), '0', legacy['comparison']['binding'])
        check(page.status_code == 200 and page.content.startswith(b'\xff\xd8\xff'), 'PDF detail unavailable')
        results['rendered_page_detail'] = digest(page.content)
        page.close()
        return results
    finally:
        connections['workbench'] = live


def detach(conn):
    conn.close()
    del connections[ALIAS]
    del connections.databases[ALIAS]


def run(root, sample, config):
    conn = connect_test(root, SOURCE)
    counts = prepare(conn, sample)
    print('Initial projection', counts, flush=True)
    revisions = revise(root, conn, sample, config)
    reimport(root, conn, sample, revisions)
    print('Revisions, two writers, retries and interrupted refreshes passed', flush=True)
    images = reopen(conn, sample['rows'], config)
    detach(conn)
    dump = root / 'sample.dump'
    options = ['-h', str(root), '-p', str(PORT)]
    pg('pg_dump', *options, '--format=custom', '--file', dump, SOURCE)
    with psycopg.connect(**target(root, RESTORE)) as db:
        verify_target(db, root, RESTORE)
        check(not db.execute("""SELECT 1 FROM pg_namespace WHERE nspname IN ('research','workbench')
                                 UNION ALL SELECT 1 FROM pg_tables WHERE schemaname = 'public'""").fetchall(),
              'Restore target is not empty')
    pg('pg_restore', *options, '--exit-on-error', '--single-transaction', '--dbname', RESTORE, dump)
    restored = connect_test(root, RESTORE)
    check(history(restored) == revisions, 'Restored decision history differs from backup')
    check(reopen(restored, sample['rows'], config) == images, 'Restored media differs from original')
    with restored.cursor() as cur:
        cur.execute("SELECT unit, count(*) FROM workbench.record WHERE kind!='embedding' GROUP BY unit")
        check(dict(cur.fetchall()) == counts, 'Restored projection counts differ')
    detach(restored)
    return dict(imported=counts, preserved_views=2, verified_records=len(sample['keys']),
                restored_revisions=len(revisions), legacy_revision=sample['review']['revision'],
                evidence=sample['binding'], media=images, dump_bytes=dump.stat().st_size,
                concurrent_saves='one accepted, one conflict', retries='idempotent',
                interrupted_and_retried=['feb', 'tfa'], stale_writes='rejected', metadata_adopted=False)


def main():
    config = settings.PROJECT['reproduction_example']
    paths = [caption_review.configured_store().path, settings.RUNTIME_ROOT / 'records/assertions.jsonl']
    before = [digest(p.read_bytes()) for p in paths]
    sample = evidence(config)
    connections['workbench'].close()
    with isolated() as root:
        result = run(root, sample, config)
    check(before == [digest(p.read_bytes()) for p in paths], 'Legacy history changed during rehearsal')
    check(evidence(config)['rows'] == sample['rows'], 'Live projection changed during rehearsal')
    result.update(finished=datetime.now(timezone.utc).isoformat(), temporary_cluster_removed=True,
                  live_records_unchanged=True, journals_unchanged=True)
    return result


if __name__ == '__main__':
    print(json.dumps(main(), ensure_ascii=False, sort_keys=True))
