"""Small, read-only joins across the imported collections and current review history."""
from itertools import chain
import json
from pathlib import PurePosixPath
import re

from django.urls import reverse

from archive_research.extract_import import UNIT_FOLDERS
from archive_research.workbench_inputs import _key
from . import baseline, caption_review, workbench_search as search
from .archive_neighbors import get_vector
from .inventory import photo_number
from . import page_readings
from .vector_bindings import vector_is_current, vector_target_join
from .workbench import _media_url, _url

LABELS = {'catalogue.objects': 'Katalog', 'extract.catalogue_paths': 'Findmittel',
          'extract.draft_transcript': 'Handschrift · Entwurf', 'extract.ocr': 'OCR',
          'extract.prior_ocr': 'Frühere OCR', 'extract.paddle': 'PaddleOCR',
          'extract.figure': 'Abbildung', 'extract.caption_candidate': 'Mögliche Bildunterschrift',
          'passage': 'Textstelle', 'embedding': 'Bild', 'extract.faces': 'Gesichtsanalyse',
          'extract.face-regions': 'Gesichtsregionen'}
FIELDS = 'unit, kind, record_key AS key, search_text AS text, payload::text'
IMAGE_FIELDS = FIELDS + ', content_sha256 AS vector_revision, target_revision'


def coverage():
    records = search._rows('workbench', """
        SELECT unit, source_counts::text AS payload FROM workbench.unit_import ORDER BY unit
    """, [])
    for row in records:
        counts = row['payload']
        row.update(views=counts.get('embedding', 0), passages=counts.get('passage', 0),
                   ocr=sum(counts.get('extract.' + name, 0) for name in ('ocr', 'prior_ocr', 'paddle')),
                   drafts=counts.get('extract.draft_transcript', 0),
                   faces=counts.get('extract.faces', 0) + counts.get('extract.face-regions', 0),
                   catalogue=counts.get('catalogue.objects', 0), paths=counts.get('extract.catalogue_paths', 0))
    return records


def lookup(key):
    parts = key.split(':', 2)
    if len(parts) != 3 or parts[0] not in UNIT_FOLDERS:
        return None
    if parts[1] == 'embedding':
        return get_vector(key)
    if parts[1] not in ('catalogue.objects', 'passage') and not parts[1].startswith('extract.'):
        return None
    rows = search._rows('workbench', f"""
        SELECT {FIELDS}, content_sha256 AS revision_hash FROM workbench.record WHERE (unit,kind,record_key)=(%s,%s,%s)
    """, [*parts[:2], key])
    return rows[0] if rows else None


def _ranked_text_rows(term, unit, limit):
    return search._rows('workbench', """
        WITH term AS (SELECT websearch_to_tsquery('german', %s) AS q),
        ranked AS (
            SELECT unit, kind, record_key, ts_rank_cd(to_tsvector('german',search_text),q,32) AS score
            FROM workbench.record, term
            WHERE (starts_with(kind,'extract.') OR kind IN ('passage','catalogue.objects'))
              AND (%s='' OR unit=%s) AND search_text <> '' AND querytree(q) <> 'T'
              AND to_tsvector('german',search_text) @@ q
        ), chosen AS (
            SELECT *, row_number() OVER (PARTITION BY unit ORDER BY score DESC,record_key) AS n
            FROM ranked
        )
        SELECT r.unit, r.kind, r.record_key AS key, left(r.search_text, 12000) AS text, r.payload::text
        FROM (SELECT * FROM chosen ORDER BY n, score DESC, unit, record_key LIMIT %s) AS hit
        CROSS JOIN LATERAL (
          SELECT * FROM workbench.record WHERE (unit,kind,record_key)=(hit.unit,hit.kind,hit.record_key) LIMIT 1
        ) AS r ORDER BY hit.n, hit.score DESC, r.unit, r.record_key
    """, [term, unit, unit, limit])


def can_search_part(query):
    return 4 <= len(query) <= 40 and query.isalpha()


