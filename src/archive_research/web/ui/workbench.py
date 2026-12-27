"""One authenticated archive workspace for catalogue, comparison and research cases."""

import json
import os
import re
from hashlib import sha256
from pathlib import Path

from django.contrib import messages
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db import DatabaseError, connections, transaction
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.urls import path
from django.views.decorators.http import require_GET, require_POST

from ..history import authored
from ..search import text_evidence, visual_review
from ..research import reproduction_evidence
from ..search import workbench_records as search
from ..access import operator
from ..links import _url, _media_url
from ..history import caption_review as reviews
from ..history.workbench_reviews import ReviewConflict, ReviewError


def shell_context(request):
    from ..history.study_findings import STUDY

    enabled = 'workbench' in settings.DATABASES and settings.PROJECT.get('mode') == 'local_review'
    return {'workbench_enabled': enabled,
            'location_enabled': enabled and bool(os.environ.get('ARCHIVE_LOCATION_REVIEW')),
            'reviewed_enabled': enabled and bool(settings.PROJECT.get('reviewed_discovery')),
            'active_study': STUDY if enabled else {},
            'reproduction_enabled': enabled and bool(settings.PROJECT.get('reproduction_panel')),
            'incoming_title': enabled and settings.PROJECT.get('incoming_image', {}).get('title'),
            'incoming_cases': settings.PROJECT.get('image_enquiries', {}) if enabled else {}}


def workbench_routes(case_list):
    from . import workbench_catalogue as catalogue
    from .baseline import current_tests, decision
    from .extract_detail import workbench_extracts
    from .archive_view import research, reproductions
    from .reviewed_discovery import reviewed
    from .reproduction_view import search as reproduction_search
    from .reading_review import reading_review
    from .incoming import incoming, incoming_sheet
    from .intake import intake
    from .study_view import study
    from ..history.study_findings import STUDY
    from ..history.entity_findings import save_finding

    def start(request):
        if not shell_context(request)['workbench_enabled']:
            return case_list(request)
        return catalogue.workbench_home(request)

    def cases(request):
        if shell_context(request)['workbench_enabled']:
            return current_tests(request)
        return case_list(request)

    routes = [
        path('', start, name='index'),
        path('start/', start, name='workbench_home'),
        path('recherche/', research, name='archive_research'),
        path('recherche/ortsvergleich/', location_review, name='location_review'),
        path('recherche/suchhinweise/', reviewed, name='reviewed_discovery'),
        path(f"recherche/{STUDY['slug']}/", study, name='study'),
        path('recherche/foto/', study, {'photo_only': True}, name='photo_study'),
        path('recherche/vorbereiten/', intake, name='intake'),
        path('recherche/abdrucke/', reproductions, name='reproduction_panel'),
        path('recherche/abdrucke/suche/', reproduction_search, name='reproduction_search'),
        path('recherche/befund/', save_finding, name='save_entity_finding'),
        path('recherche/bild/', incoming, name='incoming'),
        path('recherche/bild/vorlage/', incoming_sheet, name='incoming_sheet'),
        path('recherche/lesungen/', reading_review, name='workbench_reading'),
        path('pruefen/', compare, name='workbench_compare'),
        path('pruefen/speichern/', save_review, name='workbench_save'),
        path('bestand/extrakte/', workbench_extracts, name='workbench_extracts'),
        path('bestand/', catalogue.workbench_catalogue, name='workbench_catalogue'),
        path('cases/', cases, name='workbench_cases'),
        path('cases/tests/<int:number>/', decision, name='workbench_test_decision'),
        path('cases/tests/<int:number>/quelle/', current_tests, name='workbench_test_source'),
        path('beleg/<slug:kind>/', media, name='workbench_media'),
    ]
    if len({str(route.pattern) for route in routes}) != len(routes):
        raise ValueError('Study route conflicts with an existing view')
    return routes


@login_required
@require_GET
def location_review(request):
    operator(request)
    if not shell_context(request)['location_enabled']:
        raise Http404()
    try:
        path = Path(os.environ['ARCHIVE_LOCATION_REVIEW'])
        if not path.is_absolute() or path.is_symlink() or not path.is_file():
            raise Http404()
        raw = path.read_bytes()
        groups = json.loads(raw)
        if not isinstance(groups, dict) or not groups:
            raise Http404()
        for group, images in groups.items():
            if not re.fullmatch(r'G[0-9]+', group) or not isinstance(images, dict) or len(images) < 2:
                raise Http404()
            for letter, image in images.items():
                if not re.fullmatch('[A-Z]', letter) or not isinstance(image, str) or not re.fullmatch(
                        r'/9j/[A-Za-z0-9+/]+=*', image):
                    raise Http404()
    except (OSError, ValueError) as error:
        raise Http404() from error
    return render(request, 'research_web/location_review.html', {
        'groups': groups, 'sheet_digest': sha256(raw).hexdigest(),
    })


