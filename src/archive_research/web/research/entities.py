"""One-hop research entities projected from existing, source-bound decisions."""
import re

from django.conf import settings
from django.urls import reverse

from ..ui import baseline, incoming
from ..history import caption_review
from . import reproduction
from ..links import _url


def _review(request, config, pair):
    """A positive answer is meaningful only for this exact reproduction question."""
    number = config['review_case']
    case = baseline._case(baseline._assignments(request), number)
    example = case['example']
    evidence = baseline._evidence(case)
    source = pair['ocr']['payload']['source']
    photo = pair['photo']
    views = example['views']
    if not (baseline.comparison_version(case) == config['review_binding']
            and example['source'] == evidence['source'] == source['path']
            and example['sha256'] == source['sha256']
            and len(views) == 2 and views[0]['kind'] == 'source' and views[0]['page'] == source['page']
            and views[1]['kind'] == 'photo' and views[1]['key'] == photo['key']
            and views[1]['sha256'] == pair['meta']['access_sha256'].removeprefix('sha256:')
            and photo['revision_hash'] == config['photo_revision']):
        return None
    store = caption_review.configured_store()
    state = store.baseline(evidence) if store else None
    current = caption_review.current(state)
    if not current or baseline.stale_example(case, current) or current['status'] != 'bearbeitet':
        return None
    choices = dict(baseline.ExampleForm.base_fields['verdict'].choices)
    verdict = current['comparison']['verdict']
    return dict(number=number, url=reverse('workbench_test_decision', args=[number]),
                accepted=verdict == 'yes', verdict=choices[verdict], current=current,
                history=state['history'])


def equipment(request, context):
    pair = context.get('trail') or context.get('related_equipment')
    config = settings.PROJECT.get('reproduction_example', {})
    if not pair or not config.get('entity_key'):
        return None
    review = _review(request, config, pair)
    if not review:
        return None
    # The catalogue identifies a type. The reviewer answered a separate
    # question about the photograph. Never infer one decision from the other.
    other = pair['alternative']
    if not (other and other['unit'] == 'tfa' and other['kind'] == 'catalogue.objects'
            and other['key'] != pair['photo']['key']
            and other.get('revision_hash') == config['alternative_revision']
            and reproduction.mentions(other, pair['term'])):
        other = None
    comparison_key = other['key'] if other else None
    mention = context.get('mention')
    if mention and not (other and mention['key'] == other['key']):
        other = None
    return dict(key=config['entity_key'], kind='equipment_type', label=pair['term'],
                url=pair['term_url'], photo=pair['photo'], figure=pair['figure'], page=pair['ocr'],
                caption=pair['caption'], other=other, review=review, mention=mention, comparison_key=comparison_key,
                documents=pair['documents'])


def _normalize(text):
    text = re.sub(r'str\.(?=\s|\d|$)', 'strasse', ' '.join(text.casefold().split()))
    return re.sub(r'strasse(?=\d)', 'strasse ', text)


def building(query, row):
    """Only the reviewed depiction identifies a house. Street references stay separate."""
    for slug, config in settings.PROJECT.get('image_enquiries', {}).items():
        if not config.get('entity_key'):
            continue
        terms = [config['entity_key'], *config.get('aliases', [])]
        if query:
            if _normalize(query) not in {_normalize(t) for t in terms}:
                continue
        elif not row or row['unit'] not in config.get('context_units', []):
            continue
        report = incoming.bound_report(config)
        references = report['sources']
        if row and row['key'] not in {ref['key'] for ref in references}:
            continue
        review, meta = report['review'], report['metadata']
        if (not {'photo_address', 'object_type', 'note_date_reading'}.issubset(review['confirmed_fields'])
                or review['photo_address'] != meta['photo_address']
                or review['note_date_reading'] != meta['note_date']
                or review['object_date'] != meta['object_date']
                or review['note_date_role'] != meta['note_date_interpretation']):
            raise ValueError('Unconfirmed building')
        records = incoming._records({ref['key']: report['pins'][ref['key']] for ref in references})
        links = [dict(ref, record=records[ref['key']]) for ref in references if ref['key'] in records]
        if row and row['key'] not in records:
            raise ValueError('Changed street reference')
        return dict(key=config['entity_key'], kind='building', label=review['photo_address'],
                    url=_url('incoming', case=slug), origin=report['origin'], review=review,
                    metadata=meta, links=links, stale=len(links) != len(references))
    return None
