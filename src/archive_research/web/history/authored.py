"""Append-only staff decisions. Imported catalogue rows are never write targets."""
from contextlib import contextmanager
from contextvars import ContextVar
from hashlib import sha256
import json
import logging
from pathlib import Path
import subprocess

from django.conf import settings
from django.db import DatabaseError, connections, transaction

from archive_research.common import atomic_write, plain_file, require
from .workbench_reviews import ReviewConflict

ALIAS = 'workbench'
backup_failed = ContextVar('backup_failed', default=False)
TABLES = ('workbench.authored_stream', 'workbench.authored_entry')


def marker():
    # Keep the switch alongside the locked journals, independent of project.toml.
    return settings.RUNTIME_ROOT / 'records' / 'authored-history.json'


def enabled():
    if 'authored_history' in settings.PROJECT:
        return True
    try:
        marker().lstat()
    except FileNotFoundError:
        return False
    return True


def require_legacy():
    require(not enabled(), 'The decision journals are frozen. Reopen using PostgreSQL.')


def config():
    cfg = settings.PROJECT.get('authored_history')
    if cfg is None:
        cfg = json.loads(plain_file(marker()).read_bytes())
    require(settings.PROJECT.get('mode') == 'local_review' and cfg['cutover']
            and cfg['database'] == connections[ALIAS].settings_dict['NAME'],
            'Wrong project or decision database')
    return cfg


def _hash(data):
    return sha256(data).hexdigest()


def _lines(data):
    require(data and data.endswith(b'\n'), 'Incomplete decision history')
    lines = data[:-1].split(b'\n')
    require(all(isinstance(json.loads(line), dict) for line in lines), 'Invalid decision record')
    return lines


def _insert(cur, stream, start, lines):
    cur.executemany("""INSERT INTO workbench.authored_entry(stream,position,entry)
                       VALUES (%s,%s,%s::json)""",
                    [(stream, n, line.decode('utf-8')) for n, line in enumerate(lines, start)])


