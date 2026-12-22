"""Read-only, same-space visual retrieval over the archive projection."""

import json
import math
from pathlib import PurePosixPath

from django.conf import settings

from archive_research.unit_config import catalogue
from archive_research.workbench_inputs import CLIP_SPACE
from archive_research.workbench_dinov3_batch import BATCH_SPACE

from .vector_bindings import vector_is_current, vector_target_join
from . import vector_index
from .workbench_records import _rows


_VECTOR = """
    kind = 'embedding' AND embedding IS NOT NULL AND vector_space <> ''
    AND payload->>'compatibility' = 'compatible'
"""

_COLUMNS = """
    record_key AS key, unit, payload::text, vector_space AS space, kind, search_text AS text,
    content_sha256 AS vector_revision, target_revision
"""

# The default configuration predates the archive-wide index and selects CLIP
# for two units. Use the installed DINOv3 batch for unqualified archive search.
# An explicitly configured space is still honored when the seed supports it.
def _preferred_space():
    preferred = getattr(settings, 'WORKBENCH_VISUAL_SPACE', '')
    machine = getattr(settings, 'MACHINE', None)
    if preferred == CLIP_SPACE and machine is not None and 'visual_space' not in machine.get('workbench', {}):
        return ''
    return preferred


def _valid(value):
    return isinstance(value, str) and '\x00' not in value and value == value.strip()


def _key_parts(key):
    if not _valid(key):
        return '', ''
    unit, _, suffix = key.partition(':')
    kind, _, identity = suffix.partition(':')
    if not unit or not identity:
        return '', ''
    return unit, kind


def _display(record):
    payload = record['payload']
    source = payload.get('source') or {}
    record['text'] = (record['text'] or payload.get('crop_key')
                      or PurePosixPath(source.get('path') or '').name or record['key'])
    return record


def get_vector(key, *, alias='workbench'):
    """Get the catalogue record for a compatible indexed embedding."""
    unit, kind = _key_parts(key)
    if kind != 'embedding':
        return None
    records = _rows(alias, f"""
        SELECT {_COLUMNS} FROM workbench.record {vector_target_join()}
        WHERE unit = %s AND record_key = %s AND {_VECTOR} AND {vector_is_current()}
    """, [unit, key])
    return _display(records[0]) if records else None


def _choices(key, alias):
    unit, kind = _key_parts(key)
    exact = get_vector(key, alias=alias) if kind == 'embedding' else None
    if kind == 'embedding' and exact is None:
        return []
    if exact:
        payload = exact['payload']
        if catalogue(unit) == 'photo' and payload.get('image_role') == 'photo':
            key = payload.get('object_key')
            kind = 'catalogue.objects'
        elif catalogue(unit) == 'issue' and payload.get('image_role') == 'newspaper-crop':
            key = payload.get('region_key')
            kind = 'region'
        else:
            return [exact]
    fields = {
        ('photo', 'catalogue.objects'): ('object_key', 'photo'),
        ('issue', 'region'): ('region_key', 'newspaper-crop'),
    }
    if (catalogue(unit), kind) not in fields or not key:
        return [exact] if exact else []
    field, role = fields[(catalogue(unit), kind)]
    records = _rows(alias, f"""
        SELECT {_COLUMNS} FROM workbench.record {vector_target_join()}
        WHERE unit = %s AND {_VECTOR} AND {vector_is_current()} AND payload->>%s = %s AND payload->>'image_role' = %s
        ORDER BY CASE WHEN record_key = %s THEN 0
                      WHEN payload->>'projection' = 'dinov3-batch' THEN 1 ELSE 2 END,
                 record_key
    """, [unit, field, key, role, exact['key'] if exact else ''])
    by_space = {}
    if exact:
        by_space[exact['space']] = exact
    for record in records:
        by_space.setdefault(record['space'], record)
    return list(by_space.values())


def _priority(record, preferred):
    payload = record['payload']
    return (record['space'] != preferred, payload.get('projection') != 'dinov3-batch',
            payload.get('method') != 'dinov3', record['space'])


def visual_spaces(key, *, alias='workbench'):
    """List usable spaces and their corresponding query embedding keys."""
    options = []
    preferred = _preferred_space()
    for record in sorted(_choices(key, alias), key=lambda row: _priority(row, preferred)):
        payload = record['payload']
        encoder = (payload.get('metadata') or {}).get('encoder')
        space = record['space']
        if not encoder and space.startswith('openclip:'):
            encoder = space.split(':', 2)[1]
        method = {'dinov3': 'DINOv3', 'openclip': 'OpenCLIP'}.get(payload.get('method'), 'Bildmerkmale')
        options.append({'key': record['key'], 'space': space, 'label': f"{method} · {encoder or space[:12]}"})
    return options


# A source frame can have several crops or tiles. Prefer its closest view.
# The same prepared image may also be indexed under different source locators.
_SOURCE_ID = """
    ROW(COALESCE(payload->'source'->>'sha256', payload->'source'->>'path', record_key),
        COALESCE(payload->'source'->>'frame', '0'),
        COALESCE(payload->'source'->>'page', ''))
"""
_VIEW_ID = """
    COALESCE(payload->'prepared_input'->>'sha256', payload->>'input_view_sha256', record_key)
"""

_INDEXED = f"""
    WITH seed AS MATERIALIZED (
        SELECT record_key AS key, vector_space AS space, embedding AS vector,
               {_SOURCE_ID} AS source_id, {_VIEW_ID} AS view_id
        FROM workbench.record {vector_target_join()}
        WHERE unit = %s AND record_key = %s AND vector_space = %s
          AND kind='embedding' AND payload->>'compatibility'='compatible'
          AND content_sha256 = %s AND target_revision IS NOT DISTINCT FROM %s
          AND {vector_is_current()}
    )"""

