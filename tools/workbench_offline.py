"""Read an explicitly retained workbench dump in a disposable, socket-only PG17."""
from contextlib import contextmanager, ExitStack
from hashlib import file_digest
import os
from pathlib import Path
import re
import runpy
import stat
import subprocess

import psycopg
from django.conf import settings
from django.db import connections, transaction
from django.test import override_settings

from archive_research.web.search.vector_index import SPACES


TABLES = {'unit_import', 'record', 'authored_stream', 'authored_entry'}
ALIASES = ('default', 'workbench')


def _check(ok, message):
    if not ok:
        raise RuntimeError(message)


def _private_dump(path, expected):
    path = Path(path)
    _check(path.is_absolute() and path.resolve() == path
           and path.is_relative_to(Path.home()), 'Use an absolute private dump under the operator home')
    info = path.stat()
    parent = path.parent.stat()
    _check(stat.S_ISREG(info.st_mode) and info.st_nlink == 1
           and info.st_uid == parent.st_uid == os.geteuid()
           and not (info.st_mode | parent.st_mode) & 0o077,
           'Dump and its directory must be private and operator-owned')
    with path.open('rb') as dump:
        _check(dump.read(5) == b'PGDMP', 'Custom-format PostgreSQL dump required')
        dump.seek(0)
        _check(file_digest(dump, 'sha256').hexdigest() == expected, 'Dump checksum mismatch')
    return path


def _restore_list(recovery, root, path):
    listing = recovery['pg']('pg_restore', '--list', path, capture_output=True, text=True).stdout
    tables, data, omitted = set(), set(), []
    names = {name for name, _ in SPACES.values()}
    lines = []
    for line in listing.splitlines():
        match = re.match(r'^\d+; \d+ \d+ (TABLE DATA|TABLE) (\S+) (\S+) ', line)
        if match:
            kind, schema, table = match.groups()
            _check(schema == 'workbench' and table in TABLES, 'Unexpected table in index dump')
            (data if kind == 'TABLE DATA' else tables).add(table)
        index = re.match(r'^\d+; \d+ \d+ INDEX workbench (\S+) ', line)
        if index and index[1] in names:
            omitted.append(index[1])
            line = ';' + line
        lines.append(line)
    _check(tables == data == TABLES, 'Index dump lacks table definitions or contents')
    use_list = root / 'restore.list'
    use_list.write_text('\n'.join(lines) + '\n')
    return use_list, sorted(omitted)


def restore_search_projection(db, restore, listing):
    """Build the current search columns before loading a verified disposable dump."""
    from archive_research.web.ingest.postgres_projection import SEARCH_COLUMNS, require_search_projection

    lines = listing.read_text().splitlines()
    indexes = [line for line in lines if ' INDEX workbench record_german_text ' in line]
    _check(len(indexes) == 1, 'Expected one German search index in the dump')
    listing.write_text(''.join(line + '\n' for line in lines if line not in indexes))
    restore('--section=pre-data')
    # A dump from the current release already defines these stored columns.
    # Older dumps list only input columns in their COPY command.
    with db.cursor() as cur:
        for column in SEARCH_COLUMNS:
            cur.execute("ALTER TABLE workbench.record ADD COLUMN IF NOT EXISTS " + column)
        require_search_projection(cur)
    restore('--section=data')
    restore('--section=post-data')
    db.execute("""CREATE INDEX record_german_text ON workbench.record
                  USING gin (search_vector) WHERE search_text <> ''""")


