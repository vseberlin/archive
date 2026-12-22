"""Reopen the portable recovery supplement without any dependency on the work area."""
from collections import defaultdict
import csv
import hashlib
import json
from pathlib import Path
import zipfile

from .catalogue_supplement import iter_catalogue_supplement
from .unit_config import UNIT_FOLDERS
from .workbench_inputs import (
    InputIntegrityError, _digest, _locator, _relative, _require_same, _row, _stamp,
)

NAME = 'research-supplement-20261222.zip'


def _check(ok, context):
    if not ok:
        raise InputIntegrityError(f'Invalid research supplement: {context}')


def _file_hash(path):
    with path.open('rb') as handle:
        return hashlib.file_digest(handle, 'sha256').hexdigest()


def _native(unit, archive, result, sources):
    seen = set()
    for i, line in enumerate(archive.open('native.jsonl'), 1):
        page = json.loads(line)
        src = page['source']
        leaf, path = src['page'], src['path']
        _check(page['unit'] == unit and src['root'] == 'holdings' and
               (path, src['sha256']) in sources and path.lower().endswith('.pdf')
               and type(leaf) is int and leaf > 0 and (path, leaf) not in seen, path)
        seen.add((path, leaf))
        words = page['words']
        _check(page['text'] == ' '.join(word['text'] for word in words), path)
        value = dict(positioned_words=words, word_count=len(words), pdf_leaf=leaf,
                     size_points=page['size_points'], pdf_geometry=page['pdf_geometry'])
        yield _row(unit, 'extract.native_text', (NAME, path, leaf), {
            'source': src, 'result': result('native.jsonl', row=i), 'value': value,
            'method': 'native_text', 'recipe': dict(engine=page['producer'], version=page['version']),
            'coordinate_space': page['coordinate_space'] if page['geometry_valid'] else None,
            'raw_coordinate_space': page['coordinate_space'], 'geometry_issues': page['geometry_issues'],
            'status': page['status'], 'metadata_adopted': False,
        }, page['text'])


def _directory(archive, result, sources):
    # The producer's document indexes are zero-based, PDF leaves are one-based.
    inventory = json.loads(archive.read('archiv-wf-ocr-20261221-inventory.json'))
    name = 'archiv-wf-index-20261221-entries.jsonl'
    for i, line in enumerate(archive.open(name), 1):
        entry = json.loads(line)
        index, leaf = map(int, entry['page'].split('/'))
        doc = inventory[index]
        _check(index == doc['index'] and index >= 0 and 1 <= leaf <= doc['pages']
               and leaf == entry['leaf'] and entry['sha'] == doc['sha256']
               and (doc['source'], entry['sha']) in sources, (name, i))
        src = _locator('holdings', doc['source'], entry['sha'], page=leaf)
        text = ' '.join(str(entry[key]) for key in (
            'year', 'dept', 'unit', 'person', 'kst', 'building', 'floor', 'phone', 'raw'
        ) if entry.get(key))
        yield _row('archiv-wf', 'extract.directory_candidate', (NAME, i), {
            'source': src, 'result': result(name, row=i), 'content': entry,
            'record_key': doc['key'], 'metadata_adopted': False, 'status': 'proposal',
        }, text)


def _trials(unit, archive, index, result, catalogue):
    if not index['trials']:
        return
    with catalogue.open(encoding='utf-8-sig', newline='') as handle:
        roles = {(f"units/{UNIT_FOLDERS[unit]}/" + row['final_relative_path'],
                  row['final_sha256'].removeprefix('sha256:').lower(), row['file_role'])
                 for row in csv.DictReader(handle)
                 if row['file_role'] in ('preservation_master', 'access_derivative')}
    readings = defaultdict(dict)
    for trial in index['trials']:
        name = trial['receipt']
        _check(name == 'evidence-' + index['members'][name] + '.json', name)
        evidence = json.loads(archive.read(name))
        data = evidence['result']
        page = data['page']
        original = page['source']
        path, digest, leaf = original['path'], original['sha256'], page['index']
        pdf = page['kind'] == 'pdf'
        _check((path, digest, trial['role']) in roles, name)
        _check(original['root'] == 'archive' and _relative(path).startswith(
            'units/' + UNIT_FOLDERS[unit] + '/') and len(digest) == 64 and
            pdf == path.lower().endswith('.pdf') and type(leaf) is int and
            (leaf > 0 if pdf else leaf == 0), name)
        src = _locator('holdings', path, digest, **({'page': leaf} if pdf else {'frame': 0}))
        for artifact in data['artifacts']:
            _check(artifact['root'] == 'artifacts' and
                   index['members'][artifact['path']] == artifact['sha256'], name)
        # Keep each producer's coordinates, partial status and raw words separately.
        # Older visual features do not enter a current embedding space.
        yield _row(unit, 'extract.trial_receipt', (name,), {
            'source': src, 'result': result(name), 'method': trial['method'],
            'file_role': trial['role'], 'primary': trial['primary'], 'status': data['status'],
            'artifacts': data['artifacts'], 'region': data.get('region'),
            'words': evidence.get('words') if not trial['primary'] else None,
            'metadata_adopted': False,
        })
        if trial['primary'] or data['status'] not in ('complete', 'partial') or trial['method'] != 'ocr':
            continue
        text = ' '.join(w['text'] for w in evidence.get('words', [])).strip()
        if text:
            readings[path, digest, leaf].setdefault(text, []).append(name)
    for (path, digest, leaf), variants in readings.items():
        src = _locator('holdings', path, digest, **({'page': leaf} if leaf else {'frame': 0}))
        yield _row(unit, 'extract.trial_ocr', (NAME, path, leaf), {
            'source': src, 'result': result('index.json'), 'metadata_adopted': False,
            'variants': [dict(text=text, receipts=names) for text, names in variants.items()],
            'status': 'alternative readings',
        }, '\n'.join(variants))


