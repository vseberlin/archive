"""Configured and individual photograph studies sharing the authenticated entities journal."""
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
import tomllib

from django.conf import settings
from django.db import connections, transaction

from archive_research.common import plain_file, require
from archive_research.unit_config import record_type
from . import authored
from .entity_findings import line
from ..links import _url
from .workbench_reviews import ReviewConflict


def load_config(data):
    fields = {'entity', 'label', 'slug', 'case', 'photo_key_sha256', 'plan_sha256'}
    require(isinstance(data, dict) and set(data) == fields and
            all(isinstance(value, str) and value.strip() for value in data.values()),
            'Invalid study configuration')
    require(re.fullmatch(r'[a-z0-9][a-z0-9_-]*:[a-z0-9][a-z0-9_-]*', data['entity']),
            'Invalid study entity')
    require(re.fullmatch(r'[a-z0-9][a-z0-9_-]*', data['slug']), 'Invalid study route')
    require(data['label'].isprintable(), 'Invalid study label')
    require(re.fullmatch(r'[0-9a-f]{64}', data['photo_key_sha256']), 'Invalid study photograph SHA-256')
    require(re.fullmatch(r'[0-9a-f]{64}', data['plan_sha256']), 'Invalid study plan SHA-256')
    case = Path(data['case'])
    require(not case.is_absolute() and '..' not in case.parts and case.suffix == '.json' and
            case.as_posix() == data['case'] and '\\' not in data['case'] and data['case'].isprintable(),
            'Invalid study case path')
    return dict(data)


STUDY = load_config(tomllib.loads(Path(__file__).parents[1].joinpath('study.toml').read_text(encoding='utf-8')))
ENTITY = STUDY['entity']
PLAN = STUDY['plan_sha256']
FIELDS = {'title': 'Titel', 'description': 'Beschreibung', 'tags': 'Schlagwörter'}
GOALS = ['Gerät', 'Verwendung', 'Personen', 'Abteilung', 'Ort', 'Datierung', 'Veröffentlichung', 'Zusammenhang']
ROLES = ['Besteller', 'Forschung', 'Entwicklung', 'Konstruktion', 'Arbeiter', 'Architektur', 'Fotografie', 'Abgebildete Person']
RELATIONS = ['Identische Aufnahme', 'Andere Ansicht desselben Geräts', 'Gleiche Aufnahmeserie',
             'Gleicher Gerätetyp', 'Gleiche Person', 'Gleicher Ort', 'Gleiches Ereignis',
             'Technischer Zusammenhang', 'Historischer Zusammenhang', 'Vergleichsmaterial',
             'Möglicher Abdruck', 'Zusammenhang offen']


def is_study_photo(key):
    """Recognize the configured source without opening the private plan."""
    return (isinstance(key, str) and key.isprintable() and len(key) <= 1024
            and record_type(key) == ('photo', 'catalogue.objects')
            and sha256(key.encode()).hexdigest() == STUDY['photo_key_sha256'])


def plan():
    root = Path(settings.MACHINE['source_roots']['archive']).parent / 'iss-archive-work'
    path = root / STUDY['case']
    require(path.resolve() == path, 'Redirected study')
    data = plain_file(path).read_bytes()
    require(sha256(data).hexdigest() == PLAN, 'Changed study')
    case = json.loads(data)
    require(isinstance(case, dict) and not case.get('photo_study')
            and isinstance(case.get('photos'), list) and case['photos']
            and isinstance(case['photos'][0], dict) and is_study_photo(case['photos'][0].get('key')),
            'Changed study photograph')
    return case


def identity(case):
    """A photograph uses its existing record key and a bound starting plan."""
    if not case or not case.get('photo_study'):
        return ENTITY, PLAN
    require(case['photo_study'] is True and len(case['photos']) == 1, 'Invalid photograph study')
    photo = case['photos'][0]
    key = photo['key']
    require(isinstance(key, str) and record_type(key) == ('photo', 'catalogue.objects')
            and key != ENTITY and isinstance(photo['revision'], str) and photo['revision'],
            'Invalid photograph study source')
    return key, sha256(line(case)).hexdigest()


