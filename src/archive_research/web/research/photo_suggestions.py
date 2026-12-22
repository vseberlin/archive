"""Read-only, bounded photograph research. No suggested relationship is adopted."""
import re
from threading import Lock

from django.db import DatabaseError, transaction

from archive_research.vocabulary import key as normalized
from ..search import archive_neighbors, visual_search, archive_search as search
from ..history import caption_review
from . import description_leads
from . import lead_rules, page_readings, photo_ranking
from ..search import text_evidence, vocabulary, workbench_records
from ..links import _media_url, _url


BUSY = Lock()


def _photo_ocr(photo):
    """Use the indexed passage key range, then verify the object and the actual Master."""
    return workbench_records.photo_ocr_batch([photo]).get(photo['key'], [])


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
        passage = workbench_records.get_passage(hit['key'])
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


PURPOSES = {
    'compare': 'Vergleichsfotos und Serie',
    'use': 'Verwendung und Veröffentlichungen',
    'people': 'Personen und Abteilungen',
}
_NOUN = {'Motiv vor Kennung', 'Technikthesaurus', 'ISS', 'Motiv'}


def _roles(group):
    return {name for rule in lead_rules.RULES if rule['group']==group
            for name in rule.get('labels',[]) + rule.get('roles',[])}


_PERSON = _roles('Personen') | {'Abgebildet'}
_DEPARTMENT = _roles('Abteilung')


def _identity(phrase):
    return normalized(phrase.replace(' ', '') if text_evidence.full_code(phrase) else phrase)


def _forms(phrase, role):
    """Return the index expression, strict verification pattern and correction lookups."""
    code = text_evidence.full_code(phrase)
    generated = role != 'Eigener Suchbegriff'
    if generated and code and (role.startswith(('Kennung','Lesung','Korrigierte')) or role in _DEPARTMENT):
        forms = list(dict.fromkeys([phrase, *text_evidence.code_forms(code)]))
        query = '"' + phrase + '"'
        if not text_evidence.code_queries(query):
            query = ' OR '.join(f'"{term}"' for term in forms)
        return query, re.compile(text_evidence.code_pattern(code), re.I), forms
    if generated and role in (_NOUN | {'Textanfang'}) and phrase.isalpha() and 8 <= len(phrase) <= 40:
        return phrase, re.compile(r'(?<!\w)' + re.escape(phrase) + r'[^\W\d_]*(?!\w)',re.I), [phrase]
    return '"' + phrase + '"', _literal(phrase), [phrase]


def _focused_query(anchor, query):
    return ' OR '.join(f'"{anchor}" {term}' for term in query.split(' OR '))


def _focused_match(text, pattern, anchor):
    """Keep the original wording near the new code, including on repeated pages."""
    code = text_evidence.full_code(anchor)
    original = re.compile(text_evidence.code_pattern(code), re.I) if code else _literal(anchor)
    for candidate in pattern.finditer(text):
        left, right = max(0, candidate.start()-140), candidate.end()+140
        for clue in original.finditer(text, left, min(len(text), right+1)):
            if clue.end() > right:
                continue
            if clue.end() <= candidate.start():
                gap = text[clue.end():candidate.start()]
            elif candidate.end() <= clue.start():
                gap = text[candidate.end():clue.start()]
            else:
                continue
            if not re.search(r'[.!?]\s', gap):
                return candidate


