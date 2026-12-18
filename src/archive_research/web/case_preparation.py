"""Read-only, bounded photograph research. No suggested relationship is adopted."""
import re

from django.db import DatabaseError, transaction

from archive_research.vocabulary import key as normalized
from archive_research.workbench_inputs import _key
from . import archive_neighbors, archive_search as search, caption_review, description_leads
from . import page_readings, vocabulary, workbench_search
from .workbench import _media_url, _url


def _photo_ocr(photo):
    """Use the indexed passage key range, then verify the object and the actual Master."""
    meta = photo['payload']['metadata']
    prefix = _key('tfa', 'passage', meta['record_key'])[:-1]
    digest = (meta.get('master_sha256') or '').removeprefix('sha256:')
    if not digest:
        return []
    return workbench_search._rows('workbench', """
        SELECT record_key AS key, payload::text, left(search_text, 4000) AS text,
               content_sha256 AS revision_hash
        FROM workbench.record WHERE unit='tfa' AND kind='passage'
          AND record_key >= %s AND record_key < %s AND payload->>'object_key'=%s
          AND payload#>>'{source,sha256}'=%s AND payload#>>'{source,path}'=%s
        ORDER BY record_key LIMIT 8
    """, [prefix + ',', prefix + ']', photo['key'], digest, 'units/tfa/' + meta['master_relative_path']])


def _literal(phrase):
    return re.compile(r'(?<!\w)' + re.escape(phrase) + r'(?!\w)', re.I)


def _leaf(hit):
    payload = hit['payload']
    if search.catalogue(hit['unit']) == 'photo' and payload.get('object_key'):
        return payload['object_key']
    if search.catalogue(hit['unit']) == 'issue' and payload.get('page_key'):
        return hit['unit'], payload['page_key']
    return vocabulary._leaf(hit)


def _current(hit, store):
    """Withhold invalidated readings. Use current corrections before quoting or expanding."""
    if not store:
        return hit
    if hit['kind'] in page_readings.KINDS:
        evidence = page_readings.comparison(hit['key'])['evidence']
        state = store.page_reading(evidence)
    elif search.catalogue(hit['unit']) == 'issue' and hit['payload'].get('method') == 'caption':
        passage = workbench_search.get_passage(hit['key'])
        if not passage:
            return None
        state = store.transcription(passage)
    else:
        return hit
    if state.get('stale'):
        return None
    saved = caption_review.current(state)
    if saved:
        return dict(hit, text=saved['text'], correction=saved['revision'], original_text=hit['text'])
    return hit


def _excerpt(text, match):
    start, end = max(0, match.start()-480), match.end()+240
    return ('…' if start else '') + text[start:end] + ('…' if end < len(text) else '')


def _hits(phrase, store, seen):
    query = '"' + phrase + '"'
    # Current, corrected captions may be absent from the imported text index.
    corrected = [search.describe(row) for line in caption_review.enrichment_hits(phrase, store)
                 if (row := search.lookup(line['key']))]
    if store:
        for record in store.iter_page_hits(phrase):
            row = search.lookup(record['evidence']['key'])
            if row:
                corrected.append(search.describe(row))
            if len(corrected) >= 12:
                break
    pattern = _literal(phrase)
    hits = []
    for row in corrected + search.text_hits(query, limit=12):
        if row['kind'].startswith('extract.') and not row.get('path'):
            continue
        leaf = _leaf(row)
        if leaf in seen or not (hit := _current(row, store)):
            continue
        text = ' '.join(hit['text'].split())
        match = pattern.search(text)
        if not match:
            continue
        hit['excerpt'] = _excerpt(text, match)
        hits.append(hit)
        seen.add(leaf)
        if len(hits) == 3:
            break
    return hits


def _phrases(description, readings):
    for lead in (description or {}).get('leads', []):
        if lead['role'] not in ('Fotodatierung laut Text', 'Zeitung erwähnt'):
            yield lead['role'], lead['phrase']
    for reading in readings:
        text = reading['text'][:4000]
        role = 'Korrigierte Lesung' if reading.get('correction') else 'Lesung · ungeprüft'
        for code in description_leads.CODE.finditer(text):
            yield role, code[0]
        if not description:
            for source, word in description_leads.technical(text, vocabulary.terms()):
                yield f'{role} · {source}', word


def _usable(phrase, used):
    return (3 <= len(phrase) <= 150 and '"' not in phrase and '\x00' not in phrase
            and normalized(phrase) not in used)


def _branch(groups, used):
    # Only from displayed text. Never feed follow-up results back into this pass.
    for group in groups:
        for hit in group['hits']:
            for match in description_leads.CODE.finditer(hit['excerpt']):
                if match[0] != hit['title'] and _usable(match[0], used):
                    return match[0], hit
    return None


