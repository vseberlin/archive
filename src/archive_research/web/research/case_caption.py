"""Reopen bound newspaper captions in the shared comparison."""
from dataclasses import dataclass
from urllib.parse import urlencode

from django.conf import settings
from django.db import DatabaseError
from django.urls import reverse

from archive_research.common import ReviewError
from ..search import workbench_records as search
from ..search.historical import wf_same_source
from .article_reading import article_for_detail
from .case_bindings import box, load_case_binding
from ..history.records import check_binding, checked_cases
from ..history.authored import review_backend, require_legacy
from ..history.workbench_reviews import ReviewStore, review_root


@dataclass(frozen=True)
class Caption:
    case_photo: str
    inventory: str
    photo_key: str
    crop_key: str
    passage_key: str
    printed: str
    case_box: tuple
    pdf_figure: tuple
    pdf_line: tuple
    photo_master: str
    photo_relative: str

    @property
    def case_crop(self):
        return self.case_photo + '-crop'


@dataclass(frozen=True)
class CaptionBinding:
    case: str
    page_master: str
    page_label: str
    page_pdf: dict
    captions: tuple


def _binding():
    data = load_case_binding('caption')
    if data is None:
        return None
    try:
        captions = []
        for item in data['captions']:
            fields = dict(item)
            for name in ('case_box', 'pdf_figure', 'pdf_line'):
                fields[name] = box(fields[name])
            if not all(isinstance(fields[key], str) and fields[key] for key in
                       ('case_photo', 'inventory', 'photo_key', 'crop_key', 'passage_key',
                        'printed', 'photo_master', 'photo_relative')):
                return None
            captions.append(Caption(**fields))
        return CaptionBinding(**{**data, 'captions': tuple(captions)})
    except (KeyError, TypeError, ValueError):
        return None


def captions_for_photo(photo_key):
    binding = _binding()
    return tuple(item for item in binding.captions if item.photo_key == photo_key) if binding else ()


def is_caption_crop(record, view):
    binding = _binding()
    return bool(binding and record.key == binding.case
                and any(item.case_crop == view['key'] for item in binding.captions))


def _case_evidence(binding, record, caption):
    views = {view['key']: view for view in record.payload['views']}
    crop, photo = views.get(caption.case_crop, {}), views.get(caption.case_photo, {})
    if (crop.get('source', {}).get('path') != binding.page_master or not crop.get('preview_crop')
            or crop.get('printed_page_label') != binding.page_label
            or tuple(crop.get('region_xywh', ())) != caption.case_box
            or photo.get('source', {}).get('path') != caption.photo_master):
        return None

    def finding(key):
        assertion = next((a for a in record.payload['assertions'] if a['key'] == key), None)
        if (assertion and assertion.get('reviewer') and assertion['subject'] == caption.inventory
                and {crop['key'], photo['key']} <= set(assertion['citation_keys'])):
            return assertion
        return None

    reproduction = finding(caption.case_photo + '-reproduction')
    return {
        'printed': caption.printed, 'passage_key': caption.passage_key,
        'reproduction': reproduction, 'attribution': finding(caption.case_photo + '-name'),
        'url': reverse('case', args=[record.key]) + '?' + urlencode({'assertion': caption.case_photo + '-reproduction'}),
    }


def _matching_photo(caption, photo):
    if not photo or photo['key'] != caption.photo_key:
        return False
    metadata = photo['payload']['metadata']
    return (metadata.get('inventory') == caption.inventory
            and metadata.get('master_relative_path') == caption.photo_relative)


def _printed_line(binding, caption, crop):
    if not crop or crop['key'] != caption.crop_key:
        return None
    page = crop.get('page')
    if (not page or not wf_same_source(page['payload']['source'], binding.page_pdf)
            or not wf_same_source(crop['payload']['source'], binding.page_pdf)
            or tuple(crop['payload']['box_pdf_pt_xyxy']) != caption.pdf_figure):
        return None
    line = next((row for row in crop['captions'] if row['key'] == caption.passage_key), None)
    if (not line or not wf_same_source(line['payload']['source'], binding.page_pdf)
            or tuple(line['payload']['box_pdf_pt_xyxy']) != caption.pdf_line):
        return None
    return line