def _hits(phrase, store, seen, role='', seed=None, *, anchor='', exclude=None, eligible=None):
    query, pattern, forms = _forms(phrase, role)
    if anchor:
        query = _focused_query(anchor, query)
    checked = {}

    def match_text(text):
        if anchor:
            return _focused_match(text, pattern, anchor)
        return (_literal(phrase).search(text) if query == phrase else None) or pattern.search(text)

    def candidate(row):
        if _leaf(row) in seen or (exclude and exclude(row)):
            return None
        key = row['key']
        if key not in checked:
            hit = _current(row, store)
            if hit and hit.get('correction') and not match_text(' '.join(hit['text'].split())):
                hit = None
            checked[key] = hit if hit and (not eligible or eligible(hit)) else None
        current = checked[key]
        if current and current.get('correction'):
            return dict(row, text=current['text'], correction=current['correction'], original_text=row['text'])
        return row if current else None

    corrected = {}

    def corrected_candidate(key):
        if key in corrected:
            return True
        if (row := search.lookup(key)) and candidate(row):
            corrected[key] = search.describe(row)
            return True
        return False

    options = {'exclude': lambda row: not candidate(row)} if exclude or eligible else {}
    if store:
        for form in forms:
            # Count current, eligible corrected readings against the existing lookup budget.
            correction_options = {'exclude': lambda line: not corrected_candidate(line['key'])} if options else {}
            lines = caption_review.enrichment_hits(form, store, **correction_options)
            keys = [line['key'] for line in lines if corrected_candidate(line['key'])]
            for record in store.iter_page_hits(form):
                key = record['evidence']['key']
                if corrected_candidate(key):
                    keys.append(key)
                if len(keys) >= 12:
                    break
    hits = {}
    for row in [*corrected.values(), *search.text_hits(query, limit=40, **options)]:
        if row['kind'].startswith('extract.') and not row.get('path'):
            continue
        leaf = _leaf(row)
        if not (hit := candidate(row)):
            continue
        text = ' '.join(hit['text'].split())
        match = match_text(text)
        if not match:
            continue
        # Show the spelling on the current page, never a reconstructed citation.
        spelling = match[0]
        if 'profile' in hit:
            hit = search.describe(dict(hit),spelling)
        hit['excerpt'] = _excerpt(text, match)
        hit['matched'] = spelling
        offset = min(match.start(),480) + int(match.start()>480)
        hit['before'] = hit['excerpt'][:offset]
        hit['after'] = hit['excerpt'][offset + len(spelling):]
        hit['photo'] = search.catalogue(hit['unit']) == 'photo'
        reasons = []
        score = (0,False)
        if seed and hit['photo'] and hit['kind']=='catalogue.objects':
            score, reasons = photo_ranking.compare(seed,photo_ranking.subject(hit['payload']['metadata']))
        elif seed:
            context = photo_ranking.context(seed,hit['excerpt'],phrase)
            if context:
                reasons.append('Kontext · ' + ', '.join(context[:2]))
                score = (min(3,len(context))*.1,False)
        if normalized(spelling) != normalized(phrase):
            reasons.append(('Wortanfang' if len(forms)==1 else 'Schreibweise')+' · '+spelling)
        if anchor:
            reasons.insert(0, 'Ausgangsspur und Kennung gemeinsam · '+anchor+' · '+spelling)
        hit.update(rank=score, reasons=reasons)
        if leaf not in hits or score > hits[leaf]['rank']:
            hits[leaf] = hit
    return sorted(hits.values(),key=lambda h:h['rank'],reverse=True)


def _phrases(description, readings):
    panel = description or {}
    for lead in panel.get('candidates', panel.get('leads', [])):
        if (lead['role'] not in ('Fotodatierung laut Text', 'Zeitung erwähnt')
                and lead.get('asserted',True) and not lead.get('uncertain')):
            yield lead['role'], lead['phrase']
    for reading in readings:
        text = reading['text'][:4000]
        role = 'Korrigierte Lesung' if reading.get('correction') else 'Lesung · ungeprüft'
        for code in description_leads.CODE.finditer(text):
            if _eligible_code(code):
                yield role, code[0]
        if not description:
            for source, word in description_leads.technical(text, vocabulary.terms()):
                yield f'{role} · {source}', word


def _usable(phrase, used):
    return (3 <= len(phrase) <= 150 and '"' not in phrase and '\x00' not in phrase
            and _identity(phrase) not in used)


def _priority(role, phrase, purpose):
    if role in ('Eigener Suchbegriff','Seitenverweis'):
        return -1
    if role in _PERSON:
        category = 'person'
    elif role in _DEPARTMENT:
        category = 'department'
    elif role in _NOUN or (role=='Textanfang' and phrase.isalpha() and len(phrase)>=8):
        category = 'noun'
    elif role in ('Berichtstitel','Kennung im Bericht','Tätigkeit','Findbuch'):
        category = 'process'
    elif role.startswith('Kennung'):
        category = 'code'
    elif role == 'Textanfang' and len(phrase.split()) > 3:
        category = 'long'
    else:
        category = 'other'
    return lead_rules.PREPARATION[purpose].index(category)


