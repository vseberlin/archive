"""Read-only catalogue and evidence retrieval over the M0 PostgreSQL projection."""
import json
from math import isfinite

from django.conf import settings
from django.db import connections

from archive_research.workbench_inputs import _key

from .vector_bindings import vector_is_current, vector_target_join
from . import text_evidence


PHOTO_FILTER = """
    unit = 'tfa' AND kind = 'catalogue.objects'
    AND payload->'metadata'->>'master_relative_path' <> ''
"""


def _rows(alias, sql, parameters):
    with connections[alias].cursor() as cursor:
        cursor.execute(sql, parameters)
        names = [column.name for column in cursor.description]
        results = []
        for row in cursor.fetchall():
            record = dict(zip(names, row))
            record['payload'] = json.loads(record['payload'])
            results.append(record)
        return results


def _query(value):
    return value.strip()[:250]


def search_photos(query, *, alias='workbench'):
    """The intake picker still needs a TFA photo, including description matches."""
    query = _query(query)
    if not query:
        return []
    code = text_evidence.catalogue_pattern(query)
    return _rows(alias, f"""
        SELECT record_key AS key, payload::text, content_sha256 AS digest
        FROM workbench.record
        WHERE {PHOTO_FILTER}
          AND (strpos(lower(payload->'metadata'->>'inventory'), lower(%s)) > 0
               OR CASE WHEN %s='' THEN strpos(lower(search_text),lower(%s))>0
                       ELSE search_text ~* %s END)
        ORDER BY CASE
            WHEN lower(payload->'metadata'->>'inventory') = lower(%s) THEN 0
            WHEN strpos(lower(payload->'metadata'->>'inventory'), lower(%s)) = 1 THEN 1
            WHEN lower(payload->'metadata'->>'title') = lower(%s) THEN 2
            ELSE 3 END,
            payload->'metadata'->>'inventory', record_key
        LIMIT 20
    """, [query, code, query, code] + [query] * 3)


def get_photo(photo_key, *, alias='workbench'):
    if not photo_key:
        return None
    matches = _rows(alias, f"""
        SELECT record_key AS key, payload::text, content_sha256 AS digest FROM workbench.record
        WHERE {PHOTO_FILTER} AND record_key = %s
    """, [photo_key])
    return next(iter(matches), None)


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
              AND candidate.payload->>'image_role' = 'newspaper-crop'
              AND candidate.payload->>'compatibility' = 'compatible' AND {vector_is_current('candidate')}
        ), nearest AS (
            SELECT region_key, vector_space, method, photo_revision, crop_revision, min(distance) AS distance
            FROM ranked WHERE distance IS NOT NULL
            GROUP BY region_key, vector_space, method, photo_revision, crop_revision
            ORDER BY distance, region_key LIMIT %s
        )
        SELECT region.record_key AS key, region.payload::text,
               nearest.distance, nearest.vector_space, nearest.method,
               nearest.photo_revision, nearest.crop_revision, nearest.crop_revision AS digest
        FROM nearest JOIN workbench.record region ON region.record_key = nearest.region_key
        WHERE region.unit = 'wf-sender' AND region.kind = 'region'
          AND region.payload->>'method' = 'wf-figure'
        ORDER BY nearest.distance, region.record_key
    """, [settings.WORKBENCH_VISUAL_SPACE, photo_key, settings.WORKBENCH_VISUAL_LIMIT])
    if hits:
        page_keys = {_key('wf-sender', 'page', hit['payload']['page_key']) for hit in hits}
        pages = {row['key']: row for row in _rows(alias, """
            SELECT record_key AS key, payload::text, content_sha256 AS digest FROM workbench.record
            WHERE unit = 'wf-sender' AND kind = 'page' AND record_key = ANY(%s)
        """, [sorted(page_keys)])}
        for hit in hits:
            hit['page'] = pages.get(_key('wf-sender', 'page', hit['payload']['page_key']))
    return hits


def search_passages(query, *, alias='workbench'):
    """Rank all matching WF source passages independently of the selected photo."""
    query = _query(query)
    if not query:
        return []
    term, code = text_evidence.terms(query)
    return _rows(alias, """
        WITH ranked AS MATERIALIZED (
            SELECT record_key, ts_rank_cd(to_tsvector('german', search_text), terms, 32) AS rank
            FROM workbench.record CROSS JOIN websearch_to_tsquery('german', %s) AS terms
            WHERE unit = 'wf-sender' AND kind = 'passage' AND search_text <> ''
              AND querytree(terms) <> 'T' AND to_tsvector('german', search_text) @@ terms
              AND (%s = '' OR search_text ~* %s)
            ORDER BY rank DESC, record_key LIMIT 10
        )
        SELECT ranked.record_key AS key, passage.payload::text, passage.search_text AS text, ranked.rank
        FROM ranked JOIN workbench.record passage USING (record_key)
        WHERE passage.unit = 'wf-sender' AND passage.kind = 'passage'
        ORDER BY ranked.rank DESC, ranked.record_key
    """, [term, code, code])


def _wf_record(kind, key, alias):
    if not key:
        return None
    matches = _rows(alias, """
        SELECT record_key AS key, payload::text, search_text AS text, content_sha256 AS digest
        FROM workbench.record WHERE unit = 'wf-sender' AND kind = %s AND record_key = %s
    """, [kind, key])
    return next(iter(matches), None)


def _parent_page(payload, alias):
    page = _wf_record('page', _key('wf-sender', 'page', payload['page_key']), alias)
    if page and page['payload']['source'] == payload['source']:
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
    payload = record['payload']
    page = _parent_page(payload, alias)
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
        captions = {record['key']: record for record in _rows(alias, """
            SELECT record_key AS key, payload::text, search_text AS text, content_sha256 AS digest
            FROM workbench.record WHERE unit = 'wf-sender' AND kind = 'passage'
              AND record_key = ANY(%s) AND payload->>'method' = 'caption'
        """, [keys]) if record['payload']['source'] == payload['source']}
    crop['captions'] = [captions[key] for key in keys if key in captions]
    return _with_page(crop, alias)


def get_passage(passage_key, *, alias='workbench'):
    passage = _wf_record('passage', passage_key, alias)
    return _with_page(passage, alias) if passage else None


def get_page(page_key, *, alias='workbench'):
    """Resolve a complete WF page record key from the catalogue."""
    return _wf_record('page', page_key, alias)


def page_crops(page_key, *, alias='workbench'):
    page = get_page(page_key, alias=alias)
    if not page:
        return []
    payload = page['payload']
    return _rows(alias, """
        SELECT record_key AS key, payload::text
        FROM workbench.record WHERE unit = 'wf-sender' AND kind = 'region'
          AND payload->>'method' = 'wf-figure' AND payload->>'page_key' = %s
          AND payload->'source' = %s::jsonb
        ORDER BY (payload->'page_box_xyxy'->>1)::integer,
                 (payload->'page_box_xyxy'->>0)::integer, record_key
        LIMIT 30
    """, [payload['page_key'], json.dumps(payload['source'])])