def iter_supplement_rows(unit, *, holdings_root, research_root):
    base = Path(research_root).resolve(strict=True)
    folder = UNIT_FOLDERS[unit]
    path = base / folder / 'evidence' / NAME
    yield from _read_package(unit, holdings_root, path)
    if unit == 'brigadebuecher' and path.exists():
        yield from _alternate_transcripts(base)


def _read_package(unit, holdings_root, path):
    folder = UNIT_FOLDERS[unit]
    checksum = path.with_suffix('.zip.sha256')
    if not path.exists() and not checksum.exists() and not path.is_symlink() and not checksum.is_symlink():
        return
    catalogue = Path(holdings_root).resolve(strict=True) / 'units' / folder / 'CATALOG.csv'
    stamps = {}
    for file in (path, checksum, catalogue):
        _check(file.resolve(strict=True) == file and file.is_file(), file)
        stamps[file] = _stamp(file)
    sha = _file_hash(path)
    _check(checksum.read_text() == f'{sha}  {NAME}\n', checksum)
    locator = _locator('research', f'{folder}/evidence/{NAME}', sha)
    with zipfile.ZipFile(path) as archive:
        index = json.loads(archive.read('index.json'))
        members = index['members']
        _check(index['unit'] == unit and index['catalogue_sha256'] == _file_hash(catalogue)
               and sorted(archive.namelist()) == sorted([*members, 'index.json']), path)
        for name, digest in members.items():
            _check(Path(_relative(name)).name == name and _digest(archive.read(name)) == digest, name)

        def result(name, **where):
            return dict(locator, member=name, member_sha256=members.get(name) or
                        _digest(archive.read(name)), **where)

        yield _row(unit, 'extract.supplement', (NAME,), {
            'result': result('index.json'), 'catalogue_sha256': index['catalogue_sha256'],
            'members': members, 'metadata_adopted': False,
        })
        sources = set()
        if 'catalogue.jsonl' in members:
            with archive.open('catalogue.jsonl') as stream:
                for row in iter_catalogue_supplement(unit, holdings_root):
                    expected = dict(key=row.key, payload=row.payload, text=row.search_text)
                    _check(json.loads(stream.readline()) == expected, row.key)
                    src = row.payload['source']
                    sources.add((src['path'], src['sha256']))
                    yield row
                _check(not stream.readline(), 'extra catalogue records')
        if 'native.jsonl' in members:
            yield from _native(unit, archive, result, sources)
        if unit == 'archiv-wf':
            yield from _directory(archive, result, sources)
        yield from _trials(unit, archive, index, result, catalogue)
    for file, stamp in stamps.items():
        _require_same(_stamp(file), stamp, file.name)


def _alternate_transcripts(base):
    """Retain the six comparison readings separately from the original draft."""
    name = 'alternate-transcripts-20261222.json'
    relative = 'brigadebuecher/evidence/' + name
    path = base / relative
    checksum = base / (relative + '.sha256')
    _check(all(p.resolve(strict=True) == p and p.is_file() for p in (path, checksum)), name)
    data = path.read_bytes()
    digest = _digest(data)
    _check(checksum.read_text() == f'{digest}  {name}\n', name)
    entries = json.loads(data)
    _check(len(entries) == 6, name)
    for i, item in enumerate(entries, 1):
        prep = item['preparation']
        ref = _relative(prep['path'])
        _check(prep['root'] == 'research' and ref.startswith('brigadebuecher/evidence/')
               and (base / ref).resolve(strict=True) == base / ref, ref)
        raw = (base / ref).read_bytes()
        _check(_digest(raw) == prep['sha256'], ref)
        original = json.loads(raw)
        attachment, = original['transport']['attachments']
        source, draft = item['source'], item['assessment']
        _check(source['root'] == 'holdings' and attachment['role'] == 'complete-page'
               and draft['page_id'] == attachment['id']
               and item['image_sha256'] == attachment['transport_sha256']
               and all(source[k] == original['source'][k] for k in ('path', 'sha256'))
               and source['member'] == original['member']
               and (source.get('page') == original['index'] if original['kind'] == 'pdf'
                    else source.get('frame', 0) == original['index'])
               and item['metadata_adopted'] is False, ref)
        yield _row('brigadebuecher', 'extract.alternate_transcript', (name, draft['page_id']),
                   dict(item, result=_locator('research', relative, digest, row=i)),
                   '\n'.join(line['text'] for line in draft['lines']))
