"""Small, read-only joins across the imported collections and current review history."""
from contextlib import ExitStack
from itertools import chain, islice, zip_longest
import json
from pathlib import PurePosixPath
from urllib.parse import urlencode
import re

from django.urls import reverse

from archive_research.runpod_returns import NAME as RETURN_NAME
from archive_research.unit_config import UNIT_FOLDERS, UNITS, catalogue, label
from archive_research.workbench_inputs import _key
from ..ui import baseline
from ..history import caption_review
from . import workbench_records as search
from .archive_neighbors import get_vector
from .inventory import inventory_pattern, inventory_term, photo_number
from ..research import page_readings
from . import historical, text_evidence
from .vector_bindings import vector_is_current, vector_target_join
from ..links import _media_url, _url

LABELS = {'catalogue.objects': 'Katalog', 'extract.catalogue_paths': 'Findmittel',
          'extract.catalogue_record': 'Katalog', 'extract.native_text': 'PDF-Text',
          'extract.directory_candidate': 'Verzeichniseintrag · Vorschlag',
          'extract.trial_ocr': 'Frühere OCR · Varianten',
          'extract.ocr_excerpt': 'KI-Lesung · Ausschnitt · ungeprüft',
          'extract.historical_trial': 'Früherer Extraktionsversuch',
          'extract.document_excerpt': 'Dokumentauszug',
          'extract.regional_comparison': 'Textausschnitt · Vergleichslesung',
          'extract.sift_control': 'SIFT · Kontrollbild',
          'extract.alternate_transcript': 'Handschrift · Vergleichslesung',
          'extract.draft_transcript': 'Handschrift · Entwurf', 'extract.ocr': 'OCR',
          'extract.prior_ocr': 'Frühere OCR', 'extract.paddle': 'PaddleOCR',
          'extract.figure': 'Abbildung', 'extract.caption_candidate': 'Mögliche Bildunterschrift',
          'passage': 'Textstelle', 'embedding': 'Bild', 'extract.faces': 'Gesichtsanalyse',
          'extract.face-regions': 'Gesichtsregionen'}
FIELDS = 'unit, kind, record_key AS key, search_text AS text, payload::text'
IMAGE_FIELDS = FIELDS + ', content_sha256 AS vector_revision, target_revision'


def _passage_count(unit, method):
    # The producer places the reading method first in the compound key.
    # Count imported rows via the primary index, without opening OCR payloads.
    prefix = _key(unit, 'passage', method)[:-1]
    return search._rows('workbench', """
        SELECT count(*) AS total, '{}'::text AS payload FROM workbench.record
        WHERE unit=%s AND kind='passage' AND record_key>=%s AND record_key<%s
    """, [unit, prefix + ',', prefix + ']'])[0]['total']


def coverage(*, details=True):
    records = search._rows('workbench', """
        SELECT unit, source_counts::text AS payload FROM workbench.unit_import ORDER BY unit
    """, [])
    records = [row for row in records if row['unit'] in UNITS]
    for row in records:
        counts = row['payload']
        slug = row['unit']
        formats = UNITS[slug].formats if slug in UNITS else ()
        row.update(label=label(slug), views=counts.get('embedding', 0), passages=counts.get('passage', 0),
                   drafts=counts.get('extract.draft_transcript', 0),
                   faces=counts.get('extract.faces', 0) + counts.get('extract.face-regions', 0),
                   catalogue=counts.get('catalogue.objects', 0), paths=counts.get('extract.catalogue_paths', 0),
                   catalogue_records=counts.get('extract.catalogue_record', 0))
        if details:
            row['ocr'] = sum(counts.get('extract.' + name, 0) for name in ('ocr','prior_ocr','paddle'))
            row['pdf_text'] = counts.get('extract.native_text', 0)
            if 'photo_ocr' in formats:
                row['ocr'] += row['passages']
            if 'ocr_passage' in formats:
                row['ocr'] += _passage_count(slug, 'ocr')
            if 'pdf_passage' in formats:
                row['pdf_text'] += _passage_count(slug, 'native')
    return records


# The collection menu, result list and file links must group the same records.
_FINDING_KINDS = "kind='extract.catalogue_record'"
_FINDING_ID = """CASE WHEN meta->>'record_key' ~ '[^[:space:]]' THEN 'object:'||(meta->>'record_key')
                      ELSE 'row:'||record_key END"""
_TEXT_ID = f"""CASE WHEN {_FINDING_KINDS} THEN
    {_FINDING_ID.replace("meta->", "payload->'content'->")}
    ELSE 'row:'||record_key END"""


# Materialise each indexed JSON object once for the multiple eligibility and
# grouping fields. Repeatedly decompressing the stored payload times out on
# archive-wide browse. Keep the unit restriction inside the lateral scan.
_CATALOGUE_ROWS = """
    SELECT unit,kind,record_key,search_text,payload || '{}'::jsonb AS payload
    FROM workbench.record WHERE unit=u.unit AND kind IN ('catalogue.objects','extract.catalogue_record')
    OFFSET 0
"""


def _finding_identity(row):
    key = row['payload']['content'].get('record_key') or ''
    return 'object:'+key if key.strip() else 'row:'+row['key']


def finding_counts(units):
    if not units:
        return {}
    rows = search._rows('workbench', f"""
        SELECT u.unit, count(DISTINCT {_FINDING_ID}) AS total, '{{}}'::text AS payload
        FROM workbench.unit_import u CROSS JOIN LATERAL (
            SELECT record_key, payload->'content' AS meta FROM ({_CATALOGUE_ROWS}) candidates
            WHERE {historical.CATALOGUE_SQL} OFFSET 0
        ) files WHERE u.unit=ANY(%s) GROUP BY u.unit
    """, [units])
    return {row['unit']:row['total'] for row in rows}


