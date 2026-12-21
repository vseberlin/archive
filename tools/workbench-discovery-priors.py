"""Private post-judgment audit of current authored evidence in a fixed DB snapshot.

The caller keeps this output out of retrieval and blind judging. No review text,
answers or links are returned. Source keys identify checked evidence, not truth
of every sentence in a review note or a corrected reading.
"""
from collections import Counter
from functools import lru_cache
import json
from types import SimpleNamespace

from django.conf import settings
from django.http import Http404

from archive_research.common import ReviewError
from archive_research.workbench_inputs import _key
from archive_research.web import (
    authored, caption_review, entities, entity_findings, page_readings, records,
    reproduction, workbench_search as search,
)


CHECK_ERRORS = (ValueError, KeyError, TypeError, OSError, ReviewError, Http404)


def _text(value):
    return ' '.join(str(value).casefold().split())


def _literal(query, *values):
    return bool(query and any(query in _text(value) for value in values))


def _reference(row):
    return {'key': row['key'], 'revision': row.get('digest') or row.get('revision_hash')}


def _equipment_card():
    """Verify the existing fixed reproduction without following its search term."""
    cfg = settings.PROJECT['reproduction_example']
    proof = reproduction.receipt(cfg)
    visual = proof['visual_query']
    figure = reproduction.lookup(visual['feb_figure'])
    photo = reproduction.lookup(visual['tfa_ranks'][0]['key'])
    if not figure or not photo:
        return None
    ocr = reproduction._source_ocr(visual['source'])
    crop = reproduction.lookup(_key('feb', 'embedding', 'dinov3-batch', figure['key']))
    image = reproduction.lookup(_key('tfa', 'embedding', 'dinov3-batch', photo['key']))
    if not reproduction._verified(proof, figure, photo, ocr, crop, image):
        return None
    other = reproduction.lookup(visual['tfa_ranks'][1]['key'])
    pair = dict(figure=crop, photo=photo, ocr=ocr, meta=photo['payload']['metadata'],
                term=cfg['catalogue_term'], caption=proof['printed_caption'], alternative=other,
                documents=[], term_url='')
    request = SimpleNamespace(user=SimpleNamespace(is_staff=True))
    return entities.equipment(request, {'trail': pair})


