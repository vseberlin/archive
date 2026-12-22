"""Portable extract inputs for the private workbench projection."""
import ast
from pathlib import Path, PurePosixPath
import re
import struct
from xml.etree import ElementTree

from .workbench_inputs import (
    OFFLINE_ERRNOS, InputIntegrityError, InputOfflineError, _Research, _require_same, _row,
)

from .unit_config import UNIT_FOLDERS

# These are words recorded by the producer. Paths, technical IDs, numeric
# descriptors, review histories and agent transport events are not text readings.
TEXT_FIELDS = frozenset(('text', 'ocr_text', 'native_text', 'paddle_text', 'header_text', 'positioned_lines',
                         'title', 'description', 'caption', 'label', 'transcription', 'words', 'lines'))

PINNED_EVIDENCE = re.compile(r'evidence-[a-f0-9]{64}\.json')
LEGACY_EVIDENCE = re.compile(r'[a-f0-9]{64}\.json')
TRIAL_DIRECTORY = re.compile(r'positioned-extraction-trial-\d{8}')
TFA_TRIAL_RESULTS = re.compile(
    r'(?:TFA-\d+-face-(?:comparison|review)-\d{8}|profile-packet-TFA-\d+-\d{8}|'
    r'object-outlines-fresh-tfa-\d+-\d{8}-check|roof-trace-tfa-\d+(?:-hidden)?|'
    r'research-baseline-tfa-(?:halftone-)?retrieval-\d{8})\.json'
)
WF_TRIAL_RESULTS = re.compile(
    r'(?:WFS-\d{4}-\d{2}-p\d+-lower-left-review-\d{8}|'
    r'newspaper-(?:page6-(?:automatic-order|evaluation)|seven-page-results)-\d{8}|'
    r'table-recovery(?:-v2)?-newspaper-parts-\d{8}|'
    r'wf-(?:caption-extension-(?:pages|predictions|score|assisted-score)|'
    r'face-(?:crops|predictions|score)|heldout-(?:pages|predictions|score)|'
    r'interior-five-caption-misses|nearby-passages|'
    r'scrfd10g-(?:predictions|score)|scrfd-preprocessing-\d{8}-[a-z-]+-predictions|'
    r'scrfd-smoothing-sweep-\d{8}-[\d.]+-predictions|'
    r'semantic-caption-(?:candidates|(?:counted-credit-|credit-word-)?score)|'
    r'sigma4-expanded-(?:pages|photo-regions|predictions|score)|signing-photo-check|'
    r'speaker-grouping(?:-score)?|photo-caption-baseline-\d{8}-proposals|'
    r'photo-caption-eval-\d{8}-validation-pages|\d{4}-\d{2}-blind-caption-search)'
    r'(?:-\d{8})?)\.json'
)
TFA_PROVISIONAL_RESULTS = frozenset((
    'finish-lettering-20261205-technical-trial-latin-table-proposals.json',
    'finish-ocr-20261205-diagram-check.json',
    'finish-ocr-20261205-source-plate-check.json',
    'plate-prod50-20261205-search.json',
))


def _searchable(value, selected=False):
    if isinstance(value, str):
        if selected and value.strip():
            yield value
    elif isinstance(value, list):
        for item in value:
            yield from _searchable(item, selected)
    elif isinstance(value, dict):
        for key, item in value.items():
            if key in TEXT_FIELDS or isinstance(item, (list, dict)):
                yield from _searchable(item, key in TEXT_FIELDS)


def _text(value):
    return ' '.join(_searchable(value))


def _json_rows(research, path):
    if path.endswith('.json'):
        yield research.read_json(path)
    else:
        yield from research.records(path)


def _historical_vector(data):
    # The retained Kurt Schwarz run exported 512-dimensional NPY v1 float32.
    if data[:8] != b'\x93NUMPY\x01\x00' or len(data) < 10:
        raise InputIntegrityError('Unexpected NPY format')
    size = int.from_bytes(data[8:10], 'little')
    if size > 4096 or len(data) != 10 + size + 512 * 4:
        raise InputIntegrityError('Unexpected NPY dimensions')
    header = ast.literal_eval(data[10:10+size].decode('ascii').strip())
    _require_same(header, {'descr': '<f4', 'fortran_order': False, 'shape': (512,)}, 'NPY header')
    return list(struct.unpack_from('<512f', data, 10+size))


