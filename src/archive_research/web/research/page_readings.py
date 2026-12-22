"""Source-bound reading comparison. Preserve the producer text and draft uncertainty."""
from difflib import SequenceMatcher
from itertools import groupby
from pathlib import PurePosixPath
import re
import unicodedata

from archive_research.common import require
from archive_research.unit_config import UNIT_FOLDERS
from archive_research.workbench_inputs import _key
from ..search import historical, workbench_records as search
from ..links import _media_url, _url

KINDS = {
    'extract.ocr': 'OCR',
    'extract.native_text': 'Eingebetteter PDF-Text',
    'extract.draft_transcript': 'Brigadebuch · Transkriptentwurf',
    'extract.prior_ocr': 'Frühere OCR',
    'extract.prior_language_correction': 'Frühere Sprachkorrektur',
    'extract.paddle': 'PaddleOCR · Ausschnitte',
}
# The two newspaper and photo passage viewers have their own source and revision contracts.
FIELDS = 'unit, kind, record_key AS key, search_text AS text, payload::text, content_sha256 AS digest'
READING_LIMIT = 50000


def reading_url(key):
    return _url('workbench_reading', key=key)


def key_parts(key):
    parts = key.split(':', 2)
    require(len(key) <= 1024 and '\x00' not in key and len(parts) == 3
            and parts[0] in UNIT_FOLDERS and parts[1] in KINDS, 'Unknown reading')
    return parts[:2]


def record(key):
    unit, kind = key_parts(key)
    rows = search._rows('workbench', f"""
        SELECT {FIELDS} FROM workbench.record WHERE {historical.TEXT_SQL} AND (unit,kind,record_key)=(%s,%s,%s)
    """, [unit, kind, key])
    require(len(rows) == 1, 'Missing reading')
    return rows[0]


def excerpt_scan(unit, excerpt):
    """Use the original scan only on the exact same source, representation and leaf."""
    key = excerpt['prior_record']
    if key.startswith(unit + ':extract.trial_ocr:'):
        rows = search._rows('workbench', f"""
            SELECT payload::text FROM workbench.record
            WHERE {historical.TEXT_SQL} AND unit=%s AND kind='extract.trial_ocr' AND record_key=%s
        """, [unit, key])
        if len(rows) != 1 or rows[0]['payload']['source'] != excerpt['source']:
            return ''
        key = rows[0]['payload']['prior_record']
    if not key.startswith(unit + ':extract.ocr:'):
        return ''
    try:
        original = record(key)
        if original['payload']['source'] != excerpt['source']:
            return ''
        source(original)
    except (ValueError, KeyError, TypeError):
        return ''
    return _media_url('reading-page', key, original['digest'])


def source(row):
    src = row['payload']['source']
    path = src['path']
    prefix = 'units/' + UNIT_FOLDERS[row['unit']] + '/'
    require(src['root'] == 'holdings' and (path.startswith((prefix + 'masters/', prefix + 'export/'))
            or (row['unit'] == 'aeb' and row['kind'] == 'extract.native_text'
                and path.startswith(prefix + 'documents/') and path.lower().endswith('.pdf')))
            and re.fullmatch('[a-f0-9]{64}', src['sha256']), 'Missing or foreign source')
    suffix = PurePosixPath(path).suffix.lower()
    require(suffix in ('.pdf', '.jpg', '.jpeg', '.tif', '.tiff', '.png'), 'Unsupported reading source')
    if row['kind'] == 'extract.draft_transcript':
        view = row['payload']['content']['prepared_view']
        expected = 'pdf' if suffix == '.pdf' else 'tiff' if suffix in ('.tif', '.tiff') else 'image'
        require(view['kind'] == expected and type(view['index']) is int
                and view['index'] == (src.get('page') if suffix == '.pdf' else 0)
                and view['member'] == src['member'] and view['source']['path'] == src['path']
                and view['source']['sha256'] == src['sha256'], 'Mismatched prepared page')
    if suffix == '.pdf':
        require(type(src.get('page')) is int and src['page'] > 0, 'Missing physical PDF page')
    else:
        require(src.get('frame') in (None, 0), 'Unsupported image frame')
    return {k: src[k] for k in ('root', 'path', 'sha256', 'page', 'member', 'frame') if src.get(k) is not None}


