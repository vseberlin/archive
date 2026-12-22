"""Independent, approximate SIFT discovery for the reproduction pilot.

The cache contains binary signatures, never catalogue decisions. Geometry must
use the original arrays. Neither the gallery nor the query needs global vectors.
"""
from hashlib import sha256
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from itertools import groupby
from pathlib import Path
import json
import tempfile
import time
from zipfile import ZipFile

import numpy as np

from .contracts import encoded, require
from .evidence_files import open_evidence
from .sift import decode_arrays

try:
    from . import _sift_scan
except ImportError:
    _sift_scan = None

RECIPE = 'rootsift-pca128-sign-v1'
BANDS = 8
LIVE_WORKERS = 4 if _sift_scan is not None else 2


def gallery(keys=None):
    """Read only the projected crop bindings, preserving their content revisions."""
    from django.db import connections, transaction
    from .workbench_inputs import _key
    bindings = []
    for key in keys or []:
        region = json.loads(key.removeprefix('wf-sender:region:'))
        require(len(region) == 2 and region[0] == 'wf-figure', 'Invalid region')
        bindings.append(_key('wf-sender', 'feature_binding', 'sift', region[1]))
    with transaction.atomic(using='workbench'), connections['workbench'].cursor() as cur:
        cur.execute('SET TRANSACTION READ ONLY')
        cur.execute("SET LOCAL statement_timeout = '120s'")
        cur.execute("""
            SELECT payload->>'region_key', content_sha256, payload#>>'{artifact,path}',
                   payload#>>'{artifact,nested_member}', payload#>>'{artifact,nested_member_sha256}',
                   (payload#>>'{metadata,keypoints}')::int, payload->>'input_view_sha256',
                   payload#>>'{artifact,root}'='research' AND payload#>>'{artifact,member}'='sift-arrays.zip'
                   AND payload#>>'{metadata,status}'='ok'
                   AND payload#>>'{crop,member_sha256}'=payload->>'input_view_sha256'
                   AND payload#>>'{metadata,sha256}'=payload#>>'{artifact,nested_member_sha256}'
                   AND payload#>>'{metadata,member}'=payload#>>'{artifact,nested_member}'
                   AND payload#>>'{artifact,path}'=payload#>>'{crop,path}'
            FROM workbench.record
            WHERE unit='wf-sender' AND kind='feature_binding' AND payload->>'method'='sift'
              AND (%s OR record_key=ANY(%s::text[]))
            ORDER BY 3, 1
        """, [keys is None, bindings])
        rows = cur.fetchall()
    require(rows and all(ok and key and n >= 0 for key, _, _, _, _, n, _, ok in rows),
            'Missing WF-Sender SIFT binding')
    require(len({r[0] for r in rows}) == len(rows), 'Ambiguous WF-Sender SIFT binding')
    return [dict(key=k, revision=rev, path=path, member=member, sha256=digest, count=n, raster=raster)
            for k, rev, path, member, digest, n, raster, _ in rows]


def _member(archive, name, limit):
    info = archive.getinfo(name)
    require(info.file_size <= limit, 'Oversize SIFT member')
    return archive.read(info)


def _archive_row(unit, key, revision, payload):
    from .workbench_inputs import _key
    result, source = payload['result'], payload['source']
    content = payload.get('content') or {}
    crop = payload.get('crop') or {}
    if key.startswith(unit + ':extract.figure:'):
        data = content['features']['sift']
        crop = result
    else:
        data = payload.get('value') or content.get('record') or content
        parts = json.loads(key.split(':', 2)[2])
        kind = {'trafo': 'extract.region', 'aeb': 'extract.embedding'}.get(unit, 'extract.clip')
        if kind == 'extract.clip' and parts[1] == 'sift.json':
            parts[1] = 'clip.json'
        key = _key(unit, kind, *parts)
        if unit == 'paragon' and len(parts) == 3 and parts[2].startswith('paragon:catalogue-image:'):
            from .runpod_returns import NAME
            require(parts[:2] == [NAME, 'clip.json'], 'Invalid Paragon SIFT view')
            key = parts[2]
    require(result['root'] == 'research' and source['root'] == 'holdings'
            and data.get('status', 'ok') == 'ok' and data['keypoints'] >= 0,
            'Invalid retained SIFT binding')
    if crop:
        require(crop['member_sha256'] == data.get('raster_sha256', crop['member_sha256']),
                'SIFT raster mismatch')
    direct = data.get('result')
    if direct:
        require(direct['path'] == result['path'] and direct['archive_member'] == data['member']
                and direct['member_sha256'] == data['sha256'], 'SIFT member mismatch')
    return dict(unit=unit, key=key, revision=revision, path=result['path'],
                member=data['member'], sha256=data['sha256'], count=data['keypoints'],
                source=source, raster=crop.get('member_sha256'), direct=bool(direct))


