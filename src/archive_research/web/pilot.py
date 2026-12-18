"""Bounded, local research workspace with the original workbench media and retrieval."""
import json
import re
from hashlib import sha256
from pathlib import PurePosixPath
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth.decorators import login_required
from django.db import DatabaseError, connections, transaction
from django.http import Http404, JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_http_methods

from archive_research.common import require
from archive_research.unit_config import UNITS, catalogue, label, publications, record_type
from archive_research.workbench_inputs import CLIP_SPACE, _key
from archive_research.workbench_dinov3_batch import BATCH_SPACE
from . import (archive_neighbors, archive_search, authored, caption_review, case_preparation, lead_rules, page_readings,
               photo_leads, pilot_findings as findings, reproduction_search, research_assistant,
               text_evidence, workbench_search as search)
from .views import operator
from .workbench import _media_url, _url, shell_context
from .workbench_reviews import ReviewConflict


def _document(key):
    row = archive_search.lookup(key)
    require(row and row['kind'] != 'embedding', 'Missing text record')
    hit = archive_search.describe(row)
    unit, kind = row['unit'], row['kind']
    title = hit['title']
    if hit['page']:
        title += ' · S. ' + str(hit['page'])
    if title == unit:
        source = row['payload'].get('result') or {}
        title = (PurePosixPath(source.get('path','')).name or hit['label'])
        if 'row' in source:
            title += ' · ' + str(source['row'])
    item = dict(id=key, title=label(unit)+' · '+title, caption=hit['label'], kind='Text',
                revision=row['revision_hash'], text=row['text'][:30000], href=hit.get('reading') or hit['url'])
    if kind in page_readings.KINDS:
        try:
            page_readings.source(row)
        except (ValueError, KeyError, TypeError):
            return item
        image = _media_url('reading-page', key, item['revision'])
        spec = UNITS[unit]
        item.update(image=image, thumb=image, caption=page_readings.KINDS[kind],
                    markable=kind in ('extract.ocr','extract.native_text'))
        if spec.type == 'newspaper':
            item['kind'] = 'Zeitung'
    elif catalogue(unit) == 'photo' and kind == 'passage':
        photo = search.get_photo(row['payload'].get('object_key'))
        if photo and any(p['key']==key for p in case_preparation._photo_ocr(photo)):
            item.update(title=photo['payload']['metadata']['inventory']+' · OCR',
                        image=_media_url('photo',photo['key'],photo['digest']),
                        thumb=_media_url('photo-thumb',photo['key'],photo['digest']))
    return item


def evidence(key, reviews=None):
    require(isinstance(key, str) and 0 < len(key) <= 1024 and '\x00' not in key, 'Invalid record')
    profile, kind = record_type(key)
    if (profile,kind) == ('photo','catalogue.objects'):
        row = search.get_photo(key)
        if not row:
            return _document(key)
        meta, rev = row['payload']['metadata'], row['digest']
        prefix = UNITS[key.partition(':')[0]].inventory_prefix
        return dict(id=key, title=meta['inventory'], shortTitle=meta['inventory'].removeprefix(prefix+'-'),
                    caption=meta['title'], text=meta.get('description') or '',
                    kind='Foto', revision=rev, image=_media_url('photo', key, rev),
                    thumb=_media_url('photo-thumb', key, rev))
    if profile == 'issue' and kind in ('region','passage'):
        crop = kind == 'region'
        row = search.get_crop(key) if crop else search.get_passage(key)
        require(row and row['page'], 'Missing page')
        page, rev = row['page'], row['digest']
        image = _media_url('crop' if crop else 'passage-page', key, rev)
        captions = row.get('captions', [])
        binding = [rev, page['digest'], *[c['digest'] for c in captions]]
        review = (reviews or {}).get(key, {})
        binding.append(review)
        reading = {'native-pdf-text':'PDF-Text', 'pdf-text':'PDF-Text', 'ocr':'OCR',
                   'caption':'Mögliche Bildunterschrift'}.get(row['payload'].get('method'))
        return dict(**review, id=key, kind='Zeitung', title=row['payload']['page_key'],
                    confirmedPrint=review.get('review') == caption_review.MATCHES['accepted'],
                    caption='Ausschnitt' if crop else reading or 'Zeitungsseite', image=image, thumb=image,
                    page=_media_url('leaf', page['key'], page['digest']), crop=crop, markable=not crop, digest=rev,
                    revision=sha256(findings.line(binding)).hexdigest(),
                    text=(' · '.join(c['text'] for c in captions) if crop else row['text'])[:12000])
    if kind != 'embedding':
        return _document(key)
    row = archive_neighbors.get_vector(key)
    require(row, 'Missing image')
    hit = archive_search.describe(row)
    return dict(id=key, title=label(hit['unit'])+' · '+hit['title'], caption=hit['label'], text=hit['snippet'],
                kind='Bild', revision=hit['vector_revision'], image=hit['image'], thumb=hit['thumb'])


