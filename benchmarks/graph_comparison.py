"""Offline comparison of baseline_checks reports with independent staff captures."""
from copy import deepcopy
import html
import json
import re

from archive_research.unit_config import UNITS
from archive_research.web.research import question_search as search

from benchmarks import baseline_checks as baseline

require = baseline._require
BRIGADE = 'brigadebuecher'
UNITS14 = sorted(k for k, unit in UNITS.items() if unit.type != 'mixed')
# G0Render29A decision, G0Check28B replay.
FROZEN = 'c7813a8622762b883403fe32bc1835ce740227262a7a2d28d8195ee7ab934ce7'
OFF = baseline._digest({'graph': False})
LIMITS = dict(direct=search.DIRECT_LIMIT, direct_lookups=search.DIRECT_LOOKUPS,
              additional=search.ADDITIONAL_LIMIT, parents=search.PARENT_LIMIT, hops=search.HOPS,
              lookups_per_hop=search.LOOKUPS_PER_HOP, candidates_per_lookup=search.CANDIDATES_PER_LOOKUP)


def _frozen(raw):
    require(baseline._sha(raw) == FROZEN, 'Wrong frozen G0 replay')
    return json.loads(raw)


def capture_staff(response, context, *, blocked=()):
    """Capture a single staff render independently before closing its response."""
    require(response.status_code == 200 and response.get('Cache-Control') == 'no-store'
            and not any(context.get(k) for k in ('offline', 'cancelled', 'history_unavailable',
                                                 'directory_unavailable', 'warnings')), 'Incomplete staff request')
    body = response.content.decode()
    require('Recherche abgeschlossen' in body and 'Recherche unterbrochen' not in body,
            'Incomplete staff rendering')
    result = context['full_result']
    rows = _ordered(result)
    cards = context['direct'] + context['further']
    sections = re.findall(r'<section>(.*?)</section>', body, re.S)
    marker = '<article class="rs-hit">'
    require(len(sections) == body.count(marker) == len(rows) and len(context['direct']) == len(result['direct'])
            and len(context['further']) == len(result['additional']), 'Missing rendered evidence')
    hits = {card['evidence']['key']: card['hit'] for card in cards}
    steps = [None] * len(result['direct']) + result['additional']
    for card, proof, section, step in zip(cards, rows, sections, steps, strict=True):
        prefix, _, article = section.partition(marker)
        target = re.search(r'<h3><a href="([^"]+)">', article)
        require(card['evidence'] == proof and proof['key'] not in blocked and 'score' in proof and
                target and html.unescape(target[1]) == card['hit']['url'] and
                proof['text'] in html.unescape(article.partition('</article>')[0]), 'Different rendered evidence')
        note = search.year_note(proof)
        require(article.count('<p class="rs-year">') == bool(note)
                and (not note or f'<p class="rs-year"><strong>{note}</strong></p>' in article), 'Different rendered year')
        parents = [hits.get(e['key']) for e in step['path'][:-1]] if step else []
        rendered = [html.unescape(url) for url in re.findall(r'<a href="([^"]+)">', prefix)]
        require(prefix.count('<a ') == len(parents) and None not in parents and card.get('parents', []) == parents
                and rendered == [parent['url'] for parent in parents], 'Different rendered parents')
        scope = step['scope'] if step else None
        paragraphs = [html.unescape(p) for p in re.findall(r'<p>(.*?)</p>', prefix, re.S)]
        expected = []
        if 'observation' in proof:
            reading = proof['observation']
            expected.append(f"Geprüfter Verzeichniseintrag {proof['citation']['year']} · "
                            f"Gebäude {reading['building']} · {reading['dept']} · KSt {reading['kst']}")
        elif scope == 'directory_context':
            require(len(step['path']) == 2 and 'observation' in step['path'][0]
                    and any(other['evidence'] == step['path'][0] for other in context['further']),
                    'Incomplete directory citation')
            expected.append(f"Hinweis aus einem Bericht von {proof['citation']['year']}. "
                            "Der Ort der Tätigkeit ist unbekannt.")
        require(paragraphs == expected, 'Different rendered directory citation')
        notice = ('<small>Über eine geprüfte Verknüpfung gefunden. '
                  'Die Textstelle muss die Suchbegriffe nicht enthalten.</small>')
        require(prefix.count(notice) == int(scope == 'approved_link'), 'Different approved link notice')
    return dict(status=response.status_code, complete=True, response=baseline._sha(response.content),
                result=deepcopy(result))