_INCOMING = """
    WITH seed AS MATERIALIZED (
        SELECT ''::text AS key, %s::text AS space, %s::vector AS vector,
               ROW(''::text, '0'::text, ''::text) AS source_id, ''::text AS view_id
    )"""

_EXACT = """
    , distances AS (
        SELECT record_key, unit,
               CASE WHEN vector_dims(record.embedding) = vector_dims(seed.vector)
                    THEN record.embedding <=> seed.vector END AS distance
        FROM workbench.record AS record
        JOIN seed ON seed.space = record.vector_space AND seed.key <> record.record_key
        WHERE kind='embedding' AND embedding IS NOT NULL AND (%s = '' OR unit = %s)
    ), shortlist AS MATERIALIZED (
        SELECT * FROM distances WHERE distance < 'Infinity'::double precision
        ORDER BY distance, unit, record_key LIMIT %s
    )"""

_GRAPH = f""", shortlist AS MATERIALIZED ({vector_index.shortlist(BATCH_SPACE)})"""

_CANDIDATES = f"""
    , candidates AS (
        SELECT record_key, unit, target_revision, {_SOURCE_ID} AS source_id, {_VIEW_ID} AS view_id, distance
        FROM shortlist
        JOIN workbench.record AS record USING (unit, record_key)
        CROSS JOIN seed
        {vector_target_join()}
        WHERE record.kind = 'embedding' AND payload->>'compatibility' = 'compatible' AND {vector_is_current()}
          AND distance < 'Infinity'::double precision
          AND {_SOURCE_ID} <> seed.source_id AND {_VIEW_ID} <> seed.view_id
    ), distinct_sources AS (
        SELECT DISTINCT ON (source_id) unit, record_key, view_id, distance, target_revision
        FROM candidates ORDER BY source_id, distance, unit, record_key
    ), distinct_views AS (
        SELECT DISTINCT ON (view_id) unit, record_key, distance, target_revision FROM distinct_sources
        ORDER BY view_id, distance, unit, record_key
    ), nearest AS (
        SELECT * FROM distinct_views ORDER BY distance, unit, record_key LIMIT %s
    )
    SELECT record.record_key AS key, record.unit, record.payload::text,
           record.vector_space AS space, record.kind, record.search_text AS text,
           record.content_sha256 AS vector_revision, nearest.target_revision,
           1 - nearest.distance AS score
    FROM nearest JOIN workbench.record AS record USING (unit, record_key)
    WHERE record.kind = 'embedding'
    ORDER BY nearest.distance, nearest.unit, nearest.record_key
"""


_NEIGHBORS = _INDEXED + _EXACT + _CANDIDATES


def incoming_neighbors(vector, *, alias='workbench'):
    """Compare the offline encoder's single normalized query without indexing it."""
    if (not isinstance(vector, list) or len(vector) != 384
            or not all(type(v) in (float, int) and -1 <= v <= 1 for v in vector)
            or not math.isclose(sum(v*v for v in vector), 1, abs_tol=0.0001)):
        raise ValueError('Invalid DINOv3 query')
    args = [BATCH_SPACE, json.dumps(vector)]
    matches = vector_index.ranked(alias, _INCOMING + _GRAPH + _CANDIDATES,
                                  [*args, 48, 6], space=BATCH_SPACE)
    if len(matches) < 6:
        matches = _rows(alias, _INCOMING + _EXACT + _CANDIDATES, [*args, '', '', None, 6])
    return [_display(record) for record in matches]


def visual_neighbors(key, *, space='', unit='', limit=20, alias='workbench', revision=None):
    """Rank compatible views by cosine similarity, excluding the query and duplicate sources."""
    if not _valid(space) or not _valid(unit) or type(limit) is not int or limit <= 0:
        return []
    _, kind = _key_parts(key)
    if space == CLIP_SPACE and kind == 'embedding':
        # A batch view can be the display handle for an extract.clip or figure.
        seed = get_vector(key, alias=alias)
        if seed and seed['space'] == BATCH_SPACE:
            if revision is not None and revision != seed.get('vector_revision'):
                return []
            from .visual_search import clip
            return clip(seed, unit, min(limit, 100), alias)
    if kind == 'embedding':
        query = get_vector(key, alias=alias)
        if not query or (space and query['space'] != space):
            return []
    else:
        choices = [record for record in _choices(key, alias) if not space or record['space'] == space]
        preferred = _preferred_space()
        query = min(choices, key=lambda row: _priority(row, preferred), default=None)
        if not query:
            return []

    if revision is not None and revision != query.get('vector_revision'):
        return []
    limit = min(limit, 100)
    if query['space'] == CLIP_SPACE:
        from .visual_search import clip
        return clip(query, unit, limit, alias)
    parameters = [query['unit'], query['key'], query['space'], query.get('vector_revision'),
                  query.get('target_revision'), unit, unit]
    if query['space'] == BATCH_SPACE and not unit and limit <= 20:
        matches = vector_index.ranked(alias, _INDEXED + _GRAPH + _CANDIDATES,
                                      [*parameters[:5], limit * 8, limit], space=BATCH_SPACE)
    else:
        matches = _rows(alias, _NEIGHBORS, [*parameters, limit * 8, limit])
    if len(matches) < limit:
        # A dense group of duplicate views can consume the initial shortlist.
        matches = _rows(alias, _NEIGHBORS, [*parameters, None, limit])
    return [_display(record) for record in matches]
