"""Atomic refresh of the file-backed archive workbench projection."""
from collections import Counter
import csv
import hashlib
import io
import json
import re

from django.db import connections, transaction

from archive_research.web.search.historical import LOCAL_COLUMNS
from archive_research.workbench_dinov3 import PILOT_PROJECTION
from archive_research.workbench_dinov3_batch import BATCH_PROJECTION
from archive_research.unit_config import CORE, UNITS, UNIT_FOLDERS
from archive_research.workbench_inputs import InputOfflineError, ProjectionRow, _key, iter_unit_rows, mixed_permitted


SEARCH_COLUMNS = ("""search_vector tsvector STORAGE MAIN GENERATED ALWAYS AS
                     (to_tsvector('german'::regconfig, search_text)) STORED""", *LOCAL_COLUMNS)


def require_search_projection(cursor):
    """Do not stage or replace records in a projection from an older release."""
    cursor.execute("""SELECT attname FROM pg_attribute
                      WHERE attrelid='workbench.record'::regclass AND attgenerated='s'
                        AND NOT attisdropped""")
    generated = {name for name, in cursor.fetchall()}
    if any(column.split()[0] not in generated for column in SEARCH_COLUMNS):
        raise ValueError('Incompatible search projection. Rebuild separately before switching releases.')


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True,
                      separators=(',', ':'))


