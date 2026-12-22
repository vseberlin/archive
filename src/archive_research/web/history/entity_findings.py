"""Cited research notes on the two existing M2 entity cards."""
from datetime import datetime, timezone
from hashlib import sha256
import json

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import connections, transaction, DatabaseError
from django.http import Http404, HttpResponse
from django.shortcuts import redirect
from django.views.decorators.http import require_POST

from archive_research.common import ReviewError, require
from archive_research.contracts import encoded
from . import authored
from ..research import entities, reproduction
from ..ui import incoming
from ..access import operator
from ..links import _url
from ..ui.workbench import shell_context
from .workbench_reviews import ReviewConflict


def line(record):
    return encoded(record).encode() + b'\n'


def equipment_source(card):
    cfg = settings.PROJECT['reproduction_example']
    return dict(key=card['key'], kind=card['kind'], label=card['label'],
                receipt=cfg['sha256'], review_case=cfg['review_case'], review_binding=cfg['review_binding'],
                photo=card['photo']['key'], photo_revision=cfg['photo_revision'],
                figure=card['figure']['payload']['view_key'], page=card['page']['key'],
                caption=card['caption'], source=card['page']['payload']['source'])


def building_source(slug):
    cfg = settings.PROJECT['image_enquiries'][slug]
    report = incoming.bound_report(cfg)
    review = report['review']
    require('photo_address' in review['confirmed_fields'], 'No confirmed address')
    return dict(key=cfg['entity_key'], kind='building', label=review['photo_address'],
                case=slug, origin=report['origin'],
                report=cfg['report_sha256'], sheet=cfg['sheet_sha256'], review=review,
                street_context=[dict(key=r['key'], revision=report['pins'][r['key']], label=r['label'])
                                for r in report['sources']])


def initial_entities(request):
    cfg = settings.PROJECT['reproduction_example']
    pair = reproduction.investigate(reproduction.receipt(cfg), cfg['catalogue_term'])
    card = entities.equipment(request, {'trail': pair})
    require(card and card['review']['accepted'] and card['other'], 'Unverified equipment example')
    first = equipment_source(card)
    first['links'] = dict(catalogue_type=first['photo'], same_photo_review=card['review']['number'],
                          comparison_only=card['other']['key'], comparison_revision=cfg['alternative_revision'])
    sources = [first]
    for slug, config in settings.PROJECT.get('image_enquiries', {}).items():
        if config.get('entity_key'):
            building = entities.building(config['entity_key'], None)
            require(building and not building['stale'], 'Changed building evidence')
            sources.append(building_source(slug))
    require(len({s['key'] for s in sources}) == len(sources), 'Duplicate entity identity')
    return b''.join(line(dict(kind='entity', source=s, metadata_adopted=False)) for s in sources)


def attach(card, data):
    rows = [json.loads(row) for row in data.splitlines()]
    seeds = [r['source'] for r in rows if r['kind']=='entity' and r['source']['key']==card['key']]
    require(len(seeds)==1, 'Unknown entity')
    seed = seeds[0]
    # Older journals included lookup aliases. Compare only the evidence, but
    # keep the exact saved seed in the binding so existing citations still open.
    evidence = {k: v for k, v in seed.items() if k != 'aliases'}
    if card['kind']=='equipment_type':
        links = evidence.pop('links')
        require(equipment_source(card) == evidence, 'Changed equipment evidence')
        cfg = settings.PROJECT['reproduction_example']
        card['stale'] = (links['comparison_only'] != card['comparison_key']
                         or links['comparison_revision'] != cfg['alternative_revision'])
        review = card['review']['current']
        citation = review['citation']
        origin = dict(case=card['review']['number'], revision=review['revision'],
                      verdict=review['comparison']['verdict'], binding=review['comparison']['binding'])
    else:
        require(evidence == building_source(seed['case']) and seed['label'] == card['label'],
                'Changed building evidence')
        citation = seed['origin']
        origin = dict(report=seed['report'], sheet=seed['sheet'])
    binding = sha256(line([seed, origin])).hexdigest()
    notes = [r for r in rows if r['kind']=='finding' and r['entity']==card['key']]
    for pos, entry in enumerate(notes, 1):
        require(entry['revision']==pos and entry['supersedes']==(pos-1 or None), 'Broken finding history')
        entry['stale'] = bool(card.get('stale')) or entry['binding'] != binding
    card['finding'] = dict(binding=binding, revision=len(notes), history=notes, blocked=bool(card.get('stale')),
                           latest=notes[-1] if notes else None, citation=citation, origin=origin)
    return card['finding']