def archive_gallery():
    """Whole images and extracted figures outside the two original galleries."""
    from django.db import connections, transaction
    from .unit_config import UNIT_FOLDERS
    units = sorted(set(UNIT_FOLDERS) - {'tfa', 'wf-sender'})
    with transaction.atomic(using='workbench'), connections['workbench'].cursor() as cur:
        cur.execute('SET TRANSACTION READ ONLY')
        cur.execute("SET LOCAL statement_timeout = '120s'")
        cur.execute("""
            SELECT unit, record_key, content_sha256,
                   jsonb_build_object('result', payload->'result', 'source', payload->'source',
                       'crop', payload->'crop', 'value', payload->'value',
                       'content', CASE WHEN kind='extract.figure' THEN
                         jsonb_build_object('features',jsonb_build_object(
                             'sift',payload#>'{content,features,sift}'))
                         ELSE payload->'content' END)::text
              FROM workbench.record
             WHERE unit=ANY(%s) AND (kind='extract.sift' OR
                 (kind='extract.figure' AND payload#>>'{content,features,sift,sha256}' IS NOT NULL))
             ORDER BY unit, record_key
        """, [units])
        rows = [_archive_row(u, k, rev, json.loads(p)) for u, k, rev, p in cur]
    require(rows and len({r['key'] for r in rows}) == len(rows), 'Ambiguous archive SIFT binding')
    return sorted(rows, key=lambda row: (row['unit'], row['path'], row['direct'], row['key']))


def archive_cache_path(runtime_root):
    return cache_path(runtime_root, False).with_name('archive-sift-signatures.npz')


def features(rows):
    """Reuse the indexed, hashed NPZ payloads. Read each requested packet once."""
    from django.conf import settings
    root = settings.MACHINE['workbench']['research_root']
    if rows and 'artifact' in rows[0]:
        yield from _tfa_features(rows, root)
        return
    from .unit_config import UNIT_FOLDERS
    def packet_key(row):
        return row.get('unit', 'wf-sender'), row['path'], row.get('direct', False)
    for (unit, path, direct), group in groupby(rows, key=packet_key):
        with open_evidence(root, path, UNIT_FOLDERS[unit]) as handle, ZipFile(handle) as archive:
            if direct:
                yield from _arrays(archive, group)
                continue
            require(archive.namelist().count('sift-arrays.zip') == 1, 'Ambiguous SIFT packet')
            packet = _member(archive, 'sift-arrays.zip', 256 * 1024**2)
        with ZipFile(BytesIO(packet)) as members:
            yield from _arrays(members, group)


def _arrays(members, group):
    require(len(set(members.namelist())) == len(members.filelist), 'Duplicate SIFT member')
    for row in group:
        data = _member(members, row['member'], 8 * 1024**2)
        require(sha256(data).hexdigest() == row['sha256'], 'SIFT artifact digest mismatch')
        arrays = decode_arrays(np, data)
        require(len(arrays[0]) == row['count'], 'SIFT keypoint count mismatch')
        yield row, arrays


def _root(descriptors):
    require(np.isfinite(descriptors).all() and (descriptors >= 0).all(), 'Invalid SIFT histogram')
    return np.sqrt(descriptors / np.maximum(descriptors.sum(axis=1, keepdims=True), 1e-12))


