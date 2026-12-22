"""Archive-wide retrieval over stored views. A display binding never supplies a vote."""
from functools import lru_cache
from zipfile import BadZipFile

from django.conf import settings
from django.db import connections

from archive_research.common import plain_file
from archive_research.contracts import require
from archive_research.unit_config import label, record_type
from archive_research.workbench_dinov3_batch import BATCH_SPACE
from archive_research.workbench_inputs import CLIP_SPACE, _key, _stat_stamp

from . import archive_neighbors as neighbors, vector_index
from . import reproduction_search
from .vector_bindings import vector_is_current, vector_target_join
from .workbench_records import _rows


METHODS = ('Kombiniert', 'DINOv3', 'CLIP', 'SIFT')
CORE = ('tfa', 'wf-sender')
CHECKS = reproduction_search.CHECKS
UNAVAILABLE = (ValueError, KeyError, OSError, EOFError, BadZipFile)


def _view(record):
    p = record['payload']
    if record['unit'] == 'tfa':
        return p.get('object_key')
    if record['unit'] == 'wf-sender':
        return p.get('region_key')
    return p.get('view_key') or record['key'].replace('trafo:extract.embedding:', 'trafo:extract.region:', 1)


def _same_file(a, b):
    return (a.get('sha256') and a.get('path') and
            all(a.get(k) == b.get(k) for k in ('sha256', 'path', 'root', 'page')) and
            a.get('frame', 0) == b.get('frame', 0))


def _bound(item, record):
    """Match both the source frame and the exact crop before using a feature."""
    p = record['payload']
    if not item or item['key'] != p.get('view_key'):
        return False
    source, view = p['source'], p['input']
    if item.get('source') and not any(_same_file(item['source'], f) for f in (source, view)):
        return False
    if view.get('member'):
        return bool(item.get('raster')) and item['raster'] == view.get('member_sha256')
    return bool(item.get('source')) and not item.get('raster')


def _clip_binding(record):
    p = record['payload']
    crop = p.get('result') if record['kind'] == 'extract.figure' else p.get('crop')
    return dict(key=_view(record), source=p.get('source'), raster=(crop or {}).get('member_sha256'))


def _display_rows(views, alias='workbench'):
    """Re-use the current, revision-checked media routes for each canonical view."""
    units, keys = [], []
    for view in views:
        if view:
            unit = view.partition(':')[0]
            units.append(unit)
            keys.append(_key(unit, 'embedding', 'dinov3-batch', view))
    if not keys:
        return {}
    rows = _rows(alias, f"""
        WITH shortlist AS MATERIALIZED (
            SELECT r.* FROM unnest(%s::text[], %s::text[]) wanted(u,k)
            JOIN workbench.record r ON unit=u AND kind='embedding' AND record_key=k
        )
        SELECT {neighbors._COLUMNS} FROM shortlist AS record
        {vector_target_join()}
        WHERE {neighbors._VECTOR} AND vector_space=%s AND {vector_is_current()}
    """, [units, keys, BATCH_SPACE])
    return {_view(row): neighbors._display(row) for row in rows}


def _identity(row):
    p = row['payload']
    src = p['source']
    return ((src['sha256'], src.get('frame', 0), src.get('page')),
            (p.get('prepared_input') or {}).get('sha256') or p.get('input_view_sha256') or _view(row))


def _present(seed, items, limit, alias='workbench'):
    records = _display_rows([item['key'] for item in items], alias)
    source, view = _identity(seed)
    sources, views = {source}, {view}
    result = []
    for item in items:
        row = records.get(item['key'])
        if not row or not _bound(item, row):
            continue
        source, view = _identity(row)
        if source in sources or view in views:
            continue
        sources.add(source)
        views.add(view)
        if 'score' in item:
            row['score'] = item['score']
        result.append(row)
        if len(result) == limit:
            break
    return result


