"""One bounded search between a TFA Master and WF-Sender regions, either way."""
from functools import lru_cache
from threading import Lock
from zipfile import BadZipFile

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db import DatabaseError, connections, transaction
from django.http import Http404, HttpResponse
from django.shortcuts import render
from django.views.decorators.http import require_GET

from archive_research.common import plain_file
from archive_research.contracts import require
from archive_research.workbench_dinov3_batch import BATCH_SPACE
from archive_research.workbench_inputs import _stat_stamp
from .vector_bindings import vector_is_current, vector_target_join
from .views import operator
from . import reproduction_evidence
from .workbench import _media_url, _url, shell_context

# Both methods have a fixed budget. Their scores never share a scale.
DEPTH = 10
CHECKS = 5
_LOCK = Lock()


def _imports():
    with connections['workbench'].cursor() as cur:
        cur.execute("""SELECT unit, imported_at FROM workbench.unit_import
                       WHERE unit IN ('tfa', 'wf-sender') ORDER BY unit""")
        stamps = tuple(cur.fetchall())
    require(len(stamps) == 2, 'Incomplete import')
    return stamps


@lru_cache(maxsize=2)
def _index(reverse, path, stamp, imports):
    """Share both validated galleries with archive search, keyed by file and import."""
    from .sift_bindings import load_gallery
    return load_gallery('tfa' if reverse else 'wf-sender', path, imports)


def _sift(key, reverse, imports):
    from archive_research import sift_retrieval as sift
    (seed, arrays), = sift.queries([key], reverse=reverse)
    if not len(arrays[1]):
        return seed, []
    path = plain_file(sift.cache_path(settings.PILOT_ROOT, reverse))
    rows, index = _index(reverse, path, _stat_stamp(path.stat()), imports)
    scores = sift.rank(index, [arrays[1]], workers=sift.LIVE_WORKERS)[0]
    return seed, [row for row, _ in sift.candidates(scores, rows, DEPTH)]


def _dino(key, reverse, *, alias='workbench'):
    """Rank distinct eligible views in the seed's installed DINOv3 space."""
    photo = ('tfa', 'photo', 'object_key')
    crop = ('wf-sender', 'newspaper-crop', 'region_key')
    source, target = (crop, photo) if reverse else (photo, crop)
    with transaction.atomic(using=alias), connections[alias].cursor() as cur:
        cur.execute("SET LOCAL statement_timeout = '30s'")
        cur.execute(f"""
            WITH seed AS MATERIALIZED (
                SELECT embedding, vector_space, payload#>>'{{source,sha256}}' AS master,
                       payload#>>'{{crop,member_sha256}}' AS raster
                FROM workbench.record {vector_target_join()}
                WHERE unit=%s AND kind='embedding' AND payload->>'image_role'=%s
                  AND payload->>%s=%s AND vector_space=%s
                  AND embedding IS NOT NULL AND payload->>'compatibility'='compatible'
                  AND {vector_is_current()}
                ORDER BY record_key LIMIT 1
            ), ranked AS (
                -- Older compatible receipts can repeat a view. Use the same
                -- canonical record as the benchmark before limiting the list.
                SELECT DISTINCT ON (view_key) r.payload->>%s AS view_key,
                       r.payload#>>'{{source,sha256}}' AS photo_sha,
                       r.payload#>>'{{crop,member_sha256}}' AS crop_sha,
                       seed.master, seed.raster,
                       CASE WHEN vector_dims(r.embedding) = vector_dims(seed.embedding)
                            THEN r.embedding <=> seed.embedding END AS distance
                FROM workbench.record r JOIN seed USING (vector_space)
                {vector_target_join('r')}
                WHERE r.unit=%s AND r.kind='embedding' AND r.payload->>'image_role'=%s
                  AND r.embedding IS NOT NULL AND r.payload->>'compatibility'='compatible'
                  AND {vector_is_current('r')}
                ORDER BY view_key, r.record_key
            )
            SELECT view_key, photo_sha, crop_sha, master, raster
            FROM ranked WHERE distance IS NOT NULL ORDER BY distance, view_key LIMIT %s
        """, [*source, key, BATCH_SPACE, target[2], target[0], target[1], DEPTH])
        found = cur.fetchall()
    if not found:
        return None, []
    return (found[0][4] if reverse else found[0][3],
            [(k, master if reverse else raster) for k, master, raster, _, _ in found])


def _merge(dino, local, reverse):
    """One result per key, preserving independent ranks and source hashes."""
    merged = {}
    for method, hits in [('dino', dino), ('sift', local)]:
        for rank, (key, digest) in enumerate(hits, 1):
            require(key and digest and key.startswith('tfa:catalogue.objects:' if reverse else 'wf-sender:region:'),
                    'Unbound candidate')
            hit = merged.setdefault(key, dict(key=key, digest=digest))
            require(hit['digest'] == digest and method not in hit, 'Conflicting candidate')
            hit[method] = rank
    return sorted(merged.values(), key=lambda h: (min(h.get('dino', 99), h.get('sift', 99)),
                                                   h.get('dino', 99), h['key']))