def _staff(capture, trace, key):
    require(isinstance(capture, dict) and capture.get('status') == 200 and capture.get('complete') is True
            and re.fullmatch('[a-f0-9]{64}', str(capture.get('response', '')))
            and baseline._digest(capture.get('result')) == baseline._digest(trace),
            f'staff/replay mismatch at {key}')


def pinned_inputs(mode, build, units, *, graph, policy, projection, budget, **history):
    """Pin the complete source/revision projection including non-hits, graph and policy."""
    require(mode in ('G0', 'full', 'incremental') and isinstance(build, str) and build.strip(),
            'Missing comparison mode or build')
    require(len(units) == 14 and sorted(units) == UNITS14, 'Invalid panel units')
    for digest in (graph, policy, projection):
        require(isinstance(digest, str) and re.fullmatch('[0-9a-f]{64}', digest), 'Missing graph, projection or policy pin')
    require((graph == OFF) == (mode == 'G0'), 'Graph switch differs')
    require(baseline._digest(budget) == baseline._digest(LIMITS), 'Different comparison budget')
    expected = dict(created_from_scratch=True) if mode == 'full' else {}
    if mode == 'incremental':
        expected = dict(created_from_scratch=True, initial=sorted(set(units) - {BRIGADE}), imported=[BRIGADE],
                        rebuilt=False, repeated_extraction=[], repeat_records=0,
                        repeat_links=0, repeat_reviews=0, rollback_verified=True)
    require(baseline._digest(history) == baseline._digest(expected), 'Invalid build history')
    return dict(mode=mode, build=build, units=sorted(units), graph=graph, policy=policy,
                budget=dict(budget), projection=projection, **history)


def _panel(pins):
    # Reimports are noted per build. The complete, ordered source digest
    # (including non-hits) must still agree before comparing outcomes.
    return {k:v for k,v in pins['panel'].items() if k != 'changed_imports'}


def _checked(pins, frozen):
    require(_panel(pins) == _panel(frozen['pins']) and
            all(pins.get(k) == frozen['pins'][k] for k in ('topics', 'journals')),
            'Different frozen panel, topics or journals')
    require(re.fullmatch('[0-9a-f]{64}', pins.get('code_sha256', '')), 'Missing installed code')
    current = pins.get('comparison')
    require(isinstance(current, dict) and {'mode', 'build', 'units', 'projection', 'graph', 'policy', 'budget'} <= current.keys()
            and current == pinned_inputs(**current), 'Invalid comparison pins')
    require(sorted(pins['environment']['units']) == current['units']
            == sorted(frozen['pins']['environment']['units']), 'Unit scope differs')
    return current


def resume(output, pins, current, *, frozen_replay):
    """The caller supplies current() reading live pins before each resume."""
    _checked(pins, _frozen(frozen_replay))
    require(pins == current(), 'Stale comparison inputs')
    report = baseline._resume(output, pins)
    staff = report.setdefault('staff', {})
    require(list(staff) == list(report['traces']), 'Missing staff capture')
    for key, trace in report['traces'].items():
        _staff(staff[key], trace, key)
    return report


def _validate(report, mode, frozen):
    body = {k: v for k, v in report.items() if k != 'checksum'}
    require(report.get('checksum') == baseline._digest(body), 'Damaged comparison evidence')
    require(report['complete'] is True and report['scored'] is False, 'Incomplete or scored trace')
    pins = report['pins']
    run = _checked(pins, frozen)
    require(run['mode'] == mode, 'Wrong comparison mode')
    topics = pins['topics']
    ids = [f'Q{i:02d}' for i in range(1, 96)]
    require([t['id'] for t in topics] == ids and all(list(report[k]) == ids
            for k in ('traces', 'profiles', 'staff')), 'Missing or out-of-order questions')
    for topic in topics:
        key = topic['id']
        trace = report['traces'][key]
        _staff(report['staff'][key], trace, key)
        require(trace['topic'] == topic, f'Wrong topic at {key}')
        if mode == 'G0':
            require(baseline._digest(trace) == baseline._digest(frozen['traces'][key]),
                    f'Frozen G0 drift at {key}')
        require(trace['budget'] == dict(run['budget'], lookups=len(trace['trace']))
                and 0 < len(trace['trace']) <= LIMITS['direct_lookups'] + LIMITS['hops'] * LIMITS['lookups_per_hop']
                and len(trace['direct']) <= LIMITS['direct'] and len(trace['additional']) <= LIMITS['additional']
                and len(trace['trace']) == len(report['profiles'][key]), f'Budget mismatch at {key}')
    require(report['probe'] == report['traces']['Q41'] and report['group_lead'] is True,
            'Named group probe differs')
    # Import clocks and database names belong to each independent installation.
    env = pins['environment']
    units = {name: {k: v for k, v in row.items() if k != 'imported'}
             for name, row in env['units'].items()}
    common = {k: v for k, v in pins.items() if k != 'comparison'}
    common['panel'] = _panel(pins)
    common['environment'] = dict(env, units=units)
    common['environment'].pop('database', None)
    return dict(common, projection=run['projection'], policy=run['policy'], budget=run['budget'])