def initialize(cursor):
    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS workbench.record (
            unit text NOT NULL,
            kind text NOT NULL,
            record_key text NOT NULL,
            payload jsonb NOT NULL,
            search_text text NOT NULL DEFAULT '',
            embedding vector,
            vector_space text,
            content_sha256 text NOT NULL,
            {", ".join(SEARCH_COLUMNS)},
            PRIMARY KEY (unit, kind, record_key),
            CHECK (vector_space IS NULL OR embedding IS NOT NULL)
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS workbench.unit_import (
            unit text PRIMARY KEY, source_counts jsonb NOT NULL,
            imported_at timestamptz NOT NULL DEFAULT now()
        )
    """)


def _staff_pairs(unit, rows, grants):
    """Project only verified pairs from a complete, independently reviewed snapshot.

    The private caller verifies the approval and source receipts first. Neither
    a catalogue row nor a unit default can issue its own grant.
    """
    for row in rows:
        if row.unit != unit or row.kind != 'catalogue.objects' or not row.key.startswith(unit + ':catalogue.objects:'):
            raise ValueError('Invalid staff metadata identity')
        grant = grants.get((unit, row.key))
        if not isinstance(grant, dict):
            continue
        meta = row.payload.get('metadata', {})
        sections = (row.payload, meta, row.payload.get('source', {}), row.payload.get('content', {}))
        if any(not isinstance(obj, dict) or obj.get('accession_hold_reason')
               or any(obj.get(field) not in (None, '', 'publication blocked')
                      for field in ('access_restriction','representation_access_restriction'))
               for obj in sections):
            continue
        revision = row.payload.get('source_revision')
        title, inventory = meta.get('title'), meta.get('inventory')
        if (not all(isinstance(s, str) and s.strip() for s in (title, inventory))
                or not isinstance(revision, str) or not re.fullmatch('[a-f0-9]{64}', revision)
                or (revision, title, inventory) != (grant.get('revision'), grant.get('title'), grant.get('inventory'))
                or not isinstance(grant.get('rule_id'), str) or not re.fullmatch('[a-f0-9]{64}', grant['rule_id'])):
            continue
        pair = dict(title=title, inventory=inventory)
        payload = dict(metadata=pair, source_revision=revision)
        permission = dict(**pair, target=row.key, source_revision=revision, rule=grant['rule_id'],
                          folder=UNITS[unit].folder)
        lines = [inventory, title]
        # Existing title/inventory approvals never authorize excerpts. A scoped
        # decision cannot fall back to those approvals on denial or expiry.
        if set(grant) - {'unit', 'identity', 'revision', 'title', 'inventory', 'rule_id'}:
            if not all(mixed_permitted(row, grant, 'internal_research', field) for field in pair):
                continue
            media = row.payload['media']
            citations = []
            if mixed_permitted(row, grant, 'internal_research', 'evidence'):
                for part in row.payload['evidence']:
                    citations.append({k:part[k] for k in ('page','stream','start_ms','end_ms','text') if k in part})
                    lines.append(part['text'])
            payload.update(media=media, citations=citations)
            permission.update(media=media, citations=citations, purpose='internal_research', decision='allowed')
        yield ProjectionRow(unit, row.kind, row.key, payload, '\n'.join(lines))
        kind = 'permission.staff_metadata'
        yield ProjectionRow(unit, kind, _key(unit, kind, row.key), permission)


def stage_unit(cursor, unit, rows, *, extracts=False, embedding_projection=None, supplement=None,
               staff_grants=None):
    counts = Counter()
    if staff_grants is not None:
        if unit not in UNITS or unit in CORE or extracts or embedding_projection or supplement:
            raise ValueError('Invalid staff metadata scope')
        rows = _staff_pairs(unit, rows, staff_grants)
    buffer = io.StringIO(newline='')
    writer = csv.writer(buffer)
    # FORCE_NOT_NULL preserves an empty search string. Optional vectors and
    # their space are the only nullable fields in this COPY stream.
    with cursor.copy("""COPY workbench_stage
            (unit, kind, record_key, payload, search_text, embedding, vector_space, content_sha256)
            FROM STDIN WITH (FORMAT CSV, FORCE_NOT_NULL (search_text))""") as copy:
        for row in rows:
            if row.kind == 'permission.staff_metadata' and staff_grants is None:
                raise ValueError('Grant records require a verified staff snapshot')
            if row.unit != unit or not row.kind or not row.key:
                raise ValueError(f'Invalid import identity in {unit}')
            if row.kind.startswith('extract.') != extracts:
                raise ValueError(f'Unexpected record kind in import scope: {unit}/{row.kind}')
            if embedding_projection and (row.kind != 'embedding' or row.payload.get('method') != 'dinov3'):
                raise ValueError(f'Unexpected non-DINOv3 embedding in import scope: {unit}/{row.kind}')
            projection = row.payload.get('projection')
            if embedding_projection == BATCH_PROJECTION and projection != BATCH_PROJECTION:
                raise ValueError(f'Unexpected projection in batch embedding import: {unit}/{row.key}')
            if projection in (PILOT_PROJECTION, BATCH_PROJECTION) and projection != embedding_projection:
                raise ValueError(f'Unexpected embedding projection in import scope: {unit}/{row.key}')
            payload = encode(row.payload)
            vector = encode(row.embedding) if row.embedding is not None else None
            # JSON escapes control characters. Framing also distinguishes empty and null fields.
            fields = (payload, row.search_text, vector, row.vector_space)
            digest = hashlib.sha256()
            for field in fields:
                if field is None:
                    digest.update(b'-')
                else:
                    data = field.encode('utf-8')
                    digest.update(str(len(data)).encode('ascii') + b':')
                    digest.update(data)
            writer.writerow((unit, row.kind, row.key, *fields, digest.hexdigest()))
            counts[row.kind] += 1
            if buffer.tell() >= 512 * 1024:
                copy.write(buffer.getvalue().encode('utf-8'))
                buffer.seek(0)
                buffer.truncate()
        if buffer.tell():
            copy.write(buffer.getvalue().encode('utf-8'))
    if supplement:
        if not extracts or counts[supplement] != 1:
            raise ValueError(f'{unit} requires one verified research supplement')
        return dict(sorted(counts.items()))
    required = 'embedding' if embedding_projection else 'extract.artifact' if extracts else 'catalogue.objects'
    if not counts[required] and staff_grants is None:
        raise ValueError(f'{unit} import contained no {required} records')
    if extracts and (not counts['extract.inventory'] or not (counts.keys() - {'extract.artifact', 'extract.inventory'})):
        raise ValueError(f'{unit} import contained no inventory or extract results')
    return dict(sorted(counts.items()))


def _verify_alternative_sources(cursor, *, full_refresh):
    pages = 'pg_temp.workbench_stage' if full_refresh else 'workbench.record'
    cursor.execute(f"""SELECT s.record_key FROM pg_temp.workbench_stage s
        WHERE s.kind='extract.trial_ocr' AND s.payload ? 'prior_record'
          AND NOT EXISTS (SELECT 1 FROM {pages} p
              WHERE p.unit=s.unit AND p.kind='extract.ocr'
                AND p.record_key=s.payload->>'prior_record'
                AND p.payload->'source'=s.payload->'source')
        LIMIT 1""")
    if cursor.fetchone():
        raise ValueError('Alternative reading does not match the previous source')


def _verify_feb_pages(cursor, *, full_refresh):
    # The current OCR selection is authoritative. A historical receipt or a
    # package's embedded allowlist cannot independently release a held page.
    pages = 'pg_temp.workbench_stage' if full_refresh else 'workbench.record'
    cursor.execute(f"""WITH allowed AS MATERIALIZED (
        SELECT payload->'source' AS source FROM {pages}
        WHERE unit='feb' AND kind='extract.ocr')
        SELECT s.record_key FROM pg_temp.workbench_stage s
        WHERE s.unit='feb' AND s.kind IN ('extract.regional_comparison','extract.historical_trial',
                    'extract.trial_receipt','extract.trial_ocr','extract.sift_control')
          AND NOT EXISTS (SELECT 1 FROM allowed a WHERE a.source=s.payload->'source')
        LIMIT 1""")
    if cursor.fetchone():
        raise ValueError('Recovered FEB evidence is outside the current OCR page selection')


def refresh(units, holdings_root, research_root, *, alias='workbench', reader=iter_unit_rows,
            progress=None, extracts=False, dinov3=False, embedding_projection=None, staff_grants=None, graph=None):
    """Readers see the preceding complete projection until the requested import commits."""
    units = tuple(units)
    if staff_grants is None and not set(units) <= UNIT_FOLDERS.keys():
        raise ValueError('Unit outside legacy import scope')
    if staff_grants is not None and (not set(units) <= UNITS.keys() - CORE.keys()
                                     or extracts or dinov3 or embedding_projection):
        raise ValueError('Invalid staff metadata scope')
    if dinov3:
        if embedding_projection is not None:
            raise ValueError('Choose one DINOv3 projection')
        embedding_projection = PILOT_PROJECTION
    if embedding_projection not in (None, PILOT_PROJECTION, BATCH_PROJECTION):
        raise ValueError(f'Unknown embedding projection: {embedding_projection}')
    if extracts and embedding_projection:
        raise ValueError('Choose one workbench import scope')
    connection = connections[alias]
    if connection.vendor != 'postgresql':
        raise ValueError('The workbench projection requires PostgreSQL')
    report = {}
    with transaction.atomic(using=alias), connection.cursor() as cursor:
        # Serialize importing processes, including first-time schema creation.
        cursor.execute("SELECT pg_advisory_xact_lock(hashtext('iss_archive_workbench_import'))")
        initialize(cursor)
        require_search_projection(cursor)
        cursor.execute("""CREATE TEMP TABLE workbench_stage
                          (LIKE workbench.record INCLUDING CONSTRAINTS) ON COMMIT DROP""")
        available = []
        for unit in units:
            if progress:
                progress(f'Reading {unit}')
            try:
                # A disconnected source may fail after some COPY rows have been sent.
                with transaction.atomic(using=alias):
                    rows = reader(unit, holdings_root=holdings_root, research_root=research_root)
                    counts = stage_unit(cursor, unit, rows, extracts=extracts, embedding_projection=embedding_projection,
                                        staff_grants=staff_grants)
            except InputOfflineError as error:
                if staff_grants is not None:
                    raise
                report[unit] = {'status': 'offline', 'reason': str(error)}
                continue
            available.append(unit)
            report[unit] = {'status': 'online', 'counts': counts}
            if progress:
                progress(f'{unit} staged {sum(counts.values()):,} records')
        if not available:
            cursor.execute("DROP TABLE pg_temp.workbench_stage")
            return report
        # A duplicate producer key aborts before the live projection changes.
        cursor.execute('CREATE UNIQUE INDEX ON workbench_stage (unit, kind, record_key)')
        cursor.execute('ANALYZE workbench_stage')
        if staff_grants is not None:
            scope = "r.kind IN ('catalogue.objects','permission.staff_metadata')"
            scope_params = []
            cursor.execute("""SELECT 1 FROM workbench.record WHERE unit=ANY(%s)
                              AND kind='catalogue.objects' AND NOT (payload ? 'source_revision') LIMIT 1""",
                           [available])
            if cursor.fetchone():
                raise ValueError('Cannot replace an existing native catalogue with staff metadata')
        elif embedding_projection:
            scope = """r.kind = 'embedding' AND r.payload->>'method' = 'dinov3'
                       AND r.payload->>'projection' = %s"""
            scope_params = [embedding_projection]
        else:
            scope = """starts_with(r.kind, 'extract.') = %s
                       AND NOT (r.kind = 'embedding' AND r.payload->>'method' IS NOT DISTINCT FROM 'dinov3'
                                AND r.payload->>'projection' IS NOT NULL)"""
            scope_params = [extracts]
        if extracts:
            _verify_alternative_sources(cursor, full_refresh=True)
            if 'feb' in available:
                _verify_feb_pages(cursor, full_refresh=True)
            cursor.execute("""SELECT r.unit FROM workbench.record r
                WHERE r.unit = ANY(%s) AND r.kind IN ('extract.supplement','extract.work_recovery',
                    'extract.runpod_return','extract.runpod_inputs','extract.held_inventory') AND NOT EXISTS (
                    SELECT 1 FROM workbench_stage s
                    WHERE (r.unit,r.kind,r.record_key) = (s.unit,s.kind,s.record_key)
                    AND r.payload#>>'{result,sha256}' = s.payload#>>'{result,sha256}') LIMIT 1""",
                [available])
            missing = cursor.fetchone()
            if missing:
                raise ValueError(f'Missing or changed installed research supplement for {missing[0]}')
        # Derive the exact delta from the three writes, inside the import lock.
        if graph is not None:
            graph.begin(cursor)
        else:
            cursor.execute("SELECT to_regclass('workbench.graph_fact')")
            if cursor.fetchone()[0] is not None:
                raise ValueError('Graph projection present. Supply the current graph policy for this import.')

        def mutate(statement, params=()):
            if graph is not None:
                statement = ("WITH changed AS (" + statement +
                             " RETURNING r.unit,r.kind,r.record_key) "
                             "INSERT INTO pg_temp.graph_delta SELECT * FROM changed")
            cursor.execute(statement, params)
            return cursor.rowcount

        deleted = mutate(f"""DELETE FROM workbench.record r
                          WHERE r.unit = ANY(%s) AND {scope} AND NOT EXISTS (
                            SELECT 1 FROM workbench_stage s
                            WHERE (r.unit,r.kind,r.record_key) = (s.unit,s.kind,s.record_key))""",
                       [available, *scope_params])
        updated = mutate("""UPDATE workbench.record r SET
                              payload=s.payload, search_text=s.search_text, embedding=s.embedding,
                              vector_space=s.vector_space, content_sha256=s.content_sha256
                          FROM workbench_stage s
                          WHERE (r.unit,r.kind,r.record_key) = (s.unit,s.kind,s.record_key)
                              AND r.content_sha256 <> s.content_sha256""")
        added = mutate("""INSERT INTO workbench.record AS r
                              (unit,kind,record_key,payload,search_text,embedding,vector_space,content_sha256)
                          SELECT s.unit,s.kind,s.record_key,s.payload,s.search_text,s.embedding,s.vector_space,s.content_sha256
                          FROM workbench_stage s WHERE NOT EXISTS (
                              SELECT 1 FROM workbench.record r
                              WHERE (r.unit,r.kind,r.record_key) = (s.unit,s.kind,s.record_key))""")
        if graph is not None:
            report['graph'] = graph.finish(cursor, added + updated + deleted)
        for unit in available:
            cursor.execute('SELECT source_counts::text FROM workbench.unit_import WHERE unit=%s', [unit])
            previous = cursor.fetchone()
            kept = json.loads(previous[0]) if previous else {}
            if staff_grants is not None:
                kept = {kind: count for kind, count in kept.items()
                        if kind not in ('catalogue.objects','permission.staff_metadata')}
            elif not embedding_projection:
                kept = {kind: count for kind, count in kept.items() if kind.startswith('extract.') != extracts}
            total_counts = {**kept, **report[unit]['counts']}
            if not extracts:
                # The core and DINOv3 refreshes share the embedding kind.
                cursor.execute("SELECT count(*) FROM workbench.record WHERE unit=%s AND kind='embedding'", [unit])
                (embedding_count,) = cursor.fetchone()
                if embedding_count:
                    total_counts['embedding'] = embedding_count
                else:
                    total_counts.pop('embedding', None)
            if staff_grants is not None and not (added or updated or deleted) and previous:
                if json.loads(previous[0]) == total_counts:
                    continue
            cursor.execute("""INSERT INTO workbench.unit_import (unit,source_counts)
                              VALUES (%s,%s::jsonb) ON CONFLICT (unit) DO UPDATE
                              SET source_counts=excluded.source_counts, imported_at=now()""",
                           [unit, encode(total_counts)])
        cursor.execute("""CREATE INDEX IF NOT EXISTS record_german_text ON workbench.record
                          USING gin (search_vector) WHERE search_text <> ''""")
        cursor.execute("""CREATE INDEX IF NOT EXISTS record_title_trgm ON workbench.record
                          USING gin ((payload->'metadata'->>'title') gin_trgm_ops)
                          WHERE kind='catalogue.objects'""")
        cursor.execute("""CREATE INDEX IF NOT EXISTS record_vector_space ON workbench.record
                          (vector_space) WHERE embedding IS NOT NULL""")
        cursor.execute('DROP TABLE pg_temp.workbench_stage')
        report['changes'] = {'added': added, 'updated': updated, 'deleted': deleted}
    return report


def append_supplements(units, holdings_root, research_root, *, alias='workbench', progress=None,
                       recovery=False, runpod=False):
    """Add verified evidence to an existing projection without replacing any record."""
    units = tuple(units)
    if not set(units) <= UNIT_FOLDERS.keys():
        raise ValueError('Unit outside legacy import scope')
    from archive_research.research_supplement import iter_supplement_rows
    from archive_research.work_recovery import iter_recovered_rows
    if recovery and runpod:
        raise ValueError('Choose one research supplement scope')
    if runpod:
        from archive_research.runpod_returns import iter_runpod_rows
        reader, marker = iter_runpod_rows, 'extract.runpod_return'
    elif recovery:
        reader, marker = iter_recovered_rows, 'extract.work_recovery'
    else:
        reader, marker = iter_supplement_rows, 'extract.supplement'

    connection = connections[alias]
    if connection.vendor != 'postgresql':
        raise ValueError('The workbench projection requires PostgreSQL')
    report = {}
    with transaction.atomic(using=alias), connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(hashtext('iss_archive_workbench_import'))")
        require_search_projection(cursor)
        cursor.execute("""CREATE TEMP TABLE workbench_stage
                          (LIKE workbench.record INCLUDING CONSTRAINTS) ON COMMIT DROP""")
        for unit in units:
            rows = reader(unit, holdings_root=holdings_root, research_root=research_root)
            counts = stage_unit(cursor, unit, rows, extracts=True, supplement=marker)
            report[unit] = {'staged': counts, 'added': {}}
            if progress:
                progress(f'{unit} staged {sum(counts.values())} records')
        cursor.execute('CREATE UNIQUE INDEX ON workbench_stage (unit, kind, record_key)')
        cursor.execute('ANALYZE workbench_stage')
        if 'feb' in report:
            _verify_feb_pages(cursor, full_refresh=False)
        if runpod:
            _verify_alternative_sources(cursor, full_refresh=False)
        if runpod or recovery:
            cursor.execute("""SELECT r.unit FROM workbench.record r
                WHERE r.unit=ANY(%s) AND r.kind=%s
                  AND NOT EXISTS (SELECT 1 FROM workbench_stage s
                    WHERE (r.unit,r.kind,r.record_key)=(s.unit,s.kind,s.record_key)) LIMIT 1""",
                [list(report), 'extract.runpod_inputs' if runpod else 'extract.held_inventory'])
            if cursor.fetchone():
                raise ValueError('Missing installed companion evidence')
        # Reuse the comparison after insertion to verify every staged row
        # while the original files and exact COPY input are still available.
        different = """(s.content_sha256,s.payload,s.search_text,s.embedding,s.vector_space) IS DISTINCT FROM
                       (r.content_sha256,r.payload,r.search_text,r.embedding,r.vector_space)"""
        cursor.execute(f"""SELECT s.unit,s.kind,s.record_key FROM workbench_stage s
                           JOIN workbench.record r USING(unit,kind,record_key)
                           WHERE {different} LIMIT 1""")
        conflict = cursor.fetchone()
        if conflict:
            raise ValueError(f'Existing evidence differs: {conflict}')
        cursor.execute("""WITH added AS (
            INSERT INTO workbench.record
              (unit,kind,record_key,payload,search_text,embedding,vector_space,content_sha256)
            SELECT s.unit,s.kind,s.record_key,s.payload,s.search_text,s.embedding,s.vector_space,s.content_sha256
            FROM workbench_stage s WHERE NOT EXISTS (
                SELECT 1 FROM workbench.record r
                WHERE (r.unit,r.kind,r.record_key)=(s.unit,s.kind,s.record_key))
            RETURNING unit,kind)
            SELECT unit,kind,count(*) FROM added GROUP BY unit,kind""")
        for unit, kind, count in cursor.fetchall():
            report[unit]['added'][kind] = count
        cursor.execute(f"""SELECT s.unit,s.kind,s.record_key FROM workbench_stage s
                           LEFT JOIN workbench.record r USING(unit,kind,record_key)
                           WHERE r.unit IS NULL OR {different} LIMIT 1""")
        mismatch = cursor.fetchone()
        if mismatch:
            raise ValueError(f'Imported evidence differs: {mismatch}')
        for unit, detail in report.items():
            cursor.execute('SELECT source_counts::text FROM workbench.unit_import WHERE unit=%s FOR UPDATE', [unit])
            prior = cursor.fetchone()
            if not prior:
                raise ValueError(f'Missing base import: {unit}')
            total = Counter(json.loads(prior[0]))
            total.update(detail['added'])
            cursor.execute("""SELECT kind,count(*) FROM workbench.record
                              WHERE unit=%s GROUP BY kind""", [unit])
            if dict(total) != dict(cursor.fetchall()):
                raise ValueError(f'Import counts do not reconcile for {unit}')
            if detail['added']:
                cursor.execute("""UPDATE workbench.unit_import SET source_counts=%s::jsonb,
                                  imported_at=now() WHERE unit=%s""", [encode(total), unit])
        cursor.execute('DROP TABLE pg_temp.workbench_stage')
    return report