def _supplementary_indexes(unit, research):
    for name in sorted(research.checksums):
        file = PurePosixPath(name)
        if file.suffix not in ('.csv', '.jsonl', '.tsv', '.json'):
            continue
        if not (name.startswith(('indexes/historical-visual/', 'indexes/historical-documents/',
                                 'indexes/cross-unit/'))
                or name in ('indexes/catalogue-paths.jsonl', 'indexes/staging-exclusions.tsv',
                            'indexes/feature-binding-gaps.tsv', 'indexes/wf-1967-1968-extractions-20261201.jsonl')):
            continue
        for index, value in enumerate(_json_rows(research, name)):
            payload = {'content': value, 'result': research.locator(name, row=index), 'metadata_adopted': False}
            vector = None
            if name == 'indexes/historical-visual/openclip.jsonl':
                member = value['feature_member']
                if member not in research.checksums:
                    raise InputIntegrityError(f'Missing vector checksum: {member}')
                vector = _historical_vector(research.data(member))
                payload['feature'] = research.locator(member)
            elif name == 'indexes/wf-1967-1968-extractions-20261201.jsonl':
                vector = value.get('vector')
            yield _row(unit, 'extract.' + file.stem.replace('-', '_'), (name, index),
                       payload, _text(value), vector or None)


def _ancillary_documents(research):
    for record in research.records('inventory.csv'):
        if record['kind'] != 'ancillary_document':
            continue
        name, index = record['result'], int(record['row_index'])
        doc = research.cached_json(name)['documents'][index]
        if (doc['source']['unit_relative_path'] != record['source_path']
                or doc['source']['catalogue_sha256'] != record['source_sha256']):
            raise InputIntegrityError('Ancillary source path mismatch')
        yield _row('tfa', 'extract.ancillary_document', (record['source_path'],), {
            'source': record, 'result': research.locator(name, selector=f'/documents/{index}'), 'content': doc,
        }, _text(doc))


def _named_specialist_result(unit, file, trial_output):
    if unit == 'tfa':
        return (
            trial_output and TFA_TRIAL_RESULTS.fullmatch(file.name)
            or str(file.parent) == 'evidence/tfa-extraction/provisional'
            and file.name in TFA_PROVISIONAL_RESULTS
        )
    return unit == 'wf-sender' and trial_output and WF_TRIAL_RESULTS.fullmatch(file.name)


def _page_words(element):
    children = [word for child in element if child.tag.rsplit('}', 1)[-1] != 'TextEquiv'
                for word in _page_words(child)]
    if children:
        return children
    alternatives = element.findall('{*}TextEquiv')
    if alternatives:
        primary = alternatives[0]
        for alternative in alternatives:
            if alternative.get('index') == '0':
                primary = alternative
                break
        return [primary.findtext('{*}Unicode') or primary.findtext('{*}PlainText') or '']
    return []


def _positioned_xml(unit, research, name, page_xml):
    data = research.data(name)
    doc = ElementTree.fromstring(data)
    payload = {'result': research.locator(name), 'xml': data.decode('utf-8-sig')}
    if page_xml:
        page = doc.find('{*}Page')
        if page is None or not page.get('imageFilename'):
            raise InputIntegrityError(f'Missing PAGE XML image reference: {name}')
        payload['image_reference'] = page.get('imageFilename')
        payload['reference_status'] = 'reference' if name.endswith('.gt.page.xml') else 'machine_reading'
        words = _page_words(page)
    else:
        words = [e.get('CONTENT') or e.text for e in doc.iter()
                 if e.tag.rsplit('}', 1)[-1] in ('String', 'word')]
    return _row(unit, 'extract.positioned_xml', (name,), payload, ' '.join(w for w in words if w))