def _compound_rows(query, unit, limit):
    if not can_search_part(query):
        return
    # The catalogue title has a trigram index for matching within a word.
    yield from search._rows('workbench', f"""
        SELECT {FIELDS} FROM workbench.record
        WHERE kind='catalogue.objects' AND (%s='' OR unit=%s)
          AND payload->'metadata'->>'title' ILIKE %s
        ORDER BY unit, record_key LIMIT %s
    """, [unit, unit, f'%{query}%', limit])


def text_hits(query, unit='', limit=40, *, word_part=False):
    """Rank across units. Keep repeated representations from crowding out other collections."""
    if limit <= 0:
        return []
    number = photo_number(query)
    term = f'"TFA-{number}" OR "{number}"' if number else query
    identifier = bool(re.fullmatch(r'[\w.-]+[-:]\d[\w.-]*', query))
    if identifier and not number:
        term = '"' + query + '"'
    if word_part:
        # Only the title has a trigram index. Search OCR literally on explicit
        # request, within the research view's existing statement timeout.
        if not can_search_part(query):
            return []
        rows = search._rows('workbench', f"""
            SELECT {FIELDS} FROM workbench.record
            WHERE (starts_with(kind,'extract.') OR kind IN ('passage','catalogue.objects'))
              AND (%s='' OR unit=%s) AND search_text ILIKE %s
            ORDER BY unit,kind,record_key LIMIT %s
        """, [unit, unit, f'%{query}%', limit * 2])
    else:
        rows = _ranked_text_rows(term, unit, limit * 2)
    if identifier or number:
        inventory = 'TFA-' + number if number else query
        exact = search._rows('workbench', f"""
            SELECT found.* FROM unnest(%s::text[]) AS u(slug)
            CROSS JOIN LATERAL (
                SELECT {FIELDS} FROM workbench.record
                WHERE unit=u.slug AND kind='extract.catalogue_paths' AND
                      (lower(payload->'content'->>'inventory')=lower(%s)
                       OR lower(payload->'content'->>'record_key')=lower(%s))
                ORDER BY CASE WHEN payload->'content'->>'role'='preservation_master' THEN 0 ELSE 1 END,
                         record_key LIMIT 12
            ) AS found
            UNION ALL
            SELECT {FIELDS} FROM workbench.record
            WHERE unit IN ('tfa','wf-sender') AND (%s='' OR unit=%s) AND kind='catalogue.objects'
              AND (lower(payload->'metadata'->>'inventory')=lower(%s)
                   OR lower(payload->'metadata'->>'record_key')=lower(%s))
        """, [[unit] if unit else sorted(UNIT_FOLDERS), inventory, query, unit, unit, inventory, query])
        rows = exact + rows
    seen, hits = set(), []
    for row in chain(rows, () if word_part else _compound_rows(query, unit, limit * 2)):
        identity = row['key']
        if row['kind'] == 'extract.paddle':
            # Model messages remain available in the raw extract and at review.
            parts = row['payload']['content']['record'].get('candidates', [])
            selected = [part['text'] for part in parts if part.get('text') and not page_readings.anomaly(part['text'])]
            cleaned = '\n'.join(selected)
            if not cleaned.strip() or (query.casefold() in row['text'].casefold()
                                       and query.casefold() not in cleaned.casefold()):
                continue
            row['text'] = cleaned
        if row['kind'] == 'extract.catalogue_paths':
            c = row['payload']['content']
            identity = (row['unit'], c.get('record_key') or c.get('inventory') or identity, row['text'])
        if identity not in seen:
            hits.append(describe(row, query))
            seen.add(identity)
            if len(hits) == limit:
                break
    return hits


def source_of(row):
    p = row['payload']
    if row['kind'] == 'extract.catalogue_paths':
        c = p['content']
        return {'path': c.get('source_path'), 'sha256': c.get('sha256')}
    return p.get('source') or {}


