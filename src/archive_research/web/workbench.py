"""One authenticated archive workspace for catalogue, comparison and research cases."""
from urllib.parse import urlencode

from django.contrib import messages
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db import DatabaseError, connections, transaction
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.urls import path, reverse
from django.views.decorators.http import require_GET, require_POST

from . import visual_review
from . import reproduction_evidence
from . import workbench_search as search
from .views import operator
from . import caption_review as reviews
from .workbench_reviews import ReviewConflict, ReviewError


def shell_context(request):
    enabled = 'workbench' in settings.DATABASES and settings.PROJECT.get('mode') == 'local_review'
    return {'workbench_enabled': enabled,
            'reproduction_enabled': enabled and bool(settings.PROJECT.get('reproduction_panel')),
            'incoming_title': enabled and settings.PROJECT.get('incoming_image', {}).get('title'),
            'incoming_cases': settings.PROJECT.get('image_enquiries', {}) if enabled else {}}


def workbench_routes(case_list):
    from . import workbench_catalogue as catalogue
    from .baseline import current_tests, decision
    from .extract_search import workbench_extracts
    from .research import research, reproductions
    from .reproduction_search import search as reproduction_search
    from .reading_review import reading_review
    from .incoming import incoming, incoming_sheet
    from .entity_findings import save_finding

    def start(request):
        if not shell_context(request)['workbench_enabled']:
            return case_list(request)
        return catalogue.workbench_home(request)

    def cases(request):
        if shell_context(request)['workbench_enabled']:
            return current_tests(request)
        return case_list(request)

    return [
        path('', start, name='index'),
        path('start/', start, name='workbench_home'),
        path('recherche/', research, name='archive_research'),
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


def _url(name, **params):
    fields = {k: v for k, v in params.items() if v}
    return reverse(name) + ('?' + urlencode(fields) if fields else '')


def _media_url(kind, key):
    return reverse('workbench_media', args=(kind,)) + '?' + urlencode({'key': key})


METHODS = {'caption': 'Bildunterschrift · Textvorschlag', 'ocr': 'OCR der Zeitungsseite',
           'native-pdf-text': 'Text der PDF-Seite', 'pdf-native-text': 'Text der PDF-Seite'}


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
        return _url('workbench_compare', photo=photo_key, text=text_query, **selection)

    store = reviews.configured_store()
    visual = visual_review.shortlist(photo, store) if photo else []
    active_hits = [hit for hit in visual if hit.get('status') != 'rejected']
    passages = search.search_passages(text_query) if text_query else []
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
    selected_hit = None
    for rank, hit in enumerate(visual, 1):
        hit.update(rank=rank, url=link(crop=hit['key']), similarity=1 - hit['distance'])
        if hit['key'] == (origin_key or crop_key):
            selected_hit = hit
    for hit in passages:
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
    context = {
        'photo': photo, 'visual': visual, 'active_hits': active_hits,
        'rejected_hits': [hit for hit in visual if hit.get('status') == 'rejected'],
        'bulk_anchor': next((hit for hit in active_hits if hit.get('status') == 'accepted'), None),
        'dismissible_count': sum(1 for hit in active_hits if hit.get('dismissible')),
        'text_query': text_query, 'passages': passages,
        'selected_hit': selected_hit, 'crop': crop, 'passage': passage, 'page': page,
        'box': selected.get('box_percent') if selected else None, 'enriched': enriched, **review,
        'page_crops': crops, 'show_crop': show_crop,
        'empty': not any((photo, selected, page, text_query)),
        'origin_url': link(crop=origin_key) if origin_key else '',
        'text_origin': METHODS.get(passage['payload']['method'], passage['payload']['method']) if passage else '',
    }
    subject = review_crop or passage
    if text_query or (subject and subject.get('page')):
        from .archive_search import photo_matches
        context['reviewed_photos'] = photo_matches(text_query, '', store,
                                                   record_key='' if text_query else subject['key'])
    if passage and not review_crop and passage['payload'].get('method') == 'caption' and passage.get('page'):
        context['passage_links'] = reviews.passage_review_links(passage, link)
        if store:
            context['human_reading'] = reviews.current(store.transcription(passage)).get('text', '')
    if photo:
        context.update(photo_image=_media_url('photo', photo_key), photo_original=_media_url('photo-original', photo_key))
        if review_crop and settings.PROJECT.get('reproduction_panel'):
            context['pair_evidence'] = reproduction_evidence.evidence(
                reproduction_evidence.saved_pairs(), photo_key, review_crop['key'],
                photo['payload']['metadata'].get('master_sha256'),
                review_crop['payload'].get('crop', {}).get('member_sha256'))
    if crop:
        context.update(crop_image=_media_url('crop', crop_key), crop_url=link(crop=crop_key),
                       full_page_url=link(crop=crop_key, view='page'))
    if page:
        key = page['key']
        context.update(page_image=_media_url('leaf', key),
                       page_original=_media_url('leaf-original', key) + '#page=' + str(page['payload']['source']['page']))
    return context


@login_required
@require_GET
def compare(request):
    operator(request)
    if not shell_context(request)['workbench_enabled']:
        raise Http404()
    if not request.GET:
        return redirect('workbench_cases')
    try:
        context = _comparison(request)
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
    try:
        store = reviews.configured_store()
        if not store:
            return problem('Kein Prüfspeicher eingerichtet.', 503)
        photo = search.get_photo(photo_key) if photo_key else None
        if action == 'dismiss' and photo and not line_key:
            if not data.getlist('target'):
                return problem('Bitte mindestens einen offenen Bildtreffer auswählen.', 400)
            count = visual_review.dismiss_selected(photo, store, data, request.user.get_username())
            messages.success(request, f'Als „Kein Abdruck“ gespeichert: {count}.')
            return redirect(back)
        crop = search.get_crop(crop_key)
        if not crop or not crop.get('page') or (photo_key and not photo):
            raise Http404()
        author = request.user.get_username()
        if action == 'match' and photo and not line_key:
            store.save_match(photo, crop, binding=data.get('binding'), revision=int(data['revision']),
                             status=data.get('status'), reason=data.get('reason', ''), author=author)
        elif action == 'line':
            passage = next((c for c in crop['captions'] if c['key'] == line_key), None)
            if not passage:
                raise Http404('Diese Zeile gehört nicht zum Ausschnitt.')
            reading = data.get('reading', '')
            if not reading.strip():
                return problem('Bitte die gedruckte Zeile eintragen oder die bestehende Lesung übernehmen.', 400)
            passage = {**passage, 'page': crop['page']}
            store.save_line(crop, passage, binding=data.get('binding'),
                            relationship_revision=int(data['relationship_revision']),
                            transcription_revision=int(data['transcription_revision']), role=data.get('role'),
                            text=reading, author=author)
        else:
            return problem('Bitte einen gültigen Prüfvorgang auswählen.', 400)
    except ReviewConflict:
        return problem('Der Beleg oder seine Prüfung hat sich geändert. Bitte den aktuellen Stand öffnen.', 409)
    except (ReviewError, ValueError, KeyError):
        return problem('Die Auswahl konnte nicht gespeichert werden. Bitte die Eingaben prüfen.', 400)
    except (DatabaseError, OSError):
        return problem('Der Suchindex oder Prüfspeicher ist derzeit nicht erreichbar.', 503)
    messages.success(request, 'Prüfung gespeichert.')
    return redirect(back)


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
    if kind == 'reading-page':
        from .reading_review import scan
        return scan(key, request.GET.get('region', ''))
    return open_media(kind, key)
