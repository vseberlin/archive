"""Review the displayed photo-to-clipping shortlist using the shared review history."""
from archive_research.common import ReviewError
from . import workbench_records as search
from ..history.caption_review import MATCHES
from ..research.case_caption import captions_for_photo, prior_review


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
            hit['review_label'] = 'Fallbeleg · einzeln prüfen'
        hit['status'] = status
        if status in MATCHES:
            hit['review_label'] = MATCHES[status]
        hit['open_suggestion'] = state['revision'] == 0 and hit['key'] not in case_keys
    return hits
