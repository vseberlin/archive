"""Guarded local M2 SIFT search. Reads saved descriptors, never runs extraction."""
import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from pathlib import Path
import time
from types import SimpleNamespace

import django
from django.conf import settings

from archive_research import sift, sift_retrieval as search
from archive_research.common import atomic_write, plain_file
from archive_research.contracts import require


def verification(queries, rows, pairs, workers):
    """Reuse each packet once. Bound the outstanding decoded arrays per worker."""
    cv, np = sift.matching_runtime()
    cv.setNumThreads(1)
    profile = dict(sift.DEFAULTS, variants=['direct'])
    engine = SimpleNamespace(cv=cv, np=np, profile=profile)
    needed = defaultdict(list)
    for i, key in pairs:
        needed[key].append(i)
    results, pending = {}, []
    selected = [r for r in rows if r['key'] in needed]
    require(len(selected) == len(needed), 'Unknown verification target')
    started = time.monotonic()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for j, (row, target) in enumerate(search.features(selected), 1):
            for i in needed[row['key']]:
                future = pool.submit(sift.compare_features, engine, queries[i][1], target)
                pending.append(((i, row['key']), future))
                if len(pending) >= 4 * workers:
                    key, future = pending.pop(0)
                    results[key] = future.result()
            if j % 200 == 0:
                print(f'Geometry {j}/{len(selected)} views, {time.monotonic()-started:.1f}s', flush=True)
        for key, future in pending:
            results[key] = future.result()
    return results, dict(opencv=cv.__version__, numpy=np.__version__, profile=profile)


def query(index, rows, queries, depth, workers, *, reverse=False):
    started = time.monotonic()
    scores = search.rank(index, [arrays[1] for _, arrays in queries], workers=workers,
                         progress=lambda i: print(f'SIFT band {i}/{search.BANDS}, '
                                                  f'{time.monotonic()-started:.1f}s', flush=True))
    shortlists = [search.candidates(s, rows, depth) for s in scores]
    ranked = time.monotonic()
    pairs = [(i, row['key']) for i, hits in enumerate(shortlists) for row, _ in hits]
    print(f'Verifying {len(pairs)} independent candidates', flush=True)
    geometry, method = verification(queries, rows, pairs, workers)
    results = []
    for i, hits in enumerate(shortlists):
        found = [dict(rank=j, candidate=row, score=score, geometry=geometry[i, row['key']])
                 for j, (row, score) in enumerate(hits, 1)]
        results.append({'crop' if reverse else 'photo': queries[i][0], 'candidates': found})
    return dict(results=results, method=method, depth=depth, gallery_size=len(rows),
                direction='wf-to-tfa' if reverse else 'tfa-to-wf',
                binding=search.fingerprint(rows), recipe=search.RECIPE, metadata_adopted=False,
                discovery_seconds=round(ranked-started, 2), geometry_seconds=round(time.monotonic()-ranked, 2))


def check_panel(cases, queries, rows, reverse=False):
    gallery = {row['key']: row for row in rows}
    require(len(cases) == len(queries) == 30 and len(gallery) == len(rows) == (7769 if reverse else 30285),
            'Frozen primary panel or gallery size changed')
    for case, (seed, _) in zip(cases, queries):
        photo = gallery[case['photo_postgres_key']] if reverse else seed
        crop = seed if reverse else gallery[case['crop_postgres_key']]
        master = case['photo_master']
        require(photo['key'] == case['photo_postgres_key'] and photo['source']['path'] == master['path']
                and photo['source']['sha256'] == master['sha256_catalogue'].removeprefix('sha256:'),
                'Frozen photograph binding changed')
        require(crop['key'] == case['crop_postgres_key'] and
                crop['raster'] == case['crop_locator']['member_sha256'], 'Frozen crop changed')


