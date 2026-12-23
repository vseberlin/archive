"""Compare real staff GET views in a guarded, already restored offline workbench.

Usage inside the coordinator's prepared Django environment and
workbench_offline.restored_index (without an enclosing atomic transaction)::

    runpy.run_path(str(script))['run'](runtime, reference, output, case_snapshot)

All arguments are absolute pathlib.Path objects. The output is a new or previously
interrupted private JSON receipt. Use a separate receipt for each code version.
This probe resolves and calls Django URL callbacks, renders their real templates,
and streams bound media. It creates no session, account, journal, or backup.
"""
from collections import Counter, defaultdict
from contextlib import ExitStack, contextmanager, closing
from hashlib import sha256
import json
from math import ceil
import os
from pathlib import Path
import re
import sqlite3
from statistics import median
from tempfile import NamedTemporaryFile
from time import perf_counter
from urllib.parse import urlencode, urlsplit
from unittest.mock import patch


REFERENCE = '15716e60122a6578f758ad402a8bd469b9ba575b8fbc91c9b1b85ea9f66d7c19'
DATABASE = 'archive_workbench_test_recovered'
TABLES = {'unit_import', 'record', 'authored_stream', 'authored_entry'}
ALIASES = ('default', 'workbench')
CASE_ALIAS = 'offline_request_cases'
CASE_TABLE = 'research_web_researchcase'
CASE_QUERY = f'SELECT key, title, revision, payload FROM {CASE_TABLE} ORDER BY key'
ROUTES = {'archive_research', 'photo_study', 'intake', 'workbench_compare', 'workbench_media'}
TEMPLATES = {'research_web/research.html', 'research_web/workbench_catalogue.html',
             'research_web/photo_study.html', 'research_web/workbench_compare.html'}
CSRF = re.compile(rb'(<input[^>]*name=[\"\']csrfmiddlewaretoken[\"\'][^>]*value=[\"\'])[^\"\']+')


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def digest(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                             separators=(',', ':'), default=str).encode()).hexdigest()


def private_file(path):
    info = path.stat()
    require(path.is_file() and not path.is_symlink() and info.st_nlink == 1
            and info.st_uid == os.geteuid() and not info.st_mode & 0o077,
            'Expected an operator-owned private file')


def verify_target(runtime, retained):
    from django.conf import settings
    from django.db import connections

    require(os.geteuid() != 0 and '/issarchive.slice/' in Path('/proc/self/cgroup').read_text(),
            'Launch the request probe through the archive guard')
    require(set(connections.databases) == set(ALIASES) and Path(settings.RUNTIME_ROOT) == runtime,
            'Unexpected runtime or database aliases')
    root = Path(connections.databases['workbench']['HOST'])
    require(root.is_absolute() and root.resolve() == root and root.parent == retained
            and root.name.startswith('iss-m2-') and root.stat().st_uid == os.geteuid()
            and root.stat().st_mode & 0o777 == 0o700, 'Expected a private disposable socket')
    require(settings.PROJECT['authored_history']['database'] == DATABASE
            and Path(settings.PROJECT['authored_history']['backup']).parent == root,
            'Unexpected authored history target')
    for alias in ALIASES:
        conn = connections[alias]
        db = conn.settings_dict
        require(db['ENGINE'] == 'django.db.backends.postgresql' and db['NAME'] == DATABASE
                and db['HOST'] == str(root) and int(db['PORT']) == 55437
                and not conn.in_atomic_block and conn.get_autocommit(), 'Unsafe request database configuration')
        with conn.cursor() as cur:
            cur.execute("""SELECT current_database(), current_setting('data_directory'),
                           current_setting('listen_addresses'), inet_server_addr(),
                           current_setting('server_version_num'), current_setting('transaction_read_only'),
                           current_setting('default_transaction_read_only')""")
            name, directory, listen, address, version, read_only, default = cur.fetchone()
            require((name, directory, listen, address, read_only, default) ==
                    (DATABASE, str(root / 'data'), '', None, 'on', 'on')
                    and 170000 <= int(version) < 180000, 'Unsafe PostgreSQL target')
            cur.execute("SELECT tablename FROM pg_tables WHERE schemaname='workbench'")
            require({row[0] for row in cur.fetchall()} == TABLES, 'Unexpected restored table set')
            # Some read views set tighter limits themselves; give other GETs a finite limit.
            cur.execute("SET statement_timeout = '60s'")
    return version