def describe(row, query=''):
    p, unit, kind, key = row['payload'], row['unit'], row['kind'], row['key']
    src = source_of(row)
    meta = p.get('metadata') or {}
    if kind == 'extract.catalogue_paths':
        meta = p['content']
    title = meta.get('inventory') or p.get('record_key') or p.get('page_key')
    name = PurePosixPath(src.get('path') or '').name
    text = row['text'] or ''
    index = text.lower().find(query.lower()) if query else 0
    start = max(index - 90, 0)
    row.update(label=LABELS.get(kind, kind.removeprefix('extract.')), title=title or name or unit,
               path=src.get('path'), page=src.get('page'), filename=name,
               snippet=('…' if start else '') + text[start:start + 310] + ('…' if len(text) > start + 310 else ''),
               url=_url('archive_research', item=key))
    if kind in ('extract.faces', 'extract.face-regions'):
        views = (p.get('content') or {}).get('record', {}).get('views', [])
        row['snippet'] = ('Gesichtsregionen vorgeschlagen. Identität offen.' if any(
            v.get('boxes_xywh_score') for v in views) else 'Analyse vorhanden. Keine gesicherte Identität.')
    if kind == 'catalogue.objects':
        row['original'] = _url('workbench_catalogue', unit=unit,
                               **{'record' if unit == 'tfa' else 'issue': key})
    elif kind == 'passage' and unit == 'wf-sender':
        row['original'] = _url('workbench_compare', passage=key)
    elif kind == 'embedding':
        row.update(thumb=_media_url('archive-thumb', key, row.get('vector_revision')),
                   image=_media_url('archive-image', key, row.get('vector_revision')),
                   similar=_url('archive_research', bild=key))
        if unit == 'tfa' and p.get('object_key'):
            row['original'] = _url('workbench_catalogue', unit=unit, record=p['object_key'])
        elif unit == 'wf-sender' and p.get('region_key'):
            row['original'] = _url('workbench_compare', crop=p['region_key'], crop_revision=row.get('target_revision'))
    else:
        row['original'] = _url('workbench_extracts', unit=unit, key=key)
        if kind in page_readings.KINDS:
            row['reading'] = page_readings.reading_url(key)
    return row


def gallery(unit, after=''):
    rows = search._rows('workbench', f"""
        SELECT {IMAGE_FIELDS} FROM workbench.record {vector_target_join()}
        WHERE unit=%s AND kind='embedding' AND {vector_is_current()}
        AND embedding IS NOT NULL AND record_key>%s AND payload->>'method'='dinov3'
        AND payload->>'compatibility'='compatible' ORDER BY record_key LIMIT 13
    """, [unit, after])
    return [describe(r) for r in rows[:12]], rows[11]['key'] if len(rows) > 12 else ''


def related_images(row):
    unit, p = row['unit'], row['payload']
    if unit == 'tfa' and (row['kind'] == 'catalogue.objects' or p.get('object_key')):
        keys = [row['key'] if row['kind'] == 'catalogue.objects' else p['object_key']]
    elif unit == 'wf-sender' and p.get('page_key'):
        keys = [crop['key'] for crop in search.page_crops(_key(unit, 'page', p['page_key']))]
    else:
        source = source_of(row)
        if not source.get('sha256'):
            return []
        rows = search._rows('workbench', f"""
            SELECT {IMAGE_FIELDS} FROM workbench.record {vector_target_join()}
            WHERE unit=%s AND kind='embedding' AND {vector_is_current()}
              AND embedding IS NOT NULL AND payload->>'compatibility'='compatible'
              AND payload->>'projection'='dinov3-batch'
              AND ((payload->'source'->>'sha256'=%s AND payload->'source'->>'path'=%s
                    AND (%s='' OR payload->'source'->>'page'=%s))
                   OR (payload->'input'->>'sha256'=%s AND payload->'input'->>'path'=%s))
            ORDER BY record_key LIMIT 12
        """, [unit, source['sha256'], source['path'], str(source.get('page') or ''),
              str(source.get('page') or ''), source['sha256'], source['path']])
        return [describe(r) for r in rows]
    if not keys:
        return []
    rows = search._rows('workbench', f"""
        SELECT {IMAGE_FIELDS} FROM workbench.record {vector_target_join()}
        WHERE unit=%s AND kind='embedding' AND {vector_is_current()}
          AND embedding IS NOT NULL AND payload->>'compatibility'='compatible'
          AND record_key=ANY(%s) ORDER BY record_key LIMIT 12
    """, [unit, [_key(unit, 'embedding', 'dinov3-batch', k) for k in keys]])
    if unit == 'tfa' and not rows:
        rows = search._rows('workbench', f"""
            SELECT {IMAGE_FIELDS} FROM workbench.record {vector_target_join()}
            WHERE unit='tfa' AND kind='embedding' AND {vector_is_current()}
            AND embedding IS NOT NULL AND payload->>'compatibility'='compatible'
            AND payload->>'object_key'=%s AND payload->>'image_role'='photo'
            ORDER BY (payload->>'method'='dinov3') DESC, record_key LIMIT 1
        """, keys[:1])
    return [describe(r) for r in rows]