def _clip_seed(seed, alias):
    if seed['space'] == CLIP_SPACE:
        return seed
    view = _view(seed)
    if not view:
        return None
    if seed['unit'] in CORE:
        choices = neighbors._choices(view, alias)
    else:
        key = view.replace('trafo:extract.region:', 'trafo:extract.embedding:', 1)
        if view.startswith('paragon:catalogue-image:'):
            from archive_research.runpod_returns import NAME
            key = _key('paragon', 'extract.clip', NAME, 'clip.json', view)
        choices = _rows(alias, """
            SELECT record_key AS key, unit, kind, payload::text, vector_space AS space,
                   content_sha256 AS vector_revision FROM workbench.record
            WHERE unit=%s AND kind=%s AND record_key=%s AND vector_space=%s
        """, [seed['unit'], key.split(':', 2)[1], key, CLIP_SPACE])
    return next((r for r in choices if r['space'] == CLIP_SPACE and _bound(_clip_binding(r), seed)), None)


_CLIP_SEED = """
        WITH seed AS MATERIALIZED (
            SELECT record_key AS key, embedding AS vector
            FROM workbench.record WHERE unit=%s AND kind=%s AND record_key=%s
                AND vector_space=%s AND content_sha256=%s
        ), ranked AS MATERIALIZED ("""

_CLIP_EXACT = """
            SELECT r.unit, r.kind, r.record_key, r.embedding <=> seed.vector AS distance
            FROM workbench.record r CROSS JOIN seed
            WHERE r.vector_space=%s AND r.embedding IS NOT NULL
              AND vector_dims(r.embedding)=vector_dims(seed.vector)
              AND (%s='' OR r.unit=%s)
            ORDER BY distance, r.unit, r.record_key LIMIT %s
"""

_CLIP_RESULTS = """
        )
        SELECT r.unit, r.record_key AS key, r.kind, r.payload::text, 1-distance AS score
        FROM ranked JOIN workbench.record r USING(unit,kind,record_key)
        WHERE distance < 'Infinity'::double precision
          AND (r.kind IN ('extract.clip','extract.figure','extract.embedding') OR
               (r.kind='embedding' AND r.payload->>'compatibility'='compatible'))
        ORDER BY distance, r.unit, r.record_key
"""


def clip(seed, unit='', limit=20, alias='workbench'):
    """Use one pinned CLIP space. Keep restricted galleries on exact search."""
    query = _clip_seed(seed, alias)
    if not query:
        return []
    args = [query['unit'], query['kind'], query['key'], CLIP_SPACE, query['vector_revision']]
    depth = limit * 5 + 1

    def present(rows):
        items = [dict(_clip_binding(row), score=row['score']) for row in rows]
        return _present(seed, items, limit, alias)

    if not unit and limit <= 20:
        sql = _CLIP_SEED + vector_index.shortlist(CLIP_SPACE) + _CLIP_RESULTS
        matches = present(vector_index.ranked(alias, sql, [*args, depth], space=CLIP_SPACE))
        if len(matches) == limit:
            return matches
    return present(_rows(alias, _CLIP_SEED + _CLIP_EXACT + _CLIP_RESULTS,
                         [*args, CLIP_SPACE, unit, unit, depth]))



@lru_cache(maxsize=1)
def _extra(path, stamp, imports):
    from .sift_bindings import load_gallery
    return load_gallery('archive', path, imports)


def _galleries(units, warnings):
    from archive_research import sift_retrieval as sift

    with connections['workbench'].cursor() as cur:
        cur.execute("SELECT unit, imported_at FROM workbench.unit_import ORDER BY unit")
        imports = tuple(cur.fetchall())
    galleries = []
    for group in (*CORE, 'archive'):
        if units and group not in units:
            continue
        try:
            if group == 'archive':
                path = plain_file(sift.archive_cache_path(settings.RUNTIME_ROOT))
                data = _extra(path, _stat_stamp(path.stat()), imports)
            else:
                reverse = group == 'tfa'
                path = plain_file(sift.cache_path(settings.RUNTIME_ROOT, reverse))
                core = tuple(row for row in imports if row[0] in CORE)
                data = reproduction_search._index(reverse, path, _stat_stamp(path.stat()), core)
            galleries.append(data)
        except UNAVAILABLE:
            name = 'weitere Sammlungen' if group == 'archive' else group
            warnings.append(f'SIFT-Index fehlt oder ist veraltet · {name}')
    return galleries