def fit(descriptors):
    """Learn a decorrelating rotation from unlabelled gallery features only."""
    x = _root(descriptors)
    mean = x.mean(axis=0)
    x -= mean
    _, axes = np.linalg.eigh(x.T @ x)
    # Interleave strong and weak components across the eight hash tables.
    return mean, np.ascontiguousarray(axes[:, ::-1].reshape(128, 16, BANDS)
                                      .transpose(0, 2, 1).reshape(128, 128))


def signatures(descriptors, mean, axes):
    projected = (_root(descriptors) - mean) @ axes
    return np.packbits(projected > 0, axis=1).view('<u2')


def fingerprint(rows):
    return sha256(encoded([RECIPE, rows]).encode()).hexdigest()


def build(rows, target):
    """Build in one pass. Publish only after every requested array has verified."""
    started = time.monotonic()
    # TFA stores keypoint counts inside the NPZ. Stream each file only once.
    counts, blocks, pending = [], [], []
    first, total, buffered, projection = 0, 0, 0, None
    for i, (row, (_, desc, _)) in enumerate(features(rows), 1):
        require(row == rows[i-1], 'Gallery order changed')
        pending.append(desc)
        counts.append(len(desc))
        total += len(desc)
        buffered += len(desc)
        if buffered < 65536 and i < len(rows):
            continue
        batch = np.concatenate(pending)
        require(total > 0, 'Empty gallery')
        if projection is None:
            projection = fit(batch)
        blocks.append(signatures(batch, *projection))
        if i // 500 != first // 500 or i == len(rows):
            print(f'{i}/{len(rows)} views, {total} descriptors, {time.monotonic()-started:.1f}s',
                  flush=True)
        pending.clear()
        buffered, first = 0, i
    require(first == len(rows) and 0 < total < 2**32, 'Incomplete SIFT gallery')
    offsets = np.r_[0, np.cumsum(counts)]
    codes = np.concatenate(blocks)
    blocks.clear()
    target = Path(target)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as handle:
        staging = Path(handle.name)
    try:
        with staging.open('wb') as stream:
            np.savez(stream, binding=fingerprint(rows), mean=projection[0], axes=projection[1],
                     offsets=offsets, codes=codes)
        staging.replace(target)
    finally:
        staging.unlink(missing_ok=True)


def load_index(rows, path):
    with np.load(path, allow_pickle=False) as data:
        require(str(data['binding']) == fingerprint(rows), 'Stale SIFT index')
        mean, axes, offsets, codes = (data[k] for k in ('mean', 'axes', 'offsets', 'codes'))
    require(mean.shape == (128,) and axes.shape == (128, 128)
            and np.isfinite(mean).all() and np.isfinite(axes).all(), 'Bad SIFT projection')
    require(offsets.shape == (len(rows)+1,) and offsets.dtype.kind == 'i' and offsets[0] == 0
            and (np.diff(offsets) >= 0).all()
            and all(row.get('count', n) == n for row, n in zip(rows, np.diff(offsets)))
            and codes.dtype == np.dtype('<u2') and codes.shape == (offsets[-1], BANDS),
            'Bad SIFT gallery layout')
    # These arrays are shared across requests. Worker threads borrow the
    # signature buffer while scanning without the interpreter lock.
    for array in (mean, axes, offsets, codes):
        array.setflags(write=False)
    return mean, axes, offsets, codes


def _collisions(words, probes):
    """Invert the smaller side of the join. Bound work even for a frequent hash."""
    order = np.argsort(probes, kind='stable')
    counts = np.bincount(probes, minlength=65536)
    starts = np.cumsum(counts) - counts
    sizes = counts[words]
    end = sizes.cumsum()
    if end[-1] <= 1048576:
        where = np.repeat(np.arange(len(words)), sizes)
        if len(where):
            pos = np.arange(len(where)) + (starts[words] - end + sizes)[where]
            yield where, order[pos]
        return
    for lo in range(0, end[-1], 262144):
        offsets = np.arange(lo, min(lo + 262144, end[-1]))
        where = np.searchsorted(end, offsets, side='right')
        yield where, order[starts[words[where]] + offsets - (end[where] - sizes[where])]