def _validate_history(rows, entity, digest):
    for pos, row in enumerate(rows, 1):
        require(row['revision'] == pos, 'Invalid study history')
        if entity != ENTITY and row['plan'] != digest:
            raise ReviewConflict('Changed photograph study')
        require(row['plan'] == digest, 'Invalid study history')
    if rows and entity != ENTITY:
        require(identity(rows[0]['source']) == (entity, digest), 'Invalid photograph study history')
    return rows


def _rows(data, entity):
    entries = []
    for raw in data.splitlines():
        row = json.loads(raw)
        if row.get('kind') == 'study' and row.get('entity') == entity:
            entries.append(row)
    return entries


def history(data, case=None):
    entity, digest = identity(case)
    return _validate_history(_rows(data, entity), entity, digest)


def saved_case(data, key):
    """Reopen the original bound plan, even if question generation has changed."""
    require(key != ENTITY, 'Invalid photograph study identity')
    rows = _rows(data, key)
    if not rows:
        return None
    case = rows[0]['source']
    entity, digest = identity(case)
    require(entity == key, 'Invalid photograph study identity')
    _validate_history(rows, entity, digest)
    return case


def recent(data, limit=6):
    """Navigation only. Opening a study still validates its plan and evidence."""
    latest = {}
    for raw in reversed(data.splitlines()):
        row = json.loads(raw)
        if row.get('kind') != 'study' or row['entity'] in latest:
            continue
        key = row['entity']
        if key == ENTITY:
            if row['plan'] != PLAN:
                continue
            url = _url('study')
        elif record_type(key) == ('photo','catalogue.objects'):
            url = _url('intake',item=key)
        else:
            continue
        latest[key] = dict(url=url, title=row['fields']['title'], revision=row['revision'],
                           date=row['created_at'][:10])
        if len(latest) >= limit:
            break
    return list(latest.values())


def initial():
    return dict(answers={}, custom={}, links={}, pins=[], goals=['Gerät', 'Verwendung'],
                roles=[], manual={}, sources={}, ignored={})


def binding_status(rows, index, field, key, resolve):
    """Compare persisted evidence only. A matching current revision always wins."""
    saved = rows[index]['state'][field][key]['revision']
    try:
        item = resolve(key)
        revision = item['revision']
        if revision == saved:
            return 'current', revision
        if record_type(key) != ('issue', 'region') or not hasattr(resolve, 'legacy'):
            return 'changed', saved
        # A later edit or undo may carry an earlier binding forward unchanged.
        origin = next(row for row in rows
                      if row['state'].get(field, {}).get(key, {}).get('revision') == saved)
        acquired = datetime.fromisoformat(origin['created_at'])
        if acquired.utcoffset() is None:
            return 'ambiguous', saved
        status = resolve.legacy(key, saved, acquired)
        return status, revision if status == 'compatible' else saved
    except ReviewConflict:
        return 'changed', saved
    except (ValueError, KeyError, TypeError, OSError):
        return 'missing', saved


def checked_dismissals(data, resolver_for, *, seeds=None, observe=None):
    """Revalidate the latest exclusions per photograph. Replay can audit older bindings too."""
    studies = {}
    total = checked = 0
    for row in map(json.loads, data.splitlines()):
        if row.get('kind') == 'study':
            total += 1
            studies.setdefault(row['entity'], row.get('source'))
    dismissed = {}
    for entity, case in studies.items():
        if seeds is not None and case and case['photos'][0]['key'] not in seeds:
            continue
        rows = history(data, case)
        require(rows and rows[0]['entity'] == entity, 'Study could not be reopened')
        checked += len(rows)
        resolve = resolver_for(case)
        for i, row in enumerate(rows):
            latest = i == len(rows) - 1
            if not latest and not observe:
                continue
            for field in (('sources', 'ignored') if observe else ('ignored',)):
                for key in row['state'].get(field, {}):
                    status, revision = binding_status(rows, i, field, key, resolve)
                    if observe:
                        observe(entity, row['revision'], field, key, status, latest)
                    if latest and field == 'ignored' and status in ('current', 'compatible'):
                        seed = (case or plan())['photos'][0]['key']
                        if seeds is None or seed in seeds:
                            dismissed.setdefault(seed, {})[key] = revision
    require(seeds is not None or checked == total, 'Not every saved revision was audited')
    return dismissed