def _group(unit):
    return unit if unit in CORE else 'archive'


def _local(seed, unit, limit, warnings):
    from archive_research import sift_retrieval as sift

    groups = {_group(seed['unit']), _group(unit)} if unit else set()
    galleries = _galleries(groups, warnings)
    lookup = {row['key']: row for rows, _ in galleries for row in rows}
    query = lookup.get(_view(seed))
    if not _bound(query, seed):
        warnings.append('Keine passenden SIFT-Merkmale für das Ausgangsbild.')
        return [], None, {}
    try:
        (_, arrays), = sift.features([query])
    except UNAVAILABLE:
        warnings.append('Die SIFT-Quelldatei konnte nicht geprüft werden.')
        return [], None, {}
    if not len(arrays[1]):
        warnings.append('Keine SIFT-Merkmale im Ausgangsbild.')
        return [], None, {}
    targets = [(rows, index) for rows, index in galleries
               if not unit or _group(rows[0]['key'].partition(':')[0]) == _group(unit)]
    if not targets:
        return [], None, {}
    # Use the full retained query for discovery and verification. No DINO/CLIP shortlist.
    scores = sift.rank_galleries([index for _, index in targets], [arrays[1]], workers=sift.LIVE_WORKERS)
    items = []
    for (rows, _), values in zip(targets, scores):
        if unit:
            for i, row in enumerate(rows):
                if not row['key'].startswith(unit + ':'):
                    values[0, i] = 0
        items.extend(sift.candidates(values[0], rows, limit * 5 + 1))
    items.sort(key=lambda hit: (-hit[1], hit[0]['key']))
    return _present(seed, [row for row, _ in items[:limit * 5 + 1]], limit), arrays, lookup


def _fuse(groups):
    """Reciprocal ranks only. Never compare raw distances from different methods."""
    views = {}
    for method, hits in groups.items():
        for rank, hit in enumerate(hits, 1):
            row = views.setdefault(_view(hit), dict(hit, ranks={}))
            row.pop('score', None)
            row['ranks'][method] = rank
    return list(views.values())


def _priority(row):
    score = sum(1 / (20 + k) for k in row['ranks'].values())
    if row.get('context_reason'):
        score += 0.006
    return (not row.get('geometry', {}).get('supported'), -score, row['key'])


def _verify(rows, arrays, lookup):
    if arrays is None:
        return
    from archive_research import sift_geometry, sift_retrieval as sift

    # Reserve two slots for local discoveries and three for cross-method agreement.
    ordered = sorted(rows, key=lambda r: (min(3, r['ranks'].get('SIFT', 3)), _priority(r)))
    remaining = CHECKS
    for row in ordered:
        item = lookup.get(_view(row))
        if not _bound(item, row):
            row['geometry_note'] = 'Keine passenden SIFT-Daten'
            continue
        if not remaining:
            continue
        remaining -= 1
        try:
            (_, other), = sift.features([item])
            check = sift_geometry.verify(arrays, other)
        except UNAVAILABLE:
            row['geometry_note'] = 'Merkmale nicht prüfbar'
            continue
        row['geometry'] = check
        if check['reason'] == 'feature_limit':
            row['geometry_note'] = 'Zu viele Merkmale für die Live-Prüfung'
        elif not check['attempted']:
            row['geometry_note'] = f"SIFT · {check['matched']} von 12 nötigen Punkten · kein RANSAC"
        elif check['reason'] == 'degenerate_geometry':
            row['geometry_note'] = 'Keine prüfbare Punktverteilung'
        else:
            status = 'Geometrie gestützt' if check['supported'] else 'Geometrie nicht gestützt'
            row['geometry_note'] = f"RANSAC · {check['inliers']}/{check['matched']} Punkte · {status}"


def _results(rows, limit):
    sources, views, result = set(), set(), []
    for row in sorted(rows, key=_priority):
        source, view = _identity(row)
        if source in sources or view in views:
            continue
        sources.add(source)
        views.add(view)
        parts = [f'{method} Rang {rank}' for method, rank in row['ranks'].items()]
        if row.get('geometry_note'):
            parts.append(row['geometry_note'])
        row['reason'] = ' · '.join(parts)
        result.append(row)
        if len(result) == limit:
            break
    return result


