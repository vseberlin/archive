"""Presentation of source-bound newspaper lines and the corresponding operator decisions."""
from datetime import datetime
from hashlib import sha256
from urllib.parse import urlencode

from django.conf import settings
from django.http import Http404

from archive_research.contracts import encoded
from archive_research.workbench_inputs import _key
from ..search import workbench_records as search
from ..research.case_caption import newspaper_reading, prior_review
from .authored import review_backend, require_legacy
from .workbench_reviews import ReviewStore, review_root, ReviewError


ROLES = {'caption': 'Bildunterschrift', 'heading': 'Überschrift', 'context': 'Kontext',
         'unrelated': 'Ohne Bezug zum Foto', 'unsure': 'Unklar'}
MATCHES = {'accepted': 'Abdruck bestätigt', 'rejected': 'Kein Abdruck', 'unsure': 'Unklar'}


def configured_store():
    root = review_root(settings.MACHINE)
    return ReviewStore(root, backend=review_backend(), check_legacy=require_legacy) if root else None


def position(crop, line):
    """Use only the strip immediately above or below the image, in the same column."""
    box = crop.get('payload', {}).get('box_pdf_pt_xyxy')
    rect = line.get('payload', {}).get('box_pdf_pt_xyxy')
    if not box or not rect:
        return None
    left, top, right, bottom = rect
    x, y, x2, y2 = box
    height = bottom - top
    overlap = max(0, min(right, x2) - max(left, x))
    if height <= 0 or right <= left or overlap < .68 * (right-left) or not x <= (left+right)/2 <= x2:
        return None
    if 0 <= top-y2 <= height*1.2:
        return (0, top-y2)
    if 0 <= y-bottom <= height*1.2:
        return (1, y-bottom)
    return None


def current(state):
    if not state or state.get('stale'):
        return {}
    return state.get('current') or {}


def pair_state(store, photo, crop):
    if not store or not photo:
        return {}
    try:
        return store.match(photo, crop)
    except ReviewError:
        return {'stale': True}


def line_state(store, crop, line):
    if not store:
        return {}
    try:
        return store.line(crop, line)
    except ReviewError:
        return {'relationship': {'stale': True}}


def _version(state):
    """Bind the saved decision, including a superseded source, without display fields."""
    latest = (state.get('history') or [{}])[-1]
    return [state.get('revision', 0), latest.get('binding'), bool(state.get('stale'))]


def resolve_crop(store, photo, crop):
    """Resolve the exact pair and the independent role and reading of each line."""
    pair = pair_state(store, photo, crop)
    status = current(pair).get('status')
    blocked = bool(pair.get('stale') or status == 'rejected')
    versions, lines = [], []
    for line in crop.get('captions', []):
        state = line_state(store, crop, line)
        relation, reading = state.get('relationship', {}), state.get('transcription', {})
        role = current(relation).get('role')
        relevant = not blocked and not relation.get('stale') and role in (None, 'caption')
        if relation.get('revision') or relation.get('stale') or (
                relevant and (reading.get('revision') or reading.get('stale'))):
            versions.append([line['key'], line['digest'], state.get('binding'), _version(relation),
                             role, _version(reading) if relevant else None])
        if not relevant or reading.get('stale'):
            continue
        text = current(reading).get('text', line.get('text', ''))
        if text:
            lines.append(dict(key=line['key'], text=text, unchecked=role is None))
    binding = [photo and [photo['key'], photo['digest']], crop['key'], pair.get('binding'),
               _version(pair), status, versions]
    # Legacy citations used an empty object for a crop with no decisions.
    # Only retain that revision when no applicable review exists.
    reviewed = versions or pair.get('revision') or pair.get('stale')
    return pair, lines, binding if reviewed else {}


def _unchanged(state, acquired):
    # A reading edited away and back can reproduce the old display string.
    # Require each event to predate the original citation, including carried rows.
    return not state.get('stale') and all(
        datetime.fromisoformat(event['created_at']) < acquired for event in state['history'])