def initialize(cur, streams, cutover):
    """First install only, inside the caller’s transaction. No replacement or truncation."""
    require(set(streams) == {'reviews', 'assertions', 'entities'}, 'Incomplete decision sources')
    cur.execute("""CREATE TABLE workbench.authored_stream (
        stream text PRIMARY KEY, cutover timestamptz NOT NULL,
        legacy_count integer NOT NULL CHECK (legacy_count>=0),
        legacy_size bigint NOT NULL, legacy_sha256 text NOT NULL,
        head integer NOT NULL CHECK (head>=legacy_count), head_sha256 text NOT NULL)""")
    # PostgreSQL json retains whitespace, key order and number spelling for existing revision tokens.
    cur.execute("""CREATE TABLE workbench.authored_entry (
        stream text NOT NULL REFERENCES workbench.authored_stream(stream),
        position integer NOT NULL CHECK(position>0),
        entry json NOT NULL CHECK(json_typeof(entry)='object'),
        PRIMARY KEY(stream,position))""")
    for stream, data in streams.items():
        lines = _lines(data)
        legacy = data if stream != 'entities' else b''
        cur.execute("""INSERT INTO workbench.authored_stream VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                    [stream, cutover, len(lines) if legacy else 0, len(legacy), _hash(legacy),
                     len(lines), _hash(data)])
        _insert(cur, stream, 1, lines)


@contextmanager
def stable_projection(store):
    """Keep the final evidence lookup and journal commit on one import generation."""
    if not settings.DATABASES.get(ALIAS, {}).get('ENGINE'):
        # Synthetic forms have no projection or importer.
        yield
        return
    completed = False
    try:
        with transaction.atomic(using=ALIAS):
            with connections[ALIAS].cursor() as cur:
                _lock_projection(cur)
            yield
            completed = True
    except DatabaseError:
        # COMMIT may have succeeded before the connection failed. Confirm the
        # exact appended bytes from a new connection, without retrying a write.
        journal = store.backend
        if not completed or not isinstance(journal, Journal) or not journal.expected:
            raise
        connections[ALIAS].close()
        try:
            confirmed = journal.read().startswith(journal.expected)
        except (DatabaseError, OSError, ValueError):
            confirmed = False
        if not confirmed:
            raise
        backup_after_save()


def _lock_projection(cur):
    # A writer may already hold a file lock. Never queue behind an importer
    # waiting for a shared reader that needs that same file lock.
    cur.execute("SELECT pg_try_advisory_xact_lock_shared(hashtext('iss_archive_workbench_import'))")
    if not cur.fetchone()[0]:
        raise ReviewConflict('Import in progress. Reopen the evidence.')


def hold_assertions():
    db = connections[ALIAS]
    require(db.in_atomic_block, 'Confirmation needs the review transaction')
    with db.cursor() as cur:
        cur.execute("SELECT head FROM workbench.authored_stream WHERE stream='assertions' FOR SHARE")
        require(cur.fetchone(), 'Missing assertion history')


class Journal:
    def __init__(self, stream):
        self.stream = stream
        self.expected = None

    def _snapshot(self, cur):
        cur.execute("""SELECT s.head,s.head_sha256,e.position,e.entry::text
                       FROM workbench.authored_stream s JOIN workbench.authored_entry e USING(stream)
                       WHERE s.stream=%s AND s.cutover=%s ORDER BY e.position""",
                    [self.stream, config()['cutover']])
        rows = cur.fetchall()
        require(rows and len(rows) == rows[0][0] and rows[-1][2] == len(rows),
                'Decision history missing or incomplete')
        data = ''.join(row[3] + '\n' for row in rows).encode('utf-8')
        require(_hash(data) == rows[0][1], 'Decision history checksum mismatch')
        return data, len(rows)

    def read(self):
        with connections[ALIAS].cursor() as cur:
            return self._snapshot(cur)[0]

    def append(self, before, suffix):
        lines = _lines(suffix)
        with transaction.atomic(using=ALIAS), connections[ALIAS].cursor() as cur:
            _lock_projection(cur)
            cur.execute("SELECT stream FROM workbench.authored_stream WHERE stream=%s FOR UPDATE",
                        [self.stream])
            actual, position = self._snapshot(cur)
            if actual != before:
                raise ReviewConflict('Decision history changed. Reload the evidence.')
            _insert(cur, self.stream, position + 1, lines)
            cur.execute("UPDATE workbench.authored_stream SET head=%s,head_sha256=%s WHERE stream=%s",
                        [position + len(lines), _hash(before + suffix), self.stream])
            self.expected = before + suffix
            transaction.on_commit(backup_after_save, using=ALIAS, robust=True)


def pg_command(name, db):
    require(db['HOST'].startswith('/') and not db.get('PASSWORD'), 'Local peer connection required')
    return ['/usr/lib/postgresql/17/bin/' + name, '-h', db['HOST'], '-p', str(db['PORT']), '-d', db['NAME']]


def backup(path):
    """A small custom-format dump only of the two authored tables. Serialize publishers."""
    path = plain_file(Path(path))
    require(path.is_absolute() and path.parent.resolve() == path.parent
            and path.parent.stat().st_mode & 0o077 == 0, 'Private backup folder required')
    db = connections[ALIAS]
    require(not db.in_atomic_block, 'Back up committed decisions only')
    with transaction.atomic(using=ALIAS), db.cursor() as cur:
        cur.execute("SELECT pg_advisory_xact_lock(hashtext('iss_archive_authored_backup'))")
        for stream in ('assertions', 'reviews', 'entities'):
            Journal(stream)._snapshot(cur)
        command = pg_command('pg_dump', db.settings_dict) + ['-Fc', '--no-owner', '--no-acl']
        for table in TABLES:
            command.extend(['--table', table])
        dump = subprocess.run(command, capture_output=True, timeout=45, check=True).stdout
        listing = subprocess.run(['/usr/lib/postgresql/17/bin/pg_restore', '--list'], input=dump,
                                 capture_output=True, timeout=15, check=True).stdout
        require(dump.startswith(b'PGDMP') and all(b'TABLE DATA workbench ' + t.split('.')[1].encode() in listing
                                                 for t in TABLES), 'Incomplete backup')
        atomic_write(path, dump)
    return _hash(dump)


def backup_after_save():
    try:
        backup(config()['backup'])
    except Exception:
        backup_failed.set(True)
        logging.getLogger(__name__).exception('Decision committed. Refresh of the separate backup failed.')


def review_backend():
    return Journal('reviews') if enabled() else None