def _revision(saved):
    return {field: saved[field] for field in ('author', 'revision', 'binding', 'created_at')}


def _caption_evidence(store, photo, crop, key):
    """The caption belongs to this clipping. Its reading belongs to the passage."""
    passage = search.get_passage(key)
    if not passage or not passage.get('page'):
        return None
    state = store.line(crop, passage)
    relation = caption_review.current(state['relationship'])
    if relation.get('role') != 'caption' or state['transcription']['stale']:
        return None
    saved = caption_review.current(state['transcription'])
    revision = '&revision=' + passage['digest']
    return dict(key=key, text=saved.get('text', passage['text']), original=passage['text'],
                relationship=_revision(relation), transcription=_revision(saved) if saved else None,
                comparison=_url('workbench_compare', photo=photo['key'], crop=crop['key'], line=key,
                                photo_revision=photo.get('digest'), crop_revision=crop.get('digest')) + '#line-review',
                detail=_media_url('line', key) + revision, scan=_media_url('passage-page', key) + revision)


def _inventory_photos(term, number):
    # The normalized number also matches grouped digits in older catalogue rows.
    space = '[ \u00a0]?'
    pattern = (f'^(tfa[- ]?)?{number[:2]}{space}{number[2:4]}{space}{number[4:]}$'
               if number else None)
    rows = search._rows('workbench', f"""
        SELECT record_key AS key, payload::text, content_sha256 AS digest
        FROM workbench.record WHERE {search.PHOTO_FILTER}
          AND (lower(payload->'metadata'->>'inventory')=ANY(%s)
               OR lower(payload->'metadata'->>'inventory') ~ %s)
    """, [[term, 'tfa-' + term], pattern])
    return {row['key']: row for row in rows}


def photo_matches(query, unit, store, *, record_key=''):
    """Reuse only current Prüfen judgments, retaining a distinct result for each pair."""
    if not store or unit not in ('', 'tfa', 'wf-sender') or not (query.strip() or record_key):
        return []
    term = query.strip().casefold()
    number = photo_number(term)
    inventory_query = number or re.fullmatch(r'(?:tfa[- ]?[0-9]+|[0-9]{6,})(?:-[0-9]+)*', term)
    inventory_photos = None
    hits = []
    for candidate, captions in store.reviewed_pairs():
        photo_key, crop_key = candidate['keys']
        endpoint = record_key in (photo_key, crop_key)
        note_hit = bool(term and term in candidate.get('reason', '').casefold())
        caption_hit = record_key in captions or (term and any(term in text.casefold() for text in captions.values()))
        if inventory_query and inventory_photos is None:
            inventory_photos = _inventory_photos(term, number)
        photo = (inventory_photos or {}).get(photo_key)
        by_number = photo is not None
        if not (by_number or endpoint or note_hit or caption_hit):
            continue
        if not by_number:
            photo = search.get_photo(photo_key)
        if not photo or photo['key'] != photo_key:
            continue
        inventory = photo['payload']['metadata'].get('inventory') or ''
        crop = search.get_crop(crop_key)
        if not crop or crop['key'] != crop_key or not crop.get('page'):
            continue
        try:
            current = caption_review.current(store.match(photo, crop))
        except baseline.ReviewError:
            continue
        if not current or current != candidate:
            continue
        lines = []
        for key in captions:
            try:
                line = _caption_evidence(store, photo, crop, key)
            except baseline.ReviewError:
                continue
            if line and (endpoint or note_hit or by_number or key == record_key
                         or (term and term in line['text'].casefold())):
                lines.append(line)
        if not (lines or by_number or note_hit or endpoint):
            continue
        source = crop['payload']['source']
        pair = _url('workbench_compare', photo=photo_key, crop=crop_key,
                    photo_revision=photo.get('digest'), crop_revision=crop.get('digest'))
        revision = '&revision=' + photo['digest']
        status = current['status']
        hits.append(dict(**_revision(current), inventory=inventory, status=status,
                         label=caption_review.MATCHES[status], open=status == 'unsure',
                         note=current.get('reason', ''), lines=lines,
                         citation=f"{crop['payload']['page_key']} · PDF-Blatt {source['page']}",
                         url=pair + '#match-review', comparison=lines[0]['comparison'] if lines else pair,
                         photo=_media_url('photo', photo_key) + revision,
                         thumb=_media_url('photo-thumb', photo_key) + revision,
                         crop=_media_url('crop', crop_key) + '&revision=' + crop['digest']))
        if len(hits) == 20:
            break
    return hits