def siblings(seed):
    unit = seed['unit']
    src = source(seed)
    if unit == 'kurt-schwarz':
        # The paired producers use the same packet + member + object tuple.
        identity = seed['key'].split(':', 2)[2]
        rows = [record(f'{unit}:{k}:{identity}') for k in ('extract.ocr', 'extract.paddle')]
    elif unit in ('feb', 'aeb'):
        rows = search._rows('workbench', f"""
            SELECT {FIELDS} FROM workbench.record WHERE {historical.TEXT_SQL} AND unit=%s AND kind=ANY(%s)
              AND payload->'source'->>'path'=%s AND payload->'source'->>'sha256'=%s
              AND (payload->'source'->>'page') IS NOT DISTINCT FROM %s::text ORDER BY record_key LIMIT 9
        """, [unit, list(KINDS), src['path'], src['sha256'], str(src['page']) if 'page' in src else None])
    elif unit == 'trafo' and seed['kind'] == 'extract.native_text':
        # The same PDF leaf may occur in multiple packet maps. Filter their
        # primary keys first, then compare the complete physical locator.
        prefix = _key(unit, seed['kind'], src['path'], src['page'])[:-1] + ','
        rows = search._rows('workbench', f"""
            SELECT {FIELDS} FROM workbench.record WHERE {historical.TEXT_SQL} AND unit=%s AND kind=%s
              AND starts_with(record_key,%s) ORDER BY record_key LIMIT 9
        """, [unit, seed['kind'], prefix])
    else:
        # Distinct TRAFO access PDFs and master TIFFs need a verified crosswalk.
        rows = [seed]
    rows = [row for row in rows if source(row) == src]
    require(len(rows) <= 8 and any(r['key'] == seed['key'] and r['digest'] == seed['digest'] for r in rows),
            'Changed or ambiguous readings')
    return sorted(rows, key=lambda row: (not row['text'].strip(), row['kind'] == 'extract.paddle',
                                         row['kind'] != 'extract.prior_language_correction',
                                         row['kind'] != 'extract.ocr', row['key']))


def normalize(text):
    """No spelling, digit, hyphenation, table-column or script substitutions."""
    value = unicodedata.normalize('NFC', text.replace('\r\n', '\n').replace('\r', '\n'))
    return '\n'.join(line.rstrip(' \t') for line in value.removeprefix('\ufeff').split('\n')).strip('\n')


def _lines(words, raw):
    def address(word):
        return word['block'], word['paragraph'], word['line']

    if not words or not all(isinstance(w, dict) and all(f in w for f in ('block','paragraph','line','text'))
                            and isinstance(w['text'], str) for w in words):
        return raw
    candidate = '\n'.join(' '.join(w['text'] for w in group) for _, group in groupby(words, address))
    # Restore producer breaks only when the entire flattened text is accounted for.
    return candidate if '\n' not in raw and candidate.replace('\n', ' ') == raw else raw


def anomaly(text):
    """Flag non-readings without discarding the producer output."""
    compact = ''.join(text.split())
    if text.strip() == 'The image is too blurry to recognize any text content.':
        return 'Modellmeldung zur Bildqualität'
    if 'The quick brown fox jumps over the lazy dog.' in text:
        return 'Möglicher Modellbeispielsatz'
    if re.search(r'(.)\1{11,}', compact):
        return 'Auffällige Zeichenwiederholung'
    return ''


def compare_regions(ocr, paddle):
    """Compare only words centered inside the same source-pixel rectangle."""
    fields = ('width', 'height', 'orientation', 'id', 'transport_sha256')
    same = all(ocr.get(k) is not None and ocr[k] == paddle.get(k) for k in fields)
    results = []
    for part in paddle.get('candidates', []):
        text = part.get('text') or ''
        found = []
        box = part.get('box_xyxy') or []
        bound = same and len(box) == 4 and 0 <= box[0] < box[2] <= ocr['width'] and 0 <= box[1] < box[3] <= ocr['height']
        if bound:
            for word in ocr.get('words', []):
                coords = word.get('source_xywh') or []
                if len(coords) != 4:
                    continue
                x, y, width, height = coords
                if width > 0 and height > 0 and box[0] <= x + width/2 < box[2] and box[1] <= y + height/2 < box[3]:
                    found.append(word['text'])
        excerpt = ' '.join(found)
        results.append(dict(text=text, other=excerpt, same=bool(found and excerpt == text),
                            warning=anomaly(text), bound=bound, box=box,
                            truncated=part.get('token_limit_reached', False)))
    return results


def display(row):
    p, raw, kind = row['payload'], row['text'], row['kind']
    content, value = p.get('content') or {}, p.get('value') or {}
    record_data = content.get('record') or {}
    label = KINDS[kind]
    model = content.get('model') or value.get('model') or p.get('recipe') or {}
    engine = model.get('engine', '') if isinstance(model, dict) else ''
    if kind == 'extract.ocr' and 'tesseract' in engine.lower():
        label = 'Tesseract'
    if kind == 'extract.draft_transcript':
        label += ' · ' + str(content.get('provider') or 'Handschrift')
    prepared = raw
    if kind == 'extract.ocr':
        words = record_data.get('words') or value.get('words') or content.get('words')
        prepared = _lines(words, raw)
    text = normalize(prepared)
    uncertainty = [line for line in content.get('assessment', {}).get('lines', []) if line.get('uncertainty')]
    parts = compare_regions({}, record_data) if kind == 'extract.paddle' else []
    return dict(key=row['key'], label=label, raw=raw, text=text, uncertain=uncertainty, parts=parts,
                partial=kind == 'extract.paddle', changed=text != raw, reused=content.get('ocr_status') == 'reused',
                url=_url('workbench_extracts', unit=row['unit'], key=row['key']))


