"""Private, rebuildable gallery bindings for the retained SIFT signatures."""
from functools import lru_cache
from io import BytesIO
import json
from zipfile import BadZipFile, ZipFile

import numpy as np
from django.conf import settings
from django.db import connections, transaction

from archive_research import sift_retrieval as sift
from archive_research.common import atomic_write, plain_file, work_root
from archive_research.contracts import encoded, require
from archive_research.unit_config import CORE, catalogue
from archive_research.workbench_inputs import _stat_stamp


GROUPS = (*CORE, 'archive')
MAX_BYTES = 128 * 1024**2
VERSION = 1


def cache_path():
    return plain_file(work_root(settings.RUNTIME_ROOT / 'cache') / 'sift-gallery-rows.json')


def _imports(stamps):
    return {unit: imported_at.isoformat() for unit, imported_at in stamps}


def _gallery(group):
    if group == 'archive':
        return sift.archive_gallery()
    return {'photo': sift.photo_gallery, 'issue': sift.gallery}[catalogue(group)]()


def _index_path(group):
    if group == 'archive':
        return sift.archive_cache_path(settings.RUNTIME_ROOT)
    return sift.cache_path(settings.RUNTIME_ROOT, catalogue(group) == 'photo')


def _binding(path):
    """Inspect just the small fingerprint NPY member, without loading signatures."""
    with ZipFile(plain_file(path)) as archive:
        info = archive.getinfo('binding.npy')
        require(info.file_size <= 4096, 'Oversize SIFT index fingerprint')
        with archive.open(info) as handle:
            data = BytesIO(handle.read(4097))
    version = np.lib.format.read_magic(data)
    require(version in ((1, 0), (2, 0)), 'Unsupported SIFT fingerprint header')
    header = (np.lib.format.read_array_header_1_0 if version == (1, 0)
              else np.lib.format.read_array_header_2_0)
    shape, _, dtype = header(data)
    require(shape == () and dtype.kind == 'U' and dtype.itemsize == 256,
            'Invalid SIFT fingerprint')
    data.seek(0)
    return str(np.load(data, allow_pickle=False))


def build_cache():
    """Capture all bindings in one read-only projection snapshot and publish atomically."""
    target = cache_path()
    with transaction.atomic(using='workbench'), connections['workbench'].cursor() as cur:
        cur.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        cur.execute('SELECT unit, imported_at FROM workbench.unit_import ORDER BY unit')
        imports = _imports(cur.fetchall())
        require(all(unit in imports for unit in CORE), 'Incomplete SIFT imports')
        galleries = {}
        for group in GROUPS:
            rows = _gallery(group)
            require(_binding(_index_path(group)) == sift.fingerprint(rows),
                    f'Stale SIFT index: {group}')
            galleries[group] = rows
        data = encoded(dict(version=VERSION, imports=imports, galleries=galleries)).encode('utf-8')
        require(len(data) <= MAX_BYTES, 'Oversize SIFT gallery cache')
    atomic_write(target, data)
    return target, {group: len(rows) for group, rows in galleries.items()}


@lru_cache(maxsize=1)
def _document(path, stamp):
    with path.open('rb') as handle:
        data = handle.read(MAX_BYTES + 1)
    require(len(data) <= MAX_BYTES, 'Oversize SIFT gallery cache')
    document = json.loads(data)
    require(isinstance(document, dict) and document.get('version') == VERSION,
            'Unsupported SIFT gallery cache')
    return document


def _cached_rows(group, imports):
    try:
        path = cache_path()
        stat = path.stat()
        require(stat.st_size <= MAX_BYTES and stat.st_mode & 0o077 == 0,
                'Unsafe SIFT gallery cache')
        document = _document(path, _stat_stamp(stat))
        expected = _imports(imports)
        saved = document['imports']
        require(isinstance(saved, dict), 'Invalid SIFT import stamps')
        if group != 'archive':
            # Both existing core callers key their in-memory indices on these units.
            saved = {unit: saved[unit] for unit in CORE}
        require(expected == saved, 'Stale SIFT gallery cache')
        rows = document['galleries'][group]
        require(isinstance(rows, list) and rows and all(isinstance(row, dict) for row in rows),
                'Invalid SIFT gallery rows')
        return rows
    except (ValueError, KeyError, TypeError, OSError, RecursionError):
        return None


def load_gallery(group, path, imports):
    rows = _cached_rows(group, imports)
    if rows is not None:
        try:
            return rows, sift.load_index(rows, path)
        except (ValueError, KeyError, TypeError, OSError, EOFError, BadZipFile, RecursionError):
            pass
    rows = _gallery(group)
    return rows, sift.load_index(rows, path)
