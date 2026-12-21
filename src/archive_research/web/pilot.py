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
from . import (archive_neighbors, archive_search, authored, caption_review, case_preparation, description_leads, lead_rules, page_readings,
               photo_leads, photo_ranking, pilot_findings as findings, reproduction_search, research_assistant,
               text_evidence, visual_search, workbench_search as search)
from .views import operator
from .workbench import _media_url, _url, shell_context
from .workbench_reviews import ReviewConflict


def _bind_reading(item, state):
    saved = caption_review.current(state)
    if saved:
        binding = [item['revision'], saved['binding'], saved['revision'], saved['text']]
        item.update(revision=sha256(findings.line(binding)).hexdigest(), markable=False,
                    originalText=item['text'], text=saved['text'], correction=saved['revision'],
                    caption='Korrigierte Lesung · '+item['caption'])
    return item


def _document(key, store=None):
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
    if unit == 'trafo':
        item['issue_source'] = PurePosixPath(hit.get('path') or '').stem
    if kind in page_readings.KINDS:
        try:
            page_readings.source(row)
        except (ValueError, KeyError, TypeError):
            return item
        image = _media_url('reading-page', key, item['revision'])
        spec = UNITS[unit]
        item.update(image=image, thumb=image, caption=page_readings.KINDS[kind],
                    markable=kind in ('extract.ocr','extract.native_text'))
        if store and store.has_page_reading(unit, page_readings.source(row)):
            _bind_reading(item, store.page_reading(page_readings.comparison(key)['evidence']))
        if spec.type == 'newspaper':
            item['kind'] = 'Zeitung'
    elif catalogue(unit) == 'photo' and kind == 'passage':
        photo = search.get_photo(row['payload'].get('object_key'))
        if photo and any(p['key']==key for p in case_preparation._photo_ocr(photo)):
            item.update(title=photo['payload']['metadata']['inventory']+' · OCR',
                        image=_media_url('photo',photo['key'],photo['digest']),
                        thumb=_media_url('photo-thumb',photo['key'],photo['digest']))
    return item