def _restore(recovery, root, path, *, load=None):
    name = recovery['RESTORE']
    with psycopg.connect(**recovery['target'](root, name), autocommit=True) as db:
        recovery['verify_target'](db, root, name)
        _check(db.execute("SELECT to_regnamespace('workbench')").fetchone()[0] is None,
               'Disposable restore target already contains workbench')
        db.execute('CREATE SCHEMA workbench')
        db.execute('CREATE EXTENSION pg_trgm')
        db.execute('CREATE EXTENSION vector')
        use_list, omitted = _restore_list(recovery, root, path)
        def restore(*options):
            subprocess.run([recovery['BIN'] / 'pg_restore', '-h', str(root), '-p', str(recovery['PORT']),
                            '--dbname', name, '--exit-on-error', '--single-transaction', '--no-owner',
                            '--no-acl', '--use-list', use_list, *options, path], check=True, timeout=3600)

        if load is None:
            restore_search_projection(db, restore, use_list)
        else:
            # Offline experiments may load the same checked dump section by
            # section. This connection exists only inside isolated().
            load(db, restore, use_list)
        _check({row[0] for row in db.execute("SELECT tablename FROM pg_tables WHERE schemaname='workbench'")}
               == TABLES, 'Unexpected restored table set')
        db.execute('ANALYZE')
        streams = dict(db.execute('SELECT stream,cutover FROM workbench.authored_stream').fetchall())
        _check(set(streams) == {'assertions', 'reviews', 'entities'} and len(set(streams.values())) == 1,
               'Restored authored history has missing streams or conflicting cutover times')
        db.execute(psycopg.sql.SQL('ALTER DATABASE {} SET default_transaction_read_only TO on').format(
            psycopg.sql.Identifier(name)))
    return dict(database=name, cutover=next(iter(streams.values())).isoformat(), omitted_indexes=omitted)


@contextmanager
def read_snapshot():
    """Keep replay cursors in read-only transactions, separately from staff GETs."""
    with ExitStack() as stack:
        for alias in ALIASES:
            stack.enter_context(transaction.atomic(using=alias))
            with connections[alias].cursor() as cur:
                cur.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
                cur.execute('SHOW transaction_read_only')
                _check(cur.fetchone()[0] == 'on', 'Offline alias is writable')
        yield


@contextmanager
def restored_index(path, sha256, *, request_transactions=False, load=None):
    """After guarded Django setup, redirect both aliases until the checked copy is destroyed.

    The dump must contain definitions and data for exactly the four workbench tables.
    All ordinary indexes are restored; expensive known HNSW indexes are omitted.
    """
    path = _private_dump(path, sha256)
    recovery = runpy.run_path(str(Path(__file__).with_name('workbench-recovery.py')))
    databases = connections.databases
    _check(set(databases) == set(ALIASES) and databases is settings.DATABASES,
           'Expected the two configured workbench aliases')
    originals = {alias: databases[alias] for alias in ALIASES}
    previous = {conn.alias: conn for conn in connections.all(initialized_only=True)}
    _check(all(conn.connection is None for conn in previous.values()),
           'Offline runner requires Django setup without any open database connections')
    replaced = []
    try:
        with recovery['isolated'](directory=path.parent) as root:
            info = _restore(recovery, root, path, load=load)
            info['dump_sha256'] = sha256
            for alias in ALIASES:
                original = originals[alias]
                _check(original['ENGINE'] == 'django.db.backends.postgresql', 'PostgreSQL alias required')
                options = '-c default_transaction_read_only=on'
                if alias == 'default':
                    options += ' -c search_path=workbench'
                databases[alias] = dict(original, NAME=info['database'], HOST=str(root),
                                        PORT=recovery['PORT'], USER='', PASSWORD='', CONN_MAX_AGE=0,
                                        OPTIONS={'connect_timeout': 3, 'options': options})
                replaced.append(alias)
                connections[alias] = connections.create_connection(alias)
            # The backup destination is private to the disposable instance, too.
            authored = dict(database=info['database'], cutover=info['cutover'],
                            backup=str(root / 'authored.dump'))
            with override_settings(PROJECT=dict(settings.PROJECT, authored_history=authored)), ExitStack() as stack:
                for alias in ALIASES:
                    conn = connections[alias]
                    recovery['verify_target'](conn, root, info['database'])
                    # GET views establish their own isolation at transaction start.
                    # Both entry points require the same read-only server and session.
                    with conn.cursor() as cursor:
                        cursor.execute('SHOW default_transaction_read_only')
                        _check(cursor.fetchone()[0] == 'on', 'Writable offline session default')
                        cursor.execute('SHOW transaction_read_only')
                        _check(cursor.fetchone()[0] == 'on', 'Offline alias is writable')
                if not request_transactions:
                    stack.enter_context(read_snapshot())
                yield info
    finally:
        # isolated() closes its connections and stops the server before this restoration.
        for alias in replaced:
            databases[alias] = originals[alias]
            if alias in previous:
                connections[alias] = previous[alias]
            else:
                del connections[alias]