def reopen(rows, resolve, index=-1):
    """Adapt only a copy of the requested snapshot. Never edit the journal in place."""
    if not rows:
        return rows
    state = rows[index]['state']
    updated = None
    for field in ('sources', 'ignored'):
        for key in state.get(field, {}):
            if record_type(key) != ('issue', 'region'):
                continue
            status, revision = binding_status(rows, index, field, key, resolve)
            if status == 'compatible':
                if updated is None:
                    updated = deepcopy(state)
                updated[field][key]['revision'] = revision
    if updated is None:
        return rows
    result = list(rows)
    result[index] = dict(rows[index], state=updated)
    return result


def ignored(state, key, revision):
    """A negative judgment applies only to the exact evidence the operator saw."""
    saved = state.get('ignored', {}).get(key)
    return bool(saved and saved['revision'] == revision)


def questions(case, state):
    return {**{q['id']: q for q in case['questions']}, **state['custom']}


def answer_tags(question, answer):
    # Older one-click confirmations saved an empty list even for a tagged proposal.
    if answer.get('tags') or answer.get('tags_edited') or answer.get('text') != question.get('answer'):
        return answer.get('tags', [])
    return question.get('tags', [])


def draft(case, state):
    title, date, lines, tags = case['label'], '', [], []
    for key, q in questions(case, state).items():
        a = state['answers'].get(key, {})
        if a.get('status') != 'supported':
            continue
        lines.append(a['text'])
        # Edited answers must never silently resurrect the original suggestion.
        if a['text'] == q['answer']:
            title = q.get('name', title)
            date = q.get('date', date)
        tags.extend(answer_tags(q, a))
    for link in state['links'].values():
        confirmed = [r for r,status in link['meanings'].items() if status == 'supported']
        if confirmed:
            lines.append(link['label'] + ' — ' + ', '.join(sorted(confirmed)) + '.')
    return dict(title=title + (', ' + date if date else ''), description=' '.join(lines),
                tags=', '.join(dict.fromkeys(tags)))


def clean(value, size=1500, optional=False):
    require(isinstance(value, str) and len(value) <= size and '\x00' not in value and
            (optional or value.strip()), 'Invalid text')
    return value.strip()


def choices(values, options, limit=30):
    require(isinstance(values, list) and len(values) <= limit and
            all(isinstance(v, str) and v in options for v in values), 'Unknown selection')
    return list(dict.fromkeys(values))