def _select(leads, purpose):
    # Cover different questions before spending the budget on a second term of one kind.
    queues = {}
    for role, raw in leads:
        phrase = ' '.join(raw.split())
        if _usable(phrase,set()) or (role=='Eigener Suchbegriff' and 0<len(phrase)<3):
            queues.setdefault(_priority(role,phrase,purpose),[]).append((role,phrase))
    for queue in queues.values():
        nouns = {normalized(v) for role,v in queue if role=='Motiv vor Kennung'}
        queue.sort(key=lambda pair: (pair[0]=='Fotobestellung' and purpose=='people',
                                     pair[0]=='Kennung im Beschreibungstext' and not pair[1].isupper(),
                                     pair[0]=='Motiv vor Kennung' and pair[1].endswith('s')
                                     and normalized(pair[1][:-1]) in nouns))
    used = set()
    for index in range(max(map(len,queues.values()),default=0)):
        for priority in sorted(queues):
            if index < len(queues[priority]):
                role, phrase = queues[priority][index]
                if role=='Eigener Suchbegriff' or _usable(phrase,used):
                    used.add(_identity(phrase))
                    yield role,phrase
                    if len(used)==3:
                        return


def _eligible_code(match):
    return ((not description_leads.NOISE_CODE.match(match[0]) or description_leads.REPORT_CODE.fullmatch(match[0]))
            and not description_leads.CODE_CONTEXT.search(match.string[max(0,match.start()-45):match.start()])
            and not description_leads.UNCERTAIN.search(match.string[max(0,match.start()-24):match.start()]))


def _branch(groups, used):
    candidates = []
    for group in groups:
        for hit in group['hits']:
            if hit.get('photo') and not hit.get('reasons'):
                continue
            excerpt = hit['excerpt']
            for match in description_leads.CODE.finditer(excerpt):
                # Prevent a stray code elsewhere on a newspaper page from steering the case.
                if hit.get('matched'):
                    start = len(hit['before'])
                    left, right = sorted((start,match.start()))
                    if right-left > 140 or re.search(r'[.!?]\s',excerpt[left:right]):
                        continue
                if match[0] != hit['title'] and _usable(match[0], used) and _eligible_code(match):
                    candidates.append((match[0],hit))
    if candidates:
        return max(candidates,key=lambda pair: (pair[1].get('rank',(0,False)),len(pair[0].replace(' ',''))))


def _search(phrase, role, seen, store, warnings, seed=None, *, anchor='', exclude=None, eligible=None):
    hits = []
    incomplete = False
    try:
        with transaction.atomic(using='workbench'):
            hits = _hits(phrase, store, seen, role, seed, anchor=anchor, exclude=exclude, eligible=eligible)
    except (DatabaseError, OSError, ValueError, KeyError, TypeError):
        incomplete = True
        warnings.append(f'Suche nach „{phrase}“ unvollständig.')
    query = _forms(phrase,role)[0]
    if anchor:
        query = _focused_query(anchor, query)
    return dict(phrase=phrase, role=role, hits=hits, incomplete=incomplete,
                url=_url('archive_research', q=query), anchor=anchor)


def _choose(groups, seen, purpose):
    support = {}
    for group in groups:
        for hit in group['hits']:
            support.setdefault(_leaf(hit),[]).append(group['phrase'])
    for group in groups:
        available = [h for h in group['hits'] if _leaf(h) not in seen]
        photos = [h for h in available if h['photo']]
        documents = [h for h in available if not h['photo']]
        if purpose=='use' or group['role'] in _NOUN:
            first, second = documents,photos
        else:
            first, second = photos,documents
        group['hits'] = (first+second)[:10 if group['role']=='Seitenverweis' else 3]
        for hit in group['hits']:
            leaf = _leaf(hit)
            seen.add(leaf)
            hit['also'] = [term for term in support[leaf] if term != group['phrase']]