def case_rows(source):
    """Read only the case projection from an immutable, retained SQLite file."""
    private_file(source)
    with closing(sqlite3.connect(source.as_uri() + '?mode=ro&immutable=1', uri=True)) as db:
        return db.execute(CASE_QUERY).fetchall()


@contextmanager
def case_projection(source, root):
    """Route real ResearchCase ORM reads to a sealed copy of that single table."""
    from django.db import connections
    from django.test import override_settings
    from archive_research.web.history import records
    from archive_research.web.models import ResearchCase

    rows = case_rows(source)
    require(rows and len({row[0] for row in rows}) == len(rows)
            and len({row[2] for row in rows}) == 1, 'Invalid retained case table')
    copy = root / 'request-cases.sqlite3'
    # The disposable directory belongs to restored_index; never replace any file.
    fd = os.open(copy, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    os.close(fd)
    with closing(sqlite3.connect(copy)) as db:
        db.execute(f'CREATE TABLE {CASE_TABLE} (key TEXT PRIMARY KEY, title TEXT NOT NULL, '
                   'revision TEXT NOT NULL, payload TEXT NOT NULL)')
        db.executemany(f'INSERT INTO {CASE_TABLE} VALUES (?, ?, ?, ?)', rows)
        db.commit()
    require(case_rows(copy) == rows, 'Case-only copy differs')
    copy.chmod(0o400)
    meta = dict(rows=len(rows), source=source.name, sha256=digest(rows), revision=rows[0][2], verified=False)

    class CaseReadRouter:
        def db_for_read(self, model, **hints):
            if model is ResearchCase:
                return CASE_ALIAS

        def db_for_write(self, model, **hints):
            if model is ResearchCase:
                raise RuntimeError('Case projection is read-only')

    require(CASE_ALIAS not in connections.databases, 'Case alias already exists')
    connections.databases[CASE_ALIAS] = dict(connections.databases['default'],
        ENGINE='django.db.backends.sqlite3', NAME=copy.as_uri() + '?mode=ro&immutable=1',
        HOST='', PORT='', USER='', PASSWORD='', OPTIONS={'init_command': 'PRAGMA query_only=ON'})
    try:
        with override_settings(DATABASE_ROUTERS=[CaseReadRouter()]):
            conn = connections[CASE_ALIAS]
            with conn.cursor() as cur:
                cur.execute('PRAGMA query_only')
                require(cur.fetchone()[0] == 1, 'Disposable case connection is writable')
                cur.execute(CASE_QUERY)
                require(cur.fetchall() == rows, 'Case query differs')
            try:
                # Normal view guard verifies all keys and the revision against
                # the current evidence.json and restored assertions journal.
                cases = records.checked_cases()
                require(len(cases) == len(rows), 'Case projection count differs')
                meta['verified'] = True
            except records.StaleProjection:
                meta['error'] = 'StaleProjection'
            if meta['verified']:
                yield meta
                require(case_rows(source) == rows and case_rows(copy) == rows, 'Case projection changed')
                return
        # A stale projection must not contribute evidence. Real views will
        # report the missing Django table on the four-table restore instead.
        yield meta
        require(case_rows(source) == rows and case_rows(copy) == rows, 'Case projection changed')
    finally:
        connections[CASE_ALIAS].close()
        del connections[CASE_ALIAS]
        del connections.databases[CASE_ALIAS]


def code_pin():
    import archive_research

    package = Path(archive_research.__file__).resolve().parent
    files = sorted(path for path in package.rglob('*') if path.is_file()
                   and path.suffix in ('.py', '.html', '.css', '.js', '.toml')
                   and not path.name.startswith('test_'))
    return digest({str(path.relative_to(package)): sha256(path.read_bytes()).hexdigest() for path in files})


def journal_pins():
    from archive_research.web.history.authored import Journal

    result = {}
    for name in ('entities', 'reviews', 'assertions'):
        data = bytes(Journal(name).read())
        result[name] = dict(events=len(data.splitlines()), sha256=sha256(data).hexdigest())
    return result


def input_pins(runtime, frozen, version):
    from django.conf import settings
    from django.db import connections
    from archive_research.web.research import wf_directory
    import django

    require(journal_pins() == frozen['journals'], 'Journal mismatch')
    with connections['workbench'].cursor() as cur:
        cur.execute("SET statement_timeout = '300s'")
        cur.execute("""SELECT u.unit, u.imported_at, u.source_counts::text, n.total
                       FROM workbench.unit_import u FULL JOIN
                         (SELECT unit, count(*) AS total FROM workbench.record GROUP BY unit) n USING(unit)
                       ORDER BY u.unit""")
        imports = {unit: dict(imported=stamp.isoformat(), counts=json.loads(counts), rows=total)
                   for unit, stamp, counts, total in cur.fetchall()}
        cur.execute("SET statement_timeout = '60s'")
    expected = frozen['environment']['units']
    require(imports == expected and len(imports) == 14, 'Restored collection imports differ')
    require(settings.PROJECT['wf_directory']['report_sha256'] == frozen['environment']['directory_sha256']
            and wf_directory.snapshot(), 'Validated directory differs')
    return dict(reference=REFERENCE, code=code_pin(), runner=sha256(Path(__file__).read_bytes()).hexdigest(),
                project=sha256((runtime/'project.toml').read_bytes()).hexdigest(),
                machine=sha256((runtime/'machine.toml').read_bytes()).hexdigest(),
                evidence=sha256((runtime/'records/evidence.json').read_bytes()).hexdigest(),
                journals=frozen['journals'], imports=imports, directory=frozen['environment']['directory_sha256'],
                postgresql=version, django=django.get_version(), panel=frozen['panel'],
                topics=frozen['topics'])


def route(name, **params):
    from django.urls import reverse

    return reverse(name) + '?' + urlencode(params)


def requests(topics):
    from archive_research.web.search.archive_search import PAGE_SIZE

    for topic in topics:
        key, query = topic['id'], topic['query']
        for mode, params in (
                ('archive', {'q': query}), ('archive-page2', {'q': query, 'page': 2}),
                ('catalogue', {'q': query, 'scope': 'catalogue'}),
                ('catalogue-page2', {'q': query, 'scope': 'catalogue', 'page': 2})):
            yield dict(id=f'{key}/{mode}', mode=mode, url=route('archive_research', **params))
        for index, seed in enumerate(topic['seeds'], 1):
            prefix = f'{key}/seed{index}'
            yield dict(id=f'{prefix}/workspace', mode='workspace', url=route('intake', item=seed))
            for method, term, offset in (('Lokal', 'compare', 0), ('Archiv', query, 0),
                                          ('Archiv', query, PAGE_SIZE), ('Katalog', query, 0),
                                          ('Katalog', query, PAGE_SIZE)):
                mode = 'study-' + method + ('-page2' if offset else '')
                yield dict(id=f'{prefix}/{mode}', mode=mode,
                           url=route('photo_study', item=seed, method=method, q=term, offset=offset))
            yield dict(id=f'{prefix}/compare', mode='compare', url=route('workbench_compare', photo=seed))


def safe_url(url, expected=None):
    from django.urls import resolve

    fields = urlsplit(url)
    require(not fields.scheme and not fields.netloc and fields.path.startswith('/'), 'External or invalid URL')
    match = resolve(fields.path)
    require(match.url_name in ROUTES and (not expected or match.url_name == expected),
            'Request is outside the read-only workbench route allowlist')
    return fields, match


def result_rows(context):
    """Record stable displayed evidence identities and ordered content fingerprints."""
    groups = ('hits', 'question_hits', 'rows', 'items', 'passages', 'visual', 'active_hits',
              'open_hits', 'rejected_hits', 'readings', 'matches', 'page_crops', 'enriched')
    result = {}
    for group in groups:
        value = context.get(group)
        if isinstance(value, (list, tuple)):
            result[group] = [dict(key=row.get('key') or row.get('id'),
                                  revision=row.get('revision') or row.get('revision_hash') or row.get('digest'),
                                  sha256=digest(row)) for row in value if isinstance(row, dict)]
    return result


def follow_requests(spec, context):
    """Follow only links emitted by the real views, with bound revisions where supplied."""
    follow = []

    def add(mode, url, expected):
        if url:
            fields, _ = safe_url(url, expected)
            local = fields.path + ('?' + fields.query if fields.query else '')
            follow.append(dict(id=spec['id'] + '/' + mode, mode=mode, url=local))

    if spec['mode'] == 'workspace':
        study = context.get('study', {})
        root = study.get('root')
        source = next((row for row in study.get('items', ()) if row.get('id') == root), {})
        add('photo-media', source.get('image'), 'workbench_media')
        for n, key in enumerate(study.get('state', {}).get('ignored', {}), 1):
            add(f'dismissed-{n}', route('photo_study', item=root, candidate=key), 'photo_study')
    elif spec['mode'] == 'archive':
        # Open the first displayed newspaper comparison, without consulting the reference answers.
        for row in (*context.get('hits', ()), *context.get('question_hits', ())):
            url = row.get('original')
            if row.get('kind') == 'passage' and url and urlsplit(url).path == '/pruefen/':
                add('newspaper-compare', url, 'workbench_compare')
                break
    elif spec['mode'] in ('compare', 'newspaper-compare'):
        add('page-media', context.get('page_image'), 'workbench_media')
        add('crop-media', context.get('crop_image'), 'workbench_media')
    return follow


def request(spec, principal, *, verify_connections=True):
    from django.db import connections
    from django.http import Http404
    from django.core.exceptions import PermissionDenied
    from django.template import Template
    from django.test import RequestFactory
    from django.test.signals import template_rendered
    from django.test.utils import instrumented_test_render

    fields, match = safe_url(spec['url'])
    req = RequestFactory().get(fields.path + '?' + fields.query, HTTP_HOST='127.0.0.1')
    req.user = principal
    req.resolver_match = match
    measurements = defaultdict(lambda: {'calls': 0, 'seconds': 0.0, 'errors': 0, 'error_states': Counter()})
    captured = {}

    def rendered(sender, template, context, **kwargs):
        if template.name in TEMPLATES:
            captured.update(context.flatten())

    def sql(execute, statement, params, many, info):
        stats = measurements[info['connection'].alias + '/' + sha256(str(statement).encode()).hexdigest()]
        stats['calls'] += 1
        start = perf_counter()
        try:
            return execute(statement, params, many, info)
        except Exception as exc:
            stats['errors'] += 1
            stats['error_states'][getattr(exc.__cause__, 'sqlstate', None) or type(exc).__name__] += 1
            raise
        finally:
            stats['seconds'] += perf_counter() - start

    response = None
    result = dict(request=spec, status=None, error=None, warnings=[], follow=[], results={})
    # HttpResponse.close() fires request_finished and may close zero-age aliases.
    # Recheck the read-only transaction and restore finite timeout on each connection.
    if verify_connections:
        for alias in ALIASES:
            with connections[alias].cursor() as cur:
                cur.execute('SHOW transaction_read_only')
                require(cur.fetchone()[0] == 'on', 'Request database lost read-only mode')
                cur.execute("SET statement_timeout = '60s'")
    started = perf_counter()
    template_rendered.connect(rendered, weak=False)
    try:
        with ExitStack() as stack:
            stack.enter_context(patch.object(Template, '_render', instrumented_test_render))
            for alias in connections.databases:
                stack.enter_context(connections[alias].execute_wrapper(sql))
            response = match.func(req, *match.args, **match.kwargs)
            result['status'] = response.status_code
            result['type'] = response.get('Content-Type', '')
            if response.streaming:
                hasher, size = sha256(), 0
                for chunk in response.streaming_content:
                    hasher.update(chunk)
                    size += len(chunk)
                result.update(sha256=hasher.hexdigest(), bytes=size)
            elif 'application/json' in result['type']:
                data = json.loads(response.content)
                result.update(sha256=digest(data), bytes=len(response.content), results=result_rows(data))
                result['warnings'] = data.get('warnings', []) + data.get('missing', [])
                if data.get('error'):
                    result['error'] = data['error']
            else:
                body = CSRF.sub(rb'\g<1>CSRF', response.content)
                result.update(sha256=sha256(body).hexdigest(), bytes=len(body), results=result_rows(captured))
                if 'study' in captured:
                    result['results'].update(result_rows(captured['study']))
                result['warnings'] = [name for name, value in captured.items() if value is True and
                                      (name.endswith('_error') or name in ('offline', 'history_unavailable'))]
                if response.status_code == 200:
                    result['follow'] = follow_requests(spec, captured)
            if response.status_code != 200 and not result['error']:
                result['error'] = f'HTTP {response.status_code}'
    except (Http404, PermissionDenied) as exc:
        result.update(status=404 if isinstance(exc, Http404) else 403, error=type(exc).__name__)
    except Exception as exc:
        # Error classes are enough to identify missing coverage without serializing secrets or tracebacks.
        result['error'] = type(exc).__name__
    finally:
        if response is not None:
            response.close()
        template_rendered.disconnect(rendered)
    result['seconds'] = perf_counter() - started
    result['sql'] = dict(measurements)
    return result


def summarize(entries):
    modes = defaultdict(list)
    for entry in entries.values():
        modes[entry['request']['mode']].append(entry)
    summary = {}
    for mode, rows in modes.items():
        times = sorted(row['seconds'] for row in rows if row['status'] == 200 and not row['error'])
        summary[mode] = dict(requests=len(rows), successes=len(times),
                             errors=Counter(row['error'] for row in rows if row['error']),
                             warnings=sum(bool(row['warnings']) for row in rows),
                             median_seconds=median(times) if times else None,
                             p95_seconds=times[ceil(.95 * len(times))-1] if times else None,
                             sql_calls=sum(s['calls'] for row in rows for s in row['sql'].values()),
                             sql_execute_seconds=sum(s['seconds'] for row in rows for s in row['sql'].values()))
    return summary


def save(output, report):
    if output.exists():
        private_file(output)
    with NamedTemporaryFile(mode='w', dir=output.parent, delete=False) as handle:
        temp = Path(handle.name)
        try:
            json.dump(dict(report, checksum=digest(report)), handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
            os.replace(temp, output)
        finally:
            temp.unlink(missing_ok=True)


def run(runtime: Path, reference: Path, output: Path, case_snapshot: Path):
    """Resume only if the pinned data, source, settings, and route plan still match."""
    from archive_research.web.research.baseline_checks import _digest
    from archive_research.web.history import records
    from django.db import connections

    retained = runtime.parent / 'retained'
    require(all(p.is_absolute() and p.resolve() == p for p in (runtime, reference, output))
            and reference.parent == output.parent == retained and output != reference
            and retained.stat().st_uid == os.geteuid() and retained.stat().st_mode & 0o777 == 0o700,
            'Choose a private separate output alongside the frozen reference')
    require(case_snapshot.parent == retained and case_snapshot.resolve() == case_snapshot
            and case_snapshot not in (output, reference), 'Choose a separate private case snapshot')
    private_file(reference)
    frozen = json.loads(reference.read_text())
    require(frozen.pop('checksum') == REFERENCE and _digest(frozen) == REFERENCE and frozen['complete'],
            'Reference receipt checksum mismatch')
    frozen = frozen['pins']
    require(len(frozen['topics']) == 95 and sum(len(t['seeds']) for t in frozen['topics']) == 38,
            'Reference topics or seeds differ')
    version = verify_target(runtime, retained)
    pins = input_pins(runtime, frozen, version)
    # Existing GET case-record readers open an exclusive lock with O_CREAT. Keep
    # that lock inside this disposable instance, while still reading real evidence.
    lock = records.file_lock
    isolated_lock = Path(connections.databases['workbench']['HOST']) / 'request-probe.lock'

    def read_lock(path):
        require(path == runtime / 'records/.research.lock', 'Unexpected case lock path')
        return lock(isolated_lock)

    with patch.object(records, 'file_lock', read_lock), case_projection(case_snapshot, isolated_lock.parent) as projection:
        pins['case_projection'] = projection
        return collect_plan(runtime, frozen, output, version, pins)


def collect_plan(runtime, frozen, output, version, pins):
    from django.contrib.auth import get_user_model

    plan = list(requests(frozen['topics']))
    pins['route_plan'] = digest(plan)
    report = dict(pins=pins, complete=False, entries={}, base_requests=len(plan),
                  limitations=[
                      'RequestFactory with unsaved authenticated staff principal; URL resolution, decorators, views and templates exercised. Login/session middleware, browser JS and request transport untested.',
                      'Read-only four-table snapshot plus a separate case-only read-only SQLite projection, used only if real revision and key checks pass. No save, undo, stale write, external model, or account tests.',
                      'Case evidence reads use an isolated lock file alongside the disposable PostgreSQL socket. The real readable evidence is pinned before and after.',
                      'Lokal uses the compare purpose for every seed; other purposes and standalone visual methods untested.',
                      'HNSW indexes omitted by the four-table restore. Visual rankings and latency reflect this restore.',
                      'Wall times include view execution, fetches, rendering and streaming. SQL wrapper measures execute only; includes neither separate fetch time nor complete replay timings.',
                      'Comparison/page/crop/media and dismissal links followed when the corresponding views expose them. No original TIFF/PDF downloads.'
                  ])
    if output.exists():
        private_file(output)
        report = json.loads(output.read_text())
        require(report.pop('checksum') == digest(report) and report['pins'] == pins,
                'Receipt damaged or different pinned inputs')
    principal = get_user_model()(username='offline-staff-probe', is_staff=True, is_active=True)
    entries = report['entries']
    visited = set()

    def collect(spec):
        key = spec['id']
        require(key not in visited, 'Duplicate scheduled request')
        visited.add(key)
        if key in entries:
            require(entries[key]['request'] == spec, 'Saved request differs')
        else:
            entries[key] = request(spec, principal)
            report['complete'] = False
            report['summary'] = summarize(entries)
            save(output, report)
            print('Workbench request', key, entries[key]['status'],
                  round(entries[key]['seconds'], 3), entries[key]['error'] or '', flush=True)
        for child in entries[key]['follow']:
            collect(child)

    for spec in plan:
        collect(spec)
    require(set(entries) == visited, 'Unexpected receipt entries')
    require(input_pins(runtime, frozen, version) | {'route_plan': digest(plan),
                                                   'case_projection': pins['case_projection']} == pins,
            'Pinned inputs changed during request probe')
    report['complete'] = True
    report['summary'] = summarize(entries)
    report['coverage'] = dict(expected_base=len(plan), completed_base=sum(spec['id'] in entries for spec in plan),
                              errors=sum(bool(e['error']) for e in entries.values()),
                              warnings=sum(bool(e['warnings']) for e in entries.values()),
                              follow_requests=len(entries)-len(plan),
                              ignored_candidates_reopened=sum(e['request']['mode'].startswith('dismissed-')
                                                              and e['status']==200 for e in entries.values()))
    save(output, report)
    return report


if __name__ == '__main__':
    print(__doc__.strip())