def _supplementary_evidence(unit, research):
    pinned_digests = {
        digest for name, digest in research.checksums.items()
        if name.startswith('evidence/') and PINNED_EVIDENCE.fullmatch(PurePosixPath(name).name)
    }
    for name in sorted(research.checksums):
        if not name.startswith('evidence/'):
            continue
        file = PurePosixPath(name)
        trial_output = len(file.parts) >= 4 and file.parts[2] == 'outputs' and bool(
            TRIAL_DIRECTORY.fullmatch(file.parts[1]))
        if PINNED_EVIDENCE.fullmatch(file.name):
            value = research.read_json(name)
            yield _row(unit, 'extract.positioned_evidence', (name,), {
                'result': research.locator(name), 'content': value,
            }, _text(value))
        elif (unit in ('tfa', 'wf-sender') and trial_output and LEGACY_EVIDENCE.fullmatch(file.name)
              and research.checksums[name] not in pinned_digests):
            value = research.read_json(name)
            result = value.get('result', {}) if isinstance(value, dict) else {}
            source = result.get('page', {}).get('source', {})
            if result.get('format') == 'archive-research-result-1' and source.get('root') == 'archive' and (
                source.get('path', '').startswith(f'units/{unit}/')
            ):
                yield _row(unit, 'extract.positioned_evidence', (name,), {
                    'result': research.locator(name), 'content': value,
                }, _text(value))
        elif _named_specialist_result(unit, file, trial_output):
            value = research.read_json(name)
            yield _row(unit, 'extract.specialist_evidence', (name,), {
                'result': research.locator(name), 'content': value, 'metadata_adopted': False,
            }, _text(value))
        else:
            page_xml = unit == 'wf-sender' and trial_output and name.endswith(('.ocr.page.xml', '.gt.page.xml'))
            if page_xml or name.endswith(('.alto.xml', '.bbox.xhtml')):
                yield _positioned_xml(unit, research, name, page_xml)


def _primary_results(unit, research, holdings_root, research_root):
    from .retained_extracts import RETAINED_LOOKUP_UNITS, iter_retained_extracts
    yield from _supplementary_indexes(unit, research)
    yield from _supplementary_evidence(unit, research)
    if unit in RETAINED_LOOKUP_UNITS:
        yield from iter_retained_extracts(unit, holdings_root=holdings_root, research_root=research_root)
    elif unit in ('aeb', 'trafo'):
        from .packet_extracts import iter_packet_extracts
        yield from iter_packet_extracts(unit, research)
    elif unit == 'tfa':
        yield from _ancillary_documents(research)


def iter_extract_rows(unit, *, holdings_root, research_root):
    from .research_supplement import iter_supplement_rows
    from .runpod_returns import iter_runpod_rows
    from .work_recovery import iter_recovered_rows
    if unit not in UNIT_FOLDERS:
        raise ValueError(f'Unknown extract unit: {unit}')
    try:
        research = _Research(Path(research_root), unit, physical_name=UNIT_FOLDERS[unit])
        inventory = 'inventory.csv'
        if inventory not in research.checksums:
            raise InputIntegrityError(f'{unit} is missing the installed inventory')
        for path, digest in sorted(research.checksums.items()):
            if not re.fullmatch('[a-f0-9]{64}', digest):
                raise InputIntegrityError(f'Invalid installed checksum: {unit}/{path}')
            yield _row(unit, 'extract.artifact', (path,), {'result': research.locator(path),
                       'manifest_sha256': research.checksum_file_sha256})
        for i, record in enumerate(research.records(inventory)):
            yield _row(unit, 'extract.inventory', (i,), {'content': record, 'result': research.locator(inventory, row=i)})
        # Recovered material must never mask a missing primary projection.
        produced = False
        for row in _primary_results(unit, research, holdings_root, research_root):
            produced = True
            yield row
        if not produced:
            raise InputIntegrityError(f'{unit} contained no primary extract results')
        yield from iter_supplement_rows(unit, holdings_root=holdings_root, research_root=research_root)
        yield from iter_recovered_rows(unit, holdings_root=holdings_root, research_root=research_root)
        yield from iter_runpod_rows(unit, holdings_root=holdings_root, research_root=research_root)
        research.verify_indexes()
    except OSError as error:
        if isinstance(error, FileNotFoundError) or error.errno in OFFLINE_ERRNOS:
            raise InputOfflineError(f'{unit} retained input unavailable: {error.filename or error}') from error
        raise