def _search(phrase, role, seen, store, warnings):
    hits = []
    incomplete = False
    try:
        # Keep a timed-out search from poisoning the other results or the seen set.
        pending = seen.copy()
        with transaction.atomic(using='workbench'):
            hits = _hits(phrase, store, pending)
        seen.update(pending)
    except (DatabaseError, OSError, ValueError, KeyError, TypeError):
        incomplete = True
        warnings.append(f'Suche nach „{phrase}“ unvollständig.')
    return dict(phrase=phrase, role=role, hits=hits, incomplete=incomplete,
                url=_url('archive_research', q=f'"{phrase}"'))


def _visual(source, upload):
    if upload is not None:
        return archive_neighbors.incoming_neighbors(upload['vector']) if upload['vector'] else []
    if not source:
        return []
    rows = archive_neighbors.visual_neighbors(source['key'], limit=6, revision=source['vector_revision'])
    for row in rows:
        crop = row['payload'].get('region_key')
        photo = source['payload'].get('object_key')
        if (search.catalogue(source['unit']) == 'photo' and search.catalogue(row['unit']) == 'issue' and photo and crop
                and source.get('target_revision') and row.get('target_revision')):
            row['compare'] = _url('workbench_compare', photo=photo, crop=crop,
                                  photo_revision=source['target_revision'], crop_revision=row['target_revision'])
    return rows


def prepare(case, item, upload=None, note=''):
    """Yield progress between bounded reads in the caller's read-only snapshot."""
    warnings, groups, used, seen = [], [], set(), set()
    case.update(warnings=warnings, groups=groups, upload=upload, note=note)
    store = caption_review.configured_store()
    source = description = None
    readings = []
    if upload is not None:
        if upload['ocr']:
            readings = [dict(text=upload['ocr'][:4000], payload={'method': 'Tesseract'})]
        if not upload['vector']:
            warnings.append('Bildmerkmale konnten nicht berechnet werden.')
    else:
        row = search.lookup(item)
        if not row:
            raise ValueError('Missing source')
        seen.add(_leaf(row))
        if row['kind'] == 'embedding':
            source = search.describe(row)
            if search.catalogue(row['unit']) == 'photo' and row['payload'].get('object_key'):
                row = search.lookup(row['payload']['object_key'])
                if not row or row['revision_hash'] != source.get('target_revision'):
                    raise ValueError('Stale photograph')
        if search.catalogue(row['unit']) == 'photo' and row['kind'] == 'catalogue.objects':
            meta = row['payload']['metadata']
            if not meta.get('master_relative_path'):
                raise ValueError('Missing Master')
            case.update(meta=meta, image=_media_url('photo', row['key'], row['revision_hash']),
                        compare=_url('workbench_compare', photo=row['key'], photo_revision=row['revision_hash']))
            description = description_leads.panel(row)
            readings = _photo_ocr(row)
            for reading in readings:
                reading['url'] = _url('archive_research', item=reading['key'])
            case['matches'] = search.photo_matches('', '', store, record_key=row['key'])
        elif source:
            readings = [current for hit in search.image_context(source)
                        if hit['kind'] in (*page_readings.KINDS, 'passage', 'extract.catalogue_paths')
                        and (current := _current(hit, store))]
        else:
            raise ValueError('Select a photograph')
        case['record'] = search.describe(row)
        seen.add(_leaf(row))
        if not source:
            source = next(iter(search.related_images(row)), None)
        if source:
            case.setdefault('image', source['image'])
            seen.add(_leaf(source))
        else:
            warnings.append('Keine passenden Bildmerkmale im Index.')
    case.update(description=description, readings=readings)
    yield 'Bildvergleich in allen Sammlungen'
    try:
        with transaction.atomic(using='workbench'):
            case['images'] = [search.describe(hit) for hit in _visual(source, upload)]
    except (DatabaseError, ValueError):
        warnings.append('Bildvergleich unvollständig.')
    leads = list(_phrases(description, readings))
    if note:
        leads.insert(0, ('Eigener Suchbegriff', note))
    known = {normalized(phrase) for _, phrase in leads}
    for role, phrase in leads:
        phrase = ' '.join(phrase.split())
        if not _usable(phrase, used):
            continue
        used.add(normalized(phrase))
        yield 'Archivsuche · ' + phrase
        group = _search(phrase, role, seen, store, warnings)
        group['terms'] = vocabulary.suggestions(phrase, '')
        groups.append(group)
        if len(groups) == 3:
            break
    follow = _branch(groups, used | known)
    if follow:
        code, origin = follow
        yield 'Einmalige Folgesuche · ' + code
        case['follow'] = dict(_search(code, 'Kennung im Texttreffer', seen, store, warnings), origin=origin)
