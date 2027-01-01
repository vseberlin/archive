"""Offline evidence checks for prefiltered review candidates.

Callers supply authorized snapshot records and independent source references.
These checks confer no permission, event clearance or transcription approval.
"""
from hashlib import sha256


def directory_entry(observation, edition):
    """Keep located, standalone entries from the exact verified edition only."""
    row = observation['row']
    if row.get('pair') or row.get('side') or not (row.get('raw') or '').strip():
        return False
    box = row.get('box')
    if not isinstance(box, (list, tuple)) or len(box) != 4:
        return False
    if not all(type(v) in (int, float) and 0 <= v <= 1 for v in box):
        return False
    left, top, width, height = box
    leaf = row.get('leaf')
    return (0 < width <= 1 and 0 < height <= 1 and left + width <= 1 and top + height <= 1
            and type(leaf) is int and 1 <= leaf <= edition['pages']
            and row['sha'] == edition['sha256']
            and row['page'] == f"{edition['index']}/{leaf}")


def compare_pdf_page(lead, page, expected_text_digest):
    """Compare the original positioned-word stream to one snapshot reading."""
    src = page['source']
    if (src['root'] != 'holdings' or page['unit'] != lead['unit']
            or src['path'] != lead['path'] or src['sha256'] != lead['source_sha']
            or type(src['page']) is not int or src['page'] < 1 or src['page'] != lead['page']):
        raise ValueError('Different source or physical leaf')
    text = ' '.join(word['text'] for word in page['words'])
    if text != page['text']:
        raise ValueError('Positioned words differ from the extracted text')
    if not text.strip():
        return 'no_embedded_words'
    if sha256(''.join(text.split()).encode()).hexdigest() != expected_text_digest:
        return 'different_text'
    return 'positioned' if page['geometry_valid'] is True else 'page_only'


def diary_crosswalk(rows):
    """Check that the three identifier namespaces agree on book membership."""
    by_catalogue, by_draft, by_object = {}, {}, {}
    for row in rows:
        triple = (row['book'], row['draft_record'], row['object_id'])
        for key, index in zip(triple, (by_catalogue, by_draft, by_object), strict=True):
            if not isinstance(key, str) or not key or index.setdefault(key, triple) != triple:
                raise ValueError('Missing or inconsistent book identity')
    return by_catalogue
