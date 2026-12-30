"""Read source records, page geometry and linked WF crops from PostgreSQL."""
from contextlib import ExitStack
import json
from math import isfinite
from uuid import uuid4

from django.conf import settings
from django.db import connections, transaction

from archive_research.workbench_inputs import _key

from . import historical
from .vector_bindings import vector_is_current, vector_target_join


PHOTO_FILTER = f"unit = 'tfa' AND {historical.OBJECT_SQL}"


def _decode(cursor):
    names = [column.name for column in cursor.description]
    for row in cursor.fetchall():
        record = dict(zip(names, row))
        record['payload'] = json.loads(record['payload'])
        yield record


def _cursor(connection, resources, prefix, sql, parameters):
    cursor = resources.enter_context(connection.cursor())
    name = prefix + uuid4().hex
    cursor.execute(f'DECLARE {name} NO SCROLL CURSOR FOR {sql}', parameters)

    def close():
        # A failed statement invalidates the transaction. Its rollback closes
        # the portal, and another command would hide the original exception.
        if (connection.connection is not None and not connection.needs_rollback
                and connection.connection.info.transaction_status.name == 'INTRANS'):
            cursor.execute(f'CLOSE {name}')

    resources.callback(close)
    return cursor, name


def _score_batches(connection, sql, parameters):
    """Run the unsorted index scan once, before the blocking global sort.

    Pass only eligible keys, identities and scores between the two cursors.
    The second statement must see exactly the snapshot that supplied the keys.
    Leave other isolation levels and oversized transfers on the original SQL.
    """
    with ExitStack() as stack:
        cur = stack.enter_context(connection.cursor())
        # Older float output settings can collapse distinct real scores on
        # the wire before the final tie-break. Require round-trip output.
        cur.execute("SELECT current_setting('transaction_isolation'), current_setting('extra_float_digits')::int")
        isolation, digits = cur.fetchone()
        if isolation not in ('repeatable read', 'serializable') or digits < 1:
            return None
        cursor, name = _cursor(connection, stack, 'scores_', sql, parameters)
        blocks = []
        size = 0
        while True:
            cursor.execute(f'FETCH FORWARD 512 FROM {name}')
            rows = cursor.fetchall()
            if not rows:
                break
            block = json.dumps([dict(zip(('unit', 'kind', 'record_key', 'identity', 'score'), row,
                                         strict=True)) for row in rows],
                               ensure_ascii=False, allow_nan=False, separators=(',', ':'))[1:-1]
            size += len(block.encode('utf-8')) + 1
            if size > 32 * 1024 * 1024:
                return None
            blocks.append(block)
            if len(rows) < 512:
                break
        return '[' + ','.join(blocks) + ']'


def _stream_rows(alias, sql, parameters, resources, score_scan=None):
    """Keep global deduplication, collation, ranking and payload lookup in PostgreSQL."""
    connection = connections[alias]
    if not connection.in_atomic_block:
        resources.enter_context(transaction.atomic(using=alias))
    if score_scan is not None:
        scores = _score_batches(connection, score_scan, parameters)
        if scores is not None:
            if scores == '[]':
                return
            score_scan = """SELECT * FROM json_to_recordset(%s::json)
                AS s(unit text, kind text, record_key text, identity text, score real)"""
            parameters = [scores]
        sql = f'WITH ranked AS ({score_scan}), ' + sql
    prefix = 'rank_' if score_scan is not None or 'ts_rank_cd' in sql else 'results_'
    cursor, name = _cursor(connection, resources, prefix, sql, parameters)
    while True:
        cursor.execute(f'FETCH FORWARD 80 FROM {name}')
        count = cursor.rowcount
        yield from _decode(cursor)
        if count < 80:
            return


def _rows(alias, sql, parameters, *, resources=None, score_scan=None):
    if resources is not None:
        return _stream_rows(alias, sql, parameters, resources, score_scan)
    if score_scan is not None:
        raise ValueError('Scored cursors require an owning context')
    with connections[alias].cursor() as cursor:
        cursor.execute(sql, parameters)
        return list(_decode(cursor))