def _hits(codes, query, probes, band):
    """The full 128-bit Hamming distance filters accidental 16-bit collisions."""
    a, b = codes.view('<u8'), query.view('<u8')
    # For single-view queries most words have no collision. A short membership
    # table avoids allocating integer offsets for every gallery keypoint.
    present = None
    if len(probes) < 8192:
        present = np.zeros(65536, dtype=bool)
        present[probes] = True
    for start in range(0, len(codes), 262144):
        words = codes[start:start+262144, band]
        if present is not None:
            subset = np.flatnonzero(present[words])
            if not len(subset):
                continue
            words = words[subset]
        for g, q in _collisions(words, probes):
            if present is not None:
                g = subset[g]
            g += start
            q %= len(query)
            d = (np.bitwise_count(a[g, 0] ^ b[q, 0]) +
                 np.bitwise_count(a[g, 1] ^ b[q, 1]))
            keep = d <= 37
            if keep.any():
                yield g[keep], q[keep], d[keep]


def _scan_votes(codes, qcodes, flip, offsets, workers):
    """Split at view boundaries so each feature/view minimum belongs to one worker."""
    n = len(offsets) - 1
    workers = min(workers, BANDS, n)
    bounds = np.linspace(0, n, workers + 1, dtype=int)
    qcodes.setflags(write=False)
    flip.setflags(write=False)

    def scan(part):
        i, j = part
        start, stop = int(offsets[i]), int(offsets[j])
        relative = np.ascontiguousarray(offsets[i:j+1] - start, dtype='<i8')
        block = _sift_scan.matches(codes[start:stop], qcodes, flip, relative)
        values = np.frombuffer(block, dtype=np.uint8).reshape(len(qcodes), j-i)
        q, col = np.nonzero(values)
        return q, col+i, values[q, col]

    with ThreadPoolExecutor(max_workers=workers) as pool:
        parts = list(pool.map(scan, zip(bounds, bounds[1:])))
    features, crops, values = (np.concatenate(field) for field in zip(*parts))
    # Keep the original accumulation order even when several workers contributed.
    order = np.argsort(features, kind='stable')
    return features[order], crops[order], np.exp2((38.0 - values[order]) / 3)