def _caption_hits(query, cases, store):
    # A transcription can remain valid after the photograph or its review changes.
    hits = {}
    for item in caption_review.enrichment_hits(query, store):
        saved = item['saved']
        line = saved['evidence']['line']
        source = line['source']
        key = item['key']
        hits[key] = dict(**_revision(saved), title=item['page'], text=item['text'], original=line['raw_ocr'],
                         citation=f"{PurePosixPath(source['path']).name} · PDF-Blatt {source['page']}",
                         url=_url('workbench_compare', passage=key),
                         scan=_media_url('passage-page', key) + '&revision=' + item['digest'],
                         detail=_media_url('line', key) + '&revision=' + item['digest'])
    for case in cases:
        if not case.get('caption'):
            continue
        key = case['caption']['passage_key']
        evidence = baseline._evidence(case)
        review = caption_review.current(store.baseline(evidence))
        if not review.get('caption') or review['status'] == 'zurückgestellt':
            continue
        initial = dict(review)
        try:
            comparison = baseline._comparison(case, evidence, store, initial)
        except baseline.ReviewError:
            continue
        if comparison['stale'] or comparison['updated']:
            continue
        note = initial['finding'].strip()
        if not any(query.casefold() in text.casefold() for text in (note, initial['reading'])):
            continue
        passage = search.get_passage(key)
        if not passage or not passage.get('page'):
            continue
        saved = comparison['saved']
        if (caption_review.current(store.transcription(passage)) != saved
                or passage['payload'] != comparison['line']['payload']
                or passage['text'] != comparison['line']['text']):
            continue
        role = review['caption']['role']
        hits[key] = dict(**_revision(saved or review), title=f"Testfall {case['id']} · {case['locator']}",
                         text=initial['reading'], original=passage['text'], note=note,
                         citation=review['citation'] or case['locator'], relationship=caption_review.ROLES[role],
                         open=review['status'] != 'bearbeitet' or role == 'unsure',
                         review=_revision(review), comparison=comparison['link'],
                         scan=_media_url('passage-page', key) + '&revision=' + passage['digest'],
                         detail=_media_url('line', key) + '&revision=' + passage['digest'],
                         url=reverse('workbench_test_decision', args=[case['id']]))
    return list(hits.values())