def finding_files(rows):
    """Fetch one result page's indexed files together, never infer paths from names."""
    from .legacy_files import FILE_CANDIDATE_SQL, bind_finding_files

    wanted = {}
    for row in rows:
        if row['kind'] in ('extract.catalogue_paths', 'extract.catalogue_record'):
            identity = _finding_identity(row)
            wanted[(row['unit'],identity)] = row
            row['files'] = []
    if not wanted:
        return
    units, identities = zip(*wanted)
    files = search._rows('workbench', f"""
        WITH wanted AS (SELECT * FROM unnest(%s::text[],%s::text[]) AS w(unit,identity))
        SELECT u.unit, w.identity, f.record_key AS key, f.meta::text AS payload, f.revision
        FROM (SELECT DISTINCT unit FROM wanted) u CROSS JOIN LATERAL (
            SELECT record_key, payload->'content' AS meta, content_sha256 AS revision
            FROM workbench.record WHERE unit=u.unit AND {FILE_CANDIDATE_SQL} OFFSET 0
        ) f JOIN wanted w ON w.unit=u.unit AND w.identity={_FINDING_ID}
        ORDER BY u.unit,w.identity,meta->>'source_path',f.record_key
    """, [list(units),list(identities)])
    for file in bind_finding_files(files):
        wanted[(file['unit'],file['identity'])]['files'].append(file)


def catalogue_hits(query, unit='', limit=40, offset=0, *, resources=None):
    """One finding-aid result per object, alongside full catalogue descriptions."""
    parsed = inventory_term(query)
    pattern = inventory_pattern(parsed, postgres=True)
    term = parsed if pattern or query.upper().startswith('TFA') and parsed else query
    code = pattern or text_evidence.catalogue_pattern(term)
    exact_pattern = f'^{pattern}$' if pattern else None
    partial = not code or bool(re.fullmatch(r'TFA-[0-9]{2,6}', term))
    return search._rows('workbench', f"""
        WITH entries AS (
            SELECT records.unit, kind, record_key, search_text,
                CASE WHEN kind='catalogue.objects' THEN payload->'metadata'
                     ELSE payload->'content' END AS meta
            FROM workbench.unit_import u CROSS JOIN LATERAL (
                SELECT * FROM ({_CATALOGUE_ROWS}) candidates WHERE {historical.CATALOGUE_SQL}
                OFFSET 0
            ) records WHERE (%s='' OR u.unit=%s)
        ), found AS (
            SELECT DISTINCT ON (unit,identity) unit,kind,record_key,
                CASE WHEN kind='catalogue.objects' THEN 'row:'||record_key ELSE
                    {_FINDING_ID}
                END AS identity, meta->>'inventory' AS inventory
            FROM entries WHERE %s='' OR (unit='tfa' AND upper(meta->>'inventory')=%s)
                OR (%s AND (strpos(lower(meta->>'inventory'),lower(%s))>0
                        OR strpos(lower(meta->>'record_key'),lower(%s))>0
                        OR strpos(lower(search_text),lower(%s))>0))
                OR (%s<>'' AND (search_text ~* %s OR meta->>'inventory' ~* %s OR meta->>'record_key' ~* %s))
            ORDER BY unit,identity,coalesce(lower(meta->>'inventory')=lower(%s)
                                           OR meta->>'inventory' ~* %s,false) DESC,
                     (meta->>'role'='preservation_master') DESC,record_key
        ), ordered AS (
            SELECT *, coalesce(lower(inventory)=lower(%s) OR inventory ~* %s,false) AS exact
            FROM found
        ), chosen AS (
            SELECT *, row_number() OVER (PARTITION BY unit ORDER BY
                exact DESC,inventory,kind,record_key) AS n
            FROM ordered
        )
        SELECT r.unit,r.kind,r.record_key AS key,r.search_text AS text,r.payload::text,r.content_sha256 AS revision_hash
        FROM (SELECT * FROM chosen ORDER BY exact DESC,n,unit LIMIT %s OFFSET %s) AS hit
        JOIN workbench.record r USING(unit,kind,record_key)
        ORDER BY hit.exact DESC,hit.n,r.unit
    """, [unit,unit,query,term if parsed else None,partial,term,term,term,code,code,code,code,
          term,exact_pattern,term,exact_pattern,limit,offset], resources=resources)


def documents(keys):
    """Resolve current text candidates under the same access rules as the index."""
    selected = []
    for key in dict.fromkeys(keys):
        parts = key.split(':', 2)
        if len(parts) == 3 and parts[0] in UNITS and parts[1] in historical.TEXT_KINDS:
            selected.append((parts[0], parts[1], key))
    if not selected:
        return {}
    unit, kind, _ = selected[0]
    if all(u == unit and k == kind for u, k, _ in selected):
        # A known collection and record type let PostgreSQL use the primary
        # key directly without scanning unrelated collections for each batch.
        predicate = 'unit=%s AND kind=%s AND record_key=ANY(%s)'
        parameters = [unit, kind, [key for _, _, key in selected]]
    else:
        predicate = '(unit,kind,record_key) IN (SELECT * FROM unnest(%s::text[],%s::text[],%s::text[]))'
        parameters = [list(column) for column in zip(*selected)]
    rows = search._rows('workbench', f"""
        SELECT {FIELDS}, content_sha256 AS revision_hash FROM workbench.record
        WHERE {predicate} AND {historical.TEXT_SQL}
    """, parameters)
    return {row['key']: row for row in rows}


def lookup(key):
    parts = key.split(':', 2)
    if len(parts) == 3 and parts[0] in UNIT_FOLDERS and parts[1] == 'embedding':
        return get_vector(key)
    return documents([key]).get(key)


def _terms(term, prefix=False):
    if prefix:
        clauses = [(f'{term}:* & !{term}', rf'\m{term}[[:alpha:]]+')]
        converter = 'to_tsquery'
    else:
        inventory = inventory_term(term.strip('"'))
        pattern = inventory_pattern(inventory, postgres=True)
        if pattern:
            number = inventory[4:]
            alternatives = [f'"{inventory}"', f'TFA{number}', f'"{number}"']
            if re.fullmatch(r'[0-9]{7}(?:-[0-9]+)*', number):
                alternatives.append(f'"{number[:2]} {number[2:4]} {number[4:]}"')
            clauses = [(' OR '.join(alternatives), pattern)]
        else:
            clauses = text_evidence.code_queries(term) or [text_evidence.terms(term)]
        converter = 'websearch_to_tsquery'
    values = ', '.join(['(%s, %s)'] * len(clauses))
    sql = f"SELECT {converter}('german', value) AS q, pattern FROM (VALUES {values}) AS clauses(value, pattern)"
    return sql, [value for clause in clauses for value in clause]