def _votes(index, queries, *, progress=None, workers=1):
    """Score each gallery view once per query feature, irrespective of hash repeats."""
    mean, axes, offsets, codes = index
    sizes = [len(q) for q in queries]
    require(0 < sum(sizes) <= 100000, 'Expected 1 to 100000 query descriptors')
    projected = (_root(np.concatenate(queries)) - mean) @ axes
    qcodes = np.packbits(projected > 0, axis=1).view('<u2')
    # Also probe the least certain bit in each band.
    weak = abs(projected.reshape(len(qcodes), BANDS, 16)).argmin(axis=2)
    flip = (1 << ((weak // 8) * 8 + 7 - weak % 8)).astype('<u2')
    n = len(offsets) - 1
    if (_sift_scan is not None and progress is None and np.little_endian
            and 0 < n <= 100000 and len(qcodes) <= 4096 and workers > 0
            and n * len(qcodes) <= 128 * 1024**2 and codes.flags.c_contiguous):
        return _scan_votes(codes, qcodes, flip, offsets, workers)

    def search_band(band):
        hits = []
        probes = np.r_[qcodes[:, band], qcodes[:, band] ^ flip[:, band]]
        for g, q, dist in _hits(codes, qcodes, probes, band):
            crop = np.searchsorted(offsets, g, side='right') - 1
            hits.append(((q * n + crop) << 6) | dist)
        return hits

    matches = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for done, hits in enumerate(pool.map(search_band, range(BANDS)), 1):
            matches.extend(hits)
            if progress:
                progress(done)
    if matches:
        packed = np.concatenate(matches)
        packed.sort()
        # The shortest hit per (query keypoint, crop) sorts first.
        pairs = packed >> 6
        best = packed[np.r_[True, pairs[1:] != pairs[:-1]]]
        features, crops = np.divmod(best >> 6, n)
        return features, crops, np.exp2((37.0 - (best & 63)) / 3)
    return np.array([], dtype=int), np.array([], dtype=int), np.array([])


def rank_galleries(indices, queries, *, progress=None, workers=1):
    """Use each gallery's own projection but count frequent features across all of them."""
    sizes = np.cumsum([len(q) for q in queries])
    hits = [_votes(index, queries, progress=progress, workers=workers) for index in indices]
    counts = np.bincount(np.concatenate([h[0] for h in hits]))
    results = []
    for index, (features, crops, strength) in zip(indices, hits):
        offsets = index[2]
        scores = np.zeros((len(queries), len(offsets)-1), dtype=np.float64)
        ids = np.searchsorted(sizes, features, side='right')
        np.add.at(scores, (ids, crops), strength / np.sqrt(counts[features]))
        scores /= np.sqrt(np.maximum(np.diff(offsets), 128))
        results.append(scores)
    return results


def rank(index, queries, *, progress=None, workers=1):
    return rank_galleries([index], queries, progress=progress, workers=workers)[0]


def candidates(scores, rows, limit):
    """Do not pad the shortlist with unsupported zero-vote candidates."""
    voted = np.flatnonzero(scores > 0)
    ordered = sorted(voted, key=lambda i: (-scores[i], rows[i]['key']))
    return [(rows[i], float(scores[i])) for i in ordered[:limit]]


def _photo_rows(bindings):
    """Collapse repeat receipts only for the same object, Master frame and NPZ."""
    result = {}
    for key, revision, source, artifact in bindings:
        source, artifact = json.loads(source), json.loads(artifact)
        require(key and artifact['root'] == 'research' and source['root'] == 'holdings' and
                source['representation'] == 'master', 'Invalid TFA binding roots')
        if key in result:
            prior = result[key]
            require(source == prior['source'] and artifact['sha256'] == prior['artifact']['sha256'],
                    'Ambiguous TFA SIFT binding')
            continue
        result[key] = dict(key=key, revision=revision, source=source, artifact=artifact)
    return list(result.values())


def photo_gallery(keys=None):
    """Resolve saved features by object key. Physical inventory is display-only."""
    from django.db import connections, transaction
    with transaction.atomic(using='workbench'), connections['workbench'].cursor() as cur:
        cur.execute('SET TRANSACTION READ ONLY')
        cur.execute("SET LOCAL statement_timeout = '60s'")
        cur.execute("""
            SELECT payload->>'object_key', content_sha256, payload->'source', payload->'artifact'
            FROM workbench.record
            WHERE unit='tfa' AND kind='feature_binding' AND payload->>'method'='sift-features'
              AND (%s OR payload->>'object_key'=ANY(%s::text[]))
            ORDER BY payload#>>'{artifact,path}', record_key
        """, [keys is None, list(keys or [])])
        rows = _photo_rows(cur.fetchall())
    require(rows and (keys is None or {r['key'] for r in rows} == set(keys)), 'Missing TFA binding')
    return rows


def _tfa_features(rows, root):
    for row in rows:
        artifact = row['artifact']
        with open_evidence(root, artifact['path'], 'tfa') as handle:
            data = handle.read(8 * 1024**2 + 1)
        require(len(data) <= 8 * 1024**2 and sha256(data).hexdigest() == artifact['sha256'],
                'TFA feature digest mismatch')
        yield row, decode_arrays(np, data)


def queries(keys, *, reverse=False):
    """Maintain caller order even though evidence is read in packet order."""
    wanted = set(keys)
    rows = gallery(keys) if reverse else photo_gallery(keys)
    require(len(rows) == len(keys) == len(wanted) and wanted == {row['key'] for row in rows},
            'Missing or duplicate SIFT query')
    values = {row['key']: (row, arrays) for row, arrays in features(rows)}
    return [values[k] for k in keys]


def cache_path(runtime_root, reverse):
    from .common import work_root
    return work_root(runtime_root / 'cache') / ('tfa-sift-signatures.npz' if reverse else 'wf-sift-signatures.npz')
