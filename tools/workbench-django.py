"""One-time transfer of Django state. Run under the guard with the workbench stopped."""
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
import socket

from django.apps import apps
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.sessions.models import Session
from django.core.management import call_command
from django.db import connection, connections, transaction
from django.db.migrations.recorder import MigrationRecorder
from django.db.utils import ConnectionHandler
from django.test import Client
from django.utils.timezone import now

from archive_research.common import file_lock, plain_file, require
from archive_research.web.history import authored, records

# Explicit order preserves all FK targets, including the three many-to-many tables.
TABLES = ('django_migrations', 'django_content_type', 'auth_permission', 'auth_group',
          'auth_user', 'auth_group_permissions', 'auth_user_groups', 'auth_user_user_permissions',
          'django_admin_log', 'django_session', 'research_web_researchcase')
GENERATED = ('django_migrations', 'django_content_type', 'auth_permission')
LEGACY = 'legacy_sqlite'


def models():
    tables = {m._meta.db_table: m for m in apps.get_models(include_auto_created=True)}
    tables['django_migrations'] = MigrationRecorder.Migration
    require(set(tables) == set(TABLES), 'Unexpected Django models')
    return tables


def check_columns(alias):
    with connections[alias].cursor() as cur:
        for table, model in models().items():
            expected = {field.column for field in model._meta.local_concrete_fields}
            if alias == LEGACY:
                cur.execute(f'PRAGMA table_xinfo("{table}")')
                actual = {row[1] for row in cur.fetchall()}
            else:
                cur.execute("""SELECT attname FROM pg_attribute WHERE attrelid=%s::regclass
                               AND attnum > 0 AND NOT attisdropped""", ['workbench.' + table])
                actual = {row[0] for row in cur.fetchall()}
            require(actual == expected, f'Unexpected columns in {table}')


def check_access(cur):
    cur.execute("""SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                   WHERE n.nspname='workbench' AND c.relkind IN ('r','S')
                     AND c.relname ~ '^(auth_|django_|research_web_)'
                     AND (c.relowner<>current_user::regrole OR EXISTS
                       (SELECT FROM aclexplode(c.relacl) WHERE grantee<>c.relowner))""")
    require(cur.fetchone()[0] == 0, 'Unexpected Django table or sequence permissions')


def read_rows(alias):
    rows = {}
    for table, model in models().items():
        fields = [f.attname for f in model._meta.local_concrete_fields]
        rows[table] = sorted(model.objects.using(alias).values_list(*fields), key=lambda r: r[0])
    return rows


@contextmanager
def source(path):
    require(plain_file(path).is_file() and path.stat().st_nlink == 1, 'Expected one private SQLite source')
    require(not any(path.parent.glob(path.name + '-*')), 'SQLite has outstanding sidecar files')
    db = {'ENGINE': 'django.db.backends.sqlite3', 'NAME': path.as_uri() + '?mode=ro'}
    connections.settings[LEGACY] = ConnectionHandler({'default': db}).settings['default']
    try:
        with transaction.atomic(using=LEGACY), connections[LEGACY].cursor() as cur:
            cur.execute('PRAGMA query_only=ON')
            require(cur.execute('PRAGMA quick_check').fetchall() == [('ok',)]
                    and not cur.execute('PRAGMA foreign_key_check').fetchall(), 'Invalid SQLite source')
            require(set(connections[LEGACY].introspection.table_names()) == set(TABLES),
                    'Unexpected SQLite tables')
            check_columns(LEGACY)
            seq = dict(cur.execute('SELECT name, seq FROM sqlite_sequence').fetchall())
            before = sha256(path.read_bytes()).digest()
            yield read_rows(LEGACY), seq
            require(sha256(path.read_bytes()).digest() == before, 'Source changed during migration')
    finally:
        connections[LEGACY].close()
        del connections[LEGACY]
        del connections.settings[LEGACY]