def _ranked_text_rows(term, unit, resources, *, prefix=False, passages_only=False, defer_readings=False):
    terms, params = _terms(term, prefix)
    kinds = "kind='passage' AND " if passages_only else ''
    score = "ts_rank_cd(search_vector,q,32)"
    group = ''
    if len(params) > 2:
        score = f'max({score})'
        group = 'GROUP BY unit, kind, record_key, identity'
    # A phrase like WF-Sender can make PostgreSQL recheck every newspaper
    # page before filtering to a small photo collection. Bound the text first
    # for these scoped phrase searches. Keep the shared index for broad searches.
    scoped = unit in UNITS and UNITS[unit].lookups == ('photo',) and ('-' in term or ' ' in term)
    records = (f"(SELECT unit,kind,record_key,search_text,search_vector,payload,{historical.TEXT_FLAG} "
               "FROM workbench.record "
               "WHERE unit=%s AND search_text<>'' OFFSET 0) AS scoped" if scoped else 'workbench.record')
    if scoped:
        params.append(unit)
    # Keep the outer order on the ranked keys. The bounded primary-key join
    # preserves their order, so the cursor can fetch payloads as it advances.
    scan = f"""
        WITH term AS ({terms})
            SELECT unit, kind, record_key, {_TEXT_ID} AS identity, {score} AS score
            FROM (
                SELECT unit,kind,record_key,search_vector,payload,search_text,q
                FROM {records}, term
                WHERE {kinds}(%s='' OR unit=%s) AND search_text <> '' AND querytree(q) <> 'T'
                  AND search_vector @@ q AND {historical.TEXT_FLAG}
                  AND (pattern = '' OR search_text ~* pattern)
                OFFSET 0
            ) candidates
            WHERE {historical.TEXT_LINKS}
            {group}
    """
    # Eligibility, source bindings and ranking still see the complete record.
    # TRAFO's "value" contains dense word geometry. Question screening uses
    # search_text and the remaining source fields. Fetch geometry for winners
    # in the same snapshot, before handing anything to the caller.
    payload = 'r.payload::text'
    if defer_readings:
        # documents() resolves the composite identity from the key. Older
        # noncanonical keys must keep the original payload during screening.
        condition = """r.unit='trafo' AND r.kind IN ('extract.ocr','extract.native_text')
                       AND starts_with(r.record_key, r.unit || ':' || r.kind || ':')
                       AND current_setting('transaction_isolation') IN ('repeatable read','serializable')"""
        payload = f"""(CASE WHEN {condition} THEN r.payload - 'value' ELSE r.payload END)::text AS payload,
                      ({condition}) AS deferred_geometry"""
    order = f"""distinct_hits AS (
            SELECT DISTINCT ON (unit,identity) unit,kind,record_key,score
            FROM ranked ORDER BY unit,identity,score DESC,record_key
        ), chosen AS (
            SELECT *, row_number() OVER (PARTITION BY unit ORDER BY score DESC,record_key) AS n
            FROM distinct_hits
        )
        SELECT r.unit, r.kind, r.record_key AS key, r.search_text AS text, {payload},
               r.content_sha256 AS revision_hash, hit.score
        FROM (SELECT * FROM chosen ORDER BY n, score DESC, unit, record_key) AS hit
        CROSS JOIN LATERAL (
          SELECT * FROM workbench.record WHERE (unit,kind,record_key)=(hit.unit,hit.kind,hit.record_key) LIMIT 1
        ) AS r ORDER BY hit.n, hit.score DESC, hit.unit, hit.record_key
    """
    parameters = params + [unit, unit]
    # One websearch disjunction can match many thousands of pages. Fetch
    # scores incrementally, before deduplication forces a blocking sort.
    # Multi-pattern codes need the existing per-record MAX first.
    if not group and not prefix and re.search(r'(?i)\bOR\b', term):
        return search._rows('workbench', order, parameters, resources=resources, score_scan=scan)
    return search._rows('workbench', f'WITH ranked AS ({scan}), ' + order, parameters, resources=resources)


def _prefix_rows(query, unit, resources, *, passages_only=False):
    # Long literal prefixes provide compound and inflection recall through the
    # existing German GIN index. The regex verifies spelling on its candidates.
    if 8 <= len(query) <= 40 and query.isalpha():
        yield from _ranked_text_rows(query, unit, resources, prefix=True, passages_only=passages_only)


def can_search_part(query):
    return 4 <= len(query) <= 40 and query.isalpha()


def _compound_rows(query, unit, resources):
    # Incomplete photo numbers used to be available only in the picker.
    # An unqualified year should still search text, not partial inventories.
    inventory = inventory_term(query)
    if inventory and re.fullmatch(r'TFA-[0-9]{2,6}', inventory):
        yield from search._rows('workbench', f"""
            SELECT {FIELDS}, content_sha256 AS revision_hash FROM workbench.record
            WHERE {historical.OBJECT_SQL} AND (%s='' OR unit=%s)
              AND payload->'metadata'->>'inventory' ILIKE %s
            ORDER BY (lower(payload->'metadata'->>'inventory')=lower(%s)) DESC, unit, record_key
        """, [unit, unit, f'%{inventory}%', inventory], resources=resources)
        return
    if not can_search_part(query):
        return
    # The catalogue title has a trigram index for matching within a word.
    yield from search._rows('workbench', f"""
        SELECT {FIELDS}, content_sha256 AS revision_hash FROM workbench.record
        WHERE {historical.STAFF_OBJECT_SQL} AND (%s='' OR unit=%s)
          AND payload->'metadata'->>'title' ILIKE %s
        ORDER BY unit, record_key
    """, [unit, unit, f'%{query}%'], resources=resources)