def readings(request, query, unit, *, store=None):
    if store is None:
        store = caption_review.configured_store()
    if not store:
        return []
    hits = []
    cases = baseline._assignments(request)
    for saved in store.iter_page_hits(query, unit):
        key = saved['evidence']['key']
        try:
            page = page_readings.comparison(key)
        except (ValueError, KeyError, TypeError):
            continue
        evidence = page['evidence']
        if caption_review.current(store.page_reading(evidence)) == saved:
            leaf = evidence['source'].get('page')
            citation = page['filename'] + (f' · Blatt {leaf}' if leaf else '')
            digest = evidence['inputs'][0]['digest']
            hits.append(dict(**_revision(saved), title=page['filename'] + ' · Seitenlesung',
                             text=saved['text'], original=evidence['original'], citation=citation,
                             scan=_media_url('reading-page', key) + '&revision=' + digest,
                             url=page_readings.reading_url(key)))
            if len(hits) == 20:
                break
    if unit in ('', 'wf-sender'):
        hits.extend(_caption_hits(query, cases, store))
    for case in cases:
        if not case.get('example'):
            continue
        evidence = baseline._evidence(case)
        if unit and not evidence['source'].startswith(f'units/{UNIT_FOLDERS[unit]}/'):
            continue
        current = caption_review.current(store.baseline(evidence))
        if not current or baseline.stale_example(case, current) or current['status'] == 'zurückgestellt':
            continue
        comparison = current['comparison']
        reading = comparison['reading']
        note = current['finding'].partition('\n')[2].strip()
        match = reading.strip() != comparison['original'].strip() and query.casefold() in reading.casefold()
        if not match and query.casefold() not in note.casefold():
            continue
        try:
            views = baseline.comparison_views(case, evidence, verify_source=True)
        except (OSError, ValueError, KeyError, IndexError, baseline.Http404):
            continue
        verdict = dict(baseline.ExampleForm.base_fields['verdict'].choices)[comparison['verdict']]
        hits.append(dict(**_revision(current), verdict=verdict, origin=comparison['origin'],
                         title=f"Testfall {case['id']} · {case['title']}", text=reading,
                         original=comparison['original'], note=note, citation=current['citation'] or case['locator'],
                         open=current['status'] != 'bearbeitet' or comparison['verdict'] == 'unsure',
                         scan=views[0]['url'], url=reverse('workbench_test_decision', args=[case['id']])))
    return hits


def image_context(row):
    """Follow a single image back to evidence on the same source, preserving the page."""
    p, unit = row['payload'], row['unit']
    if unit == 'tfa' and p.get('object_key'):
        photo = lookup(p['object_key'])
        return [describe(photo)] if photo else []
    if unit == 'wf-sender' and p.get('region_key'):
        crop = search.get_crop(p['region_key'])
        return [describe(dict(line, unit=unit, kind='passage')) for line in (crop or {}).get('captions', [])]
    src, view = source_of(row), p.get('input') or {}
    if not src.get('sha256') or not src.get('path') or unit in ('wf-sender', 'tfa'):
        return []
    if unit == 'trafo' and p.get('view_key', '').startswith('trafo:extract.region:'):
        # The TRAFO producer pairs a vision packet with a page packet. Use its
        # key to avoid decompressing every page's OCR. Verify the source too.
        packet, region = json.loads(p['view_key'].split(':', 2)[2])
        match = re.fullmatch(r'g-(p[0-9]+)-[0-9]+', region)
        if match and packet.endswith('-vision.zip'):
            key = _key(unit, 'extract.ocr', packet.removesuffix('-vision.zip') + '-pages.zip', match[1])
            ocr = lookup(key)
            if ocr and all(source_of(ocr).get(k) == src.get(k) for k in ('path', 'sha256', 'page')):
                return [describe(ocr)]
    kinds = ['extract.' + name for name in ('ocr', 'prior_ocr', 'draft_transcript', 'paddle',
             'native_text', 'faces', 'face-regions', 'catalogue_paths', 'caption_candidate')]
    rows = search._rows('workbench', f"""
        SELECT {FIELDS} FROM workbench.record
        WHERE unit=%s AND kind=ANY(%s) AND (
            (kind='extract.catalogue_paths' AND payload->'content'->>'source_path'=%s
               AND payload->'content'->>'sha256'=%s)
            OR (payload->'source'->>'path'=%s AND payload->'source'->>'sha256'=%s
                AND coalesce(payload->'source'->>'page','')=%s)
            OR (payload->'source'->>'path'=%s AND payload->'source'->>'sha256'=%s
                AND %s='holdings'))
        ORDER BY kind, record_key LIMIT 12
    """, [unit, kinds, src['path'], src['sha256'], src['path'], src['sha256'],
          str(src.get('page') or ''), view.get('path'), view.get('sha256'), view.get('root')])
    return [describe(r) for r in rows]