def get_photo(photo_key, *, alias='workbench'):
    if not photo_key:
        return None
    matches = _rows(alias, f"""
        SELECT record_key AS key, payload::text, content_sha256 AS digest FROM workbench.record
        WHERE {PHOTO_FILTER} AND record_key = %s
    """, [photo_key])
    return next(iter(matches), None)


def photo_ocr_batch(photos, *, alias='workbench'):
    """Bound each photograph independently to its own record range and master bytes."""
    wanted = []
    for photo in photos:
        meta = photo['payload']['metadata']
        if not all(meta.get(k) for k in ('record_key', 'master_sha256', 'master_relative_path')):
            continue
        prefix = _key('tfa', 'passage', meta['record_key'])[:-1]
        wanted.append((photo['key'], prefix + ',', prefix + ']', meta['master_sha256'].removeprefix('sha256:'),
                       'units/tfa/' + meta['master_relative_path']))
    results = {}
    if wanted:
        for row in _rows(alias, f"""
            SELECT want.photo_key, hit.*
            FROM unnest(%s::text[], %s::text[], %s::text[], %s::text[], %s::text[])
              AS want(photo_key, lo, hi, digest, path)
            CROSS JOIN LATERAL (
                SELECT record_key AS key, payload::text, left(search_text, 4000) AS text,
                       content_sha256 AS revision_hash
                FROM workbench.record
                WHERE unit='tfa' AND kind='passage' AND record_key >= want.lo AND record_key < want.hi
                  AND payload->>'object_key'=want.photo_key
                  AND payload#>>'{{source,sha256}}'=want.digest AND payload#>>'{{source,path}}'=want.path
                  AND {historical.TEXT_SQL}
                ORDER BY record_key LIMIT 8
            ) AS hit ORDER BY want.photo_key, hit.key
        """, [list(column) for column in zip(*wanted)]):
            results.setdefault(row.pop('photo_key'), []).append(row)
    return results


def visual_neighbors(photo_key, *, alias='workbench'):
    """Rank WF crop regions by exact cosine distance in the configured visual space."""
    if not photo_key:
        return []
    hits = _rows(alias, f"""
        WITH query_view AS MATERIALIZED (
            SELECT embedding, vector_space, target_revision AS photo_revision
            FROM workbench.record {vector_target_join()}
            WHERE unit = 'tfa' AND kind = 'embedding' AND embedding IS NOT NULL
              AND vector_space = %s AND payload->>'object_key' = %s
              AND payload->>'image_role' = 'photo'
              AND payload->>'compatibility' = 'compatible' AND {vector_is_current()}
            ORDER BY record_key
            LIMIT 1
        ), ranked AS (
            SELECT candidate.payload->>'region_key' AS region_key,
                   candidate.vector_space, candidate.payload->>'method' AS method,
                   query_view.photo_revision, target_revision AS crop_revision,
                   CASE WHEN vector_dims(candidate.embedding) = vector_dims(query_view.embedding)
                        THEN candidate.embedding <=> query_view.embedding END AS distance
            FROM query_view JOIN workbench.record candidate USING (vector_space)
            {vector_target_join('candidate')}
            WHERE candidate.unit = 'wf-sender' AND candidate.kind = 'embedding'
              AND candidate.embedding IS NOT NULL
              AND candidate.{historical.CROP_FLAG} AND target_revision IS NOT NULL
              AND {historical.registered_path("candidate.payload#>>'{source,path}'", 'candidate.unit')}
        ), nearest AS (
            SELECT region_key, vector_space, method, photo_revision, crop_revision, min(distance) AS distance
            FROM ranked WHERE distance IS NOT NULL
            GROUP BY region_key, vector_space, method, photo_revision, crop_revision
            ORDER BY distance, region_key LIMIT %s
        )
        SELECT region.record_key AS key, region.payload::text,
               page.record_key AS page_record_key, page.payload::text AS page_payload,
               page.content_sha256 AS page_digest,
               nearest.distance, nearest.vector_space, nearest.method,
               nearest.photo_revision, nearest.crop_revision, nearest.crop_revision AS digest
        FROM nearest JOIN workbench.record region ON region.record_key = nearest.region_key
        JOIN workbench.record page ON {historical.wf_parent_sql('region', 'page')}
        WHERE region.unit = 'wf-sender' AND region.kind = 'region'
          AND region.payload->>'method' = 'wf-figure'
        ORDER BY nearest.distance, region.record_key
    """, [settings.WORKBENCH_VISUAL_SPACE, photo_key, settings.WORKBENCH_VISUAL_LIMIT])
    for hit in hits:
        hit['page'] = dict(key=hit.pop('page_record_key'), payload=json.loads(hit.pop('page_payload')),
                           digest=hit.pop('page_digest'))
    return hits