def current_note(card):
    """Expose just the checked head. Never fall back to a superseded finding."""
    state = card.get('finding')
    if not state or state['blocked']:
        return None
    latest = state['latest']
    if not latest or latest['stale'] or latest['status'] not in ('supported', 'open'):
        return None
    if latest['citation'] != state['citation'] or latest['origin'] != state['origin']:
        return None
    return dict(entity=card['key'], title=card['label'], text=latest['text'], open=latest['status'] == 'open',
                citation=latest['citation'], author=latest['author'], revision=latest['revision'],
                binding=latest['binding'], origin=latest['origin'], created_at=latest['created_at'],
                url=_url('archive_research', q=card['key']) + f"#befund-{latest['revision']}", kind=card['kind'])


def matching_notes(request, query, data, cards):
    """Only reconstruct a card for an actual literal match on its newest note."""
    heads = {}
    for raw in data.splitlines():
        row = json.loads(raw)
        if row['kind'] == 'finding':
            heads[row['entity']] = row
    cfg = settings.PROJECT.get('reproduction_example', {})
    for key, head in heads.items():
        card = cards.get(key)
        if not card and query and query.casefold() in head['text'].casefold():
            if key == cfg.get('entity_key'):
                pair = reproduction.investigate(reproduction.receipt(cfg), cfg['catalogue_term'])
                card = entities.equipment(request, {'trail': pair})
            else:
                card = entities.building(key, None)
            if card and card['key'] == key:
                attach(card, data)
        if card and card['key'] == key:
            note = current_note(card)
            if note:
                yield note


def save(request, key, revision, binding, text, status, author):
    require(status in ('supported', 'open') and text.strip() and len(text)<=3000
            and '\x00' not in text and author.strip(), 'Invalid research note')
    with transaction.atomic(using='workbench'), connections['workbench'].cursor() as cur:
        cur.execute("SELECT pg_advisory_xact_lock_shared(hashtext('iss_archive_workbench_import'))")
        cur.execute("SELECT stream FROM workbench.authored_stream WHERE stream IN ('reviews','entities') ORDER BY stream FOR UPDATE")
        cfg = settings.PROJECT['reproduction_example']
        if key == cfg['entity_key']:
            pair = reproduction.investigate(reproduction.receipt(cfg), cfg['catalogue_term'])
            card = entities.equipment(request, {'trail': pair})
        else:
            card = entities.building(key, None)
        require(card and card['key']==key, 'Missing evidence')
        journal = authored.Journal('entities')
        data = journal.read()
        state = attach(card, data)
        if state['blocked'] or binding != state['binding']:
            raise ReviewConflict('Citation changed')
        fields = dict(entity=key, author=author, text=text.strip(), status=status, binding=binding,
                      citation=state['citation'], origin=state['origin'])
        current = state['latest']
        if current and all(current[k]==v for k,v in fields.items()) and revision in (state['revision'], state['revision']-1):
            return
        if revision != state['revision']:
            raise ReviewConflict('Newer finding')
        journal.append(data, line(dict(fields, kind='finding', revision=revision+1, supersedes=revision or None,
                                       created_at=datetime.now(timezone.utc).isoformat(), metadata_adopted=False)))


@login_required
@require_POST
def save_finding(request):
    operator(request)
    if not shell_context(request)['workbench_enabled'] or not authored.enabled():
        raise Http404
    post = request.POST
    try:
        save(request, post['entity'], int(post['revision']), post['binding'], post['text'],
             post['status'], request.user.get_username())
    except ReviewConflict:
        return HttpResponse('Neuere Prüfung oder geänderter Beleg. Bitte neu öffnen und vergleichen.', status=409)
    except (ValueError, KeyError, TypeError, OSError, ReviewError):
        return HttpResponse('Bitte prüfen Sie den Befund und die aktuelle Fundstelle.', status=400)
    except DatabaseError:
        return HttpResponse('Speicherstand unklar. Bitte die Recherche erneut öffnen.', status=503)
    messages.success(request, 'Befund gespeichert.')
    return redirect(_url('archive_research', q=post['entity']) + '#befund')
