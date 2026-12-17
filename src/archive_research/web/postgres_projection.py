"""Atomic refresh of the file-backed archive workbench projection."""
from collections import Counter
import csv
import hashlib
import io
import json

from django.db import connections, transaction

from archive_research.workbench_dinov3 import PILOT_PROJECTION
from archive_research.workbench_dinov3_batch import BATCH_PROJECTION
from archive_research.workbench_inputs import InputOfflineError, iter_unit_rows


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True,
                      separators=(',', ':'))


def initialize(cursor):
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS workbench.record (
            unit text NOT NULL,
            kind text NOT NULL,
            record_key text NOT NULL,
            payload jsonb NOT NULL,
            search_text text NOT NULL DEFAULT '',
            embedding vector,
            vector_space text,
            content_sha256 text NOT NULL,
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


def stage_unit(cursor, unit, rows, *, extracts=False, embedding_projection=None):
    counts = Counter()
    buffer = io.StringIO(newline='')
    writer = csv.writer(buffer)
    # FORCE_NOT_NULL preserves an empty search string. Optional vectors and
    # their space are the only nullable fields in this COPY stream.
    with cursor.copy("""COPY workbench_stage
            (unit, kind, record_key, payload, search_text, embedding, vector_space, content_sha256)
            FROM STDIN WITH (FORMAT CSV, FORCE_NOT_NULL (search_text))""") as copy:
        for row in rows:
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
    required = 'embedding' if embedding_projection else 'extract.artifact' if extracts else 'catalogue.objects'
    if not counts[required]:
        raise ValueError(f'{unit} import contained no {required} records')
    if extracts and (not counts['extract.inventory'] or not (counts.keys() - {'extract.artifact', 'extract.inventory'})):
        raise ValueError(f'{unit} import contained no inventory or extract results')
    return dict(sorted(counts.items()))


def refresh(units, holdings_root, research_root, *, alias='workbench', reader=iter_unit_rows,
            progress=None, extracts=False, dinov3=False, embedding_projection=None):
    """Readers see the preceding complete projection until the requested import commits."""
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
                    counts = stage_unit(cursor, unit, rows, extracts=extracts, embedding_projection=embedding_projection)
            except InputOfflineError as error:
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
        if embedding_projection:
            scope = """r.kind = 'embedding' AND r.payload->>'method' = 'dinov3'
                       AND r.payload->>'projection' = %s"""
            scope_params = [embedding_projection]
        else:
            scope = """starts_with(r.kind, 'extract.') = %s
                       AND NOT (r.kind = 'embedding' AND r.payload->>'method' IS NOT DISTINCT FROM 'dinov3'
                                AND r.payload->>'projection' IS NOT NULL)"""
            scope_params = [extracts]
        cursor.execute(f"""DELETE FROM workbench.record r
                          WHERE r.unit = ANY(%s) AND {scope} AND NOT EXISTS (
                            SELECT 1 FROM workbench_stage s
                            WHERE (r.unit,r.kind,r.record_key) = (s.unit,s.kind,s.record_key))""",
                       [available, *scope_params])
        deleted = cursor.rowcount
        cursor.execute("""UPDATE workbench.record r SET
                              payload=s.payload, search_text=s.search_text, embedding=s.embedding,
                              vector_space=s.vector_space, content_sha256=s.content_sha256
                          FROM workbench_stage s
                          WHERE (r.unit,r.kind,r.record_key) = (s.unit,s.kind,s.record_key)
                              AND r.content_sha256 <> s.content_sha256""")
        updated = cursor.rowcount
        cursor.execute("""INSERT INTO workbench.record
                              (unit,kind,record_key,payload,search_text,embedding,vector_space,content_sha256)
                          SELECT s.unit,s.kind,s.record_key,s.payload,s.search_text,s.embedding,s.vector_space,s.content_sha256
                          FROM workbench_stage s WHERE NOT EXISTS (
                              SELECT 1 FROM workbench.record r
                              WHERE (r.unit,r.kind,r.record_key) = (s.unit,s.kind,s.record_key))""")
        added = cursor.rowcount
        for unit in available:
            cursor.execute('SELECT source_counts::text FROM workbench.unit_import WHERE unit=%s', [unit])
            previous = cursor.fetchone()
            kept = json.loads(previous[0]) if previous else {}
            if not embedding_projection:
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
            cursor.execute("""INSERT INTO workbench.unit_import (unit,source_counts)
                              VALUES (%s,%s::jsonb) ON CONFLICT (unit) DO UPDATE
                              SET source_counts=excluded.source_counts, imported_at=now()""",
                           [unit, encode(total_counts)])
        cursor.execute("""CREATE INDEX IF NOT EXISTS record_german_text ON workbench.record
                          USING gin (to_tsvector('german',search_text)) WHERE search_text <> ''""")
        cursor.execute("""CREATE INDEX IF NOT EXISTS record_title_trgm ON workbench.record
                          USING gin ((payload->'metadata'->>'title') gin_trgm_ops)
                          WHERE kind='catalogue.objects'""")
        cursor.execute("""CREATE INDEX IF NOT EXISTS record_vector_space ON workbench.record
                          (vector_space) WHERE embedding IS NOT NULL""")
        cursor.execute('DROP TABLE pg_temp.workbench_stage')
        report['changes'] = {'added': added, 'updated': updated, 'deleted': deleted}
    return report