def change(case, rows, cmd, sources):
    """Apply one explicit action. Sources come from fresh server-side lookups."""
    state = deepcopy(rows[-1]['state']) if rows else initial()
    exclusions = state.setdefault('ignored', {})
    action, key = cmd['action'], cmd.get('key', '')
    qs = questions(case, state)
    root = case['photos'][0]['key']
    require(isinstance(key, str), 'Invalid key')
    if action == 'direction':
        state['goals'] = choices(cmd['goals'], GOALS)
        state['roles'] = choices(cmd['roles'], ROLES)
        require(state['goals'], 'Select a direction')
        label = 'Forschungsziel'
    elif action == 'lead':
        key = 'lead-' + str(len(rows)+1)
        title = clean(cmd['title'], 240)
        state['custom'][key] = dict(id=key, title=title, answer='', group=choices([cmd['group']], GOALS)[0],
                                    refs=choices(cmd['refs'], sources, 12) or [root], origin=len(rows)+1)
        label = 'Neue Spur · ' + title
    elif action in ('answer', 'remove'):
        q = qs[key]
        label = q['title']
        if action == 'remove':
            require(key in state['custom'], 'Cannot remove starting question')
            del state['custom'][key]
            state['answers'].pop(key, None)
            label = 'Spur entfernt · ' + label
        else:
            status = choices([cmd['status']], ['supported', 'open', 'deferred'])[0]
            text = clean(cmd['text'], optional=status != 'supported')
            tags = [s.strip() for s in clean(cmd.get('tags', ''), 240, True).split(',') if s.strip()]
            refs = choices(cmd['refs'], sources, 12)
            require(refs, 'Missing citation')
            edited = cmd.get('tags_edited', state['answers'].get(key, {}).get('tags_edited', False))
            require(type(edited) is bool, 'Invalid tag edit')
            answer = dict(status=status, text=text, tags=tags, refs=refs, origin=len(rows)+1,
                          tags_edited=edited or bool(tags and tags != q.get('tags')))
            state['answers'][key] = dict(answer, tags=answer_tags(q, answer))
    elif action == 'ignore':
        require(key in sources and key != root, 'Invalid endpoint')
        item = sources[key]
        require(not ignored(state,key,item['revision']), 'Already ignored')
        require(not any(key in obj['refs'] for obj in [*state['answers'].values(), *state['custom'].values()]),
                'Cited evidence')
        link = state['links'].get(key, {})
        require('supported' not in link.get('meanings',{}).values(), 'Confirmed connection')
        state['links'].pop(key, None)
        state['pins'] = [k for k in state['pins'] if k != key]
        exclusions[key] = dict(revision=item['revision'], title=item['title'],
                               caption=item.get('caption',''), origin=len(rows)+1)
        label = 'Ohne Bezug · ' + item['title']
    elif action == 'unignore':
        require(key in exclusions, 'Unknown exclusion')
        label = 'Wieder einblenden · ' + exclusions.pop(key)['title']
    elif action in ('pin', 'link', 'unlink'):
        require(key in sources and key != root, 'Invalid endpoint')
        label = sources[key]['title']
        if action == 'pin':
            if key in state['pins']:
                state['pins'].remove(key)
            else:
                state['pins'].append(key)
            label = 'Merkliste · ' + label
        elif action == 'unlink':
            del state['links'][key]
            label = 'Verbindung entfernt · ' + label
        else:
            meanings = cmd['meanings']
            require(isinstance(meanings, dict) and meanings and
                    all(r in RELATIONS and v in ('open', 'supported') for r,v in meanings.items()),
                    'Invalid meanings')
            for name in ('Möglicher Abdruck', 'Zusammenhang offen'):
                require(meanings.get(name, 'open') == 'open', 'Tentative only')
            state['links'][key] = dict(label=label, meanings=meanings, origin=len(rows)+1,
                                       note=clean(cmd.get('note', ''), 600, True))
            label = 'Verbindung · ' + label
    elif action in ('edit', 'auto', 'restore'):
        label = FIELDS[key]
        if action == 'auto':
            state['manual'].pop(key, None)
        elif action == 'restore':
            rev = cmd['from']
            require(type(rev) is int and 0 <= rev <= len(rows), 'Unknown field revision')
            fields = rows[rev-1]['fields'] if rev else draft(case, initial())
            state['manual'][key] = fields[key]
            label += f' · Stand {rev} wiederhergestellt'
        else:
            state['manual'][key] = clean(cmd['text'], 5000 if key == 'description' else 500, True)
    elif action == 'detach':
        require(sources[key].get('stale'), 'Only unavailable evidence can be detached')
        state['links'].pop(key, None)
        state['pins'] = [k for k in state['pins'] if k != key]
        for qid, a in list(state['answers'].items()):
            if key in a['refs']:
                del state['answers'][qid]
        for q in state['custom'].values():
            if key in q['refs']:
                q['refs'].remove(key)
        label = 'Veralteten Beleg lösen · ' + sources[key]['title']
    elif action == 'undo':
        require(rows, 'No previous decision')
        state = deepcopy(rows[-2]['state']) if len(rows) > 1 else initial()
        label = 'Zurück vor Stand ' + str(len(rows))
    else:
        raise ValueError('Unknown action')
    used = set(state['links']) | set(state['pins'])
    for obj in [*state['answers'].values(), *state['custom'].values()]:
        used.update(obj['refs'])
    require(not any(ignored(state,k,sources[k]['revision']) for k in used), 'Ignored evidence')
    used.update(p['key'] for p in case['photos'])
    # Keep a locator for the cited text. Recompute positions from the bound
    # source on opening. A search term never becomes a finding.
    queries = cmd.get('queries',{}) if action in ('answer','lead','pin','link','ignore') else {}
    require(isinstance(queries,dict) and set(queries)<=cmd['bindings'].keys(), 'Invalid search terms')
    prior = state['sources']
    if action == 'ignore':
        term = queries.get(key,prior.get(key,{}).get('query'))
        if term:
            exclusions[key]['query'] = clean(term,160)
    state['sources'] = {k:dict(revision=sources[k]['revision'], title=sources[k]['title']) for k in sorted(used)}
    for k,item in state['sources'].items():
        term = queries.get(k,prior.get(k,{}).get('query'))
        if term:
            item['query'] = clean(term,160)
    require(len(used) <= 100, 'Pilot limit')
    require(state != (rows[-1]['state'] if rows else initial()) or not rows, 'No change')
    return dict(state=state, label=label, action=action, key=key, fields={**draft(case, state), **state['manual']})