def _with_excerpts(rows):
    """Prefer a matching excerpt at the original hit, retaining raw-only matches."""
    rows = list(rows)
    matched = {r['payload']['prior_record']: r for r in rows if r['kind'] == 'extract.ocr_excerpt'}
    pending = {r['key']: r['unit'] for r in rows if r['kind'] in ('extract.ocr', 'extract.trial_ocr')
               and ((r['payload'].get('result') or {}).get('path') or '').endswith('/' + RETURN_NAME)
               and r['key'] not in matched}
    checks = {}
    if pending:
        checks = {r['payload']['prior_record']: r for r in search._rows('workbench', f"""
            SELECT {FIELDS} FROM workbench.record WHERE unit=ANY(%s) AND kind='extract.ocr_excerpt'
              AND record_key=ANY(%s) AND {historical.TEXT_SQL}
        """, [sorted(set(pending.values())), [_key(u,'extract.ocr_excerpt',k) for k,u in pending.items()]])}
    for row in rows:
        check = checks.get(row['key'])
        if check:
            row['excerpt'] = _url('workbench_extracts', unit=row['unit'], key=check['key'])
        yield matched.get(row['key'], row)


PAGE_SIZE = 40
MAX_OFFSET = 400


def photo_eligible(row):
    """Both catalogue hits and bound get_photo() rows can open a photo study."""
    return bool(row and row.get('key', '').startswith('tfa:catalogue.objects:')
                and row['payload'].get('metadata', {}).get('master_relative_path'))


def _photo_filter(key, *, seed=None):
    """Exclude the starting object, its readings and exact copies, never a shared title."""
    if seed is None:
        seed = search.get_photo(key)
    if not photo_eligible(seed) or seed['key'] != key:
        raise ValueError('Missing source photograph')
    meta = seed['payload']['metadata']
    hashes = {(meta.get(field) or '').removeprefix('sha256:') for field in ('master_sha256', 'access_sha256')}
    hashes = {h for h in hashes if re.fullmatch('[a-fA-F0-9]{64}', h)}

    def matches(row):
        payload = row['payload']
        if key in (row['key'], payload.get('object_key')):
            return True
        other = payload.get('metadata') or {}
        if row['kind'] in ('extract.catalogue_paths', 'extract.catalogue_record'):
            other = payload.get('content') or {}
        if row['unit'] == 'tfa' and any(meta.get(f) and meta[f] == other.get(f)
                                        for f in ('record_key', 'inventory')):
            return True
        source = payload.get('source') or {}
        return any(isinstance(v, str) and v.removeprefix('sha256:') in hashes
                   for v in (other.get('master_sha256'), other.get('access_sha256'),
                             other.get('sha256'), other.get('final_sha256'), source.get('sha256')))
    return matches


def result_page(query, unit='', offset=0, *, catalogue_only=False, word_part=False,
                size=PAGE_SIZE, exclude_photo=''):
    """Filter the study seed before offsets and the extra continuation row."""
    exclude = _photo_filter(exclude_photo) if exclude_photo else None
    if catalogue_only:
        if not exclude:
            return catalogue_hits(query, unit, size + 1, offset)
        with ExitStack() as resources:
            rows = catalogue_hits(query, unit, None, resources=resources)
            return list(islice((r for r in rows if not exclude(r)), offset, offset + size + 1))
    options = {'word_part': True} if word_part else {}
    if exclude:
        options['exclude'] = exclude
    return text_hits(query, unit, limit=offset + size + 1, **options)[offset:]


def _word_part_rows(query, unit, resources):
    """Keep distinct finding-aid objects within the literal match window."""
    return search._rows('workbench', f"""
        WITH matches AS (
            SELECT unit, kind, record_key, {_TEXT_ID} AS identity
            FROM (
                SELECT unit,kind,record_key,search_text,payload || '{{}}'::jsonb AS payload
                FROM workbench.record
                WHERE (%s='' OR unit=%s) AND search_text ILIKE %s OFFSET 0
            ) candidates
            WHERE {historical.TEXT_SQL}
        ), distinct_hits AS (
            SELECT DISTINCT ON (unit,identity) unit,kind,record_key
            FROM matches ORDER BY unit,identity,kind,record_key
        )
        SELECT r.unit,r.kind,r.record_key AS key,r.search_text AS text,r.payload::text,r.content_sha256 AS revision_hash
        FROM (SELECT * FROM distinct_hits ORDER BY unit,kind,record_key) AS hit
        JOIN workbench.record r USING(unit,kind,record_key)
        ORDER BY r.unit,r.kind,r.record_key
    """, [unit, unit, f'%{query}%'], resources=resources)


def _batch_excerpts(rows, size, prepare):
    rows = iter(rows)
    while batch := list(islice(rows, size)):
        selected = list(_with_excerpts(batch))
        if prepare:
            prepare(selected)
        yield from selected


def text_hits(query, unit='', limit=40, *, word_part=False, passages_only=False, exclude=None,
              prepare=None, defer_readings=False):
    """Rank across units. Only distinct, usable evidence counts toward the limit."""
    with ExitStack() as resources:
        return _text_hits(query, unit, limit, word_part, passages_only, exclude, prepare, resources, defer_readings)