def archive_query(request):
    """Carry only supported search options from bookmarked entry points."""
    return redirect(_url('archive_research', **{
        k: request.GET.get(k, '').strip() for k in ('q', 'unit', 'scope', 'wortteil', 'page')
    }))


METHODS = {'caption': 'Bildunterschrift · Textvorschlag', 'ocr': 'OCR der Zeitungsseite',
           'native-pdf-text': 'Text der PDF-Seite', 'pdf-native-text': 'Text der PDF-Seite'}


def draft_problem(request, back, *, status=409):
    """Keep submitted text available even if the form evidence cannot be reloaded."""
    message = ('Die Belege haben sich geändert. Bitte den aktuellen Stand prüfen.' if status == 409 else
               'Speicherstand unklar. Bitte vor einem erneuten Versuch den aktuellen Stand prüfen.')
    fields = ('finding', 'reading', 'citation', 'text', 'reason')
    draft = '\n\n'.join(request.POST[name] for name in fields if request.POST.get(name))
    return render(request, 'research_web/workbench_save_problem.html',
                  {'problem': message, 'draft': draft, 'back': back}, status=status)


def _comparison(request):
    get = request.GET
    for field in ('photo', 'crop', 'passage', 'page', 'from_crop', 'line'):
        value = get.get(field, '')
        if len(value) > 1024 or '\x00' in value:
            raise Http404('Ungültiger Belegschlüssel')
    text_query = get.get('text', '').replace('\x00', '').strip()[:250]
    photo_key = get.get('photo', '')
    photo = search.get_photo(photo_key) if photo_key else None
    if photo_key and (not photo or not photo['payload']['metadata'].get('master_relative_path')):
        raise Http404('Fotografie nicht gefunden')

    def link(**selection):
        return _url('workbench_compare', photo=photo_key, text=text_query,
                    photo_revision=photo.get('digest') if photo else None, **selection)

    store = reviews.configured_store()
    visual = visual_review.shortlist(photo, store) if photo else []
    active_hits = [hit for hit in visual if hit.get('status') != 'rejected']
    from ..search.archive_search import text_hits
    passages = text_hits(text_query, 'wf-sender', limit=10, passages_only=True) if text_query else []
    enriched = reviews.enrichment_hits(text_query, store)
    for hit in enriched:
        hit['url'] = link(passage=hit['key'])
    crop_key, passage_key, page_key = (get.get(k, '') for k in ('crop', 'passage', 'page'))
    if sum(bool(key) for key in (crop_key, passage_key, page_key)) > 1:
        raise Http404('Bitte einen Beleg auswählen')
    if not any((crop_key, passage_key, page_key)):
        if enriched:
            passage_key = enriched[0]['key']
        elif text_query and passages:
            passage_key = passages[0]['key']
        elif active_hits:
            crop_key = active_hits[0]['key']

    crop = search.get_crop(crop_key) if crop_key else None
    passage = search.get_passage(passage_key) if passage_key else None
    page = search.get_page(page_key) if page_key else None
    if (crop_key and not crop) or (passage_key and not passage) or (page_key and not page):
        raise Http404('Beleg nicht gefunden')
    selected = crop or passage
    if selected:
        page = selected.get('page')
    origin_key = get.get('from_crop', '')
    origin = None
    if origin_key:
        origin = search.get_crop(origin_key) if passage else None
        if not origin or not any(c['key'] == passage_key for c in origin['captions']):
            raise Http404('Die Textstelle ist diesem Ausschnitt nicht zugeordnet')
    for name, row in (('photo', photo), ('crop', crop or origin)):
        expected = get.get(name + '_revision')
        if expected and (not row or expected != row.get('digest')):
            raise ReviewConflict('The selected evidence changed')
    selected_hit = None
    for rank, hit in enumerate(visual, 1):
        if hit.get('photo_revision') and hit['photo_revision'] != photo.get('digest'):
            raise ReviewConflict('Photo changed while ranking')
        if hit['key'] == (origin_key or crop_key) and hit.get('crop_revision') and (
                hit['crop_revision'] != (crop or origin).get('digest')):
            raise ReviewConflict('Clipping changed while ranking')
        hit.update(rank=rank, url=link(crop=hit['key'], crop_revision=hit.get('crop_revision')),
                   similarity=1 - hit['distance'])
        if hit['key'] == (origin_key or crop_key):
            selected_hit = hit
    for hit in passages:
        ranges = text_evidence.spans(hit['text'],text_query)
        start = max(0,ranges[0][0]-32) if ranges else 0
        hit['excerpt'] = ('…' if start else '') + hit['text'][start:start+105]
        hit.update(url=link(passage=hit['key']),
                   origin=METHODS.get(hit['payload']['method'], hit['payload']['method']))

    crops = search.page_crops(page_key) if page_key else []
    for item in crops:
        item['url'] = link(crop=item['key'])
    review_crop = crop or origin
    line_key = get.get('line') or (passage_key if origin else '')
    if line_key and (not review_crop or (origin and line_key != passage_key)):
        raise Http404('Für diese Textzeile fehlt der passende Ausschnitt')
    review = reviews.crop_review(photo, review_crop, line_key, link, _media_url, store) if review_crop else {}
    mode = get.get('view', '')
    show_crop = bool(crop and mode != 'page')
    open_hits, visible_hits = [], []
    can_hide = any(hit.get('status') == 'accepted' for hit in active_hits)
    for hit in active_hits:
        if can_hide and hit.get('open_suggestion') and hit is not selected_hit:
            open_hits.append(hit)
        else:
            visible_hits.append(hit)
    context = {
        'photo': photo, 'visual': visual, 'active_hits': visible_hits, 'open_hits': open_hits,
        'rejected_hits': [hit for hit in visual if hit.get('status') == 'rejected'],
        'text_query': text_query, 'passages': passages,
        'selected_hit': selected_hit, 'crop': crop, 'passage': passage, 'page': page,
        'box': selected.get('box_percent') if selected else None, 'enriched': enriched, **review,
        'page_crops': crops, 'show_crop': show_crop,
        'empty': not any((photo, selected, page, text_query)),
        'origin_url': link(crop=origin_key) if origin_key else '',
        'text_origin': METHODS.get(passage['payload']['method'], passage['payload']['method']) if passage else '',
    }
    subject = review_crop or passage
    if passage and page and text_query and not review_crop:
        marks, note = text_evidence.page_marks(passage,text_query)
        context['marks'] = [[value*100 for value in box] for box in marks]
        context['mark_note'] = note
        words = passage['text']
        parts, pos = [], 0
        for start,end in text_evidence.spans(words,text_query):
            parts.extend([(False,words[pos:start]),(True,words[start:end])])
            pos = end
        context['parts'] = parts + [(False,words[pos:])]
    if text_query or (subject and subject.get('page')):
        from ..search.archive_search import photo_matches
        context['reviewed_photos'] = photo_matches(text_query, '', store,
                                                   record_key='' if text_query else subject['key'])
    if passage and not review_crop and passage['payload'].get('method') == 'caption' and passage.get('page'):
        context['passage_links'] = reviews.passage_review_links(passage, link)
        if store:
            context['human_reading'] = reviews.current(store.transcription(passage)).get('text', '')
    if photo:
        context.update(photo_image=_media_url('photo', photo_key, photo.get('digest')),
                       photo_original=_media_url('photo-original', photo_key, photo.get('digest')))
        if review_crop and settings.PROJECT.get('reproduction_panel'):
            context['pair_evidence'] = reproduction_evidence.evidence(
                reproduction_evidence.saved_pairs(), photo_key, review_crop['key'],
                photo['payload']['metadata'].get('master_sha256'),
                review_crop['payload'].get('crop', {}).get('member_sha256'))
    if crop:
        context.update(crop_image=_media_url('crop', crop_key, crop.get('digest')), crop_url=link(crop=crop_key),
                       full_page_url=link(crop=crop_key, view='page'))
    if page:
        key = page['key']
        context.update(page_image=_media_url('leaf', key, page.get('digest')),
                       page_original=_media_url('leaf-original', key, page.get('digest')) + '#page=' + str(page['payload']['source']['page']))
        if passage or review.get('review_line'):
            from ..research import wf_directory
            wf_directory.enrich(context, comparison=True)
        if selected:
            from ..research import research_links
            research_links.attach(context, research_links.reviewed_cases(), selected['key'],
                                  selected.get('text', ''))
    return context


