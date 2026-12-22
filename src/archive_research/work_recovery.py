"""Reopen source-bound results recovered outside the original trial receipt set."""
import csv
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

from .unit_config import UNIT_FOLDERS
from .workbench_inputs import (
    InputIntegrityError, _digest, _locator, _relative, _require_same, _row, _sha, _stamp,
)

NAME = 'work-recovery-20261222.zip'
HELD = 'held-trials-20261222.zip'
KINDS = {'historical_trial', 'document_excerpt', 'regional_comparison', 'sift_control'}
ROLES = {'preservation_master', 'access_derivative', 'related_catalogue_image_original',
         'documentation', 'documentation_original', 'project_document', 'historical_document'}


def check(condition, context):
    if not condition:
        raise InputIntegrityError(f'Invalid work recovery: {context}')


def iter_recovered_rows(unit, *, holdings_root, research_root):
    base = Path(research_root).resolve(strict=True)
    folder = UNIT_FOLDERS[unit]
    name = f'{folder}/evidence/{NAME}'
    path = base / name
    checksum = path.with_suffix('.zip.sha256')
    if not any(f.exists() or f.is_symlink() for f in (path, checksum)):
        return
    catalogue = Path(holdings_root).resolve(strict=True) / 'units' / folder / 'CATALOG.csv'
    stamps = {}
    for file in (path, checksum, catalogue):
        check(file.resolve(strict=True) == file and file.is_file(), file)
        stamps[file] = _stamp(file)
    with path.open('rb') as handle:
        digest = hashlib.file_digest(handle, 'sha256').hexdigest()
    check(checksum.read_text() == f'{digest}  {NAME}\n', name)
    with catalogue.open(encoding='utf-8-sig', newline='') as handle:
        sources = {(f"units/{folder}/" + row['final_relative_path'], _sha(row['final_sha256']),
                    row['file_role']) for row in csv.DictReader(handle) if row['file_role'] in ROLES
                   and not row.get('access_restriction') and not row.get('representation_access_restriction')}
    with ZipFile(path) as archive:
        manifest = json.loads(archive.read('index.json'))
        members = manifest['members']
        check(manifest['unit'] == unit and manifest['catalogue_sha256'] == _digest(catalogue.read_bytes())
              and sorted(archive.namelist()) == sorted([*members, 'index.json']), name)
        for key, sha in members.items():
            check(Path(_relative(key)).name == key and _digest(archive.read(key)) == sha, key)
        yield _row(unit, 'extract.work_recovery', (NAME,), dict(
            result=_locator('research', name, digest, member='index.json'),
            catalogue_sha256=manifest['catalogue_sha256'], members=members, metadata_adopted=False))
        seen = set()
        with archive.open('rows.jsonl') as stream:
            for i, line in enumerate(stream, 1):
                entry = json.loads(line)
                src, key, kind = entry['source'], entry['key'], entry['kind']
                check(kind in KINDS and (kind, key) not in seen and key, key)
                seen.add((kind, key))
                check(src['root'] == 'holdings' and
                      (_relative(src['path']), src['sha256'], entry['role']) in sources, key)
                if kind != 'document_excerpt' and src['path'].lower().endswith('.pdf'):
                    check(type(src.get('page')) is int and src['page'] > 0, key)
                if unit == 'feb' and kind == 'document_excerpt':
                    # Only accessioned documentation spreadsheets can be cited
                    # by whole file. No report PDF can bypass the page check.
                    check(entry['role'] == 'documentation' and
                          src['path'].startswith(f'units/{folder}/documents/') and
                          src['path'].lower().endswith('.xlsx') and 'page' not in src, key)
                elif unit == 'feb':
                    check([src['path'], src['sha256'], src['page']] in manifest['selected_feb_pages'], key)
                check(all(m in members for m in entry['artifacts']), key)
                result = _locator('research', name, digest, member='rows.jsonl',
                                  member_sha256=members['rows.jsonl'], row=i)
                yield _row(unit, 'extract.' + kind, (NAME, key), dict(
                    result=result, source=src, content=entry['content'], file_role=entry['role'],
                    artifacts=entry['artifacts'], status=entry['status'], metadata_adopted=False,
                ), entry['text'])
        check(seen and len(seen) == manifest['count'], name)
    if unit == 'feb':
        yield from _held_inventory(path.with_name(HELD), sources, manifest['catalogue_sha256'])
    for file, stamp in stamps.items():
        _require_same(_stamp(file), stamp, file.name)


def _held_inventory(path, sources, catalogue_digest):
    """Retain the package as inventory only. No page, text or feature is released."""
    checksum = path.with_suffix('.zip.sha256')
    if not any(f.exists() or f.is_symlink() for f in (path, checksum)):
        return
    stamps = {}
    for f in (path, checksum):
        check(f.resolve(strict=True) == f and f.is_file(), f)
        stamps[f] = _stamp(f)
    with path.open('rb') as handle:
        digest = hashlib.file_digest(handle, 'sha256').hexdigest()
    check(checksum.read_text() == f'{digest}  {HELD}\n', path)
    with ZipFile(path) as archive:
        index = json.loads(archive.read('index.json'))
        members, items = index['members'], index['items']
        check(index['unit'] == 'feb' and index['catalogue_sha256'] == catalogue_digest
              and index['status'] == 'held' and index['metadata_adopted'] is False
              and sorted(archive.namelist()) == sorted([*members, 'index.json']), path)
        for name, sha in members.items():
            check(Path(_relative(name)).name == name and _digest(archive.read(name)) == sha, name)
        used = set()
        for item in items:
            src = item['source']
            check(src['root'] == 'holdings' and type(src['page']) is int and src['page'] > 0
                  and (src['path'], src['sha256'], 'preservation_master') in sources
                  and item['hold'].startswith('held_'), path)
            used.update([item['receipt'], *item['artifacts']])
        check(len({item['receipt'] for item in items}) == len(items) == 138 and used == members.keys(), path)
    for f, stamp in stamps.items():
        _require_same(_stamp(f), stamp, f.name)
    name = f"{UNIT_FOLDERS['feb']}/evidence/{HELD}"
    yield _row('feb', 'extract.held_inventory', (HELD,), dict(
        result=_locator('research', name, digest, member='index.json'), status='held',
        receipts=len(items), members=len(members), catalogue_sha256=catalogue_digest, metadata_adopted=False))