def evidence(key, reviews=None, store=None):
    require(isinstance(key, str) and 0 < len(key) <= 1024 and '\x00' not in key, 'Invalid record')
    profile, kind = record_type(key)
    if (profile,kind) == ('photo','catalogue.objects'):
        row = search.get_photo(key)
        if not row:
            return _document(key, store)
        meta, rev = row['payload']['metadata'], row['digest']
        prefix = UNITS[key.partition(':')[0]].inventory_prefix
        return dict(id=key, title=meta['inventory'], shortTitle=meta['inventory'].removeprefix(prefix+'-'),
                    caption=meta['title'], text=meta.get('description') or '', date_text=meta.get('date_text',''),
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
        item = dict(**review, id=key, kind='Zeitung', title=row['payload']['page_key'],
                    confirmedPrint=review.get('review') == caption_review.MATCHES['accepted'],
                    caption='Ausschnitt' if crop else reading or 'Zeitungsseite', image=image, thumb=image,
                    page=_media_url('leaf', page['key'], page['digest']), crop=crop, markable=not crop, digest=rev,
                    revision=sha256(findings.line(binding)).hexdigest(),
                    text=(' · '.join(c['text'] for c in captions) if crop else row['text'])[:12000])
        if not crop and store and row['payload'].get('method') == 'caption':
            _bind_reading(item, store.transcription(row))
        return item
    if kind != 'embedding':
        return _document(key, store)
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
        if record_type(key) == ('photo','catalogue.objects'):
            extra = visual_search.newspaper(key, spec.slug, rows, missing)
            if extra:
                for row in extra:
                    hits.append(dict(resolve(row['key']), reason=f"{spec.label} · {row['reason']}"))
                continue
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


def comparison_context(original, sources, state, query):
    def current(k):
        source = sources.get(k)
        return source and not source.get('stale') and not findings.ignored(state,k,source['revision'])

    peers = [original]
    for k,link in state.get('links',{}).items():
        if current(k) and 'supported' in link.get('meanings',{}).values() and sources[k].get('kind')=='Foto':
            peers.append(sources[k])
    terms = {}
    for answer in state.get('answers',{}).values():
        if (answer['status']=='supported' and answer['refs'] and all(current(k) for k in answer['refs'])):
            for tag in answer.get('tags',[]):
                if 3 <= len(tag) <= 80 and tag.casefold() != query.strip('"').casefold():
                    terms.setdefault(tag.casefold(),tag)
    return peers, list(terms.values())[:40]


def _photo_case(row):
    """Offer only literal catalogue statements. Unanswered questions stay open."""
    key, meta = row['key'], row['payload']['metadata']
    title = (meta.get('title') or '').strip()
    description = meta.get('description') or ''
    questions = []

    def ask(identifier, group, title, answer='', **extra):
        questions.append(dict(id=identifier, group=group, title=title, answer=answer, refs=[key], **extra))

    ask('subject', 'Gerät', 'Was zeigt die Aufnahme?', title[:1500])
    leads = photo_leads.extract(meta)
    for identifier, role, group, question in (
            ('order','Besteller','Personen','Wer gab das Foto in Auftrag?'),
            ('department','Abteilung','Abteilung','Welche Abteilung nennt der Katalog?')):
        terms = list(dict.fromkeys(l['term'] for l in leads if l['role']==role and l['asserted'] and not l['unchecked']))
        answer = f'{role} laut Katalog · {terms[0]}' if len(terms)==1 else ''
        ask(identifier, group, question, answer, tags=terms if answer else [])
    ask('people','Personen','Wer ist abgebildet und in welcher Funktion?')
    date = (meta.get('date_text') or '').strip()
    def years(value):
        return set(re.findall(r'(?<!\d)(?:18|19|20)\d{2}(?!\d)', value))

    conflict = years(date) and years(title) and years(date).isdisjoint(years(title))
    ask('date','Datierung','Wann entstand die Aufnahme?',
        'Datierung laut Katalog · '+date if date and not conflict else '',
        hint=f'Titel und Datierung ({date}) weichen voneinander ab.' if conflict else '')
    ask('use','Verwendung','Wofür wurde das Motiv verwendet?')
    citation = description_leads.PAGE.search(description)
    ask('print','Veröffentlichung','Welche Veröffentlichung ist belegt?',
        hint='Hinweis in der Beschreibung · '+citation[0]+'. Seite mit dem Foto vergleichen.' if citation else '')
    ask('series','Zusammenhang','Welche weiteren Aufnahmen gehören dazu?')
    return dict(photo_study=True, label=title or meta['inventory'], questions=questions,
                photos=[dict(key=key, revision=row['digest'], group='Ausgangsfoto')])


def _case_for(key):
    configured = findings.plan()
    if not key or key == configured['photos'][0]['key']:
        return configured
    require(record_type(key)==('photo','catalogue.objects'), 'Invalid photograph')
    row = search.get_photo(key)
    require(row and row['payload']['metadata'].get('master_relative_path'), 'Missing photograph')
    saved = findings.saved_case(authored.Journal('entities').read(),key)
    if saved and saved['photos'][0]['revision'] != row['digest']:
        raise ReviewConflict('Changed photograph')
    return saved or _photo_case(row)


def _local(key, purpose, resolve, state):
    from .intake import _BUSY
    require(purpose in case_preparation.PURPOSES, 'Invalid purpose')
    if not _BUSY.acquire(blocking=False):
        return dict(error='Lokale Suche läuft bereits. Bitte gleich erneut versuchen.')
    try:
        bundle = {}
        for _ in case_preparation.prepare(bundle,key,purpose=purpose):
            pass
        items, seen = [], {key}
        warnings = bundle['warnings']

        def add(target, reason, hit=None):
            if target in seen:
                return
            try:
                item = dict(resolve(target), reason=reason, unit=target.partition(':')[0])
            except (ValueError, KeyError, OSError, Http404):
                warnings.append('Ein Beleg ist derzeit nicht verfügbar.')
                return
            seen.add(target)
            if hit:
                if hit.get('correction'):
                    if item.get('correction') != hit['correction'] or item['text'] != hit['text']:
                        warnings.append('Eine korrigierte Lesung hat sich geändert.')
                        return
                    _highlight(item,hit['matched'])
                else:
                    _highlight(item,hit['matched'],hit['text'] if target==hit['key'] else item['text'])
            items.append(item)

        page = (bundle.get('description') or {}).get('page')
        if page:
            add(page['key'], 'Seite laut Beschreibung · '+page['phrase'])
        groups = list(bundle['groups'])
        if bundle.get('follow'):
            groups.append(bundle['follow'])
        for group in groups:
            for hit in group['hits']:
                reason = ' · '.join([group['role'], group['phrase'], *hit['reasons']])
                add(hit['key'] if hit.get('correction') else _passage_key(hit),reason,hit)
        for rank, hit in enumerate(bundle.get('images', []),1):
            payload = hit['payload']
            target = (payload.get('object_key') if hit['profile']=='photo' else
                      payload.get('region_key') if hit['profile']=='issue' else None)
            add(target or hit['key'],f'Bildähnlichkeit · Rang {rank}')
        return dict(items=photo_leads.annotate(_visible(items,state)), missing=[],
                    warnings=list(dict.fromkeys(warnings)), terms=[g['phrase'] for g in groups])
    finally:
        _BUSY.release()


def discovery(case, method, query, unit='', offset=0, *, state=None):
    seed = case['photos'][0]
    key = seed['key']
    original = evidence(key)
    require(original['revision'] == seed['revision'], 'Changed source')
    hits, missing = [], []
    state = state or {}
    resolve = current_evidence(case)
    if method == 'Lokal':
        return _local(key, query, resolve, state)
    if method in visual_search.METHODS:
        require(not unit or unit in UNITS, 'Unknown collection')
        warnings = []
        if method in ('DINOv3', 'CLIP'):
            space = BATCH_SPACE if method == 'DINOv3' else CLIP_SPACE
            rows = archive_neighbors.visual_neighbors(key, space=space, unit=unit, limit=20)
        else:
            view = visual_search._display_rows([key]).get(key)
            require(view and view.get('target_revision') == original['revision'], 'Changed image')
            rows, warnings = visual_search.search(view, method, unit)
        for n,row in enumerate(rows, 1):
            p = row['payload']
            target = (p.get('object_key') if catalogue(row['unit'])=='photo' else
                      p.get('region_key') if catalogue(row['unit'])=='issue' else None)
            hits.append(dict(resolve(target or row['key']), reason=row.get('reason') or f'{method} · Rang {n}',
                             context_url=row.get('context_url'), context_reason=row.get('context_reason'),
                             unit=row['unit']))
        return dict(items=photo_leads.annotate(_visible([h for h in hits if h['id'] != key],state)),
                    missing=missing, warnings=warnings)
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
            item = resolve(target)
            kind = row['kind'] if target==row['key'] else 'passage'
            item.update(unit=row['unit'],reason=label(row['unit'])+' · '+archive_search.LABELS.get(kind,item['caption']))
            _highlight(item,term,row['text'] if target==row['key'] and not item.get('correction') else item['text'])
            hits.append(item)
        hits = _visible(hits,state)
        if hits and original.get('kind') == 'Foto':
            # Saved evidence stays revision-bound. Only confirmed connections
            # and answers can affect the order; open questions remain searchable.
            sources = {key:original}
            if state.get('links') or state.get('answers'):
                sources = findings.load_sources(case,state,resolve)
            peers, terms = comparison_context(original, sources, state, term)
            hits = photo_ranking.rank_study(hits, peers, terms)
        return dict(items=photo_leads.annotate(hits),missing=missing,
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
    return lambda key: evidence(key, reviews, store), reviews


def current_evidence(case=None):
    # Resolve reviewed newspaper bindings only when a crop is actually cited.
    resolve = store = None
    def get(key):
        nonlocal resolve, store
        if record_type(key) == ('issue','region'):
            if resolve is None:
                resolve, _ = resolver(case or findings.plan())
            return resolve(key)
        profile, kind = record_type(key)
        if kind in page_readings.KINDS or (profile,kind)==('issue','passage'):
            if store is None:
                store = caption_review.configured_store()
            return evidence(key, store=store)
        return evidence(key)
    return get


def workspace(case=None):
    case = case or findings.plan()
    require(all(rule['group'] in findings.GOALS for rule in lead_rules.RULES)
            and set(lead_rules.IMAGE_SEARCH)<=set(findings.GOALS), 'Unknown research direction')
    rows = findings.history(authored.Journal('entities').read(), case)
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
    cited = None
    if case.get('photo_study'):
        page = description_leads._page(sources[root]['text'][:12000])
        if page:
            try:
                item = resolve(page['key'])
                if not findings.ignored(state, item['id'], item['revision']):
                    cited = item['id']
                    sources.setdefault(cited,item)['reason'] = 'Seite laut Beschreibung · '+page['phrase']
            except (ValueError, KeyError, OSError, Http404):
                pass
    collections = {r['unit']:label(r['unit']) for r in archive_search.coverage(details=False)}
    return dict(**snap, plan=findings.identity(case)[1], root=root, purposes=case_preparation.PURPOSES,
                citedPage=cited,
                photoStudy=bool(case.get('photo_study')), endpoint=_url('study',item=root if case.get('photo_study') else ''), items=photo_leads.annotate(_visible(sources.values(),state)),
                seedKeys=[p['key'] for p in case['photos']], label=case['label'], imageSearch=lead_rules.IMAGE_SEARCH,
                units=list(collections), collections=collections,
                questions=case['questions'], goals=findings.GOALS, roles=findings.ROLES,
                relations=findings.RELATIONS, names=findings.FIELDS)


@login_required
@require_http_methods(['GET','POST'])
def study(request, *, photo_key=None):
    from . import research_links
    operator(request)
    if not shell_context(request)['workbench_enabled'] or not authored.enabled():
        raise Http404
    try:
        root = photo_key if photo_key is not None else request.GET.get('item','')
        if 'item' in request.GET:
            root = findings.clean(root,1024)
        if request.method == 'POST':
            require(request.content_type == 'application/json' and len(request.body) < 64000, 'Invalid action')
            command = json.loads(request.body)
            require(isinstance(command,dict), 'Invalid action')
            if command.get('action') == 'assist':
                require(not root, 'Assistant unavailable')
                return _assistant(command)
            case = _case_for(root) if root else None
            result = findings.commit(command, request.user.get_username(), current_evidence(case),
                                     case=case if case and case.get('photo_study') else None)
            return JsonResponse(dict(result, backup_failed=authored.backup_failed.get()))
        with transaction.atomic(using='workbench'), connections['workbench'].cursor() as cur:
            cur.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
            cur.execute("SET LOCAL statement_timeout = '30s'")
            if 'marks' in request.GET:
                return _positions(request)
            case = _case_for(root)
            if request.GET.get('method') == 'Lokal':
                cur.execute("SET LOCAL statement_timeout = '12s'")
            if 'method' in request.GET or 'candidate' in request.GET:
                rows = findings.history(authored.Journal('entities').read(), case)
                state = rows[-1]['state'] if rows else findings.initial()
                if 'candidate' in request.GET:
                    # Reopen one excluded result on demand, even after a reload.
                    key = findings.clean(request.GET['candidate'],1024)
                    prior = next((r['state']['ignored'][key] for r in reversed(rows)
                                  if r['action']=='ignore' and r['key']==key), None)
                    require(prior, 'Unknown exclusion')
                    item = current_evidence(case)(key)
                    if item['revision'] != prior['revision']:
                        raise ReviewConflict('Changed candidate')
                    if prior.get('query'):
                        _highlight(item,prior['query'])
                    annotated = photo_leads.annotate([item])
                    research_links.study(annotated)
                    return JsonResponse(annotated[0])
                result = discovery(case,request.GET['method'],request.GET.get('q',''),
                                   request.GET.get('unit',''),int(request.GET.get('offset',0)),state=state)
                research_links.study(result.get('items', []))
                return JsonResponse(result)
            data = workspace(case)
            research_links.study(data['items'])
            return render(request, 'research_web/pilot.html', {'study':data})
    except ReviewConflict:
        return JsonResponse(dict(error='Stand oder Quelle geändert. Bitte neu laden und prüfen.'), status=409)
    except (ValueError, KeyError, TypeError, OSError, Http404):
        return JsonResponse(dict(error='Eingabe oder Beleg nicht verfügbar. Bitte Auswahl und Stand prüfen.'), status=400)
    except DatabaseError:
        return JsonResponse(dict(error='Datenbankantwort unklar. Vor einem erneuten Versuch bitte neu laden.'), status=503)