def newspaper_reading(crop, cache=None):
    """The source crop identifies the article independently of the comparison photograph."""
    if not crop or (binding := _binding()) is None:
        return None
    caption = next((item for item in binding.captions if item.crop_key == crop['key']), None)
    return _newspaper_reading(binding, caption, crop, {} if cache is None else cache) if caption else None


def _newspaper_reading(binding, caption, crop, cache):
    if not _printed_line(binding, caption, crop):
        return None
    try:
        article = article_for_detail(crop['page']['payload'], caption.case_box, caption.pdf_line,
                                     settings.MACHINE['workbench']['research_root'], cache)
    except (OSError, ValueError, IndexError, KeyError, TypeError):
        article = None
    return {'printed': caption.printed, 'article': article}


def prior_review(photo, crop, *, cases=None):
    """Return the retained case evidence for the same photo and PDF regions."""
    if not photo or not crop or (binding := _binding()) is None:
        return None
    caption = next((item for item in binding.captions if item.photo_key == photo['key']
                    and item.crop_key == crop['key']), None)
    if caption is None:
        return None
    try:
        cases = checked_cases() if cases is None else cases
        record = next((case for case in cases if case.key == binding.case), None)
        evidence = _case_evidence(binding, record, caption) if record else None
        if evidence is None:
            return None
        views = {view['key']: view for view in record.payload['views']}
        case_crop = views[caption.case_crop]
        if _matching_photo(caption, photo) and _printed_line(binding, caption, crop):
            check_binding(case_crop['source'])
            check_binding(views[caption.case_photo]['source'])
            return evidence
    except (ReviewError, DatabaseError, OSError, KeyError, TypeError):
        return None
    return None


def _edit_url(photo, crop, line):
    return reverse('workbench_compare') + '?' + urlencode({
        'photo': photo['key'], 'crop': crop['key'], 'line': line['key'],
    }) + '#line-review'


def _saved_lines(binding, store, photo, crop, caption_line):
    for line in crop['captions']:
        if line['key'] == caption_line['key'] or not wf_same_source(line['payload']['source'], binding.page_pdf):
            continue
        try:
            state = store.line(crop, line)
        except ReviewError:
            continue
        relationship = state['relationship']['current']
        if relationship and relationship['role'] in ('caption', 'heading', 'context'):
            yield {'role': relationship['role'], 'raw': line['text'],
                   'correction': state['transcription']['current'], 'edit_url': _edit_url(photo, crop, line)}


def case_readings(record, views):
    binding = _binding()
    if not binding or record.key != binding.case:
        return
    active_views = {view['key']: view for view in views}
    store = None
    page_words = {}
    for caption in binding.captions:
        view = active_views.get(caption.case_crop)
        evidence = _case_evidence(binding, record, caption)
        if not view or not view['available'] or evidence is None:
            continue
        view['caption_reading'] = evidence
        if 'workbench' not in settings.DATABASES:
            continue
        try:
            crop = search.get_crop(caption.crop_key)
            evidence.update(_newspaper_reading(binding, caption, crop, page_words) or {})
            photo = search.get_photo(caption.photo_key)
            line = _printed_line(binding, caption, crop) if _matching_photo(caption, photo) else None
            if line is None:
                continue
            evidence.update(raw=line['text'], edit_url=_edit_url(photo, crop, line))
            root = review_root(settings.MACHINE)
            if root is not None:
                if store is None:
                    store = ReviewStore(root, backend=review_backend(), check_legacy=require_legacy)
                state = store.line(crop, line)
                evidence.update(correction=state['transcription']['current'],
                                relationship=state['relationship']['current'],
                                related_lines=list(_saved_lines(binding, store, photo, crop, line)))
        except (ReviewError, DatabaseError, OSError, KeyError, TypeError):
            evidence['workbench_unavailable'] = True