def newspaper(key, unit, warnings):
    """Search additional newspaper galleries under the caller's reprint lock."""
    dino = neighbors.visual_neighbors(key, space=BATCH_SPACE, unit=unit, limit=10)
    if not dino:
        warnings.append(f'{label(unit)} · DINOv3')
    if record_type(key) == ('photo', 'catalogue.objects'):
        seed = _display_rows([key]).get(key)
        if seed:
            local, arrays, lookup = _local(seed, unit, reproduction_search.DEPTH, warnings)
            rows = _fuse({'DINOv3': dino, 'SIFT': local})
            _verify(rows, arrays, lookup)
            matches = _results(rows, 2 * reproduction_search.DEPTH)
            if matches:
                return matches
    return [dict(row, reason=f'DINOv3 Rang {n} · ohne SIFT') for n, row in enumerate(dino, 1)]


def for_record(key, method='', unit='', *, target_revision=None, vector_revision=None, limit=20):
    """Resolve the same pinned source and method for a study, a suggestion or the archive."""
    require(not method or method in METHODS, 'Unknown visual method')
    require(type(limit) is int and 0 < limit <= 20, 'Invalid visual limit')
    spaces = neighbors.visual_spaces(key)
    require(spaces, 'Missing image')
    selected = next((s for s in spaces if s['key'] == key), spaces[0])
    batch = next((s for s in spaces if s['space'] == BATCH_SPACE), None)
    if method:
        selected = batch
        if not selected and method == 'CLIP':
            selected = next((s for s in spaces if s['space'] == CLIP_SPACE), None)
        require(selected, 'No compatible image for this method')
    seed = neighbors.get_vector(selected['key'])
    require(seed and seed['space'] == selected['space'], 'Changed image')
    require(target_revision is None or seed.get('target_revision') == target_revision, 'Changed source')
    require(vector_revision is None or seed['vector_revision'] == vector_revision, 'Changed vector')
    options = dict(selected=selected, spaces=spaces)
    if batch and seed['space'] in (BATCH_SPACE, CLIP_SPACE):
        options.update(batch=batch, methods=METHODS,
                       legacy_spaces=[s for s in spaces if s['space'] not in (BATCH_SPACE, CLIP_SPACE)],
                       method=method or ('CLIP' if seed['space'] == CLIP_SPACE else 'DINOv3'))
    if method and seed['space'] == BATCH_SPACE:
        matches, warnings = search(seed, method, unit, limit)
    else:
        matches = neighbors.visual_neighbors(seed['key'], unit=unit, limit=limit, revision=seed['vector_revision'])
        warnings = []
    return seed, matches, warnings, options


def search(seed, method, unit='', limit=20):
    """The seed stays fixed. No hit starts another search."""
    from .visual_context import corroborate
    require(method in METHODS and 0 < limit <= 20, 'Invalid visual search')
    require(seed['space'] == BATCH_SPACE and _view(seed), 'Missing archive view')
    warnings = []
    if method == 'CLIP':
        return clip(seed, unit, limit), warnings
    if method == 'DINOv3':
        return neighbors.visual_neighbors(seed['key'], unit=unit, limit=limit,
                                          revision=seed['vector_revision']), warnings
    if not reproduction_search._LOCK.acquire(blocking=False):
        return [], ['Eine Bildsuche läuft bereits. Bitte gleich erneut versuchen.']
    try:
        groups = {}
        if method == 'Kombiniert':
            groups['DINOv3'] = neighbors.visual_neighbors(seed['key'], unit=unit, limit=limit,
                                                          revision=seed['vector_revision'])
            groups['CLIP'] = clip(seed, unit, limit)
            if not groups['CLIP']:
                warnings.append('Keine kompatiblen CLIP-Treffer.')
        groups['SIFT'], arrays, lookup = _local(seed, unit, limit, warnings)
        rows = _fuse(groups)
        if method == 'Kombiniert':
            corroborate(seed, rows)
        _verify(rows, arrays, lookup)
        return _results(rows, limit), warnings
    finally:
        reproduction_search._LOCK.release()