def _highlight(item, term, indexed=None):
    text = item['text'] if indexed is None else indexed
    matches = text_evidence.spans(text,term)
    start = max(0,matches[0][0]-100) if matches else 0
    snippet = ('…' if start else '') + text[start:start+330] + ('…' if len(text)>start+330 else '')
    item.update(query=term, snippet=snippet, snippetRanges=text_evidence.marked_text(snippet,term),
                ranges=text_evidence.marked_text(item['text'],term))
    return item


def _positions(request):
    key = findings.clean(request.GET['marks'],1024)
    term = findings.clean(request.GET['q'],150)
    if record_type(key) == ('issue','passage'):
        if evidence(key)['revision'] != request.GET['revision']:
            raise ReviewConflict('Source changed')
        marks, note = text_evidence.page_marks(search.get_passage(key),term)
    else:
        row = archive_search.lookup(key)
        require(row and row['kind'] in ('extract.ocr','extract.native_text'), 'Invalid reading')
        if row['revision_hash'] != request.GET['revision']:
            raise ReviewConflict('Source changed')
        page_readings.source(row)
        marks, note = text_evidence.extract_marks(row,term)
    return JsonResponse(dict(marks=marks,markNote=note))


def _passage_key(row):
    """Fold an earlier copy into its scan only on matching leaf, bytes and reading."""
    if catalogue(row['unit'])!='issue' or not row['kind'].startswith('extract.'):
        return row['key']
    data = row['payload'].get('content') or {}
    packet = (data.get('evidence') or data.get('result')) if isinstance(data,dict) else None
    leaf = packet.get('page') if isinstance(packet,dict) else None
    if not isinstance(leaf,dict) or leaf.get('kind')!='pdf' or type(leaf.get('index')) is not int:
        return row['key']
    source = leaf.get('source') or {}
    page_id = PurePosixPath(source.get('path','')).stem + '-p%03d' % leaf['index']
    key = _key(row['unit'],'passage','native',page_id)
    passage = search.get_passage(key)
    if passage and passage['page']:
        tokens = passage['text'].split()
        # Some earlier exports indexed both the text field and its word list.
        if not tokens or row['text'].split() not in (tokens,tokens+tokens):
            return row['key']
        src = passage['payload']['source']
        if (src['path'],src['sha256'],src['page'])==(source.get('path'),source.get('sha256'),leaf['index']):
            return key
    return row['key']


def _reprints(key, resolve):
    """Keep independent ranks and only offer pair review for verified galleries."""
    hits, missing = [], []
    installed = {r['unit']:r for r in archive_search.coverage(details=False)}
    for spec in UNITS.values():
        if spec.type != 'newspaper' or spec.slug not in installed:
            continue
        if spec.catalogue == 'issue' and record_type(key) == ('photo','catalogue.objects'):
            result = reproduction_search._results(key, False)
            missing.extend(f'{spec.label} · {method}' for method in result['missing'])
            for hit in result['hits']:
                item = resolve(hit['key'])
                item.update(reason=f"{spec.label} · DINOv3 {hit.get('dino','–')} · SIFT {hit.get('sift','–')}",
                            geometry=hit['evidence'], compare=hit['compare'])
                hits.append(item)
            continue
        if not installed[spec.slug]['views']:
            missing.append(f'{spec.label} · DINOv3')
            continue
        rows = archive_neighbors.visual_neighbors(key, space=BATCH_SPACE, unit=spec.slug, limit=10)
        if not rows:
            missing.append(f'{spec.label} · DINOv3')
        for n, row in enumerate(rows, 1):
            item = resolve(row['key'])
            item.update(reason=f'{spec.label} · DINOv3 Rang {n} · ohne SIFT')
            hits.append(item)
    return hits, missing