def _ordered(trace):
    return trace['direct'] + [item['path'][-1] for item in trace['additional']]


def compare(g0, full, incremental, *, frozen_replay):
    """Compare one triplet. Evidence changes are leads pending human verification."""
    frozen = _frozen(frozen_replay)
    inputs = [_validate(report, mode, frozen) for report, mode in
              zip((g0, full, incremental), ('G0', 'full', 'incremental'))]
    require(inputs[0] == inputs[1] == inputs[2], 'Comparison inputs differ')
    left, right = (r['pins']['comparison'] for r in (full, incremental))
    require(left['build'] != right['build'], 'G1 builds must be independent')
    require(left['graph'] == right['graph'], 'G1 graph contents differ')
    changes = {}
    for key, trace in full['traces'].items():
        other = incremental['traces'][key]
        for field in ('direct', 'additional', 'trace', 'budget'):
            require(baseline._digest(trace[field]) == baseline._digest(other[field]),
                    f'First G1 mismatch at {key} in {field}')
        original = g0['traces'][key]
        if original != trace:
            before, after = _ordered(original), _ordered(trace)
            old, new = ([item['key'] for item in rows] for rows in (before, after))
            changes[key] = dict(added=[k for k in new if k not in old],
                                lost=[k for k in old if k not in new],
                                reordered=[k for k in old if k in new] != [k for k in new if k in old],
                                changed=[k for k in old if k in new and before[old.index(k)] != after[new.index(k)]],
                                paths_changed=original['additional'] != trace['additional'],
                                lookups_changed=original['trace'] != trace['trace'])
    imports = {r['pins']['comparison']['mode']:r['pins']['panel'].get('changed_imports', [])
               for r in (g0,full,incremental)}
    return dict(identical_g1=95, unreviewed_deltas=changes, changed_imports=imports)


def projection_digests(connection, *, enabled):
    """Stream ordered rows from the same isolated transaction as the benchmark.

    Proof tokens cover both witnesses, selectors, revisions and decisions. The
    separate policy pin binds the exact review decisions and copy/hold inputs.
    """
    import hashlib
    require(connection.alias == 'workbench' and connection.in_atomic_block, 'Missing snapshot')
    with connection.cursor() as cur:
        cur.execute("SELECT current_database(),inet_server_addr(),current_setting('listen_addresses')")
        name, address, listen = cur.fetchone()
        require(address is None and not listen and name.startswith('archive_workbench_test_'),
                'Expected disposable offline database')
        cur.execute("SELECT to_regclass('workbench.graph_fact'),to_regclass('workbench.graph_dependency')")
        require(tuple(v is not None for v in cur.fetchone()) == (enabled,enabled), 'Wrong graph projection')
    def fingerprint(queries):
        result = hashlib.sha256()
        for sql in queries:
            result.update(sql.encode()+b'\n')
            with connection.connection.cursor(name='comparison_bind') as cur:
                cur.itersize=1024
                cur.execute(sql)
                for row in cur:
                    result.update(json.dumps(row,ensure_ascii=False,allow_nan=False,
                                             sort_keys=True,separators=(',',':')).encode()+b'\n')
        return result.hexdigest()
    projection = fingerprint(['SELECT unit,kind,record_key,content_sha256 FROM workbench.record ORDER BY 1,2,3'])
    graph = fingerprint([
        'SELECT unit,kind,record_key,revision,bucket,proof,citation FROM workbench.graph_fact ORDER BY 1,2,3,5,6',
        'SELECT unit,parent,kind,record_key FROM workbench.graph_dependency ORDER BY 1,2,3,4',
    ]) if enabled else OFF
    return dict(projection=projection,graph=graph)