def _tsv_lines(tsv):
    if not tsv:
        return ''
    header, *lines = tsv.splitlines()
    fields = header.split('\t')
    words = []
    for line in lines:
        cells = dict(zip(fields, line.split('\t', len(fields)-1)))
        if cells.get('level') == '5' and cells.get('text', '').strip():
            words.append((tuple(cells.get(k) for k in ('block_num', 'par_num', 'line_num')), cells['text']))
    return '\n'.join(' '.join(t for _, t in group) for _, group in groupby(words, lambda item: item[0]))


def embedded_variants(row):
    """The search projection can reuse an earlier reading even when a later run exists."""
    if row['unit'] != 'feb':
        return
    c = row['payload'].get('content') or {}
    candidates = []
    if row['kind'] == 'extract.ocr':
        candidates.extend([
            ('OCR · neuer Durchlauf', '\n'.join(line['text'] for line in c.get('ocr_draft_lines') or [])),
            ('Frühere OCR · positionierte Zeilen',
             '\n'.join(line['text'] for line in c.get('prior_positioned_lines') or [])),
        ])
    if row['kind'] == 'extract.prior_ocr':
        words = c.get('word_evidence') or {}
        candidates.append(('Tesseract · frühere Wortdaten', _tsv_lines(words.get('tesseract_raw_tsv'))))
    for label, raw in candidates:
        if raw.strip():
            yield dict(label=label, raw=raw, text=normalize(raw), key=row['key'],
                       url=_url('workbench_extracts', unit=row['unit'], key=row['key']))


def _differences(base, variant):
    # Bound the comparison for long or repetitive OCR, and never emit generated HTML.
    left, right = (re.findall(r'\S+|\s+', t) for t in (base, variant))
    if not left or not right or max(len(left), len(right)) > 3500:
        return []
    return [{'text': ''.join(right[start:end]), 'changed': op != 'equal'}
            for op, _, _, start, end in SequenceMatcher(None, left, right).get_opcodes() if start < end]


def _inputs(rows):
    return [{'key': row['key'], 'digest': row['digest']} for row in rows]


def verify_inputs(evidence):
    from ..history.workbench_reviews import ReviewConflict

    try:
        rows = siblings(record(evidence['key']))
        if source(rows[0]) == evidence['source'] and _inputs(rows) == evidence['inputs']:
            return
    except (KeyError, ValueError):
        pass
    raise ReviewConflict('Page readings changed')


def comparison(key):
    rows = siblings(record(key))
    anchor = rows[0]
    src = source(anchor)
    variants, seen = [], {}
    ocr = next((r['payload']['content']['record'] for r in rows if r['unit'] == 'kurt-schwarz'
                and r['kind'] == 'extract.ocr'), {})
    for row in rows:
        item = display(row)
        if item['partial']:
            item['parts'] = compare_regions(ocr, row['payload']['content']['record'])
            for index, part in enumerate(item['parts']):
                if part['bound']:
                    part['image'] = _media_url('reading-page', row['key'], row['digest']) + '&region=' + str(index)
        text = item['text']
        if text and text in seen and not item['partial']:
            item['duplicate'] = seen[text]
        if text:
            seen.setdefault(text, item['label'])
        variants.append(item)
    for row in rows:
        for alt in embedded_variants(row):
            if alt['text'] not in seen:
                variants.append(alt)
                seen[alt['text']] = alt['label']
    primary = variants[0]
    for other in variants[1:]:
        if not (other.get('partial') or other.get('duplicate')):
            other['diff'] = _differences(primary['text'], other['text'])
    evidence = {'unit': anchor['unit'], 'key': anchor['key'], 'source': src,
                'inputs': _inputs(rows),
                'original': primary['raw'], 'prepared': primary['text'] if not primary['partial'] else ''}
    return {'evidence': evidence, 'variants': variants, 'filename': PurePosixPath(src['path']).name,
            'language': 'ru' if re.search('[А-Яа-яЁё]', evidence['prepared']) else 'de'}


def browse(unit, kind, after):
    require(unit in UNIT_FOLDERS and kind in KINDS and (not after or key_parts(after) == [unit, kind]),
            'Invalid reading selection')
    rows = search._rows('workbench', f"""
        SELECT record_key AS key, left(search_text, 160) AS snippet,
               (payload->'source')::text AS payload
        FROM workbench.record WHERE {historical.TEXT_SQL} AND unit=%s AND kind=%s AND record_key>%s
        ORDER BY record_key LIMIT 26
    """, [unit, kind, after])
    for row in rows:
        row.update(filename=PurePosixPath(row['payload']['path']).name, url=reading_url(row['key']))
    return rows[:25], rows[24]['key'] if len(rows) > 25 else ''