def _wf_record(kind, key, alias):
    if not key:
        return None
    eligibility = {'page': historical.wf_page_sql, 'region': historical.wf_region_sql}.get(kind)
    allowed = eligibility('record') if eligibility else historical.TEXT_SQL
    matches = _rows(alias, f"""
        SELECT record_key AS key, payload::text, search_text AS text, content_sha256 AS digest
        FROM workbench.record WHERE unit = 'wf-sender' AND kind = %s AND record_key = %s
          AND {allowed}
    """, [kind, key])
    return next(iter(matches), None)


def _parent_page(payload, alias):
    page = _wf_record('page', _key('wf-sender', 'page', payload['page_key']), alias)
    return _same_source_page(payload, page)


def _same_source_page(payload, page):
    if (page and historical.wf_same_source(page['payload']['source'], payload['source'])
            and page['payload'].get('page_key', payload['page_key']) == payload['page_key']
            and page['payload'].get('object_key') == payload.get('object_key')):
        return page
    return None


def _box_percent(box, size):
    if not isinstance(box, list) or not isinstance(size, list) or len(box) != 4 or len(size) != 2:
        return None
    if not all(type(value) in (float, int) and isfinite(value) for value in [*box, *size]):
        return None
    left, top, right, bottom = box
    width, height = size
    if not (0 <= left < right <= width and 0 <= top < bottom <= height):
        return None
    return {'left': left * 100 / width, 'top': top * 100 / height,
            'width': (right - left) * 100 / width, 'height': (bottom - top) * 100 / height}


def _with_page(record, alias):
    page = _parent_page(record['payload'], alias)
    return _with_geometry(record, page) if page else None


def _with_geometry(record, page):
    payload = record['payload']
    record['page'] = page
    record['box_percent'] = _box_percent(payload.get('box_pdf_pt_xyxy'),
                                         page['payload'].get('pdf_dimensions_pt')) if page else None
    return record


def _crop_record(region_key, alias):
    crop = _wf_record('region', region_key, alias)
    if crop and crop['payload'].get('method') == 'wf-figure':
        return crop
    return None


def get_crop(region_key, *, alias='workbench'):
    """Get a crop, its parent page, and only the caption candidates explicitly bound to it."""
    crop = _crop_record(region_key, alias)
    if not crop:
        return None
    payload = crop['payload']
    keys = [_key('wf-sender', 'passage', 'caption', payload['page_key'], caption_id)
            for caption_id in payload.get('caption_candidates', [])]
    captions = {}
    if keys:
        captions = {record['key']: record for record in _rows(alias, f"""
            SELECT record_key AS key, payload::text, search_text AS text, content_sha256 AS digest
            FROM workbench.record WHERE unit = 'wf-sender' AND kind = 'passage'
              AND record_key = ANY(%s) AND payload->>'method' = 'caption' AND {historical.TEXT_SQL}
        """, [keys]) if record['payload'].get('page_key') == payload['page_key']
            and historical.wf_same_source(record['payload']['source'], payload['source'])}
    crop['captions'] = [captions[key] for key in keys if key in captions]
    return _with_page(crop, alias)