def _visible(items, state):
    return [i for i in items if not findings.ignored(state, i['id'], i['revision'])]


def _shorter_queries(query):
    """Offer explicit retries only. Keep type codes, phrases and inventories intact."""
    if re.search(r'(?:^|\s)(?:-|OR\b)',query,re.I) or query.count('"') % 2:
        return []
    terms = re.findall(r'"[^"]+"|\b[A-ZÄÖÜ]{1,6}\s+\d{1,6}\b|[^\s"]+',query)
    if len(terms) < 2:
        return []
    return list(dict.fromkeys(t for t in terms if len(t.strip('"')) >= 3 and not t.isdecimal()))[:6]


def _assistant(data):
    # Release the read-only snapshot before starting the external call.
    with transaction.atomic(using='workbench'), connections['workbench'].cursor() as cur:
        cur.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        cur.execute("SET LOCAL statement_timeout = '10s'")
        findings.plan()
        rows = findings.history(authored.Journal('entities').read())
        if data['revision'] != len(rows):
            raise ReviewConflict('Changed study')
        state = rows[-1]['state'] if rows else findings.initial()
        packet = research_assistant.packet(data, current_evidence(), state)
    result, status = research_assistant.suggest(packet)
    return JsonResponse(result, status=status, headers={'Cache-Control':'no-store'})


def discovery(case, method, query, unit='', offset=0, *, state=None):
    seed = case['photos'][0]
    key = seed['key']
    require(evidence(key)['revision'] == seed['revision'], 'Changed source')
    hits, missing = [], []
    state = state or {}
    resolve = current_evidence()
    if method in ('DINOv3', 'CLIP'):
        space = BATCH_SPACE if method == 'DINOv3' else CLIP_SPACE
        for n,row in enumerate(archive_neighbors.visual_neighbors(key, space=space, limit=20), 1):
            p = row['payload']
            target = (p.get('object_key') if catalogue(row['unit'])=='photo' else
                      p.get('region_key') if catalogue(row['unit'])=='issue' else None)
            hits.append(dict(resolve(target or row['key']), reason=f'{method} · Rang {n}'))
    elif method == 'Abdruck':
        if not reproduction_search._LOCK.acquire(blocking=False):
            return dict(error='Bildsuche läuft bereits. Bitte gleich erneut versuchen.')
        try:
            hits, missing = _reprints(key, resolve)
        finally:
            reproduction_search._LOCK.release()
    elif method in ('Archiv','Katalog') or method in publications():
        term = findings.clean(query, 150)
        if method in publications():
            unit = publications()[method]
        require(not unit or any(r['unit']==unit for r in archive_search.coverage(details=False)), 'Unknown collection')
        require(0 <= offset <= 400 and offset % 40 == 0, 'Invalid offset')
        if method == 'Katalog':
            rows = archive_search.catalogue_hits(term,unit,41,offset)
        else:
            rows = archive_search.text_hits(term,unit,limit=offset+41)[offset:]
        seen = set()
        for row in rows[:40]:
            target = _passage_key(row)
            if target in seen:
                continue
            seen.add(target)
            item = evidence(target)
            kind = row['kind'] if target==row['key'] else 'passage'
            item.update(unit=row['unit'],reason=label(row['unit'])+' · '+archive_search.LABELS.get(kind,item['caption']))
            _highlight(item,term,row['text'] if target==row['key'] else item['text'])
            hits.append(item)
        return dict(items=photo_leads.annotate(_visible(hits,state)),missing=missing,
                    alternatives=_shorter_queries(term) if not rows and not offset else [],
                    more=len(rows)>40,offset=offset,unit=unit)
    else:
        raise ValueError('Unknown search')
    return dict(items=photo_leads.annotate(_visible([h for h in hits if h['id'] != key],state)), missing=missing)


def resolver(case):
    root = case['photos'][0]['key']
    store = caption_review.configured_store()
    reviews = {}
    for pair in archive_search.photo_matches('', '', store, record_key=root):
        key = parse_qs(urlsplit(pair['crop']).query)['key'][0]
        reviews[key] = dict(group='Prüfen · '+pair['label'], review=pair['label'],
                            reviewed=' · '.join(l['text'] for l in pair['lines']), compare=pair['comparison'],
                            pairRevision=pair['revision'])
    return lambda key: evidence(key, reviews), reviews