def detail(row):
    state, key = row['state'], row['key']
    labels = {'supported':'Belegt','open':'Offen','deferred':'Zurückgestellt'}
    if row['action'] == 'direction':
        return ' · '.join(state['goals'] + state['roles'])
    if row['action'] == 'answer':
        a = state['answers'][key]
        return ' · '.join([labels[a['status']], a['text'], *a['tags'],
                           *[state['sources'][k]['title'] for k in a['refs']]])
    if row['action'] == 'link':
        link = state['links'][key]
        return ' · '.join([*(r+' ('+labels[v]+')' for r,v in link['meanings'].items()), link['note']])
    if row['action'] == 'pin':
        return 'Gemerkt' if key in state['pins'] else 'Von der Merkliste genommen'
    return ''


def snapshot(case, rows):
    state = rows[-1]['state'] if rows else initial()
    qs = questions(case, state)
    answers = {k:dict(a, tags=answer_tags(qs[k], a)) for k, a in state['answers'].items()}
    state = {'ignored':{}, **state, 'answers': answers}
    auto = draft(case, state)
    versions = [dict(revision=0, label='Ausgangsentwurf', fields=draft(case, initial()))]
    for row in rows:
        versions.append(dict(detail=detail(row), **{k:row[k] for k in
                             ('revision','label','author','created_at','fields')}))
    return dict(state=state, auto=auto, fields=versions[-1]['fields'], history=versions, revision=len(rows))


def validate(case, state, sources):
    bound = {p['key']:p['revision'] for p in case['photos']}
    bound.update({k:v['revision'] for k,v in state['sources'].items()})
    if any(k not in sources or sources[k].get('stale') or sources[k]['revision'] != digest for k,digest in bound.items()):
        raise ReviewConflict('Source changed')


def load_sources(case, state, resolve):
    sources = {}
    for p in case['photos']:
        item = resolve(p['key'])
        if item['revision'] != p['revision']:
            raise ReviewConflict('Changed study source')
        sources[p['key']] = dict(item, group=p['group'])
    for k, saved in state['sources'].items():
        if k in sources:
            continue
        try:
            item = resolve(k)
            if item['revision'] == saved['revision']:
                sources[k] = item
                continue
        except (ValueError, KeyError, OSError):
            pass
        sources[k] = dict(saved, id=k, stale=True, kind='Geändert', caption='Beleg nicht mehr aktuell')
    return sources


