"""Review the displayed photo-to-clipping shortlist using the shared review history."""
from contextlib import contextmanager

from archive_research.common import ReviewError
from . import workbench_search as search
from .caption_review import MATCHES
from .case_caption import captions_for_photo, prior_review
from .records import locked_cases
from .workbench_reviews import BULK_DISMISS_LIMIT, ReviewConflict


def shortlist(photo, store):
    hits = search.visual_neighbors(photo['key'])
    case_keys = {item.crop_key for item in captions_for_photo(photo['key'])}
    for hit in hits:
        if store is None or not hit.get('page'):
            continue
        try:
            state = store.match(photo, hit)
        except ReviewError:
            continue
        hit['binding'] = state['binding']
        hit['revision'] = state['revision']
        status = (state['current'] or {}).get('status')
        if state['stale']:
            hit['review_label'] = 'Belegstand geändert'
            continue
        if not status and hit['key'] in case_keys:
            # The older case assertion checks the source, including the printed line.
            prior = prior_review(photo, search.get_crop(hit['key'])) or {}
            reproduction = prior.get('reproduction') or {}
            status = reproduction.get('review')
            hit['case_revision'] = reproduction.get('revision')
            hit['review_label'] = 'Fallbeleg · einzeln prüfen'
        hit['status'] = status
        if status in MATCHES:
            hit['review_label'] = MATCHES[status]
        hit['dismissible'] = state['revision'] == 0 and hit['key'] not in case_keys
    return hits


@contextmanager
def _hold_confirmation(photo, anchor, submitted_case_revision):
    if anchor['revision']:
        yield
        return
    crop = search.get_crop(anchor['key'])
    with locked_cases() as cases:
        prior = prior_review(photo, crop, cases=cases) or {}
        decision = prior.get('reproduction') or {}
        if decision.get('review') != 'accepted' or str(decision['revision']) != submitted_case_revision:
            raise ReviewConflict('The confirmed case reproduction changed.')
        yield


def dismiss_selected(photo, store, data, author):
    hits = shortlist(photo, store)
    anchor = next((hit for hit in hits if hit['key'] == data.get('crop')), None)
    if (not anchor or anchor.get('status') != 'accepted' or anchor.get('binding') != data.get('binding')
            or anchor['revision'] != int(data['revision'])):
        raise ReviewConflict('The confirmed reproduction changed.')
    bindings = data.getlist('target')
    if not 1 <= len(bindings) <= BULK_DISMISS_LIMIT or len(set(bindings)) != len(bindings):
        raise ReviewError('Select at least one distinct suggestion.')
    # An already rejected target can be an exact retry. The store verifies that under its lock.
    allowed = {hit['binding']: hit for hit in hits if hit.get('dismissible')
               or (hit.get('status') == 'rejected' and hit.get('revision') == 1)}
    if any(binding not in allowed for binding in bindings):
        raise ReviewConflict('The selection or its evidence changed.')
    targets = [allowed[binding] for binding in bindings]
    with _hold_confirmation(photo, anchor, data.get('case_revision')):
        store.dismiss_matches(photo, targets, expected_bindings={hit['key']: hit['binding'] for hit in targets},
                              author=author, confirmed=(anchor, anchor['binding'], anchor['revision']))
    return len(targets)
