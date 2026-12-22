"""Bind the legacy Objektsammlung file locators to accession manifests."""
import csv
import io
import os
import re
import subprocess

from django.conf import settings

from archive_research.contracts import relative_path, require
from archive_research.evidence_files import open_evidence
from archive_research.workbench_inputs import _stat_stamp

from . import historical

UNIT = 'objektsammlung'
PREFIX = 'units/objektsammlung'
ROLES = {
    'selected_master': ('selected_master_path', 'selected_master'),
    'access_derivative': ('access_derivative_path', 'generated_access_derivative'),
}

# Blank digests are candidates for manifest binding only. Keep the ordinary
# historical file predicate unchanged for every other query.
FILE_CANDIDATE_SQL = f"""({historical.FILE_SQL} OR (
    unit='{UNIT}' AND kind='extract.catalogue_paths'
    AND payload#>>'{{content,unit_key}}'=unit
    AND payload#>>'{{content,sha256}}'=''
    AND payload#>>'{{content,role}}' IN ('selected_master','access_derivative')
    AND payload#>>'{{content,record_key}}'=payload#>>'{{content,inventory}}'
    AND payload#>>'{{content,record_key}}' ~ '[^[:space:]]'
    AND {historical._local('payload', "payload->'content'")}
    AND {historical._location("payload#>>'{content,source_path}'", "payload#>>'{content,role}'", locator=True)}
))"""


def _read_csv(root, name, fields):
    with open_evidence(root, f'{PREFIX}/{name}', PREFIX) as handle:
        before = _stat_stamp(os.fstat(handle.fileno()))
        data = handle.read()
        require(_stat_stamp(os.fstat(handle.fileno())) == before, 'Manifest changed while reading')
    reader = csv.DictReader(io.StringIO(data.decode('utf-8-sig'), newline=''), strict=True)
    columns = reader.fieldnames or []
    require(set(fields).issubset(columns) and len(set(columns)) == len(columns), 'Invalid manifest columns')
    rows = list(reader)
    require(all(None not in row and None not in row.values() for row in rows), 'Malformed manifest row')
    return rows


def _one(rows):
    matches = list(rows)
    require(len(matches) == 1, 'Expected exactly one manifest binding')
    return matches[0]


def _local(row):
    return all((row.get(field) or '') in ('', 'publication blocked') for field in historical.RESTRICTIONS)


def _bound_pair(inventory, catalogues, representations, checksums):
    catalogue = _one(row for row in catalogues if inventory in (row['inventory'], row['archival_object_id']))
    md_id = catalogue['md_object_id']
    require(catalogue['inventory'] == catalogue['archival_object_id'] == inventory
            and md_id.strip() and _local(catalogue), 'Invalid catalogue identity')
    _one(row for row in catalogues if row['md_object_id'] == md_id)
    result = {}
    master_path = catalogue['selected_master_path']
    for role, (field, representation_role) in ROLES.items():
        path = catalogue[field]
        relative_path(path)
        _one(row for row in catalogues for candidate in ('selected_master_path', 'access_derivative_path')
             if row[candidate] == path)
        representation = _one(row for row in representations if row['role'] == representation_role
                              and (row['inventory'] == inventory or row['md_object_id'] == md_id))
        require(representation['inventory'] == inventory and representation['md_object_id'] == md_id
                and representation['relative_path'] == path and _local(representation),
                'Conflicting representation identity')
        _one(row for row in representations if row['relative_path'] == path)
        require(representation['derivative_of'] == ('' if role == 'selected_master' else master_path),
                'Incorrect representation derivation')
        checksum = _one(row for row in checksums if row['relative_path'] == path)
        digest, size = representation['sha256'], representation['size_bytes']
        require(digest == checksum['sha256'] and size == checksum['size_bytes']
                and re.fullmatch(r'[1-9][0-9]*', size), 'Conflicting payload checksum')
        meta = dict(unit_key=UNIT, role=role, source_path=f'{PREFIX}/{path}', sha256=digest)
        require(historical.file_allowed(UNIT, meta), 'Invalid manifest file locator')
        result[role] = meta
    return md_id, result


def bind_finding_files(files, *, holdings_root=None):
    """Resolve missing digests for a batch, reopening manifests on each call."""
    manifests = None
    pairs = {}
    bound = []
    for file in files:
        if file['unit'] != UNIT or file['payload'].get('sha256') != '':
            bound.append(file)
            continue
        meta = file['payload']
        inventory = meta.get('inventory')
        if not (meta.get('unit_key') == UNIT and meta.get('role') in ROLES and isinstance(inventory, str)
                and inventory.strip() and meta.get('record_key') == inventory and _local(meta)):
            continue
        if manifests is None:
            try:
                root = holdings_root if holdings_root is not None else settings.MACHINE['source_roots']['archive']
                manifests = (
                    _read_csv(root, 'CATALOG.csv',
                              ('inventory', 'archival_object_id', 'md_object_id', 'selected_master_path', 'access_derivative_path')),
                    _read_csv(root, '00_MANIFESTS/representations.csv',
                              ('inventory', 'md_object_id', 'role', 'relative_path', 'sha256', 'size_bytes', 'derivative_of')),
                    _read_csv(root, '00_MANIFESTS/payload-checksums.csv', ('relative_path', 'sha256', 'size_bytes')),
                )
            except (OSError, ValueError, KeyError, TypeError, AttributeError, csv.Error, subprocess.SubprocessError):
                manifests = ()
        if not manifests:
            continue
        if inventory not in pairs:
            try:
                pairs[inventory] = _bound_pair(inventory, *manifests)
            except ValueError:
                pairs[inventory] = None
        if pairs[inventory] is None:
            continue
        md_id, pair = pairs[inventory]
        resolved = pair[meta['role']]
        if (meta.get('source_path') != resolved['source_path']
                or meta.get('md_object_id') not in (None, '', md_id)):
            continue
        payload = dict(meta, sha256=resolved['sha256'])
        if historical.file_allowed(UNIT, payload):
            bound.append(dict(file, payload=payload))
    return bound