def _text_hits(query, unit, limit, word_part, passages_only, exclude, prepare, resources, defer_readings=False):
    if limit <= 0 or not query.strip():
        return []
    if passages_only and (unit != 'wf-sender' or word_part):
        raise ValueError('Passage comparison requires WF-Sender full text')
    inventory = '' if passages_only else inventory_term(query)
    pattern = inventory_pattern(inventory, postgres=True)
    term = inventory if pattern else query
    identifier = bool(re.fullmatch(r'[\w.-]+[-:]\d[\w.-]*', term))
    if identifier:
        term = '"' + term + '"'
    if word_part:
        # Only the title has a trigram index. Search OCR literally on explicit
        # request, within the research view's existing statement timeout.
        if not can_search_part(query):
            return []
        rows = _word_part_rows(query, unit, resources)
    else:
        options = {'defer_readings': True} if defer_readings and ' OR ' in term else {}
        rows = _ranked_text_rows(term, unit, resources, passages_only=passages_only, **options)
    if not passages_only and (identifier or pattern):
        exact = search._rows('workbench', f"""
            WITH entries AS (
                SELECT records.unit,kind,record_key,
                    CASE WHEN kind='catalogue.objects' THEN payload->'metadata'
                         ELSE payload->'content' END AS meta
                FROM workbench.unit_import u CROSS JOIN LATERAL (
                    SELECT * FROM ({_CATALOGUE_ROWS}) candidates WHERE {historical.CATALOGUE_SQL}
                    OFFSET 0
                ) records WHERE (%s='' OR u.unit=%s)
            ), distinct_hits AS (
                SELECT DISTINCT ON (unit,identity) unit,kind,record_key,
                    CASE WHEN kind='catalogue.objects' THEN 'row:'||record_key ELSE
                        {_FINDING_ID} END AS identity
                FROM entries
                WHERE lower(meta->>'inventory')=lower(%s)
                   OR lower(meta->>'record_key')=lower(%s)
                   OR meta->>'inventory' ~* %s
                ORDER BY unit,identity,
                    (meta->>'role'='preservation_master') DESC NULLS LAST,record_key
            )
            SELECT r.unit,r.kind,r.record_key AS key,r.search_text AS text,r.payload::text,
                   r.content_sha256 AS revision_hash
            FROM distinct_hits hit JOIN workbench.record r USING(unit,kind,record_key)
            ORDER BY (r.kind='catalogue.objects') DESC,r.unit,r.record_key
        """, [unit,unit,inventory or query,inventory or query,f'^{pattern}$' if pattern else None])
        rows = chain(exact, rows)
    seen, hits = set(), []
    if not word_part and 8 <= len(query) <= 40 and query.isalpha():
        # Preserve the rank within each stream. Every two exact hits admit
        # one additional prefix match so compounds can appear on the first page.
        primary = iter(rows)
        prefixes = _prefix_rows(query, unit, resources, passages_only=passages_only)
        rows = (row for group in zip_longest(primary, primary, prefixes) for row in group if row is not None)
    extras = () if word_part or passages_only else _compound_rows(query, unit, resources)
    for row in chain(_batch_excerpts(rows, limit * 2, prepare), extras):
        identity = row['payload']['prior_record'] if row['kind'] == 'extract.ocr_excerpt' else row['key']
        if row['kind'] == 'extract.paddle':
            # Model messages remain available in the raw extract and at review.
            parts = row['payload']['content']['record'].get('candidates', [])
            selected = [part['text'] for part in parts if part.get('text') and not page_readings.anomaly(part['text'])]
            cleaned = '\n'.join(selected)
            if not cleaned.strip() or (query.casefold() in row['text'].casefold()
                                       and query.casefold() not in cleaned.casefold()):
                continue
            row['text'] = cleaned
        # The offline resolver reserves independent sources during screening.
        # A discarded model message must never displace another reading.
        if exclude and exclude(row):
            continue
        if row['kind'] in ('extract.catalogue_paths', 'extract.catalogue_record'):
            identity = (row['unit'], _finding_identity(row))
        if identity not in seen:
            hits.append(row)
            seen.add(identity)
            if len(hits) == limit:
                break
    pending = [row for row in hits if row.pop('deferred_geometry', False)]
    if pending:
        full = documents([row['key'] for row in pending])
        for row in pending:
            fresh = full.get(row['key'])
            if not fresh or any(fresh[field] != row[field]
                                for field in ('unit', 'kind', 'key', 'revision_hash', 'text')):
                raise ValueError('Missing or changed reading during search')
            row['payload'] = fresh['payload']
    return [describe(row, query, word_part=word_part) for row in hits]


def source_of(row):
    p = row['payload']
    if row['kind'] == 'extract.catalogue_paths':
        c = p['content']
        return {'path': c.get('source_path'), 'sha256': c.get('sha256')}
    return p.get('source') or {}


