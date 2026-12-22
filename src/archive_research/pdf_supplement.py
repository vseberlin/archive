"""Recover a PDF's existing text layer with a verified source and leaf binding."""

import hashlib
import math
import os
from pathlib import Path
import re
import stat
import subprocess
import xml.etree.ElementTree as ET

from .contracts import digest as validate_digest, relative_path, require
from .workbench_inputs import _stat_stamp


COORDINATE_SPACE = 'PDF page points, Poppler bbox'


def _page_geometry(info, leaf, size):
    """Conservatively qualify the existing reading viewer's coordinate contract."""
    prefix = rf'^Page\s+{leaf}\s+'
    rotation = re.search(prefix + r'rot:\s+(-?\d+)\s*$', info, re.M)
    geometry = {'rotation': int(rotation[1]) if rotation else None}
    for kind in ('MediaBox', 'CropBox'):
        match = re.search(prefix + kind + r':\s+(-?[\d.]+)\s+(-?[\d.]+)\s+(-?[\d.]+)\s+(-?[\d.]+)\s*$', info, re.M)
        geometry[kind] = list(map(float, match.groups())) if match else None
    issues = []
    media, crop = geometry['MediaBox'], geometry['CropBox']
    if not media or not crop or geometry['rotation'] is None:
        issues.append('Missing PDF page geometry')
    else:
        if geometry['rotation'] != 0:
            issues.append('Rotated PDF: Poppler word coordinates may differ from page dimensions')
        if media != crop:
            issues.append('Different MediaBox and CropBox: reading viewer position unverified')
        if media[:2] != [0, 0]:
            issues.append('Nonzero MediaBox origin: reading viewer position unverified')
        if not all(math.isclose(a, b, abs_tol=.02) for a, b in zip(
                size, (media[2] - media[0], media[3] - media[1]))):
            issues.append('Poppler page size differs from MediaBox')
    return geometry, issues


def _page_words(page, size):
    words = []
    invalid = 0
    width, height = size
    for word in page.iter():
        if word.tag.rsplit('}', 1)[-1] != 'word':
            continue
        value = ''.join(word.itertext()).strip()
        if not value:
            continue
        try:
            bounds = [float(word.attrib[key]) for key in ('xMin', 'yMin', 'xMax', 'yMax')]
            if not all(map(math.isfinite, bounds)):
                raise ValueError('Nonfinite bounds')
        except (KeyError, ValueError):
            bounds = None
        if bounds is None or not (
                0 <= bounds[0] < bounds[2] <= width and 0 <= bounds[1] < bounds[3] <= height):
            invalid += 1
        words.append({'text': value, 'box_xyxy': bounds})
    return words, invalid


def iter_pdf_pages(unit, pdf_path, source_path, digest, leaves):
    """Yield the requested unique one-based leaves in source order.

    Poppler's default -bbox uses the MediaBox. Retain its word stream and raw
    finite positions, including outside-page positions, for later inspection.
    No-word leaves are explicit; invalid geometry never discards their text.
    """
    relative_path(source_path)
    require(source_path.lower().endswith('.pdf'), 'Expected a PDF source path')
    validate_digest(digest)
    require(digest, 'PDF source digest required')
    leaves = list(leaves)
    require(all(type(leaf) is int and leaf > 0 for leaf in leaves), 'Invalid PDF leaf')
    if not leaves:
        return
    selected = set(leaves)
    first, last = min(selected), max(selected)
    selection = ['-f', str(first), '-l', str(last)]
    environment = {**os.environ, 'LC_ALL': 'C'}
    with Path(pdf_path).open('rb') as handle:
        fd = handle.fileno()
        original = os.fstat(fd)
        require(stat.S_ISREG(original.st_mode), 'Expected a regular PDF file')
        require(hashlib.file_digest(handle, 'sha256').hexdigest() == digest,
                'PDF source digest mismatch')
        source = f'/proc/self/fd/{fd}'
        options = dict(capture_output=True, check=True, env=environment, pass_fds=(fd,))
        info = subprocess.run(['pdfinfo', '-box', *selection, source], timeout=60, **options)
        info_text = info.stdout.decode('utf-8', errors='replace')
        count = re.search(r'^Pages:\s+(\d+)', info_text, re.M)
        require(count and last <= int(count[1]), 'PDF leaf outside source')
        version = subprocess.run(['pdftotext', '-v'], capture_output=True, check=True,
                                 timeout=10, text=True, env=environment)
        version_match = re.search(r'^pdftotext version (\S+)', version.stdout + version.stderr, re.M)
        require(version_match, 'Poppler version unavailable')
        result = subprocess.run(['pdftotext', *selection, '-enc', 'UTF-8', '-bbox', source, '-'],
                                timeout=180, **options)
        require(_stat_stamp(os.fstat(fd)) == _stat_stamp(original),
                'PDF source changed during extraction')
    root = ET.fromstring(result.stdout)
    pages = [node for node in root.iter() if node.tag.rsplit('}', 1)[-1] == 'page']
    require(len(pages) == last - first + 1, 'Poppler returned unexpected PDF leaf count')
    for leaf, page in enumerate(pages, first):
        if leaf not in selected:
            continue
        size = [float(page.attrib[key]) for key in ('width', 'height')]
        require(all(math.isfinite(n) and n > 0 for n in size), 'Invalid Poppler page dimensions')
        words, invalid = _page_words(page, size)
        geometry, issues = _page_geometry(info_text, leaf, size)
        if invalid:
            issues.append(f'{invalid} words with malformed or outside-page bounds')
        yield {
            'unit': unit,
            'source': {'root': 'holdings', 'path': source_path, 'sha256': digest, 'page': leaf},
            'text': ' '.join(word['text'] for word in words),
            'words': words,
            'size_points': size,
            'coordinate_space': COORDINATE_SPACE,
            'producer': 'pdftotext',
            'version': version_match[1],
            'status': 'text' if words else 'no_words',
            'geometry_valid': not issues,
            'geometry_issues': issues,
            'pdf_geometry': geometry,
        }
