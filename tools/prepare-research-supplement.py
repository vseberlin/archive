"""Stage the December recovery from verified trial receipts, native text and catalogues.

Use under the archive guard. No changes to holdings, primary manifests or PostgreSQL.
"""
import csv
import hashlib
import json
import re
from pathlib import Path
import shutil
import tempfile
import zipfile

from archive_research.catalogue_supplement import iter_catalogue_supplement
from archive_research.unit_config import UNIT_FOLDERS
from archive_research.research_supplement import NAME
from archive_research.workbench_inputs import _digest, _json, _sha, _relative, InputIntegrityError


def check(ok, context):
    if not ok:
        raise InputIntegrityError(str(context))


def regular(root, name):
    path = root / _relative(name)
    check(path.resolve(strict=True) == path and path.is_file(), name)
    return path


def file_hash(path):
    with path.open('rb') as handle:
        return hashlib.file_digest(handle, 'sha256').hexdigest()


def install_file(source, destination, digest):
    check(destination.parent.resolve(strict=True) == destination.parent, destination)
    if destination.exists():
        check(regular(destination.parent, destination.name) == destination and
              file_hash(destination) == digest, destination)
        return
    with source.open('rb') as src, destination.open('xb') as dst:
        shutil.copyfileobj(src, dst, 1024 * 1024)
    check(file_hash(destination) == digest, destination)


def build(unit, holdings, work, retained, trials, feb_allowed):
    folder = UNIT_FOLDERS[unit]
    staging = work / unit
    check(staging.resolve(strict=True) == staging, unit)
    target = staging / NAME
    if target.exists():
        check(regular(staging, NAME + '.sha256').read_text() ==
              f'{file_hash(regular(staging, NAME))}  {NAME}\n', target)
        return
    output = work / 'positioned-extraction-trial-20261116/outputs'
    catalogue = regular(holdings, f'units/{folder}/CATALOG.csv')
    catalogue_sha = file_hash(catalogue)
    sources = {}
    if unit != 'objektsammlung':
        with catalogue.open(encoding='utf-8-sig', newline='') as handle:
            for row in csv.DictReader(handle):
                if row['file_role'] in ('preservation_master', 'access_derivative'):
                    sources[f"units/{folder}/" + row['final_relative_path'], _sha(row['final_sha256'])] = row['file_role']
    manifest = dict(unit=unit, catalogue_sha256=catalogue_sha, trials=[], members={})
    with tempfile.TemporaryFile(dir=staging) as tmp:
        with zipfile.ZipFile(tmp, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=2) as z:
            def add(name, data, digest=None):
                check(Path(name).name == name and name not in ('', '.', '..', 'index.json'), name)
                sha = _digest(data)
                check(digest is None or sha == digest, name)
                if name in manifest['members']:
                    check(manifest['members'][name] == sha, name)
                    return
                manifest['members'][name] = sha
                z.writestr(name, data, compress_type=(zipfile.ZIP_STORED if
                           name.endswith(('.png', '.npz', '.jpg')) else zipfile.ZIP_DEFLATED))
            rows = b''.join((_json(dict(key=row.key, payload=row.payload, text=row.search_text))+'\n').encode()
                            for row in iter_catalogue_supplement(unit, holdings))
            if rows:
                add('catalogue.jsonl', rows)
            if unit in ('aeb', 'archiv-wf'):
                native = regular(staging, 'native-text-20261222.jsonl').read_bytes()
                seen = set()
                for line in native.splitlines():
                    record = json.loads(line)
                    src = record['source']
                    check(record['unit'] == unit and sources[src['path'], src['sha256']] ==
                          'preservation_master' and src['page'] > 0, src)
                    seen.add((src['path'], src['page']))
                check(len(seen) == len(native.splitlines()) == (190 if unit == 'aeb' else 898), unit)
                add('native.jsonl', native)
            if unit == 'archiv-wf':
                for suffix in ('index-20261221-entries.jsonl', 'index-20261221-readings.json',
                               'index-20261221-words.jsonl', 'ocr-20261221-inventory.json',
                               'ocr-20261221-text.json'):
                    path = regular(retained, 'archiv-wf-' + suffix)
                    add(path.name, path.read_bytes())
            for trial in trials:
                if trial['unit'] != unit:
                    continue
                identity = trial['source'], trial['sha'], trial['page']
                if unit == 'feb' and identity not in feb_allowed:
                    continue
                check(identity[:2] in sources and '/BB-24_1/' not in identity[0], identity)
                name = trial['file']
                data = regular(output, name).read_bytes()
                check(name == 'evidence-' + trial['digest'] + '.json', name)
                add(name, data, trial['digest'])
                result = json.loads(data)['result']
                page = result['page']
                src = page['source']
                check(src['root'] == 'archive' and
                      (src['path'], src['sha256'], page['index']) == identity, name)
                manifest['trials'].append(dict(receipt=name, method=trial['method'],
                                               role=sources[identity[:2]], primary=trial['exact_receipt_owners']))
                for artifact in result['artifacts']:
                    key = artifact['path']
                    check(artifact['root'] == 'artifacts' and Path(key).name == key, key)
                    if key in manifest['members']:
                        check(manifest['members'][key] == artifact['sha256'], key)
                    else:
                        add(key, regular(output, key).read_bytes(), artifact['sha256'])
            check(manifest['members'] and file_hash(catalogue) == catalogue_sha, unit)
            z.writestr('index.json', _json(manifest))
        tmp.seek(0)
        digest = hashlib.file_digest(tmp, 'sha256').hexdigest()
        tmp.seek(0)
        with target.open('xb') as handle:
            shutil.copyfileobj(tmp, handle, 1024 * 1024)
        check(file_hash(target) == digest, unit)
        with (staging / (NAME + '.sha256')).open('x') as handle:
            handle.write(f'{digest}  {NAME}\n')
        print(unit, len(manifest['trials']), len(manifest['members']), target.stat().st_size, flush=True)


def prepare(holdings, work, retained, feb_allowed):
    trials = json.loads(regular(work, 'archive-reconciliation-20261222-trial.json').read_bytes())['rows']
    check(len(feb_allowed) == 650 and len(trials) == 1749, 'Unexpected recovery inputs')
    for unit in sorted(UNIT_FOLDERS):
        build(unit, holdings, work, retained, trials, feb_allowed)


def install(unit, work, research):
    source = work / unit
    destination = research / UNIT_FOLDERS[unit] / 'evidence'
    checksum = regular(source, NAME + '.sha256')
    sha = checksum.read_text()
    digest = sha[:64]
    check(re.fullmatch('[a-f0-9]{64}', digest) and sha == f'{digest}  {NAME}\n', unit)
    install_file(regular(source, NAME), destination / NAME, digest)
    install_file(checksum, destination / checksum.name, file_hash(checksum))