def _bound_views(keys):
    with connections['workbench'].cursor() as cur:
        cur.execute("""
            SELECT record_key, content_sha256, payload#>>'{metadata,master_sha256}',
                   payload#>>'{crop,member_sha256}', payload#>>'{metadata,inventory}',
                   payload#>>'{metadata,title}', payload->>'page_key', payload#>>'{metadata,access_sha256}'
            FROM workbench.record
            WHERE (unit,kind) IN (('tfa','catalogue.objects'),('wf-sender','region'))
              AND record_key=ANY(%s)
        """, [keys])
        rows = cur.fetchall()
    result = {}
    for key, rev, master, raster, inventory, title, page, access in rows:
        photo = key.startswith('tfa:')
        digest = master if photo else raster
        require(digest, 'Missing source revision')
        kind = 'photo-thumb' if photo else 'crop'
        result[key] = dict(label=inventory if photo else page, title=title if photo else '',
                           digest=digest.removeprefix('sha256:'), revision=rev,
                           access=(access or '').removeprefix('sha256:') if photo else '',
                           thumb=_media_url(kind, key) + '&revision=' + rev)
    return result


def _dino_digest(view, digest):
    """Two earlier DINO views used the object's verified access JPEG."""
    require(view and digest and digest in (view['digest'], view.get('access')), 'Changed DINO source')
    return view['digest']


def _live_checks(key, reverse, seed, hits):
    """Keep prior bound results. Check a bounded number of new pairs on demand."""
    from archive_research import sift_geometry, sift_retrieval as sift

    def arrays(view, is_crop, digest):
        (row, data), = sift.queries([view], reverse=is_crop)
        actual = row['raster'] if is_crop else row['source']['sha256']
        require(actual == digest, 'Changed SIFT view')
        return data

    candidates = [hit for hit in hits if not hit['evidence']][:CHECKS]
    if not candidates:
        return
    errors = (OSError, ValueError, KeyError, BadZipFile, EOFError)
    try:
        source = arrays(key, reverse, seed['digest'])
    except errors:
        return
    for hit in candidates:
        try:
            target = arrays(hit['key'], not reverse, hit['digest'])
            check = sift_geometry.verify(source, target)
            if check['reason'] not in ('feature_limit', 'degenerate_geometry'):
                hit['evidence'] = dict(check=check, live=True)
        except errors:
            continue


def _results(key, reverse):
    imports = _imports()
    seed = _bound_views([key]).get(key)
    if not seed:
        raise Http404()
    missing = []
    try:
        query, rows = _sift(key, reverse, imports)
        source = query['raster'] if reverse else query['source']['sha256']
        require(source == seed['digest'], 'Stale SIFT seed')
        local = [(r['key'], r['source']['sha256'] if reverse else r['raster']) for r in rows]
    except (OSError, ValueError, KeyError, BadZipFile, EOFError):
        local = []
    if not local:
        missing.append('SIFT')
    source, dino = _dino(key, reverse)
    if not source or source not in (seed['digest'], seed.get('access')) or not dino:
        missing.append('DINOv3')
        dino = []
    views = _bound_views(list(dict.fromkeys(k for k, _ in dino + local)))
    dino = [(k, _dino_digest(views.get(k), digest)) for k, digest in dino]
    hits = _merge(dino, local, reverse)
    pairs = reproduction_evidence.saved_pairs()
    for hit in hits:
        other = hit['key']
        view = views.get(other)
        require(view and hit['digest'] == view['digest'], 'Changed evidence')
        photo, crop = (other, key) if reverse else (key, other)
        master, raster = (view, seed) if reverse else (seed, view)
        hit['evidence'] = reproduction_evidence.evidence(
            pairs, photo, crop, master['digest'], raster['digest'], reverse=reverse)
        hit.update(view, compare=_url('workbench_compare', photo=photo, crop=crop,
                                       photo_revision=master.get('revision'), crop_revision=raster.get('revision')))
    if local:
        _live_checks(key, reverse, seed, hits)
    require(imports == _imports(), 'Import changed during query')
    return dict(seed=seed, hits=hits, reverse=reverse, missing=missing)


@login_required
@require_GET
def search(request):
    operator(request)
    if not shell_context(request)['workbench_enabled'] or not settings.PROJECT.get('reproduction_panel'):
        raise Http404()
    keys = request.GET.getlist('quelle')
    if len(keys) != 1 or len(keys[0]) > 1024 or '\x00' in keys[0]:
        raise Http404()
    key = keys[0]
    if not key.startswith(('tfa:catalogue.objects:', 'wf-sender:region:')):
        raise Http404()
    if not _LOCK.acquire(blocking=False):
        return HttpResponse('Eine Bildsuche läuft bereits. Bitte gleich erneut versuchen.', status=429)
    try:
        context = _results(key, key.startswith('wf-sender:'))
        context['has_reverse'] = bool(settings.PROJECT['reproduction_panel'].get('reverse_report'))
    except (ValueError, DatabaseError):
        return HttpResponse('Der Suchindex oder seine Belege müssen erneut geprüft werden.', status=503)
    finally:
        _LOCK.release()
    return render(request, 'research_web/reproduction_search.html', context)