def populate(cur, rows, seq):
    require(not set(TABLES).intersection(connection.introspection.table_names()), 'Django tables already exist')
    call_command('migrate', database='default', run_syncdb=True, interactive=False, verbosity=0)
    cur.execute('SET CONSTRAINTS ALL IMMEDIATE')
    check_columns('default')
    check_access(cur)
    generated = read_rows('default')
    # Only replace migration receipts, permissions and content types created in
    # this transaction. Never clear a pre-existing table.
    def identities(data):
        types = {row[0]: row[1:] for row in data['django_content_type']}
        return (sorted(r[1:3] for r in data['django_migrations']),
                sorted(types.values()),
                sorted((types[r[2]], r[3]) for r in data['auth_permission']))

    require(identities(generated) == identities(rows), 'Incompatible migrations, content types or permissions')
    require(all(not generated[t] for t in TABLES if t not in GENERATED), 'Unexpected initial rows')
    for table in reversed(GENERATED):
        cur.execute(f'DELETE FROM workbench."{table}"')
    tables = models()
    for table in TABLES:
        model = tables[table]
        fields = model._meta.local_concrete_fields
        names = ','.join(connection.ops.quote_name(f.column) for f in fields)
        if rows[table]:
            values = [[f.get_db_prep_save(v, connection) for f, v in zip(fields, row, strict=True)]
                      for row in rows[table]]
            cur.executemany(f'INSERT INTO workbench."{table}" ({names}) VALUES ({",".join(["%s"]*len(fields))})',
                            values)
        if model._meta.pk.get_internal_type() in ('BigAutoField', 'AutoField'):
            high = max(seq.get(table, 0), max((r[0] for r in rows[table]), default=0))
            cur.execute("SELECT setval(pg_get_serial_sequence(%s, 'id'), %s, %s)",
                        ['workbench.' + table, max(high, 1), high > 0])
            require(cur.fetchone()[0] == max(high, 1), 'Missing ID sequence')
    cur.execute('SET CONSTRAINTS ALL IMMEDIATE')


def verify(rows, snapshot):
    require(read_rows('default') == rows, 'Django data mismatch')
    records._checked_cases(snapshot[3], snapshot[0])
    login = plain_file(settings.RUNTIME_ROOT / 'operator-login.txt')
    require(login.stat().st_mode & 0o077 == 0, 'Operator login is not private')
    credentials = dict(line.split(': ', 1) for line in login.read_text().splitlines() if ': ' in line)
    with transaction.atomic():
        records._project(snapshot)
        require(read_rows('default') == rows, 'Reconstructed case data differs')
        user = get_user_model().objects.get(username=credentials['Username'])
        require(user.is_active and user.is_staff, 'Expected active staff account')
        sessions = list(Session.objects.filter(expire_date__gt=now()))
        for session in sessions:
            previous = Client(HTTP_HOST='127.0.0.1')
            previous.cookies[settings.SESSION_COOKIE_NAME] = session.session_key
            require(previous.get('/admin/').status_code == 200, 'Existing staff session rejected')
        client = Client(HTTP_HOST='127.0.0.1')
        response = client.post('/login/', {'username': user.username, 'password': credentials['Password']})
        require(response.status_code == 302 and client.get('/admin/').status_code == 200,
                'Django login failed')
        transaction.set_rollback(True)
    require(read_rows('default') == rows, 'Verification changed account, session or case state')
    print('Verified login, rollback, case rebuild and exact row equality', {k: len(v) for k, v in rows.items()})
    print('Verified existing unexpired staff sessions', len(sessions))


def transfer(*, commit=False):
    root = settings.RUNTIME_ROOT
    require(root == Path('/home/vladimir/archive-local/runtime') and authored.enabled()
            and connection.vendor == 'postgresql' and connection.settings_dict['NAME'] == 'archive_workbench'
            and connection.settings_dict['NAME'] == authored.config()['database'], 'Wrong installation')
    with socket.socket() as port, file_lock(root / 'records/.research.lock'):
        port.bind(('127.0.0.1', 8785))
        with source(root / 'pilot.sqlite3') as (rows, seq), transaction.atomic(), connection.cursor() as cur:
            cur.execute("SET LOCAL lock_timeout='5s'")
            cur.execute("SELECT pg_advisory_xact_lock(hashtext('iss_archive_workbench_import'))")
            cur.execute("SELECT current_schema(),current_database(),pg_is_in_recovery()")
            require(cur.fetchone() == ('workbench', 'archive_workbench', False), 'Wrong destination')
            connections['workbench'].ensure_connection()
            cur.execute("""SELECT count(*) FROM pg_stat_activity WHERE datname=current_database()
                           AND backend_type='client backend' AND pid<>pg_backend_pid()
                           AND pid<>%s""", [connections['workbench'].connection.info.backend_pid])
            require(cur.fetchone()[0] == 0, 'Other database clients are active')
            snapshot = records._snapshot()
            populate(cur, rows, seq)
            verify(rows, snapshot)
            if not commit:
                transaction.set_rollback(True)
        present = set(TABLES).intersection(connection.introspection.table_names())
        require(present == (set(TABLES) if commit else set()), 'Unexpected state after transaction')
        if commit:
            require(read_rows('default') == rows, 'Committed data changed')
        print('Committed and verified' if commit else 'Rehearsal rolled back and verified')
