"""Build the portable, offline lookup from local source archives only."""
from collections import Counter, defaultdict
from hashlib import file_digest
import json
from pathlib import Path
import re
from unicodedata import normalize
from zipfile import ZipFile

from .common import atomic_write, plain_file, require
from .iss_terms import read_iss

INDEX = 'search-terms.json'
SOURCES = ('iss', 'technik', 'tags', 'places', 'open')
MAX_INDEX = 32_000_000


def key(text):
    # Lowercase preserves the distinction between e.g. Maße and Masse.
    return ' '.join(normalize('NFC', text).lower().split())


def directory(machine):
    folder = Path(machine['workbench']['research_root']) / 'vocabularies'
    require(folder.is_absolute() and folder == folder.resolve() and folder.is_dir(),
            'Missing or unsafe shared vocabulary directory')
    return folder


def _museum(path):
    """Check both endpoints. Never turn hierarchy, related terms or GND links into synonyms."""
    checked = {}
    with ZipFile(path) as book:
        for member in book.infolist():
            require(member.file_size <= 4_000_000, 'Oversized vocabulary entry')
            row = json.loads(book.read(member))
            if row['status'] != '+':
                continue
            number = row['id']
            require(type(number) is int and number > 0 and member.filename == f'{number}.json'
                    and number not in checked and row['name'].strip(), 'Invalid museum-digital identity')
            ids = sorted({str(r['source_id']) for r in row['references'] if r['source'] == 'gnd'
                          and re.fullmatch(r'[0-9]+-?[0-9X]', str(r['source_id']))})
            checked[number] = row['name'].strip(), row['synonyms'], ids
    for number, (label, synonyms, ids) in checked.items():
        terms = []
        for other in synonyms:
            target = next((other[k] for k in ('tag_syn_main', 'tag_syn_sub', 'syn_main', 'syn_sub')
                           if k in other), None)
            if target in checked and checked[target][0] == other['name'].strip():
                terms.append(checked[target][0])
        yield number, label, terms, ids


def _open_groups(path, anchors):
    # Include groups touching our local/technical vocabulary only. Never grow
    # the set of anchors while following a general-language dictionary.
    with ZipFile(path) as book:
        require(book.getinfo('openthesaurus.txt').file_size < 20_000_000, 'Oversized OpenThesaurus')
        for line_no, line in enumerate(book.read('openthesaurus.txt').decode('utf-8-sig').splitlines(), 1):
            if line.startswith('#'):
                continue
            terms = list(dict.fromkeys(t.strip() for t in line.split(';') if t.strip()))
            if len(terms) >= 2 and any(key(t) in anchors for t in terms):
                yield line_no, terms


def _sources(folder):
    receipt = json.loads(plain_file(folder / 'sources.json').read_bytes())
    require(set(receipt) == set(SOURCES), 'Incomplete vocabulary sources')
    paths = {}
    for kind, source in receipt.items():
        name = source['file']
        require(Path(name).name == name and name.endswith('.zip'), 'Invalid vocabulary archive name')
        path = plain_file(folder / name)
        with path.open('rb') as handle:
            require(file_digest(handle, 'sha256').hexdigest() == source['sha256'],
                    f'Vocabulary source has changed: {name}')
        paths[kind] = path
    return receipt, paths


def build(folder):
    sources, paths = _sources(folder)
    by_term = defaultdict(list)
    counts = Counter()

    def add(kind, ref, label, variants, ids=()):
        if not 1 <= len(label) <= 160:
            return
        entry = dict(source=kind, ref=ref, label=label)
        if ids:
            entry['gnd'] = ids
        others = [v for v in dict.fromkeys(variants) if key(v) != key(label) and len(v) <= 160]
        if others:
            entry['variants'] = others
        by_term[key(label)].append(entry)
        counts[kind] += 1

    for row in read_iss(paths['iss']):
        terms = [row['label'], *row['variants']]
        for term in terms:
            add('iss', row['source'], term, terms)
    for kind in ('technik', 'tags', 'places'):
        for ref, label, variants, ids in _museum(paths[kind]):
            add(kind, ref, label, variants, ids)
    anchors = {term for term, rows in by_term.items() if any(r['source'] in ('iss', 'technik') for r in rows)}
    for number, group in _open_groups(paths['open'], anchors):
        for term in group:
            add('open', number, term, group)
    require(all(counts[kind] for kind in SOURCES), 'Empty vocabulary input')
    result = dict(schema=1, sources=sources, counts=counts, terms=by_term)
    data = json.dumps(result, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()
    require(len(data) <= MAX_INDEX, 'Oversized vocabulary index')
    path = plain_file(folder / INDEX)
    if not path.exists() or path.stat().st_size != len(data) or path.read_bytes() != data:
        atomic_write(path, data)
    return dict(counts=counts, terms=len(by_term), bytes=len(data))