def evaluate(report, cases, queries, rows, workers):
    """Only now access expected matches. Forced checks never affect discovery."""
    reverse = report.get('direction') == 'wf-to-tfa'
    check_panel(cases, queries, rows, reverse)
    goals = [case['photo_postgres_key' if reverse else 'crop_postgres_key'] for case in cases]
    misses, ranks, supported = [], [], []
    for i, (result, goal) in enumerate(zip(report['results'], goals)):
        hits = result['candidates']
        hit = next((h for h in hits if h['candidate']['key'] == goal), None)
        ordered = sorted(hits, key=lambda h: h['geometry']['status'] != 'supported')
        result['expected'] = goal
        result['inventory'] = cases[i]['inventory']
        result['rank'] = hit['rank'] if hit else None
        result['geometry_first_rank'] = ordered.index(hit) + 1 if hit else None
        ranks.append(result['rank'])
        if hit and hit['geometry']['status'] == 'supported':
            supported.append(hit['rank'])
        if not hit:
            misses.append((i, goal))
    if misses:
        forced, _ = verification(queries, rows, misses, workers)
        for pair in misses:
            report['results'][pair[0]]['diagnostic_only'] = forced[pair]
    def counts(values):
        return {str(k): sum(x is not None and x <= k for x in values) for k in (1, 5, 10, 20, 50)
                if k <= report['depth']}
    report['hits'] = dict(independent=counts(ranks), supported_at_original_rank=counts(supported),
                          geometry_first=counts([r['geometry_first_rank'] for r in report['results']]))
    report['limits'] = ('Primary reproduction targets only. Geometry-first promotes supported candidates '
                        'within the shortlist, preserving raw order within each group. Other candidates '
                        'are unjudged. Diagnostic-only checks of missed pairs never count as retrieval.')
    print(report['hits'], flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--build', action='store_true')
    mode.add_argument('--build-archive', action='store_true', help='Index other collections and figures')
    mode.add_argument('--photo', help='Exact TFA catalogue object key')
    mode.add_argument('--crop', help='Exact WF-Sender region key, searches TFA')
    parser.add_argument('--reverse', action='store_true', help='Index TFA or query the panel from the crops')
    mode.add_argument('--panel', type=Path, help='Frozen TFA/WF primary label file')
    parser.add_argument('--depth', type=int, default=50, choices=(5, 20, 50))
    parser.add_argument('--workers', type=int, default=2, choices=(1, 2, 3))
    args = parser.parse_args()
    if args.photo and args.reverse:
        parser.error('--photo queries WF-Sender. Use --crop to search TFA')
    reverse = args.reverse or bool(args.crop)
    django.setup()
    if args.build_archive:
        if args.reverse:
            parser.error('--build-archive includes all other units in both directions')
        search.build(search.archive_gallery(), search.archive_cache_path(settings.RUNTIME_ROOT))
        return
    cache = search.cache_path(settings.RUNTIME_ROOT, reverse)
    rows = search.photo_gallery() if reverse else search.gallery()
    if args.build:
        search.build(rows, cache)
        return
    if args.panel:
        raw = plain_file(args.panel).read_bytes()
        panel_hash = sha256(raw).hexdigest()
        cases = [case for case in json.loads(raw)['cases'] if case['sample'] == 'primary']
        keys = [case['crop_postgres_key' if reverse else 'photo_postgres_key'] for case in cases]
        require(len(keys) == len(set(keys)) == 30, 'Invalid primary panel')
    else:
        keys = [args.crop if reverse else args.photo]
    queries = search.queries(keys, reverse=reverse)
    index = search.load_index(rows, plain_file(cache))
    report = query(index, rows, queries, args.depth, args.workers, reverse=reverse)
    if args.panel:
        report['label_sha256'] = panel_hash
        evaluate(report, cases, queries, rows, args.workers)
        name = ('sift-reverse-panel-' if reverse else 'sift-panel-') + panel_hash[:12]
    else:
        name = ('sift-crop-' if reverse else 'sift-photo-') + sha256(keys[0].encode()).hexdigest()[:12]
    target = cache.parent / f'{name}-{args.depth}.json'
    atomic_write(target, (json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2)+'\n').encode())
    print(target)


if __name__ == '__main__':
    main()
