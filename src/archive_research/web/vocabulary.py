"""Optional one-hop search hints. Never change the primary query or its evidence."""
from functools import lru_cache
import json
import re
from unicodedata import normalize

from django.conf import settings
from django.db import DatabaseError, transaction

from archive_research.common import plain_file, require
from archive_research.vocabulary import INDEX, MAX_INDEX, directory, key
from . import archive_search
from .workbench import _url

NAMES = {'iss': 'ISS', 'technik': 'Technikthesaurus', 'tags': 'museum-digital',
         'places': 'museum-digital · Ort', 'open': 'OpenThesaurus'}
WORDS = re.compile(r'[^\W\d_]+(?:[ -][^\W\d_]+)*')
SPELLINGS = {'meßgerät': 'Messgerät', 'meßinstrument': 'Messinstrument'}


@lru_cache(maxsize=1)
def _load(path, stamp):
    require(stamp[-1] <= MAX_INDEX, 'Oversized vocabulary index')
    data = json.loads(path.read_bytes())
    require(data['schema'] == 1 and isinstance(data['terms'], dict), 'Unknown vocabulary format')
    return data['terms']


def _word(text):
    return (3 <= len(text) <= 80 and WORDS.fullmatch(text) and not text.isupper()
            and key(text) not in {'frau', 'mann', 'kind', 'trafo', 'der trafo', 'röhre'}
            and not {'or', 'and', 'not'}.intersection(text.lower().split()))


def _subject(rows):
    """Only one unambiguous checked subject with a single authority reference."""
    if any(r['source'] == 'places' for r in rows):
        return None
    tags = [r for r in rows if r['source'] == 'tags']
    ids = {identifier for row in rows for identifier in row.get('gnd', ())}
    if len(tags) == 1 and tags[0].get('gnd') and len(ids) == 1:
        return tags[0]


def _expand(rows, other):
    # The ISS pilot requires an explicit reciprocal synonym in md:term,
    # matching GND, and a local or technical entry for each spelling.
    left, right = _subject(rows), _subject(other)
    if not left or not right or left['gnd'][0] != right['gnd'][0]:
        return False
    if left['label'] not in right.get('variants', ()) or right['label'] not in left.get('variants', ()):
        return False
    sources = [{r['source'] for r in side} for side in (rows, other)]
    return ('iss' in sources[0] | sources[1] and all(s & {'iss', 'technik'} for s in sources)
            and all(sum(r['source'] == 'open' for r in side) <= 1 for side in (rows, other)))


def _lookup(terms, query, unit):
    term = key(query)
    rows = terms.get(term, [])
    # These spellings occur in retained readings. The suggestion is a local
    # spelling rule, not an attribution to a vocabulary or an authority ID.
    modern = SPELLINGS.get(term)
    if not rows and modern and key(modern) in terms:
        variant = dict(word=modern, sources=['Heutige Schreibweise'],
                       url=_url('archive_research', q=modern, unit=unit))
        return dict(refs=[], variants=[variant], ideas=[], automatic=[])
    if not rows or all(r['label'].isupper() for r in rows):
        return None
    refs, choices, automatic = [], {}, []
    for row in rows:
        kind = row['source']
        label = row['label']
        require(isinstance(label, str) and key(label) in terms, 'Invalid term')
        refs.append(dict(name=NAMES[kind], ref=row['ref'], label=label, gnd=row.get('gnd', []),
                         general=kind == 'open'))
        if kind == 'places' or (kind == 'open' and sum(r['source'] == 'open' for r in rows) > 1):
            continue
        variants = row.get('variants', []) if key(label) == term else [label]
        for word in variants:
            if not _word(word) or key(word) == term:
                continue
            if kind == 'open' and not any(r['source'] != 'open' for r in terms.get(key(word), [])):
                continue
            if kind == 'tags' and _expand(rows, terms.get(key(word), [])):
                automatic.append(word)
            choice = choices.setdefault(key(word), dict(word=word, sources=[], general=True,
                                                        url=_url('archive_research', q=word, unit=unit)))
            if NAMES[kind] not in choice['sources']:
                choice['sources'].append(NAMES[kind])
            if kind != 'open':
                choice['general'] = False
    return dict(refs=refs, variants=[c for c in choices.values() if not c['general']][:6],
                ideas=[c for c in choices.values() if c['general']][:5],
                automatic=list(dict.fromkeys(automatic))[:3])


def _literal(word):
    # PostgreSQL already selected the German stem. Keep a visible citation
    # for the actual inflected spelling, including historical Meß- compounds.
    stem = re.escape(word)
    if word.lower().startswith(('mess', 'meß')):
        stem = r'Me(?:ss|ß)' + stem[4 if word.lower().startswith('mess') else 3:]
    return re.compile(r'(?<!\w)' + stem + r'(?:e[nrs]?|ern|n|s)?(?!\w)', re.I)


def _leaf(hit):
    payload = hit.get('payload', {})
    if hit['unit'] == 'trafo' and payload.get('related_source_map'):
        # A mapped access PDF and OCR of its original TIFF can cite the same leaf.
        original = payload.get('related_source') or {}
        if original.get('path') and original.get('page'):
            return hit['unit'], original['path'], original['page']
    if hit.get('page') and hit.get('path'):
        return hit['unit'], hit['path'], hit['page']
    return hit['key']


def _additional(words, query, unit, original):
    leaves = {_leaf(hit) for hit in original}
    seen = {hit['key'] for hit in original}
    variants = [_literal(word) for word in words]
    primary = _literal(query)
    hits = []
    # One parameterized full-text search, no second review scan or recursive expansion.
    term = ' OR '.join(f'"{word}"' for word in words)
    for row in archive_search.text_hits(term, unit, limit=20):
        # Unlocated extraction bundles can mix several unrelated documents.
        if row['kind'].startswith('extract.') and not row.get('path') and row['kind'] != 'extract.catalogue_paths':
            continue
        if row['key'] in seen or _leaf(row) in leaves or primary.search(row['text']):
            continue
        for variant in variants:
            match = variant.search(row['text'])
            if match:
                seen.add(row['key'])
                leaves.add(_leaf(row))
                row['via'] = match[0]
                hits.append(archive_search.describe(row, match[0]))
                break
        if len(hits) >= 5:
            break
    return hits


def terms():
    """Share one optional index between query hints and catalogue descriptions."""
    cfg = settings.MACHINE.get('workbench', {})
    if not cfg.get('vocabulary_enabled', True) or not cfg.get('research_root'):
        return {}
    try:
        path = plain_file(directory(settings.MACHINE) / INDEX)
        info = path.stat()
        return _load(path, (info.st_ino, info.st_mtime_ns, info.st_size))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError, RecursionError):
        return {}


def suggestions(query, unit):
    query = ' '.join(normalize('NFC', query).split())
    if not _word(query):
        return None
    try:
        return _lookup(terms(), query, unit)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError, RecursionError):
        return None


def hints(query, unit, original):
    query = ' '.join(normalize('NFC', query).split())
    try:
        result = suggestions(query, unit)
        if result and result['automatic']:
            # A timeout must roll back only the optional query, not Recherche.
            with transaction.atomic(using='workbench'):
                result['hits'] = _additional(result['automatic'], query, unit, original)
        return result
    except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError, RecursionError, DatabaseError):
        return None
