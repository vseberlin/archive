"""Dated directory clues and independent, locally cited cost-centre mentions."""
from collections import Counter
import re

from .wf_graph import DirectoryGraph, FIELDS, _term, _valid_box


DASH = r'\u00ad\u2010-\u2015\u2212\-'
# A longer code, subdivision, decimal or range is a different identifier. A dash
# before a whole word is punctuation, as in "Geb. 12 – Montagehalle".
NUMBER_END = (rf'(?!\w|[.,]\d|[ \t]+bis\s+\d|[/{DASH}]\w|'
              rf'[ \t]*[/{DASH}][ \t]*(?:\d|(?:(?-i:[A-ZÄÖÜ]{{1,2}})|\w)\b))')
LABELS = dict(kst=r'(?:Kostenstellen?|KSt\.?)', building=r'(?:Gebäudes?|Geb\.)')
_GAP = r'(?:[ \t\u00a0]*:)?[ \t\u00a0]*(?:-?Nr\.?[ \t\u00a0]*)?'
_SEPARATOR = r'(?:\s+|\s*,\s*)(?:(?:im\s+Jahre?|in|aus)\s+)?\(?'
QUESTION = re.compile(r'(?:Was (?:geschah|passierte) (?:im|in der) )?'
                      r'(Gebäude|Geb\.|KSt\.?|Kostenstelle)(?:\s*:\s*|\s+|(?<=\.))(?:Nr\.\s*|Nr\s+)?'
                      r'([\w-]{1,16})' + _SEPARATOR + r'([12][0-9]{3})\)?\??', re.I)
CODE = re.compile(r'\b(?:KSt\.?|Kostenstelle)[ \t]+([0-9]{2,12})' + NUMBER_END, re.I)


def labelled(kind, number):
    """Match one labelled number as printed, including its leading zeroes."""
    # After a line break the number may belong to the next column or sentence.
    return re.compile(rf'\b{LABELS[kind]}(?:{_GAP}{number}{NUMBER_END}|'
                      rf'[ \t]*\n[ \t]*{number}{NUMBER_END}(?![ \t]+(?-i:[A-ZÄÖÜ])))', re.I)


def question(text):
    match = QUESTION.fullmatch(text.strip())
    if match:
        name, value, year = match.groups()
        return ('kst' if name.lower().startswith('k') else 'building', _term(value), int(year))


def occurrences(field):
    """Only resolver-bound context may supply a site, date or checked reading."""
    year, site, page = (field.get(k) for k in ('year', 'site', 'page'))
    if (type(year) is not int or type(page) is not int or page < 1
            or not isinstance(site, str) or not site.strip()
            or field['field'] not in ('search_text', 'current_reading', 'cleaned_paddle')):
        return
    row = field.get('directory')
    if 'directory' in field:
        if not isinstance(row, dict) or row.get('checked') is not True:
            return
        box = row.get('box')
        if field['kind'] == 'extract.directory_candidate':
            imported = field.get('reading')
            if not imported or any(row.get(k) != v for k, v in imported.items()):
                return
        elif row.get('raw') != field['text']:
            return
        if (row.get('sha') != field['source_sha']
                or type(row.get('year')) is not int or type(row.get('leaf')) is not int
                or row['year'] != year or row['leaf'] != page
                or type(row.get('pages')) is not int or row['pages'] < page
                or not isinstance(box, (list, tuple)) or not all(type(n) in (float, int) for n in box)
                or not _valid_box(box) or row.get('side') or row.get('pair')
                or not all(isinstance(row.get(k), str) and row[k].strip() for k in ('building','dept','kst'))
                or not re.fullmatch(r'[0-9]{2,12}', row['kst'])):
            return
        for key in ('building', 'kst'):
            yield (key, _term(row[key]), year), (0, len(field['text']))
        yield region(field), (0, len(field['text']))
    elif field['kind'] != 'extract.directory_candidate':
        for match in CODE.finditer(field['text']):
            yield ('report', match[1], year, site), match.span()


def region(field):
    # One physical box must hash identically for integer, float and signed zero.
    box = tuple(float(n) if n else 0.0 for n in field['directory']['box'])
    return ('region', field['source_sha'], field['page'], box)


def starts(clue, fields, excluded):
    """Use the verified edition and scan region, keeping each observation intact."""
    observations, books, verified, current = [], {}, {}, {}
    # Keep conflicts local to their scan box. GraphSearch.current also checks
    # the complete region index across batch, building and code boundaries.
    counts = Counter(region(field) for field in fields)
    for field in fields:
        if counts[region(field)] > 1:
            continue
        reading = field['directory']
        sha = field['source_sha']
        # A PDF is content addressed. A revised reading has its own record revision.
        book = dict(source=field['path'], sha256=sha, pages=reading['pages'])
        binding = dict(book, key=sha, revision=sha)
        if verified.setdefault(sha, binding) != binding:
            return []
        books[sha] = dict(book, key=sha, title='')
        row = dict.fromkeys(FIELDS, '')
        row.update({k: reading[k] for k in ('building','dept','kst','checked','year','box','leaf','sha','raw')})
        row.update(page=f"{sha}/{field['page']}", side='', pair='')
        observations.append(dict(key=field['key'], revision=field['revision'], row=row))
        current[sha] = sha
        current[field['key']] = field['revision']
    kind, term, year = clue
    try:
        index = DirectoryGraph(observations, books, verified, {}, plan_revisions={})
    except ValueError:
        return []  # Conflicting checked readings cannot establish a start.
    found = index.lookup({kind: term}, current=current, year=year, excluded=excluded,
                         limit=max(1, len(observations)))
    return [hit['key'] for hit in found['matches']]


def report_span(field, span, reading):
    """Require the department next to its labelled code in the same passage."""
    start, end = span
    text = field['text']
    prefix = text[:start]
    # A suffix of a longer department name is not an independent heading.
    match = re.search(r'(?:^|[.!?;:\n])[ \t]*(' + re.escape(reading['dept']) +
                      r')[ \t]*[,;:]?[ \t]*\Z', prefix, re.I)
    if match:
        return match.start(1), end