def legacy_status(store, photo, crop, saved, acquired):
    """Prove equivalence for one persisted 4803990 revision. Never accept a client token."""
    if not store or not photo or not crop or not crop.get('page'):
        return 'missing'
    pair = store.match(photo, crop)
    status = current(pair).get('status')
    if status == 'rejected' or not _unchanged(pair, acquired):
        return 'changed'
    if status not in ('accepted', 'unsure'):
        return 'ambiguous'
    candidates = crop['captions']
    payload = crop['payload']
    expected = [_key('wf-sender', 'passage', 'caption', payload['page_key'], caption_id)
                for caption_id in payload.get('caption_candidates', [])]
    if [line['key'] for line in candidates] != expected:
        return 'missing'
    by_key = {line['key']:line for line in candidates}
    order = store.reviewed_lines(crop['key'])
    if len(by_key) != len(candidates) or any(k not in by_key for k in order):
        return 'ambiguous'
    captions = {}
    for line in candidates:
        state = store.line(crop, line)
        role, reading = state['relationship'], state['transcription']
        if not _unchanged(role, acquired):
            return 'changed'
        if current(role).get('role') not in (None, 'caption'):
            continue
        if not _unchanged(reading, acquired):
            return 'changed'
        if current(role).get('role') == 'caption':
            captions[line['key']] = current(reading).get('text', line['text'])
        elif current(reading):
            # The old display did not record corrections to tentative associations.
            return 'ambiguous'

    # Freeze the old serialization here. No live URL reversal, translations,
    # search ordering or display limits participate in this proof.
    keys = [k for k in order if k in captions]
    params = dict(photo=photo['key'], crop=crop['key'])
    if keys:
        params['line'] = keys[0]
    params.update(photo_revision=photo['digest'], crop_revision=crop['digest'])
    label = {'accepted':'Abdruck bestätigt', 'unsure':'Unklar'}[status]
    display = dict(group='Prüfen · '+label, review=label, pairRevision=pair['revision'],
                   reviewed=' · '.join(captions[k] for k in keys),
                   compare='/pruefen/?'+urlencode(params)+('#line-review' if keys else ''))
    raw = [crop['digest'], crop['page']['digest'], *(c['digest'] for c in candidates)]

    def revision(review):
        return sha256((encoded([*raw, review])+'\n').encode()).hexdigest()

    if revision(display) == saved:
        return 'compatible'
    # Overflow and rejection were indistinguishable from no decision.
    return 'ambiguous' if revision({}) == saved else 'changed'


def enrichment_hits(query, store, *, exclude=None):
    hits = []
    for item in store.iter_transcriptions(query) if store and query else ():
        line = search.get_passage(item['passage_key'])
        if line:
            state = store.transcription(line)
            if state['revision'] == item['revision'] and current(state).get('text') == item['text']:
                hit = dict(key=line['key'], page=line['payload']['page_key'], text=item['text'],
                           saved=current(state), digest=line['digest'])
                if exclude and exclude(hit):
                    continue
                hits.append(hit)
                if len(hits) == 10:
                    break
    return hits


def passage_review_links(passage, link):
    """Reopen a positioned search hit in each clipping cited by its extractor."""
    options = passage['payload'].get('metadata', {}).get('photo_options', [])
    links = []
    for block in dict.fromkeys(o.get('photo_block_id') for o in options):
        if not block:
            continue
        key = _key('wf-sender', 'region', 'wf-figure', block)
        crop = search.get_crop(key)
        if crop and any(line['key'] == passage['key'] for line in crop['captions']):
            links.append({'label': block, 'url': link(crop=key, line=passage['key']) + '#line-review'})
    return links


def crop_review(photo, crop, line_key, link, media_url, store):
    prior = prior_review(photo, crop) if photo else None
    match = pair_state(store, photo, crop)
    rows = []
    for line in crop['captions']:
        line = {**line, 'page': crop.get('page')}
        state = line_state(store, crop, line)
        relation = current(state.get('relationship'))
        transcription = current(state.get('transcription'))
        historic = prior and line['key'] == prior['passage_key']
        printed = prior.get('printed', '') if historic else ''
        loc = position(crop, line)
        role = relation.get('role', '')
        label = ROLES.get(role) or ('Bildunterschrift · Fallbeleg' if printed else '')
        if not label and loc:
            label = ('Direkt unter dem Foto', 'Direkt über dem Foto')[loc[0]]
        text = transcription.get('text', printed or line.get('text', ''))
        priority = (0 if role == 'caption' or (printed and not role) else
                    3 if role in ('unrelated', 'unsure') else 1 if loc else 2)
        row = dict(key=line['key'], digest=line.get('digest'), raw=line.get('text', ''), display=text, role=role,
                   label=label or 'Weitere verknüpfte Zeile', loc=loc, state=state,
                   printed=printed, transcription=transcription, relation=relation,
                   visible=priority < 3 and bool(loc or printed or role), priority=priority,
                   url=link(crop=crop['key'], line=line['key'])+'#line-review')
        rows.append(row)
    rows.sort(key=lambda row: (row['priority'], row['loc'] or (2, 0), row['key']))
    visible = [row for row in rows if row['visible']]
    selected = next((r for r in rows if r['key'] == line_key), None) if line_key else next(iter(visible), None)
    if line_key and selected is None:
        raise Http404('Die Textstelle ist diesem Ausschnitt nicht zugeordnet')
    if selected:
        key = selected['key']
        selected.update(image=media_url('line', key, selected['digest']), page_url=link(passage=key, from_crop=crop['key']))
    return dict(review_crop=crop, newspaper_reading=newspaper_reading(crop), review_available=bool(store), prior=prior, match=match,
                match_label=MATCHES.get(current(match).get('status')), statuses=MATCHES.items(),
                line_roles=ROLES.items(), near_lines=visible, other_lines=[r for r in rows if not r['visible']],
                review_line=selected)