def commit(cmd, author, resolve, *, case=None):
    require(isinstance(cmd, dict) and author.strip(), 'Unknown author or command')
    if case is None:
        case = plan()
    else:
        require(case.get('photo_study') is True, 'Invalid photograph study')
    entity, digest = identity(case)
    with transaction.atomic(using='workbench'), connections['workbench'].cursor() as cur:
        authored._lock_projection(cur)
        cur.execute("SELECT stream FROM workbench.authored_stream WHERE stream IN ('reviews','entities') ORDER BY stream FOR UPDATE")
        journal = authored.Journal('entities')
        before = journal.read()
        rows = history(before, case)
        if cmd.get('plan') != digest or type(cmd.get('revision')) is not int or cmd['revision'] != len(rows):
            raise ReviewConflict('Newer study')
        rows = reopen(rows, resolve)
        if cmd['action'] == 'undo' and len(rows) > 1:
            rows = reopen(rows, resolve, -2)
        state = rows[-1]['state'] if rows else initial()
        expected = cmd['bindings']
        require(isinstance(expected, dict) and len(expected) <= 16, 'Invalid citations')
        if cmd['action'] in ('answer','lead'):
            require(isinstance(cmd['refs'], list) and all(k in expected for k in cmd['refs']), 'Missing binding')
        if cmd['action'] in ('link','unlink','pin','detach','ignore','unignore'):
            require(cmd['key'] in expected, 'Missing binding')
        if cmd['action'] == 'unignore':
            # Removing a past judgment remains possible if the index changed or the
            # record disappeared. Only match the stored revision being withdrawn.
            if not ignored(state,cmd['key'],expected[cmd['key']]):
                raise ReviewConflict('Changed exclusion')
            expected = {k:v for k,v in expected.items() if k != cmd['key']}
        keys = set(state['sources']) | {p['key'] for p in case['photos']} | set(expected)
        if cmd['action'] == 'undo' and len(rows) > 1:
            keys.update(rows[-2]['state']['sources'])
        sources = load_sources(case, state, resolve)
        for k in keys - sources.keys():
            sources[k] = resolve(k)
        if cmd['action'] != 'detach' and any(v.get('stale') for v in sources.values()):
            raise ReviewConflict('Stale evidence')
        if cmd['action'] == 'undo' and len(rows) > 1:
            validate(case, rows[-2]['state'], sources)
        if any(sources[k]['revision'] != rev for k,rev in expected.items()):
            raise ReviewConflict('Changed selection')
        entry = change(case, rows, cmd, sources)
        entry.update(kind='study', entity=entity, plan=digest, revision=len(rows)+1,
                     author=author, created_at=datetime.now(timezone.utc).isoformat(), metadata_adopted=False)
        if not rows:
            entry['source'] = case
        journal.append(before, line(entry))
        return snapshot(case, rows+[entry])


def matches(data, query, record, resolve=None, *, resolver_for=None):
    """Only direct, currently bound findings can reappear in Recherche."""
    studies = {}
    for raw in data.splitlines():
        row = json.loads(raw)
        if row.get('kind') == 'study':
            studies.setdefault(row['entity'], []).append(row)
    result = []
    for entity, rows in studies.items():
        if entity == ENTITY:
            digest = PLAN
        elif rows[0].get('source', {}).get('photo_study'):
            root, digest = identity(rows[0]['source'])
            require(entity == root, 'Invalid photograph study identity')
        else:
            continue
        _validate_history(rows, entity, digest)
        current = resolver_for(rows[0]['source']) if resolver_for else resolve
        result.extend(_matches(reopen(rows, current), entity, query, record, current))
    return result


def _matches(rows, entity, query, record, resolve):
    head = rows[-1]
    state, case = head['state'], rows[0]['source']
    root = case['photos'][0]['key']
    term = query.strip(' "').casefold()
    found = []
    for key, q in questions(case, state).items():
        a = state['answers'].get(key)
        if not a:
            if key not in state['custom']:
                continue
            a = dict(status='open', text='', refs=q['refs'], tags=[], origin=q['origin'])
        if a['status'] != 'deferred':
            found.append((q['title']+' '+a['text'], a['status'], a['refs'], answer_tags(q, a), a['origin']))
    for k, link in state['links'].items():
        for meaning, status in link['meanings'].items():
            found.append((link['label']+' · '+meaning, status, [root,k], [], link['origin']))
        if link['note']:
            found.append((link['label']+' · Notiz · '+link['note'], 'open', [root,k], [], link['origin']))
    result, checked = [], {}
    for text, status, refs, tags, origin in found:
        if not refs:
            continue
        authored_at = rows[origin-1]
        keys = list(dict.fromkeys([root, *refs]))
        citation = ' · '.join(state['sources'][k]['title'] for k in dict.fromkeys(refs))
        haystack = ' '.join([case['label'], state['sources'][root]['title'], citation, text, *tags])
        if record not in keys and not (term and (term in haystack.casefold() or term == entity.casefold())):
            continue
        for k in keys:
            if k not in checked:
                try:
                    checked[k] = resolve(k)['revision'] == state['sources'][k]['revision']
                except (ValueError, KeyError, OSError):
                    checked[k] = False
        if all(checked[k] for k in keys):
            focus = record or refs[0]
            url = (_url('study', focus=focus) if entity == ENTITY
                   else _url('intake', item=root, focus=focus))
            result.append(dict(entity=entity, title=case['label'], text=text, citation=citation,
                               author=authored_at['author'], revision=origin, created_at=authored_at['created_at'],
                               open=status!='supported', url=url))
    return result