def current_evidence():
    # Resolve reviewed newspaper bindings only when a crop is actually cited.
    resolve = None
    def get(key):
        nonlocal resolve
        if record_type(key) == ('issue','region'):
            if resolve is None:
                resolve, _ = resolver(findings.plan())
            return resolve(key)
        return evidence(key)
    return get


def workspace():
    case = findings.plan()
    require(all(rule['group'] in findings.GOALS for rule in lead_rules.RULES)
            and set(lead_rules.IMAGE_SEARCH)<=set(findings.GOALS), 'Unknown research direction')
    rows = findings.history(authored.Journal('entities').read())
    snap = findings.snapshot(case, rows)
    state = snap['state']
    root = case['photos'][0]['key']
    resolve, reviews = resolver(case)
    sources = findings.load_sources(case, state, resolve)
    for k,saved in state['sources'].items():
        if saved.get('query') and not sources[k].get('stale'):
            _highlight(sources[k],saved['query'])
    for key in reviews:
        if key not in sources:
            sources[key] = resolve(key)
    collections = {r['unit']:label(r['unit']) for r in archive_search.coverage(details=False)}
    return dict(**snap, plan=findings.PLAN, root=root, items=photo_leads.annotate(_visible(sources.values(),state)),
                seedKeys=[p['key'] for p in case['photos']], label=case['label'], imageSearch=lead_rules.IMAGE_SEARCH,
                units=list(collections), collections=collections,
                questions=case['questions'], goals=findings.GOALS, roles=findings.ROLES,
                relations=findings.RELATIONS, names=findings.FIELDS)


@login_required
@require_http_methods(['GET','POST'])
def study(request):
    operator(request)
    if not shell_context(request)['workbench_enabled'] or not authored.enabled():
        raise Http404
    try:
        if request.method == 'POST':
            require(request.content_type == 'application/json' and len(request.body) < 64000, 'Invalid action')
            command = json.loads(request.body)
            require(isinstance(command,dict), 'Invalid action')
            if command.get('action') == 'assist':
                return _assistant(command)
            result = findings.commit(command, request.user.get_username(), current_evidence())
            return JsonResponse(dict(result, backup_failed=authored.backup_failed.get()))
        with transaction.atomic(using='workbench'), connections['workbench'].cursor() as cur:
            cur.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
            cur.execute("SET LOCAL statement_timeout = '30s'")
            if 'marks' in request.GET:
                return _positions(request)
            if 'method' in request.GET or 'candidate' in request.GET:
                rows = findings.history(authored.Journal('entities').read())
                state = rows[-1]['state'] if rows else findings.initial()
                if 'candidate' in request.GET:
                    # Reopen one excluded result on demand, even after a reload.
                    key = findings.clean(request.GET['candidate'],1024)
                    prior = next((r['state']['ignored'][key] for r in reversed(rows)
                                  if r['action']=='ignore' and r['key']==key), None)
                    require(prior, 'Unknown exclusion')
                    item = current_evidence()(key)
                    if item['revision'] != prior['revision']:
                        raise ReviewConflict('Changed candidate')
                    if prior.get('query'):
                        _highlight(item,prior['query'])
                    return JsonResponse(photo_leads.annotate([item])[0])
                return JsonResponse(discovery(findings.plan(),request.GET['method'],request.GET.get('q',''),
                                              request.GET.get('unit',''),int(request.GET.get('offset',0)),state=state))
            return render(request, 'research_web/pilot.html', {'study':workspace()})
    except ReviewConflict:
        return JsonResponse(dict(error='Stand oder Quelle geändert. Bitte neu laden und prüfen.'), status=409)
    except (ValueError, KeyError, TypeError, OSError, Http404):
        return JsonResponse(dict(error='Eingabe oder Beleg nicht verfügbar. Bitte Auswahl und Stand prüfen.'), status=400)
    except DatabaseError:
        return JsonResponse(dict(error='Datenbankantwort unklar. Vor einem erneuten Versuch bitte neu laden.'), status=503)