@login_required
@require_GET
def compare(request):
    operator(request)
    if not shell_context(request)['workbench_enabled']:
        raise Http404()
    if not request.GET:
        return redirect('intake')
    try:
        context = _comparison(request)
    except ReviewConflict:
        return HttpResponse('Der Beleg hat sich geändert. Bitte die Suche erneut öffnen.', status=409)
    except DatabaseError:
        return render(request, 'research_web/workbench_compare.html', {'offline': True}, status=503)
    except (ReviewError, OSError):
        return HttpResponse('Der Prüfspeicher ist nicht lesbar.', status=503)
    return render(request, 'research_web/workbench_compare.html', context)


@login_required
@require_POST
def save_review(request):
    operator(request)
    if not shell_context(request)['workbench_enabled']:
        raise Http404()
    data = request.POST
    action = data.get('action')
    photo_key, crop_key, line_key = (data.get(k, '') for k in ('photo', 'crop', 'line'))
    if any(len(k) > 1024 or '\x00' in k for k in (photo_key, crop_key, line_key)):
        raise Http404()
    anchor = '#line-review' if action == 'line' else '#match-review'
    back = _url('workbench_compare', photo=photo_key, crop=crop_key, line=line_key,
                text=data.get('text_query', '')[:250]) + anchor
    def problem(message, status):
        return render(request, 'research_web/workbench_save_problem.html',
                      {'problem': message, 'draft': data.get('reading') or data.get('reason'), 'back': back},
                      status=status)
    if action == 'dismiss':
        return problem('Bitte den aktuellen Vergleich öffnen. Dort lassen sich offene Vorschläge ausblenden.', 409)
    try:
        store = reviews.configured_store()
        if not store:
            return problem('Kein Prüfspeicher eingerichtet.', 503)
        if action == 'line' and not data.get('reading', '').strip():
            return problem('Bitte die gedruckte Zeile eintragen oder die bestehende Lesung übernehmen.', 400)
        with authored.stable_projection(store):
            notice = _save_selection(store, request, photo_key, crop_key, line_key)
    except ReviewConflict:
        return problem('Der Beleg oder seine Prüfung hat sich geändert. Bitte den aktuellen Stand öffnen.', 409)
    except (ReviewError, ValueError, KeyError):
        return problem('Die Auswahl konnte nicht gespeichert werden. Bitte die Eingaben prüfen.', 400)
    except (DatabaseError, OSError):
        return problem('Speicherstand unklar. Bitte prüfen Sie den aktuellen Stand vor einem erneuten Versuch.', 503)
    messages.success(request, notice)
    return redirect(back)