def _visual_candidates(source, filtered):
    # The normal indexed shortlist often suffices. If exclusions consume it,
    # extend the same pinned vector query and recheck any newly encountered views.
    limit = 20 if filtered else 6
    _, rows, _, _ = visual_search.for_record(source['key'], vector_revision=source['vector_revision'], limit=limit)
    seen = set()
    while True:
        for row in rows:
            if row['key'] not in seen:
                seen.add(row['key'])
                yield row
        if not filtered or len(rows) < limit:
            return
        limit *= 2
        rows = archive_neighbors.visual_neighbors(source['key'], revision=source['vector_revision'], limit=limit)


def _visual(source, upload, *, exclude=None, eligible=None):
    if upload is not None:
        rows = archive_neighbors.incoming_neighbors(upload['vector']) if upload['vector'] else []
    elif not source:
        return []
    else:
        rows = _visual_candidates(source, bool(exclude or eligible))
    selected = []
    for row in rows:
        if exclude and exclude(row):
            continue
        if exclude and search.catalogue(row['unit']) == 'photo' and row['payload'].get('object_key'):
            # A different access derivative may have its own source digest despite an identical Master.
            target = search.lookup(row['payload']['object_key'])
            if not target or target['revision_hash'] != row.get('target_revision') or exclude(target):
                continue
        if eligible and not eligible(search.describe(dict(row)), visual=True):
            continue
        crop = row['payload'].get('region_key')
        photo = source['payload'].get('object_key') if source else None
        if (source and search.catalogue(source['unit']) == 'photo' and search.catalogue(row['unit']) == 'issue' and photo and crop
                and source.get('target_revision') and row.get('target_revision')):
            row['compare'] = _url('workbench_compare', photo=photo, crop=crop,
                                  photo_revision=source['target_revision'], crop_revision=row['target_revision'])
        selected.append(row)
        if len(selected) == 6:
            break
    return selected


def prepare(case, item, upload=None, note='', purpose='compare'):
    """Yield progress between bounded reads in the caller's read-only snapshot."""
    warnings, groups, seen = [], [], set()
    case.update(warnings=warnings, groups=groups, upload=upload, note=note)
    store = caption_review.configured_store()
    source = description = exclude = None
    eligible = case.get('eligible')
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
            exclude = search._photo_filter(row['key'], seed=row)
            description = description_leads.panel(row)
            readings = _photo_ocr(row)
            for reading in readings:
                reading['url'] = _url('archive_research', item=reading['key'])
            case['matches'] = search.photo_matches('', '', store, record_key=row['key'])
        elif source:
            readings = [current for hit in search.image_context(source)
                        if hit['kind'] in (*page_readings.KINDS, 'passage', 'extract.catalogue_record')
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
            case['images'] = [search.describe(hit) for hit in _visual(source, upload, exclude=exclude, eligible=eligible)]
    except (DatabaseError, ValueError):
        warnings.append('Bildvergleich unvollständig.')
    leads = list(_phrases(description, readings))
    if description and description.get('page'):
        leads.insert(0, ('Seitenverweis', description['page']['phrase']))
    if note:
        leads.insert(0, ('Eigener Suchbegriff', note))
    known = {_identity(phrase) for _, phrase in leads}
    seed = photo_ranking.subject(case['meta']) if case.get('meta') else None
    for role, phrase in _select(leads,purpose):
        yield 'Archivsuche · ' + phrase
        group = _search(phrase, role, seen, store, warnings, seed, exclude=exclude, eligible=eligible)
        if role == 'Seitenverweis':
            group['hits'] = [h for h in group['hits'] if h['photo'] and h['kind']=='catalogue.objects'
                             and _literal(phrase).search(' '.join((h['payload']['metadata'].get('description') or '').split()))]
        group['terms'] = vocabulary.suggestions(phrase, '')
        groups.append(group)
    _choose(groups, seen, purpose)
    follow = _branch(groups, known)
    if follow:
        code, origin = follow
        anchor = origin['matched']
        if len(anchor) + len(code) + 5 > 160 or '"' in anchor:
            return
        yield 'Einmalige Folgesuche · ' + anchor + ' + ' + code
        case['follow'] = dict(_search(code, 'Kennung im Texttreffer', seen, store, warnings, seed,
                                      anchor=anchor, exclude=exclude, eligible=eligible), origin=origin)
        _choose([case['follow']], seen, purpose)