def collect(cur, topics):
    """Collect per-topic counts and verified indexed references in caller's transaction.

    ``topics`` has id, query and seeds. Seed links are exact. Text association is
    a literal whitespace-normalized casefolded substring, not an inferred identity.
    Only the current saved head is eligible. Stale or unverifiable candidates
    remain counted. No source bytes are hashed or processed by this evaluator.
    """
    store = caption_review.configured_store()
    if store is None or not authored.enabled():
        raise ValueError('Current authored review authority required')
    root = settings.PILOT_ROOT / 'records'
    current_evidence, _, assertions, assertion_revision = records.validate_records(
        (root / 'evidence.json').read_bytes(), authored.Journal('assertions').read())
    cases = {case['key']: case for case in current_evidence['cases']}
    # The validated ReviewStore index is the complete set of latest decisions,
    # including rejected matches (reviewed_pairs intentionally excludes them).
    review_heads = [(kind, keys, history[-1]) for (kind, keys), history in store._index.items()]
    entity_data = authored.Journal('entities').read()
    entity_rows = [json.loads(line) for line in entity_data.splitlines()]
    entity_seeds = {r['source']['key']: r['source'] for r in entity_rows if r['kind'] == 'entity'}
    entity_heads = {r['entity']: r for r in entity_rows if r['kind'] == 'finding'}

    @lru_cache(maxsize=None)
    def photo(key):
        return search.get_photo(key)

    @lru_cache(maxsize=None)
    def crop(key):
        return search.get_crop(key)

    @lru_cache(maxsize=None)
    def passage(key):
        return search.get_passage(key)

    @lru_cache(maxsize=None)
    def photo_paths(key):
        current = photo(key)
        if not current:
            return frozenset()
        meta = current['payload']['metadata']
        paths = (meta.get('master_relative_path'), meta.get('access_relative_path'))
        return frozenset(path if path.startswith('units/') else 'units/tfa/' + path
                         for path in paths if path)

    @lru_cache(maxsize=None)
    def checked_review(kind, keys):
        if kind == 'match':
            p, c = photo(keys[0]), crop(keys[1])
            return store.match(p, c), [c, c['page']]
        if kind == 'relationship':
            c, p = crop(keys[0]), passage(keys[1])
            return store.line(c, p)['relationship'], [p, c, c['page']]
        if kind == 'transcription':
            p = passage(keys[0])
            return store.transcription(p), [p, p['page']]
        raise ValueError('Unknown indexed review kind')

    @lru_cache(maxsize=None)
    def checked_page(key):
        evidence = page_readings.comparison(key)['evidence']
        return store.page_reading(evidence), [
            {'key': item['key'], 'digest': item['digest']} for item in evidence['inputs']]

    @lru_cache(maxsize=None)
    def equipment():
        return _equipment_card()

    @lru_cache(maxsize=None)
    def checked_entity(key):
        seed = entity_seeds[key]
        card = (equipment() if seed['kind'] == 'equipment_type' else entities.building(key, None))
        if not card:
            return None, []
        entity_findings.attach(card, entity_data)
        note = entity_findings.current_note(card)
        # Building street references are contextual; they do not prove the
        # identification. The reviewed photograph report is outside the index.
        references = ([reproduction.lookup(card['page']['key'])]
                      if card['kind'] == 'equipment_type' and card['review']['accepted'] else [])
        return note, references

    # Precompute the accepted/unsure pair caption candidates once.
    pair_captions = {tuple(pair['keys']): lines for pair, lines in store.reviewed_pairs()}
    result = {}
    for topic in topics:
        query, seeds = _text(topic['query']), set(topic['seeds'])
        counts = Counter()
        references = {}
        seed_paths = set().union(*(photo_paths(key) for key in seeds))

        def retain(kind, rows, saved):
            for row in rows:
                if row and (ref := _reference(row))['revision']:
                    item = references.setdefault(ref['key'], {**ref, 'kinds': [], 'review_revisions': []})
                    if kind not in item['kinds']:
                        item['kinds'].append(kind)
                    revision = {'kind': kind, 'revision': saved['revision'], 'binding': saved['binding']}
                    if revision not in item['review_revisions']:
                        item['review_revisions'].append(revision)

        for kind, keys, saved in review_heads:
            status = saved.get('status', saved.get('role', 'reading'))
            by_seed = kind == 'match' and keys[0] in seeds
            # A matching review note is a prior candidate. Only exact seed
            # matches or current reviewed captions can establish a paired source.
            note_hit = _literal(query, saved.get('text', ''), saved.get('reason', ''), saved.get('finding', ''))
            caption_hit = False
            if kind == 'match' and not by_seed:
                for line_key, text in pair_captions.get(keys, {}).items():
                    if not _literal(query, text):
                        continue
                    try:
                        c, p = crop(keys[1]), passage(line_key)
                        state = store.line(c, p)
                        relation = caption_review.current(state['relationship'])
                        reading = caption_review.current(state['transcription'])
                        caption_hit = bool(relation.get('role') == 'caption'
                                           and not state['transcription']['stale']
                                           and _literal(query, reading.get('text', p['text'])))
                    except CHECK_ERRORS:
                        continue
                    if caption_hit:
                        break
            if not (by_seed or note_hit or caption_hit):
                continue
            counts[f'{kind}:{status}'] += 1
            try:
                if kind == 'page_reading':
                    state, rows = checked_page(saved['evidence']['key'])
                elif kind in ('match', 'relationship', 'transcription'):
                    state, rows = checked_review(kind, keys)
                else:
                    # Generic baseline decisions need their specific assignment
                    # and cannot be certified from arbitrary note text.
                    counts[f'{kind}:unverified'] += 1
                    continue
                if caption_review.current(state) != saved:
                    counts[f'{kind}:stale'] += 1
                    continue
                counts[f'{kind}:current'] += 1
                if kind == 'match' and status == 'accepted' and (by_seed or caption_hit):
                    retain(kind, rows, saved)
                elif kind in ('page_reading', 'transcription'):
                    retain(kind, rows, saved)
            except CHECK_ERRORS:
                counts[f'{kind}:unverified'] += 1

        for assertion in assertions:
            case = cases[records.assertion_case(assertion)]
            if assertion['synthetic'] or case.get('superseded_by'):
                continue
            views = [v for v in case['views'] if v['key'] in assertion['citation_keys']]
            by_seed = any(v.get('source') and v['source'].get('root') == 'archive'
                          and v['source']['path'] in seed_paths for v in views)
            if not (by_seed or _literal(query, *(assertion.get(k, '') for k in ('subject', 'value', 'scope', 'reason')))):
                continue
            counts['assertion:' + assertion['review']] += 1
            # Historic case views have filesystem stamps, not projection
            # revisions. We cannot safely assign a current indexed source key.
            if assertion['review'] == 'accepted':
                counts['assertion:no_projection_binding'] += 1

        for key, seed in entity_seeds.items():
            if seed['kind'] != 'equipment_type':
                continue
            if seed.get('photo') not in seeds and _text(seed['label']) != query:
                continue
            counts['equipment_reproduction:prior'] += 1
            try:
                card = equipment()
                if not card or not card['review']['accepted']:
                    counts['equipment_reproduction:unverified'] += 1
                    continue
                entity_findings.attach(card, entity_data)
                if card.get('stale'):
                    counts['equipment_reproduction:stale'] += 1
                    continue
                review = card['review']['current']
                row = reproduction.lookup(card['page']['key'])
                counts['equipment_reproduction:accepted'] += 1
                retain('equipment_reproduction', [row], review)
            except CHECK_ERRORS:
                counts['equipment_reproduction:unverified'] += 1

        for key, head in entity_heads.items():
            seed = entity_seeds.get(key, {})
            by_seed = seed.get('photo') in seeds
            if not (by_seed or _literal(query, head.get('text', ''), seed.get('label', ''))):
                continue
            counts['entity_finding:' + head['status']] += 1
            try:
                note, rows = checked_entity(key)
                if not note or note['revision'] != head['revision'] or note['binding'] != head['binding']:
                    counts['entity_finding:stale'] += 1
                    continue
                counts['entity_finding:current'] += 1
                if not note['open'] and rows:
                    retain('entity_finding', rows, head)
                elif not note['open']:
                    counts['entity_finding:no_projection_binding'] += 1
            except CHECK_ERRORS:
                counts['entity_finding:unverified'] += 1
        result[topic['id']] = {'counts': dict(sorted(counts.items())),
                               'verified_reference_source_keys': sorted(references),
                               'references': [references[k] for k in sorted(references)]}
    cur.execute('SELECT stream, head, head_sha256 FROM workbench.authored_stream ORDER BY stream')
    heads = {name: {'head': head, 'sha256': digest} for name, head, digest in cur.fetchall()}
    return {'topics': result, 'assertion_snapshot_revision': assertion_revision, 'journal_heads': heads,
            'authority_counts': {'assertion_heads': len(assertions), 'review_heads': len(review_heads),
                                 'entity_finding_heads': len(entity_heads)}}