def _save_selection(store, request, photo_key, crop_key, line_key):
    data = request.POST
    action = data.get('action')
    photo = search.get_photo(photo_key) if photo_key else None
    crop = search.get_crop(crop_key)
    if not crop or not crop.get('page') or (photo_key and not photo):
        raise ReviewConflict('Source changed')
    author = request.user.get_username()
    if action == 'match' and photo and not line_key:
        store.save_match(photo, crop, binding=data.get('binding'), revision=int(data['revision']),
                         status=data.get('status'), reason=data.get('reason', ''), author=author)
    elif action == 'line':
        passage = next((c for c in crop['captions'] if c['key'] == line_key), None)
        if not passage:
            raise ReviewConflict('Caption changed')
        reading = data.get('reading', '')
        passage = {**passage, 'page': crop['page']}
        store.save_line(crop, passage, binding=data.get('binding'),
                        relationship_revision=int(data['relationship_revision']),
                        transcription_revision=int(data['transcription_revision']), role=data.get('role'),
                        text=reading, author=author)
    else:
        raise ReviewError('Unknown action')
    return 'Prüfung gespeichert.'


@login_required
@require_GET
def media(request, kind):
    operator(request)
    if not shell_context(request)['workbench_enabled']:
        raise Http404()
    try:
        key = request.GET.get('key', '')
        if not key or len(key) > 1024 or '\x00' in key:
            raise Http404('Ungültiger Belegschlüssel')
        if kind in ('finding-file','finding-thumb','wf-directory') and 'revision' not in request.GET:
            raise Http404()
        if 'revision' in request.GET:
            parts = key.split(':', 2)
            if len(parts) != 3 or len(request.GET['revision']) != 64:
                raise Http404()
            # Keep a dated enquiry's revision check and media lookup on the
            # same projection, even if a refresh commits during the request.
            with transaction.atomic(using='workbench'):
                with connections['workbench'].cursor() as cur:
                    cur.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
                    cur.execute('SELECT content_sha256 FROM workbench.record '
                                'WHERE (unit,kind,record_key)=(%s,%s,%s)', [*parts[:2], key])
                    row = cur.fetchone()
                    if not row or row[0] != request.GET['revision']:
                        raise Http404()
                return _serve_media(request, kind, key)
        return _serve_media(request, kind, key)
    except DatabaseError:
        return HttpResponse('Der Suchindex ist derzeit nicht erreichbar.', status=503, content_type='text/plain')


def _serve_media(request, kind, key):
    from .workbench_media import open_media
    if kind == 'wf-directory':
        from ..research.wf_directory import scan
        return scan(key, request.GET.get('page', ''))
    if kind == 'reading-page':
        from .reading_review import scan
        return scan(key, request.GET.get('region', ''))
    return open_media(kind, key)
