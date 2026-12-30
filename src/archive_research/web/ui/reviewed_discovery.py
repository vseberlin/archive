"""Read the pinned, human-reviewed WF-Sender discovery sample."""
import json
from math import isfinite

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db import DatabaseError
from django.http import Http404, HttpResponse
from django.shortcuts import render
from django.views.decorators.http import require_GET

from . import incoming
from ..research import wf_directory
from ..search import workbench_records as search
from ..search.historical import wf_same_source
from ..access import operator
from ..links import _media_url, _url
from .workbench import shell_context


OUTCOMES = {
    'offers': 'Gesucht · Hinweise bewertet',
    'no_hits': 'Gesucht · keine Hinweise zur Bewertung',
    'no_question': 'Keine formulierte Suchfrage · nicht gesucht',
    'no_pair': 'Zuordnung offen · nicht gesucht',
}
RATINGS = {
    'N': 'Neue Tatsache', 'K': 'Bestätigung', 'C': 'Ergänzender Kontext',
    'D': 'Schwach oder wiederholt', 'U': 'Ohne Bezug', 'I': 'Belege reichen nicht aus',
}
STAGES = {'direct': 'Direkte Suche', 'follow': 'Anschlusssuche'}
BOX_FIELDS = ('left', 'top', 'width', 'height')


def _check(condition):
    if not condition:
        raise ValueError('Reviewed evidence binding failed')


def _box(rect):
    _check(isinstance(rect, list) and len(rect) == 4 and
           all(type(v) in (float, int) and isfinite(v) for v in rect))
    x, y, w, h = rect
    _check(x >= 0 and y >= 0 and w > 0 and h > 0 and x + w <= 1.000001 and y + h <= 1.000001)
    return dict(zip(BOX_FIELDS, (100 * value for value in rect)))


def _overlap(rect, current):
    """The review accepted figure geometry at more than 94% IoU."""
    _check(current is not None)
    x, y, w, h = rect
    a, b, c, d = (current[field] / 100 for field in BOX_FIELDS)
    intersection = max(0, min(x + w, a + c) - max(x, a)) * max(0, min(y + h, b + d) - max(y, b))
    return intersection / (w * h + c * d - intersection)


def _page_bound(page, key, source, leaf, layout):
    _check(page and page['key'] == key and page['digest'])
    payload = page['payload']
    _check(key == search._key('wf-sender', 'page', payload['page_key']) and
           payload['source']['sha256'] == source and payload['source']['page'] == leaf and
           payload['result']['sha256'] == layout)


def load_report():
    config = settings.PROJECT.get('reviewed_discovery')
    if not config:
        raise Http404()
    try:
        report = json.loads(incoming._bound(config['report'], config['report_sha256']))
        cases = report['cases']
        _check(isinstance(cases, list) and cases and len({c['case'] for c in cases}) == len(cases))
        for case in cases:
            _check(case['outcome'] in OUTCOMES and isinstance(case['case'], str) and
                   isinstance(case['offers'], list) and bool(case['offers']) == (case['outcome'] == 'offers'))
        return report
    except (OSError, ValueError, TypeError, KeyError) as error:
        raise Http404() from error


def _case_context(case):
    page_key = search._key('wf-sender', 'page', case['page'])
    page = search.get_page(page_key)
    _page_bound(page, page_key, case['source'], case['leaf'], case['layout'])
    scan = _media_url('leaf', page_key, page['digest'])
    candidates = []
    selected = None
    keys = set()
    for candidate in case['candidates']:
        key = candidate['key']
        crop = search.get_crop(key)
        box = _box(candidate['box'])
        _check(crop and crop['key'] == key and crop['digest'] == candidate['digest'] and
               key not in keys and crop['page'] and crop['page']['digest'] == page['digest'] and
               crop['page']['key'] == page_key and wf_same_source(crop['payload']['source'], page['payload']['source']) and
               _overlap(candidate['box'], crop['box_percent']) > .94)
        keys.add(key)
        item = dict(box=box, url=_url('workbench_compare', crop=key, crop_revision=crop['digest']),
                    selected=key == case['crop'])
        candidates.append(item)
        if item['selected']:
            selected = item
    _check(candidates and (case['crop'] is None or selected is not None))
    _check(case['outcome'] != 'no_pair' or (selected is None and case['region'] is None))
    _check(case['region'] is None or selected is not None)
    region = _box(case['region']) if case['region'] is not None else None
    offers = []
    for offer in case['offers']:
        passage = search.get_passage(offer['key'])
        _check(passage and passage['key'] == offer['key'] and passage['page'])
        target = passage['page']
        _page_bound(target, target['key'], offer['source'], offer['leaf'], offer['revision'])
        _check(wf_same_source(passage['payload']['source'], target['payload']['source']) and
               passage['payload']['page_key'] == target['payload']['page_key'] and
               type(offer['block']) is int and offer['block'] >= 0 and offer['text'])
        offers.append({**offer, 'page': target['payload']['page_key'], 'box': _box(offer['box']),
                       'scan': _media_url('leaf', target['key'], target['digest']),
                       'url': _url('workbench_compare', passage=passage['key']),
                       'judgment': RATINGS[offer['rating']], 'stage_label': STAGES[offer['stage']]})
    return {**case, 'status': OUTCOMES[case['outcome']], 'candidates': candidates,
            'region': region, 'scan': scan, 'offers': offers,
            'page_url': _url('workbench_compare', page=page_key),
            'queries': [{'text': query, 'url': _url('archive_research', q=query)} for query in case['probes']]}


def _directory(case):
    if not settings.PROJECT.get('wf_directory'):
        return
    try:
        snapshot = wf_directory.snapshot()
        if not snapshot:
            return
        directory = wf_directory.Directory(*snapshot)
        # A group caption can name several people. Keep the original question
        # in focus and require the name in the actual marked text.
        subject = case['subject'].split(' · ')[0]
        if not subject or wf_directory.surname(subject) not in directory.names:
            return
        query = subject if wf_directory.name_query(subject) else wf_directory.tokens(subject)[-1]
        if case['crop']:
            directory.attach(case, case['caption'], query=query, source=case['page'])
        for offer in case['offers']:
            directory.attach(offer, offer['text'], query=query, source=offer['page'])
    except (DatabaseError, Http404, KeyError, OSError, TypeError, ValueError):
        case.pop('directory', None)
        for offer in case['offers']:
            offer.pop('directory', None)
        case['directory_unavailable'] = True


@login_required
@require_GET
def reviewed(request):
    operator(request)
    shell = shell_context(request)
    if not shell['workbench_enabled']:
        raise Http404()
    report = load_report()
    cases = report['cases']
    first = next((row for row in cases if row['offers']), cases[0])
    number = request.GET.get('case', first['case'])
    selected = next((case for case in cases if case['case'] == number), None)
    if selected is None:
        raise Http404()
    try:
        case = _case_context(selected)
    except DatabaseError:
        return HttpResponse('Der Bestandsindex ist zurzeit nicht verfügbar.', status=503)
    except (OSError, ValueError, KeyError, TypeError, ZeroDivisionError):
        return HttpResponse('Die geprüften Belege sind nicht mehr eindeutig gebunden.', status=409)
    _directory(case)
    groups = [{'label': label, 'cases': [row for row in cases if row['outcome'] == outcome]}
              for outcome, label in OUTCOMES.items()]
    return render(request, 'research_web/reviewed_discovery.html',
                  {**shell, 'case': case, 'groups': groups, 'count': len(cases)})