def _timecode(ms):
    seconds, fraction = divmod(ms, 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f'{hours:02}:{minutes:02}:{seconds:02}.{fraction:03}'


def _citation(part):
    if 'page' in part:
        label = f"Seite {part['page']}"
    elif 'stream' in part:
        label = (f"Tonspur {part['stream']} · {_timecode(part['start_ms'])}"
                 f"–{_timecode(part['end_ms'])}")
    else:
        label = 'Bildunterschrift'
    return dict(label=label, text=part['text'])


def describe(row, query='', *, focus=None, word_part=False):
    p, unit, kind, key = row['payload'], row['unit'], row['kind'], row['key']
    src = source_of(row)
    meta = p.get('metadata') or {}
    if kind in ('extract.catalogue_paths', 'extract.catalogue_record'):
        meta = p['content']
    title = meta.get('inventory') or p.get('record_key') or p.get('page_key')
    name = PurePosixPath(src.get('path') or '').name
    text = row['text'] or ''
    if focus is None:
        index = text.lower().find(query.lower()) if query else 0
        if query and (index < 0 or text_evidence.code_queries(query)):
            focus = next(iter(text_evidence.spans(text, query)), (0, 0))
        else:
            focus = (index, index + len(query))
    # Keep directory suggestions, saved case links and ranking on the same
    # narrow input. Only the rendered search result needs the extra context.
    start = max(focus[0] - 90, 0)
    if kind in historical.DOCUMENTS:
        left, right = text_evidence.excerpt_span(text, focus)
        row['display_snippet'] = ('…' if left else '') + text[left:right] + ('…' if right < len(text) else '')
    row.update(unit_label=label(unit), profile=catalogue(unit), label=LABELS.get(kind, kind.removeprefix('extract.')), title=title or name or unit,
               path=src.get('path'), page=src.get('page'), filename=name,
               snippet=('…' if start else '') + text[start:start + 310] + ('…' if len(text) > start + 310 else ''),
               url=_url('archive_research', item=key))
    if kind in ('extract.faces', 'extract.face-regions'):
        views = (p.get('content') or {}).get('record', {}).get('views', [])
        row['snippet'] = ('Gesichtsregionen vorgeschlagen. Identität offen.' if any(
            v.get('boxes_xywh_score') for v in views) else 'Analyse vorhanden. Keine gesicherte Identität.')
    if kind == 'catalogue.objects':
        if historical.staff_only(row) and p.get('citations'):
            parts = p['citations']
            if query:
                # A title or stem match does not establish a page or timestamp.
                # Keep the preview on metadata until a specific excerpt matches.
                literal = re.escape(query)
                match = re.compile(literal if word_part else rf'(?<!\w){literal}(?!\w)', re.I)
                parts = list(islice((c for c in parts if match.search(c['text'])), 1))
                row['snippet'] = row['display_snippet'] = meta['title']
            row['citations'] = [_citation(c) for c in parts]
        row['photo_eligible'] = photo_eligible(row)
        if row['photo_eligible']:
            row['reproduction_url'] = _url('reproduction_search', quelle=key)
        if row['photo_eligible'] and row.get('revision_hash'):
            row['photo_thumb'] = _media_url('photo-thumb', key, row['revision_hash'])
        if catalogue(unit):
            row['original'] = _url('workbench_catalogue', unit=unit,
                                   **{'record' if catalogue(unit) == 'photo' else 'issue': key})
    elif kind == 'passage' and catalogue(unit) == 'issue':
        row['original'] = _url('workbench_compare', passage=key, text=query)
    elif kind == 'embedding':
        row.update(thumb=_media_url('archive-thumb', key, row.get('vector_revision')),
                   image=_media_url('archive-image', key, row.get('vector_revision')),
                   similar=_url('archive_research', bild=key))
        if catalogue(unit) == 'photo' and p.get('object_key'):
            row['original'] = _url('workbench_catalogue', unit=unit, record=p['object_key'])
            if p['object_key'].startswith('tfa:catalogue.objects:'):
                row['reproduction_url'] = _url('reproduction_search', quelle=p['object_key'])
        elif catalogue(unit) == 'issue' and p.get('region_key'):
            if p['region_key'].startswith('wf-sender:region:'):
                row['reproduction_url'] = _url('reproduction_search', quelle=p['region_key'])
            row['original'] = _url('workbench_compare', crop=p['region_key'], crop_revision=row.get('target_revision'))
    else:
        row['original'] = _url('workbench_extracts', unit=unit, key=key)
        if kind in page_readings.KINDS:
            row['reading'] = page_readings.reading_url(key)
    return row


def gallery(unit, after=''):
    # Order the unit's keys first so the eligibility and binding checks can
    # stop as soon as a full page is found. Never limit the unfiltered set.
    rows = search._rows('workbench', f"""
        SELECT {IMAGE_FIELDS} FROM (
            SELECT * FROM workbench.record WHERE unit=%s AND kind='embedding' AND record_key>%s
            ORDER BY record_key OFFSET 0
        ) AS record {vector_target_join()}
        WHERE {vector_is_current()} AND embedding IS NOT NULL AND payload->>'method'='dinov3'
        AND payload->>'compatibility'='compatible' ORDER BY record_key LIMIT 13
    """, [unit, after])
    return [describe(r) for r in rows[:12]], rows[11]['key'] if len(rows) > 12 else ''


def related_images(row):
    unit, p = row['unit'], row['payload']
    if catalogue(unit) == 'photo' and (row['kind'] == 'catalogue.objects' or p.get('object_key')):
        keys = [row['key'] if row['kind'] == 'catalogue.objects' else p['object_key']]
    elif catalogue(unit) == 'issue' and p.get('page_key'):
        keys = [crop['key'] for crop in search.page_crops(_key(unit, 'page', p['page_key']))]
    else:
        source = source_of(row)
        if not source.get('sha256'):
            return []
        rows = search._rows('workbench', f"""
            SELECT {IMAGE_FIELDS} FROM workbench.record {vector_target_join()}
            WHERE unit=%s AND kind='embedding' AND {vector_is_current()}
              AND embedding IS NOT NULL AND payload->>'compatibility'='compatible'
              AND payload->>'projection'='dinov3-batch'
              AND ((payload->'source'->>'sha256'=%s AND payload->'source'->>'path'=%s
                    AND (%s='' OR payload->'source'->>'page'=%s))
                   OR (payload->'input'->>'sha256'=%s AND payload->'input'->>'path'=%s))
            ORDER BY record_key LIMIT 12
        """, [unit, source['sha256'], source['path'], str(source.get('page') or ''),
              str(source.get('page') or ''), source['sha256'], source['path']])
        return [describe(r) for r in rows]
    if not keys:
        return []
    rows = search._rows('workbench', f"""
        SELECT {IMAGE_FIELDS} FROM workbench.record {vector_target_join()}
        WHERE unit=%s AND kind='embedding' AND {vector_is_current()}
          AND embedding IS NOT NULL AND payload->>'compatibility'='compatible'
          AND record_key=ANY(%s) ORDER BY record_key LIMIT 12
    """, [unit, [_key(unit, 'embedding', 'dinov3-batch', k) for k in keys]])
    if catalogue(unit) == 'photo' and not rows:
        rows = search._rows('workbench', f"""
            SELECT {IMAGE_FIELDS} FROM workbench.record {vector_target_join()}
            WHERE unit='tfa' AND kind='embedding' AND {vector_is_current()}
            AND embedding IS NOT NULL AND payload->>'compatibility'='compatible'
            AND payload->>'object_key'=%s AND payload->>'image_role'='photo'
            ORDER BY (payload->>'method'='dinov3') DESC, record_key LIMIT 1
        """, keys[:1])
    return [describe(r) for r in rows]


def _revision(saved):
    return {field: saved[field] for field in ('author', 'revision', 'binding', 'created_at')}


def _caption_evidence(store, photo, crop, key):
    """The caption belongs to this clipping. Its reading belongs to the passage."""
    passage = search.get_passage(key)
    if not passage or not passage.get('page'):
        return None
    state = store.line(crop, passage)
    relation = caption_review.current(state['relationship'])
    if relation.get('role') != 'caption' or state['transcription']['stale']:
        return None
    saved = caption_review.current(state['transcription'])
    revision = '&revision=' + passage['digest']
    return dict(key=key, text=saved.get('text', passage['text']), original=passage['text'],
                wf_source=passage['payload']['page_key'],
                relationship=_revision(relation), transcription=_revision(saved) if saved else None,
                comparison=_url('workbench_compare', photo=photo['key'], crop=crop['key'], line=key,
                                photo_revision=photo.get('digest'), crop_revision=crop.get('digest')) + '#line-review',
                detail=_media_url('line', key) + revision, scan=_media_url('passage-page', key) + revision)


def _inventory_photos(term, number):
    pattern = inventory_pattern(number or term, postgres=True)
    rows = search._rows('workbench', f"""
        SELECT record_key AS key, payload::text, content_sha256 AS digest
        FROM workbench.record WHERE {search.PHOTO_FILTER}
          AND (lower(payload->'metadata'->>'inventory')=ANY(%s)
               OR payload->'metadata'->>'inventory' ~* %s)
    """, [[term, 'tfa-' + term], f'^{pattern}$' if pattern else None])
    return {row['key']: row for row in rows}


def photo_matches(query, unit, store, *, record_key=''):
    """Reuse only current Prüfen judgments, retaining a distinct result for each pair."""
    if not store or (unit and not catalogue(unit)) or not (query.strip() or record_key):
        return []
    term = query.strip().casefold()
    number = photo_number(term)
    inventory_query = number or re.fullmatch(r'(?:tfa[- ]?[0-9]+|[0-9]{6,})(?:-[0-9]+)*', term)
    inventory_photos = None
    hits = []
    for candidate, captions in store.reviewed_pairs():
        photo_key, crop_key = candidate['keys']
        endpoint = record_key in (photo_key, crop_key)
        note_hit = bool(term and term in candidate.get('reason', '').casefold())
        caption_hit = record_key in captions or (term and any(term in text.casefold() for text in captions.values()))
        if inventory_query and inventory_photos is None:
            inventory_photos = _inventory_photos(term, number)
        photo = (inventory_photos or {}).get(photo_key)
        by_number = photo is not None
        if not (by_number or endpoint or note_hit or caption_hit):
            continue
        if not by_number:
            photo = search.get_photo(photo_key)
        if not photo or photo['key'] != photo_key:
            continue
        inventory = photo['payload']['metadata'].get('inventory') or ''
        crop = search.get_crop(crop_key)
        if not crop or crop['key'] != crop_key or not crop.get('page'):
            continue
        try:
            current = caption_review.current(store.match(photo, crop))
        except baseline.ReviewError:
            continue
        if not current or current != candidate:
            continue
        lines = []
        for key in captions:
            try:
                line = _caption_evidence(store, photo, crop, key)
            except baseline.ReviewError:
                continue
            if line and (endpoint or note_hit or by_number or key == record_key
                         or (term and term in line['text'].casefold())):
                lines.append(line)
        if not (lines or by_number or note_hit or endpoint):
            continue
        source = crop['payload']['source']
        pair = _url('workbench_compare', photo=photo_key, crop=crop_key,
                    photo_revision=photo.get('digest'), crop_revision=crop.get('digest'))
        revision = '&revision=' + photo['digest']
        status = current['status']
        hits.append(dict(**_revision(current), inventory=inventory, status=status,
                         label=caption_review.MATCHES[status], open=status == 'unsure',
                         note=current.get('reason', ''), lines=lines,
                         citation=f"{crop['payload']['page_key']} · PDF-Blatt {source['page']}",
                         url=pair + '#match-review', comparison=lines[0]['comparison'] if lines else pair,
                         photo=_media_url('photo', photo_key) + revision,
                         thumb=_media_url('photo-thumb', photo_key) + revision,
                         crop=_media_url('crop', crop_key) + '&revision=' + crop['digest']))
        if len(hits) == 20:
            break
    return hits


def case_findings(query):
    """Match only current, navigable case assertions. Never rebuild a file index on a GET."""
    from ..history import records
    from ..research import workspace

    assessments, evaluations = workspace.navigation_cases(records.checked_cases())
    candidates, texts = [], []
    for case in assessments + evaluations:
        for row in case.payload['assertions']:
            if row['review'] == 'rejected' or row.get('component_assertions'):
                continue
            fields = ('value', 'reason', 'scope', 'uncertainty', 'relation', 'subject_uid', 'subject')
            texts.append('\n'.join(str(row.get(k) or '') for k in fields))
            candidates.append(dict(title=case.title, value=row['value'], reason=row.get('reason'),
                                   open=row['review'] != 'accepted', revision=row['revision'],
                                   url=reverse('case', args=[case.key]) + '?' +
                                   urlencode({'assertion': row['key'], 'revision': case.revision})))
    if not candidates:
        return []
    terms, params = _terms(query)
    matches = search._rows('workbench', f"""
        WITH term AS ({terms})
        SELECT DISTINCT n, '{{}}'::text AS payload
        FROM unnest(%s::text[]) WITH ORDINALITY AS findings(body, n), term
        WHERE querytree(q) <> 'T' AND to_tsvector('german',body) @@ q
          AND (pattern = '' OR body ~* pattern)
        ORDER BY n
    """, [*params, texts])
    return [candidates[match['n'] - 1] for match in matches]


def _caption_hits(query, cases, store):
    # A transcription can remain valid after the photograph or its review changes.
    hits = {}
    for item in caption_review.enrichment_hits(query, store):
        saved = item['saved']
        line = saved['evidence']['line']
        source = line['source']
        key = item['key']
        hits[key] = dict(**_revision(saved), title=item['page'], text=item['text'], original=line['raw_ocr'],
                         wf_source=item['page'],
                         citation=f"{PurePosixPath(source['path']).name} · PDF-Blatt {source['page']}",
                         url=_url('workbench_compare', passage=key),
                         scan=_media_url('passage-page', key) + '&revision=' + item['digest'],
                         detail=_media_url('line', key) + '&revision=' + item['digest'])
    for case in cases:
        if not case.get('caption'):
            continue
        key = case['caption']['passage_key']
        evidence = baseline._evidence(case)
        review = caption_review.current(store.baseline(evidence))
        if not review.get('caption') or review['status'] == 'zurückgestellt':
            continue
        initial = dict(review)
        try:
            comparison = baseline._comparison(case, evidence, store, initial)
        except baseline.ReviewError:
            continue
        if comparison['stale'] or comparison['updated']:
            continue
        note = initial['finding'].strip()
        if not any(query.casefold() in text.casefold() for text in (note, initial['reading'])):
            continue
        passage = search.get_passage(key)
        if not passage or not passage.get('page'):
            continue
        saved = comparison['saved']
        if (caption_review.current(store.transcription(passage)) != saved
                or passage['payload'] != comparison['line']['payload']
                or passage['text'] != comparison['line']['text']):
            continue
        role = review['caption']['role']
        # Replace a bare transcription once, keeping each distinct judgement about it.
        hits.pop(key, None)
        hits[(key, case['id'])] = dict(**_revision(saved or review), title=f"Testfall {case['id']} · {case['locator']}",
                         wf_source=passage['payload']['page_key'] if role not in ('unrelated', 'unsure') else '',
                         text=initial['reading'], original=passage['text'], note=note,
                         citation=review['citation'] or case['locator'], relationship=caption_review.ROLES[role],
                         open=review['status'] != 'bearbeitet' or role == 'unsure',
                         review=_revision(review), comparison=comparison['link'],
                         scan=_media_url('passage-page', key) + '&revision=' + passage['digest'],
                         detail=_media_url('line', key) + '&revision=' + passage['digest'],
                         url=reverse('workbench_test_decision', args=[case['id']]))
    return list(hits.values())


def readings(request, query, unit, *, store=None, warnings=None):
    if store is None:
        store = caption_review.configured_store()
    if not store:
        return []
    hits = []
    # Parse optional workbook assignments once. Bound page and caption reviews
    # remain usable when the workbook is unavailable.
    cases = baseline._assignments(request, warnings=warnings if warnings is not None else [])
    for saved in store.iter_page_hits(query, unit):
        key = saved['evidence']['key']
        try:
            page = page_readings.comparison(key)
        except (ValueError, KeyError, TypeError):
            continue
        evidence = page['evidence']
        if caption_review.current(store.page_reading(evidence)) == saved:
            leaf = evidence['source'].get('page')
            citation = page['filename'] + (f' · Blatt {leaf}' if leaf else '')
            digest = evidence['inputs'][0]['digest']
            hits.append(dict(**_revision(saved), title=page['filename'] + ' · Seitenlesung',
                             reading_unit=evidence['unit'], reading_source=evidence['source']['path'],
                             wf_source=evidence['source']['path'] if evidence['unit'] == 'wf-sender' else '',
                             text=saved['text'], original=evidence['original'], citation=citation,
                             scan=_media_url('reading-page', key) + '&revision=' + digest,
                             url=page_readings.reading_url(key)))
            if len(hits) == 20:
                break
    if not unit or catalogue(unit) == 'issue':
        hits.extend(_caption_hits(query, cases, store))
    for case in cases:
        if not case.get('example'):
            continue
        evidence = baseline._evidence(case)
        if unit and (unit not in UNIT_FOLDERS or not evidence['source'].startswith(f'units/{UNIT_FOLDERS[unit]}/')):
            continue
        current = caption_review.current(store.baseline(evidence))
        if not current or baseline.stale_example(case, current) or current['status'] == 'zurückgestellt':
            continue
        comparison = current['comparison']
        reading = comparison['reading']
        note = current['finding'].partition('\n')[2].strip()
        match = reading.strip() != comparison['original'].strip() and query.casefold() in reading.casefold()
        if not match and query.casefold() not in note.casefold():
            continue
        try:
            views = baseline.comparison_views(case, evidence, verify_source=True)
        except (OSError, ValueError, KeyError, IndexError, baseline.Http404):
            continue
        verdict = dict(baseline.ExampleForm.base_fields['verdict'].choices)[comparison['verdict']]
        hits.append(dict(**_revision(current), verdict=verdict, origin=comparison['origin'],
                         wf_source=evidence['source'] if evidence['source'].startswith('units/wf-sender/') else '',
                         title=f"Testfall {case['id']} · {case['title']}", text=reading,
                         original=comparison['original'], note=note, citation=current['citation'] or case['locator'],
                         open=current['status'] != 'bearbeitet' or comparison['verdict'] == 'unsure',
                         scan=views[0]['url'], url=reverse('workbench_test_decision', args=[case['id']])))
    return hits


def image_context(row):
    """Follow a single image back to evidence on the same source, preserving the page."""
    p, unit = row['payload'], row['unit']
    if catalogue(unit) == 'photo' and p.get('object_key'):
        photo = lookup(p['object_key'])
        return [describe(photo)] if photo else []
    if catalogue(unit) == 'issue' and p.get('region_key'):
        crop = search.get_crop(p['region_key'])
        return [describe(dict(line, unit=unit, kind='passage', revision_hash=line['digest']))
                for line in (crop or {}).get('captions', [])]
    src, view = source_of(row), p.get('input') or {}
    if not src.get('sha256') or not src.get('path') or catalogue(unit):
        return []
    if unit == 'trafo' and p.get('view_key', '').startswith('trafo:extract.region:'):
        # The TRAFO producer pairs a vision packet with a page packet. Use its
        # key to avoid decompressing every page's OCR. Verify the source too.
        packet, region = json.loads(p['view_key'].split(':', 2)[2])
        match = re.fullmatch(r'g-(p[0-9]+)-[0-9]+', region)
        if match and packet.endswith('-vision.zip'):
            key = _key(unit, 'extract.ocr', packet.removesuffix('-vision.zip') + '-pages.zip', match[1])
            ocr = lookup(key)
            if ocr and all(source_of(ocr).get(k) == src.get(k) for k in ('path', 'sha256', 'page')):
                return [describe(ocr)]
    kinds = ['extract.' + name for name in ('ocr', 'prior_ocr', 'draft_transcript', 'paddle',
             'native_text', 'catalogue_record', 'caption_candidate')]
    rows = search._rows('workbench', f"""
        SELECT {FIELDS} FROM workbench.record
        WHERE unit=%s AND kind=ANY(%s) AND {historical.TEXT_SQL} AND (
            (kind='extract.catalogue_record' AND payload->'source'->>'path'=%s
               AND payload->'source'->>'sha256'=%s)
            OR (payload->'source'->>'path'=%s AND payload->'source'->>'sha256'=%s
                AND coalesce(payload->'source'->>'page','')=%s)
            OR (payload->'source'->>'path'=%s AND payload->'source'->>'sha256'=%s
                AND %s='holdings'))
        ORDER BY kind, record_key LIMIT 12
    """, [unit, kinds, src['path'], src['sha256'], src['path'], src['sha256'],
          str(src.get('page') or ''), view.get('path'), view.get('sha256'), view.get('root')])
    return [describe(r) for r in rows]