def get_passage(passage_key, *, alias='workbench'):
    passage = _wf_record('passage', passage_key, alias)
    return _with_page(passage, alias) if passage else None


def passage_batch(rows, *, alias='workbench'):
    """Resolve selected raw WF captions, checking current access and revision in bulk.

    Reuse the complete text and payload returned by text retrieval. Require both
    to match the current authorized record, since text and media eligibility can
    differ. Parent pages need the same source binding as in get_passage().
    """
    selected = {row['key']: row for row in rows
                if row.get('unit') == 'wf-sender' and row.get('kind') == 'passage'
                and row['payload'].get('method') == 'caption' and row.get('revision_hash')}
    if not selected:
        return {}
    with connections[alias].cursor() as cursor:
        cursor.execute(f"""
            SELECT record.record_key
            FROM unnest(%s::text[], %s::text[], %s::text[], %s::text[])
                AS want(key, revision, expected_payload, text)
            JOIN workbench.record ON record.unit='wf-sender' AND record.kind='passage'
                AND record.record_key=want.key AND record.content_sha256=want.revision
            WHERE record.payload=want.expected_payload::jsonb AND record.search_text=want.text
              AND record.payload->>'method'='caption' AND {historical.WF_PASSAGE_SQL}
        """, [list(selected), [row['revision_hash'] for row in selected.values()],
              [json.dumps(row['payload']) for row in selected.values()],
              [row['text'] for row in selected.values()]])
        authorized = {key for key, in cursor.fetchall()}
    passages = {key: dict(key=key, payload=row['payload'], text=row['text'], digest=row['revision_hash'])
                for key, row in selected.items() if key in authorized}
    if passages:
        parents = {key: _key('wf-sender', 'page', row['payload']['page_key'])
                   for key, row in passages.items()}
        pages = {row['key']: row for row in _rows(alias, f"""
            SELECT record_key AS key, payload::text, search_text AS text, content_sha256 AS digest
            FROM workbench.record WHERE unit='wf-sender' AND kind='page' AND record_key=ANY(%s)
              AND {historical.wf_page_sql('record')}
        """, [sorted(set(parents.values()))])}
        for key, passage in list(passages.items()):
            page = _same_source_page(passage['payload'], pages.get(parents[key]))
            if page:
                _with_geometry(passage, page)
            else:
                del passages[key]
    return passages


def get_page(page_key, *, alias='workbench'):
    """Resolve a complete WF page record key from the catalogue."""
    return _wf_record('page', page_key, alias)


def page_crops(page_key, *, alias='workbench'):
    page = get_page(page_key, alias=alias)
    if not page:
        return []
    # Older parent payloads can omit the redundant leaf ID. Use the same
    # canonical key as the parent join, keeping the indexed child filter.
    try:
        leaf, = json.loads(page_key.split(':', 2)[2])
    except (ValueError, TypeError, IndexError):
        return []
    if not isinstance(leaf, str) or _key('wf-sender', 'page', leaf) != page_key:
        return []
    return _rows(alias, f"""
        SELECT record_key AS key, payload::text
        FROM (
            -- Select this page's crops before opening the page behind each one.
            SELECT unit, record_key, payload FROM workbench.record
            WHERE unit = 'wf-sender' AND kind = 'region'
              AND payload->>'method' = 'wf-figure' AND payload->>'page_key' = %s
              AND 'wf-sender:page:[' || to_json(payload->>'page_key')::text || ']' = %s OFFSET 0
        ) AS record WHERE {historical.wf_region_sql('record')}
        ORDER BY (payload->'page_box_xyxy'->>1)::integer,
                 (payload->'page_box_xyxy'->>0)::integer, record_key
        LIMIT 30
    """, [leaf, page_key])
