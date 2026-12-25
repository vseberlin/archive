"""Private, read-only projection of documented relationships from the pinned replay."""

from collections import Counter, defaultdict
from datetime import datetime
from hashlib import file_digest, sha256
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from time import perf_counter
from zipfile import ZipFile


MAX_DEGREE = 40
DOCUMENT_KINDS = {'catalogue.objects', 'extract.catalogue_record', 'passage'}


def _digest(value):
    value = value.removeprefix('sha256:') if isinstance(value, str) else ''
    return value if re.fullmatch('[0-9a-f]{64}', value) else ''


def _locator(value):
    if not isinstance(value, dict):
        return False
    path = value.get('path')
    return bool(value.get('root') in {'holdings', 'research'} and _digest(value.get('sha256'))
                and isinstance(path, str) and '\\' not in path
                and all(part not in ('', '.', '..') for part in path.split('/')))


def _serialize(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def _encoded_sha(value):
    return sha256(_serialize(value).encode()).hexdigest()


def _save(path, lines):
    with NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            for line in lines:
                handle.write(line + '\n')
            handle.close()
            # A concurrent run or prior receipt must never be replaced.
            path.hardlink_to(temporary)
        finally:
            temporary.unlink(missing_ok=True)


def _source(row):
    payload = row['payload']
    meta = payload.get('metadata') or {}
    if row['kind'] == 'extract.catalogue_paths':
        return {'sha256': payload['content'].get('sha256'), 'path': payload['content'].get('source_path')}
    if row['unit'] == 'tfa' and row['kind'] == 'catalogue.objects':
        return {'sha256': meta.get('master_sha256'), 'path': meta.get('master_relative_path')}
    return payload.get('source') or {}


def _identifiers(row):
    payload = row['payload']
    return {row['key'], *(payload.get(k) for k in ('page_key', 'object_key', 'region_key', 'prior_record'))} - {None, ''}


def _byte_leaves(row):
    source = _source(row)
    meta = row['payload'].get('metadata') or row['payload'].get('content') or {}
    hashes = [source.get('sha256'), meta.get('master_sha256'), meta.get('access_sha256')]
    return {(digest, source.get('page'), source.get('frame') or 0)
            for val in hashes if (digest := _digest(val))}


def _image_digests(row):
    payload = row['payload']
    return {digest for value in (payload.get('raster_sha256'), (payload.get('crop') or {}).get('member_sha256'))
            if (digest := _digest(value))}


def _restrictions(row):
    payload = row['payload']
    scope = [payload, *(payload.get(field) or {} for field in
                         ('source', 'content', 'metadata', 'crop', 'result', 'caption_result', 'catalogue'))]
    if any(not isinstance(group, dict) for group in scope):
        return {'unknown restriction scope'}
    return {str(group[key]) for group in scope
            for key in ('access_restriction', 'representation_access_restriction') if group.get(key)}


class Withheld:
    """Use exact source identities only for exclusion. They never create edges."""

    def __init__(self, keys):
        self.keys = set(keys)
        self.leaves = set()
        self.images = set()
        self.carrier_digests = set()
        self.whole_digests = set()

    def include(self, row, *, crop_only=False):
        if not crop_only:
            leaves = _byte_leaves(row)
            self.leaves.update(leaves)
            self.carrier_digests.update(digest for digest, page, _ in leaves if page is not None)
            self.whole_digests.update(digest for digest, page, _ in leaves if page is None)
        self.images.update(_image_digests(row))

    def blocks(self, row):
        leaves = _byte_leaves(row)
        # A carrier with a withheld leaf is itself withheld from graph paths.
        images = _image_digests(row)
        return bool(self.keys & _identifiers(row) or self.leaves & leaves or
                    images & (self.images | self.whole_digests) or
                    any((digest, None, frame) in self.leaves or
                        (page is None and digest in (self.carrier_digests | self.images))
                        for digest, page, frame in leaves))


class Graph:
    def __init__(self, withheld):
        self.withheld = withheld
        self.edges = []
        self.nodes = {}
        self.adjacency = defaultdict(list)
        self.rejections = defaultdict(Counter)

    def reject(self, unit, reason):
        self.rejections[unit][reason] += 1

    def link(self, source, target, relation, proof, *, decision=None):
        for row in (source, target):
            if not _digest(row['revision_hash']) or _restrictions(row) - {'publication blocked'}:
                self.reject(source['unit'], 'invalid_or_restricted_endpoint')
                return False
            if self.withheld.blocks(row):
                self.reject(source['unit'], 'benchmark_dismissal_or_copy_endpoint')
                return False
        if source['key'] == target['key'] or not _locator(proof):
            self.reject(source['unit'], 'missing_located_proof')
            return False
        edge = dict(source=source['key'], target=target['key'], relation=relation, locator=proof,
                    source_revision=source['revision_hash'], target_revision=target['revision_hash'],
                    local_access_only=True)
        if decision:
            edge['authored_review'] = {field: decision[field] for field in ('revision', 'created_at', 'binding')}
        index = len(self.edges)
        self.edges.append(edge)
        for origin, dest in ((source, target), (target, source)):
            key = origin['key']
            self.nodes[key] = origin
            self.adjacency[key].append((dest['key'], index))
        return True

    def paths(self, start):
        """Visit at most two edges, preserving each recorded direction in the output."""
        seen = {start}
        frontier = [(start, [])]
        for _ in range(2):
            following = []
            for key, path in frontier:
                neighbors = self.adjacency[key]
                if len(neighbors) > MAX_DEGREE:
                    continue
                for dest, edge in neighbors:
                    if dest in seen:
                        continue
                    seen.add(dest)
                    next_path = [*path, edge]
                    following.append((dest, next_path))
                    yield self.nodes[dest], next_path
            frontier = following


def _load_panel(root, reference):
    pins = reference['pins']
    body = {key: value for key, value in reference.items() if key != 'checksum'}
    topics = pins['topics']
    if (reference['checksum'] != _encoded_sha(body) or not reference['complete'] or reference['scored']
            or len(topics) != 95 or sum(len(topic['seeds']) for topic in topics) != 38
            or set(reference['traces']) != {topic['id'] for topic in topics}
            or any(reference['traces'][topic['id']]['topic'] != topic for topic in topics)):
        raise ValueError('Expected the complete, unscored pinned 95-question replay')
    path = root / 'retained' / 'search-expansion-20261221-evidence.zip'
    with path.open('rb') as handle:
        if file_digest(handle, 'sha256').hexdigest() != pins['panel']['archive_sha256']:
            raise ValueError('Wrong frozen evidence archive')
        with ZipFile(handle) as archive:
            data = archive.read('panel.json')
    if sha256(data).hexdigest() != pins['panel']['panel_sha256']:
        raise ValueError('Wrong frozen panel')
    return json.loads(data)['questions']


def _rows(workbench_records, predicate, parameters=(), *, full_text=False):
    text = 'search_text' if full_text else "''"
    return workbench_records._rows('workbench', f"""
        SELECT unit, kind, record_key AS key, payload::text, {text} AS text,
               content_sha256 AS revision_hash FROM workbench.record
        WHERE {predicate} ORDER BY unit, kind, record_key
    """, parameters)


def _validated_snapshot(reference):
    from django.db import connections
    from archive_research.web.history.authored import Journal

    connection = connections['workbench']
    with connection.cursor() as cursor:
        cursor.execute("""SELECT current_database(), inet_server_addr(), current_setting('transaction_read_only'),
                                 current_setting('listen_addresses')""")
        database, address, readonly, listen = cursor.fetchone()
        environment = reference['pins']['environment']
        if (database != 'archive_workbench_test_recovered' or database != environment['database']
                or address is not None or listen or readonly != 'on' or not connection.in_atomic_block):
            raise RuntimeError('Graph trial requires the pinned read-only disposable PostgreSQL snapshot')
        cursor.execute('SELECT unit, imported_at, source_counts::text FROM workbench.unit_import ORDER BY unit')
        units = {}
        for unit, imported_at, counts in cursor.fetchall():
            expected = environment['units'][unit]
            units[unit] = json.loads(counts)
            if units[unit] != expected['counts'] or imported_at != datetime.fromisoformat(expected['imported']):
                raise RuntimeError(f'Projection does not match pinned import for {unit}')
    if set(units) != set(environment['units']) or len(units) != 14:
        raise RuntimeError('Graph trial requires all fourteen pinned collections')
    needed = reference['pins']['journals']
    history = {name: bytes(Journal(name).read()) for name in needed}
    if any(dict(events=len(data.splitlines()), sha256=sha256(data).hexdigest()) != needed[name]
           for name, data in history.items()):
        raise RuntimeError('Authored records do not match frozen replay')
    return units, history


def _current_located(corpus, row):
    from archive_research.web.research.evidence_search import located

    raw = dict(row)
    try:
        current = corpus.resolve(raw)
        return current and located(current)
    except (ValueError, KeyError, TypeError):
        return None


def _build_graph(reference, cases, history, store, corpus):
    from archive_research.workbench_inputs import _key
    from archive_research.web.history import caption_review
    from archive_research.web.search import archive_search, historical, workbench_records

    photo_filter = f"(unit='tfa' AND {historical.OBJECT_SQL})"
    page_filter = f"(unit='wf-sender' AND kind='page' AND {historical.visual_sql('record')})"
    crop_filter = ("unit='wf-sender' AND kind='region' AND payload->>'method'='wf-figure'"
                   f" AND {historical.visual_sql('record')}")
    print('Graph building eligible photo, page and region sets', flush=True)
    photos = {row['key']: row for row in _rows(workbench_records, photo_filter)}
    pages = {row['key']: row for row in _rows(workbench_records, page_filter)}
    crops = {row['key']: row for row in _rows(workbench_records, crop_filter)}
    targets = {case['target'] for case in cases}
    withheld = Withheld(targets | {case['source'] for case in cases})
    for record in map(json.loads, history['entities'].splitlines()):
        if record.get('kind') == 'study':
            withheld.keys.update((record.get('state') or {}).get('ignored', {}))
    for key in withheld.keys & photos.keys():
        withheld.include(photos[key])
    for key in withheld.keys - photos.keys() - targets:
        row = crops.get(key) or archive_search.lookup(key)
        if row:
            withheld.include(row)
    for name in targets:
        page = pages.get(_key('wf-sender', 'page', name))
        if not page:
            raise RuntimeError('A withheld benchmark target has no eligible page binding')
        withheld.keys.add(page['key'])
        withheld.include(page)
    withheld_page_keys = {row['payload']['page_key'] for row in pages.values() if withheld.blocks(row)}
    for crop in crops.values():
        if crop['payload']['page_key'] in withheld_page_keys:
            withheld.include(crop, crop_only=True)
    graph = Graph(withheld)
    considered = defaultdict(Counter)

    def add(source, target, relation, proof, *, decision=None):
        considered[source['unit']][relation] += 1
        return graph.link(source, target, relation, proof, decision=decision)

    # The import verified the exact selected TFA master and declares its object in
    # each passage. The shared TEXT_SQL repeats that owner/path/digest check now.
    for row in _rows(workbench_records,
                     f"unit='tfa' AND kind='passage' AND {historical.TEXT_SQL} AND search_text<>''"):
        owner = photos.get(row['payload'].get('object_key'))
        if owner:
            add(row, owner, 'reading_of', row['payload'].get('result'))
        else:
            graph.reject('tfa', 'missing_eligible_photo_owner')

    accepted_crops, accepted_passages = set(), set()
    # A parsed source locator ties each WF crop to an exact current PDF leaf.
    # Unreviewed regions provide geometry only, never a caption or identity.
    for crop in crops.values():
        payload = crop['payload']
        page = pages.get(_key('wf-sender', 'page', payload['page_key']))
        wrapped = workbench_records._with_geometry(dict(crop), workbench_records._same_source_page(payload, page))
        if (not wrapped['box_percent'] or page['payload'].get('coordinate_space') != payload.get('coordinate_space')
                or page['payload'].get('object_key') != payload.get('object_key')
                or not _locator(payload.get('crop')) or not _digest(payload['crop'].get('member_sha256'))):
            graph.reject('wf-sender', 'invalid_crop_or_parent_binding')
            continue
        if add(page, crop, 'contains_crop', payload.get('result')):
            accepted_crops.add(crop['key'])

    # Complete native-page bindings plus exact direct-source and reviewed-line
    # bindings. Nearby, unreviewed caption suggestions never become caption edges.
    direct_keys = {item['key'] for trace in reference['traces'].values() for item in trace['direct'][:3]
                   if item['unit'] == 'wf-sender' and item['kind'] == 'passage'}
    reviewed = store._index
    caption_keys = {keys[1] for kind, keys in reviewed if kind == 'relationship'}
    prefix = _key('wf-sender', 'passage', 'native')[:-1]
    native = _rows(workbench_records, f"""
        unit='wf-sender' AND kind='passage' AND record_key>=%s AND record_key<%s AND {historical.TEXT_SQL}
    """, [prefix + ',', prefix + ']'])
    chosen = archive_search.documents(sorted(direct_keys | caption_keys))
    corpus.prepare(chosen.values())
    for row in {**{item['key']: item for item in native}, **chosen}.values():
        payload = row['payload']
        page = pages.get(_key('wf-sender', 'page', payload.get('page_key')))
        bound = workbench_records._same_source_page(payload, page)
        if (not bound or payload.get('object_key') != bound['payload'].get('object_key')
                or payload.get('coordinate_space') != bound['payload'].get('coordinate_space')
                or ('box_pdf_pt_xyxy' in payload and not workbench_records._box_percent(
                    payload['box_pdf_pt_xyxy'], bound['payload'].get('pdf_dimensions_pt')))
                or (row['key'] in chosen and not _current_located(corpus, row))):
            graph.reject('wf-sender', 'invalid_stale_or_restricted_passage')
            continue
        if add(bound, row, 'contains_passage', payload.get('result')):
            accepted_passages.add(row['key'])

    # WF pages carry the representation and owner resolved by the original
    # source-map import. Require the exact independently indexed catalogue binding.
    issues = {row['key']: row for row in _rows(workbench_records,
                                              f"unit='wf-sender' AND {historical.OBJECT_SQL}")}
    bindings = defaultdict(list)
    for row in _rows(workbench_records, f"""
        unit='wf-sender' AND kind='catalogue_binding' AND {historical.visual_sql('record')}
    """):
        payload = row['payload']
        source = payload['source']
        if source.get('representation') not in historical.MASTERS:
            continue
        owner = issues.get(payload.get('object_key'))
        if not owner:
            graph.reject('wf-sender', 'missing_eligible_issue_owner')
            continue
        binding = (owner['key'], source['path'], source['sha256'], source['representation'])
        bindings[binding].append(row)
    for binding, records in bindings.items():
        if len(records) != 1:
            graph.reject('wf-sender', 'ambiguous_issue_representation')
            continue
        row = records[0]
        add(issues[binding[0]], row, 'has_representation', row['payload'].get('result'))
    for page in pages.values():
        payload = page['payload']
        source = payload['source']
        binding = (payload.get('object_key'), source['path'], source['sha256'], source.get('representation'))
        records = bindings.get(binding, ())
        if len(records) == 1 and type(source.get('page')) is int and source['page'] > 0:
            add(records[0], page, 'has_page', payload.get('result'))
        else:
            graph.reject('wf-sender', 'missing_or_ambiguous_page_representation')

    # Locate representation edges through the explicit finding-aid identities.
    # Require the selected file's exact locator and the same declared object.
    descriptions = defaultdict(list)
    for row in _rows(workbench_records, f"kind='extract.catalogue_record' AND {historical.TEXT_SQL}"):
        payload = row['payload']
        source = payload.get('source') or {}
        group = (row['unit'], payload['content'].get('record_key'), source.get('path'), source.get('sha256'))
        if all(group) and _locator(source):
            descriptions[group].append(row)
        else:
            graph.reject(row['unit'], 'unverified_selected_file_locator')
    for row in _rows(workbench_records, historical.FILE_SQL):
        content = row['payload']['content']
        group = (row['unit'], content.get('record_key'), content.get('source_path'), content.get('sha256'))
        if not all(group) or content.get('role') not in (*historical.MASTERS, *historical.BOOKS):
            continue
        owners = descriptions.get(group, ())
        if len(owners) == 1:
            add(owners[0], row, 'has_representation', row['payload'].get('result'))
        elif owners:
            graph.reject(row['unit'], 'ambiguous_catalogue_identity')

    # Reviewed records are only proposals until the shared readers revalidate
    # the current crop, page, line and pair bindings. Old case prose is excluded.
    loaded_crops = {}
    for (kind, keys), records in reviewed.items():
        if kind not in ('relationship', 'match'):
            continue
        record = records[-1]
        crop_key = keys[0] if kind == 'relationship' else keys[1]
        crop = crops.get(crop_key)
        other = chosen.get(keys[1]) if kind == 'relationship' else photos.get(keys[0])
        if not crop or not other:
            graph.reject('wf-sender', 'review_endpoint_missing_or_ineligible')
            continue
        if withheld.blocks(crop) or withheld.blocks(other):
            graph.reject('wf-sender', 'review_benchmark_dismissal_or_copy_endpoint')
            continue
        if crop_key not in accepted_crops or (kind == 'relationship' and keys[1] not in accepted_passages):
            graph.reject('wf-sender', 'review_parent_page_link_unverified')
            continue
        if crop_key not in loaded_crops:
            loaded_crops[crop_key] = workbench_records.get_crop(crop_key)
        loaded = loaded_crops[crop_key]
        if not loaded or loaded['digest'] != crop['revision_hash'] or not loaded['box_percent']:
            graph.reject('wf-sender', 'stale_or_unlocated_review_crop')
            continue
        if kind == 'relationship':
            line = next((line for line in loaded['captions'] if line['key'] == other['key']), None)
            if not line or line['digest'] != other['revision_hash'] or not _current_located(corpus, other):
                graph.reject('wf-sender', 'stale_or_unlocated_review_line')
                continue
            state = caption_review.line_state(store, loaded, line)['relationship']
            decision = caption_review.current(state)
            supported = decision.get('role') == 'caption'
            proof = loaded['payload'].get('caption_result')
            source, target, relation = other, crop, 'caption_of'
        else:
            state = caption_review.pair_state(store, other, loaded)
            decision = caption_review.current(state)
            supported = decision.get('status') == 'accepted'
            proof = loaded['payload'].get('result')
            source, target, relation = crop, other, 'reproduces'
        if supported and decision['revision'] == record['revision']:
            add(source, target, relation, proof, decision=decision)
        else:
            graph.reject('wf-sender', 'stale_rejected_or_unconfirmed_review')
    return graph, considered


def _interleave(left, right, limit):
    """Share the existing candidate budget while keeping index order within its source."""
    result = []
    seen = set()
    for i in range(max(len(left), len(right))):
        for stream in (left, right):
            if i < len(stream) and stream[i]['key'] not in seen:
                result.append(stream[i])
                seen.add(stream[i]['key'])
                if len(result) == limit:
                    return result
    return result


def _evaluate(reference, graph, corpus):
    from archive_research.web.research import question_search, wf_directory
    from archive_research.web.search import archive_search

    results = {}
    for topic in reference['pins']['topics']:
        started = perf_counter()
        original = reference['traces'][topic['id']]
        policy = corpus.policy(topic)
        seen = {tuple(item['source']) if isinstance(item['source'], list) else item['source']
                for item in original['direct']}
        known = {item['key'] for item in original['direct']}
        known.update(step['path'][-1]['key'] for step in original['additional'])
        binding_mismatch = 0
        reached, same_source = {}, 0
        for parent in original['direct'][:3]:
            origin = graph.nodes.get(parent['key'])
            if not origin:
                continue
            if origin['revision_hash'] != parent['revision']:
                binding_mismatch += 1
                continue
            for row, path in graph.paths(origin['key']):
                if row['kind'] not in DOCUMENT_KINDS or row['key'] in known or policy(row):
                    continue
                repeated_photo = (row['kind'] == 'catalogue.objects' and row['unit'] == 'tfa'
                                  and any(graph.edges[index]['relation'] == 'reproduces' for index in path))
                if repeated_photo or corpus.identity(row) in seen:
                    same_source += 1
                    continue
                reached.setdefault(row['key'], {}).setdefault(origin['key'], path)
                if len(reached) == question_search.CANDIDATES_PER_LOOKUP:
                    break
            if len(reached) == question_search.CANDIDATES_PER_LOOKUP:
                break
        graph_time = perf_counter() - started
        direct_lookups = sum(step['hop'] == 0 for step in original['trace'])
        result = original
        status = 'identical_no_independent_graph_candidate'
        admitted = []
        evaluated_seconds = 0.0
        if reached and len(original['trace']) <= direct_lookups:
            status = 'independent_graph_candidate_without_shared_recursive_slot'
        elif reached:
            status = 'shared_recursive_replay'
            started = perf_counter()
            rows = archive_search.documents(reached)
            if not all(rows[key]['revision_hash'] == graph.nodes[key]['revision_hash'] for key in rows):
                raise RuntimeError('Graph candidate revision changed inside the frozen snapshot')
            calls = 0
            injected = {}
            directory = wf_directory.snapshot()
            if not directory or not directory[1]:
                raise RuntimeError('Frozen directory unavailable for shared engine')

            def observe(search):
                def with_graph(query, *, limit, exclude, **options):
                    nonlocal calls
                    calls += 1
                    indexed = search(query, limit=limit, exclude=exclude, **options)
                    index = calls - 1
                    if index >= len(original['trace']):
                        return indexed
                    pinned = original['trace'][index]
                    if pinned['hop'] != 1 or pinned['query'] != query:
                        return indexed
                    # The engine may group several parent witnesses for one lookup.
                    # Supply a candidate only if its graph path supports every witness
                    # it could be credited to by this shared screening call.
                    parents = {path[-1]['key'] for path in pinned.get('parents', [pinned['parent']]) if path}
                    if not parents:
                        return indexed
                    indexed_keys = {row['key'] for row in indexed}
                    eligible = [rows[key] for key, origins in reached.items()
                                if key in rows and key not in indexed_keys and parents <= origins.keys()]
                    corpus.prepare(eligible)
                    added = [row for row in eligible if not exclude(row)]
                    merged = _interleave(indexed, added, limit)
                    injected[index] = {row['key'] for row in merged if row['key'] not in indexed_keys}
                    return merged
                return with_graph

            result = question_search.research(topic, corpus, directory[1], observe=observe)
            if result['direct'] != original['direct']:
                raise RuntimeError('Graph trial changed the pinned direct results')
            allocated = set()
            for index, keys in injected.items():
                step = result['trace'][index]
                paths = step.get('parents', [step['parent']])
                witnesses = step.get('accepted_parent_indexes', [0] * len(step['accepted']))
                for item, witness in zip(step['accepted'], witnesses, strict=True):
                    key = item['key']
                    if key in keys:
                        parent_key = paths[witness][-1]['key']
                        if parent_key not in reached[key]:
                            raise RuntimeError('Shared engine admitted an orphan graph candidate')
                        allocated.add((key, parent_key))
            admitted = [item for item in result['additional']
                        if (item['path'][-1]['key'], item['path'][-2]['key']) in allocated]
            evaluated_seconds = perf_counter() - started
        results[topic['id']] = dict(cohort=topic['kind'], status=status, direct_unchanged=True,
                                   independent_candidate_paths=reached, shared_graph_candidates=admitted,
                                   binding_mismatches=binding_mismatch, duplicate_source_paths=same_source,
                                   graph_seconds=round(graph_time, 6), replay_seconds=round(evaluated_seconds, 6),
                                   baseline_additional=len(original['additional']),
                                   trial_additional=len(result['additional']))
    return results


def run(root, reference):
    """Build and evaluate inside the caller's guarded, pinned read-only snapshot."""
    from archive_research.web.history.caption_review import configured_store
    from archive_research.web.research.evidence_search import Corpus

    root = Path(root)
    output = root / 'graph'
    if output.resolve() != output or not output.is_dir() or output.stat().st_mode & 0o077:
        raise RuntimeError('Expected an existing private sandbox graph directory')
    if any(output.iterdir()):
        raise FileExistsError('Preserve the previous graph trial and use an empty directory')
    started = perf_counter()
    cases = _load_panel(root, reference)
    units, history = _validated_snapshot(reference)
    store = configured_store()
    if store is None:
        raise RuntimeError('Current frozen review bindings are unavailable')
    from benchmarks import baseline_checks

    histories, audit, dismissed = baseline_checks._scan()
    if histories != reference['pins']['journals'] or audit != reference['pins']['audit']:
        raise RuntimeError('Study citation or dismissal bindings differ from the frozen replay')
    corpus = Corpus(store, dismissed=dismissed)
    graph, considered = _build_graph(reference, cases, history, store, corpus)
    print('Graph projection', len(graph.nodes), 'nodes', len(graph.edges), 'links', flush=True)
    built = perf_counter()
    results = _evaluate(reference, graph, corpus)
    counts = defaultdict(Counter)
    for edge in graph.edges:
        counts[graph.nodes[edge['source']]['unit']][edge['relation']] += 1
    per_unit = {unit: dict(indexed_rows=sum(unit_counts.values()),
                           input_kinds={k: v for k, v in unit_counts.items()
                                        if k in DOCUMENT_KINDS | {'page', 'region', 'extract.catalogue_paths',
                                                                  'catalogue_binding'}},
                           considered=dict(considered[unit]), accepted=dict(counts[unit]),
                           quarantined=dict(graph.rejections[unit]))
                for unit, unit_counts in units.items()}
    states = Counter(row['status'] for row in results.values())
    independent = sum(bool(row['independent_candidate_paths']) for row in results.values())
    hits = sum(bool(row['shared_graph_candidates']) for row in results.values())
    def node_line(row):
        payload = row['payload']
        return dict(key=row['key'], unit=row['unit'], kind=row['kind'], revision=row['revision_hash'],
                    location=_source(row), proof=payload.get('result'),
                    access_restrictions=sorted(_restrictions(row)),
                    page_key=payload.get('page_key'), box_pdf_pt_xyxy=payload.get('box_pdf_pt_xyxy'))

    _save(output / 'nodes.jsonl', (_serialize(node_line(graph.nodes[key])) for key in sorted(graph.nodes)))
    _save(output / 'edges.jsonl', (_serialize(dict(edge, id=index)) for index, edge in enumerate(graph.edges)))
    metrics = dict(reference_sha256=reference['checksum'], panel_questions=95, photo_seeds=38, units=per_unit,
                   build_seconds=round(built-started, 3), evaluation_seconds=round(perf_counter()-built, 3),
                   nodes=len(graph.nodes), edges=len(graph.edges),
                   cross_unit_edges=sum(graph.nodes[edge['source']]['unit'] != graph.nodes[edge['target']]['unit']
                                        for edge in graph.edges),
                   status_counts=dict(states), bounds=dict(direct_parents=3, edges=2, degree=MAX_DEGREE),
                   independent_candidate_questions=independent, questions_with_shared_admissions=hits,
                   identical_without_candidates=states['identical_no_independent_graph_candidate'],
                   evidence_quality='unscored; no blinded review',
                   automatic_entity_graph='not run', questions=results)
    _save(output / 'metrics.json', [json.dumps(metrics, ensure_ascii=False, sort_keys=True, indent=2)])
    summary = [
        '# Existing archive relationships · private offline trial', '',
        f"Projected {metrics['edges']:,} directed edges and {metrics['nodes']:,} endpoints across 14 counted collections.",
        f"The graph retains {metrics['cross_unit_edges']:,} cross-collection links after exclusions.",
        f'{independent}/95 questions reached a graph endpoint outside the existing direct sources under the traversal limits.',
        f'{hits}/95 questions admitted a graph candidate through the shared recursive search path.',
        f"{metrics['identical_without_candidates']}/95 questions reused the pinned A trace because the graph supplied no independent candidate.",
        f"Build took {metrics['build_seconds']:.2f} s and evaluation took {metrics['evaluation_seconds']:.2f} s.", '',
        '| Collection | Accepted edges by relation | Quarantined candidates |', '|---|---|---:|',
    ]
    for unit, stats in sorted(per_unit.items()):
        relations = ', '.join(f'{name} {count:,}' for name, count in sorted(stats['accepted'].items())) or '0'
        summary.append(f"| {unit} | {relations} | {sum(stats['quarantined'].values()):,} |")
    summary.extend([
        '', 'The edge graph uses the pinned database and the frozen panel. It can be rebuilt in the same read-only environment.',
        'It records selected finding-aid representations, TFA object readings, WF issue representations and page maps, WF crop geometry,',
        'native and selected WF passage locations, and current explicitly reviewed WF caption or reprint bindings when eligible.',
        'Some WF passages were selected from the first three direct results for each test question. Coverage depends on this panel.',
        'Review checks include both endpoints. Benchmark answers, seed relationships, exact copies and dismissed sources are screened in both directions.',
        'Withholding affects the graph. The underlying documents remain available through archive search.',
        'Hashes only verify known bindings or screen copies. This trial creates no links from names, image similarity or other technical matches.',
        'The graph retains archived PDF leaf and crop geometry. A reprint establishes reproduction alone.',
        'The trial leaves unreviewed caption suggestions, proposed entities, unverified derivative relationships and unsupported local links unprojected.',
        'Independent candidates need an existing recursive lookup to enter the shared engine. A question with no such lookup remains untested for graph follow-up.',
        'Historical usefulness, missed links and entity quality require independent review. This run measures projection and bounded reach, and does not score new historical facts.',
    ])
    _save(output / 'report.md', summary)
    return metrics
