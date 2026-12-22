"""Keep letter/number codes together and locate literal hits on verified scans."""
import re
import os
import subprocess
from xml.etree import ElementTree
from itertools import product
from math import isclose, isfinite

from django.conf import settings

from .inventory import inventory_pattern


# A complete model code may end in a single variant letter. Keep leading
# zeroes and the suffix when generating alternate index spellings.
_CODE = re.compile(r'([A-Za-zÄÖÜäöü]{1,8})\s*(\d{1,6})(?:\s*([A-Za-zÄÖÜäöü]))?')


def full_code(phrase):
    match = _CODE.fullmatch(phrase.strip())
    if match and match[1].lower() != 'or':
        return match.groups()


def code_forms(parts):
    letters, digits, suffix = parts
    return tuple(letters + gap + digits + tail for gap in (' ', '')
                 for tail in ((' ' + suffix, suffix) if suffix else ('',)))


def code_pattern(parts, *, postgres=False):
    gap = r'[[:space:]]*' if postgres else r'\s*'
    left, right = (r'\m', r'\M') if postgres else (r'(?<!\w)', r'(?!\w)')
    letters, digits, suffix = parts
    return left + letters + gap + digits + (gap + suffix if suffix else '') + right


def _organisation_year(phrase):
    match = re.fullmatch(r'([^\W\d_]+)\s+(\d{4})', phrase)
    return match.groups() if match and 1800 <= int(match[2]) <= 2099 else None


def _search_code(phrase, *, quoted=False):
    parts = full_code(phrase)
    # Avoid interpreting ordinary words followed by years as equipment codes.
    if not quoted and _organisation_year(phrase):
        return None
    if parts and (len(parts[0]) <= 6 and len(parts[1]) <= 3
                  or parts[0].isupper() or quoted):
        return parts


def code_parts(query):
    # Preserve the old single-code query with an optional preceding phrase.
    stripped = query.strip()
    quoted = bool(re.fullmatch(r'"[^" ]+(?: [^" ]+)*"', stripped))
    if quoted:
        stripped = stripped[1:-1]
    for match in re.finditer(r'(?<!\S)[^\s]+', stripped):
        prefix = stripped[:match.start()]
        if prefix and not re.fullmatch(r'(?:[^\W\d_]+\s+)+', prefix):
            continue
        parts = _search_code(stripped[match.start():], quoted=quoted)
        if parts and ' OR ' not in query:
            return (prefix, *parts)


def terms(query):
    parts = code_parts(query)
    if not parts:
        return query, ''
    prefix, *code = parts
    return (' OR '.join(f'{prefix}"{form}"' for form in code_forms(code)),
            code_pattern(code, postgres=True))


def _code_clauses(query):
    """Recognize simple AND/OR clauses, preserving quoted phrases as tokens."""
    tokens = re.findall(r'"[^"]*"|[^\s"]+', query)
    if not re.fullmatch(r'\s*(?:"[^"]*"|[^\s"]+)(?:\s+(?:"[^"]*"|[^\s"]+))*\s*', query):
        return []
    clauses = [[]]
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if token.upper() == 'OR':
            clauses.append([])
            i += 1
            continue
        # Leave negation, punctuation and other websearch syntax to its parser.
        if not re.fullmatch(r'"[\w\s]+"|\w+', token):
            return []
        # Quoted phrases are indivisible. For unquoted terms try the longest
        # complete code, including a separated suffix, before a shorter form.
        match = _search_code(token.strip('"'), quoted=token.startswith('"'))
        if not token.startswith('"'):
            for count in (3, 2):
                chunk = tokens[i:i+count]
                if len(chunk) != count or not all(t.isalnum() and t.upper() != 'OR' for t in chunk):
                    continue
                # A single letter before another number can start the next
                # code, e.g. G 944 Z 573 S. Preserve both identifiers.
                if (len(chunk[-1]) == 1 and chunk[-1].isalpha() and i+count < len(tokens)
                        and tokens[i+count][0].isdigit()):
                    continue
                if (combined := _search_code(' '.join(chunk))):
                    match = combined
                    i += count - 1
                    break
        clauses[-1].append(match if match else token)
        i += 1
    if not all(clauses) or not any(isinstance(t, tuple) for c in clauses for t in c):
        return []
    # Bound the number of spelling alternatives sent to the index.
    if any(sum(isinstance(t, tuple) for t in c) > 3 for c in clauses):
        return []
    return clauses


def code_queries(query):
    """One indexed websearch query and literal adjacency guard per OR branch."""
    result = []
    for clause in _code_clauses(query):
        options, checks = [], []
        for token in clause:
            if isinstance(token, tuple):
                # A GIN phrase recheck for common short letter/number terms
                # can require reading thousands of long OCR records. Indexed
                # AND candidates plus literal adjacency avoid that recheck.
                options.append(code_forms(token))
                checks.append(code_pattern(token, postgres=True))
            else:
                options.append((token,))
        pattern = checks[0] if len(checks) == 1 else (
            '^' + ''.join(f'(?=.*{check})' for check in checks) if checks else '')
        result.append((' OR '.join(' '.join(variant) for variant in product(*options)), pattern))
    return result


def catalogue_pattern(query):
    if organisation := _organisation_year(query):
        return '^' + ''.join(r'(?=.*\m' + word + r'\M)' for word in organisation)
    parts = code_parts(query)
    if not parts:
        return ''
    prefix, *_ = parts
    words = '[[:space:]]+'.join(prefix.split())
    return (r'\m'+words + '[[:space:]:]+' if words else '') + terms(query)[1]


def spans(text, query):
    inventory = inventory_pattern(query.strip('"'))
    if inventory:
        return [match.span() for match in re.finditer(inventory, text, re.I)][:100]
    clauses = _code_clauses(query)
    if clauses:
        patterns = []
        for clause in clauses:
            for token in clause:
                if isinstance(token, tuple):
                    patterns.append(code_pattern(token))
                else:
                    patterns.append(r'\s+'.join(map(re.escape, token.strip('"').split())))
        pattern = '|'.join(patterns)
    else:
        words = re.findall(r'\w+', query)
        if not words:
            return []
        pattern = re.escape(query.strip()) if len(words)==1 else r'\s+'.join(map(re.escape,words))
        if len(words) > 1 and not re.search(pattern, text, re.I):
            pattern = '|'.join(re.escape(w) for w in words if len(w) > 1 and w != 'OR')
            if not pattern:
                return []
    return [match.span() for match in re.finditer(pattern, text, re.I)][:100]


EXCERPT_LIMIT = 640


def excerpt_span(text, focus):
    """Return original offsets. Keep short records intact, including caption credits.

    On long pages prefer complete sentences around the evidence. A display
    boundary must never cut into the smaller span used to verify a match.
    """
    if len(text) <= EXCERPT_LIMIT:
        return 0, len(text)
    begin, end = focus
    spare = max(0, EXCERPT_LIMIT - (end - begin))
    left = max(0, min(begin - spare // 2, len(text) - EXCERPT_LIMIT))
    right = min(len(text), max(end, left + EXCERPT_LIMIT))
    # Keep nearby sentences for context. Prefer whitespace over a split word
    # if the scan has no reliable sentence breaks within the outer margins.
    if left:
        margin = text[left:min(begin, left + 140)]
        boundary = re.search(r'(?<!\d)[.!?][“”»"]?\s+|\n+', margin) or re.search(r'\s+', margin)
        if boundary:
            left += boundary.end()
    if right < len(text):
        margin = text[max(end, right - 140):right]
        stops = list(re.finditer(r'(?<!\d)[.!?][“”»"]?(?=\s)|\n', margin))
        if stops:
            right -= len(margin) - stops[-1].end()
        elif ' ' in margin:
            right -= len(margin) - margin.rindex(' ')
    return left, right


def marked_text(text, query):
    matches = spans(text, query)
    # Browser offsets count UTF-16 code units.
    def offset(pos):
        return len(text[:pos].encode('utf-16-le')) // 2
    return [[offset(start), offset(end)] for start,end in matches]


def word_marks(words, size, text, query):
    """Map only the identical indexed word stream. Never bridge two columns."""
    width, height = size
    tokens = [(w['text'].strip(),w) for w in words if w.get('text') and w['text'].strip()]
    if ' '.join(t for t,_ in tokens) != text:
        return []
    hits = iter(spans(text, query))
    span = next(hits, None)
    result, pos, previous = [], 0, None
    for token, word in tokens:
        while span and span[1] <= pos:
            span = next(hits, None)
        if not span:
            break
        if pos + len(token) > span[0]:
            x,y,r,b = word['box_xyxy']
            if not (all(map(isfinite, (x,y,r,b,width,height))) and 0 <= x < r <= width and 0 <= y < b <= height):
                return []
            line = (span,word['flow'],word['block'],word['line'])
            if previous == line and 0 <= x-result[-1][2] <= 2*(b-y):
                left,top,_,bottom = result[-1]
                result[-1] = (left,min(top,y),r,max(bottom,b))
            else:
                result.append((x,y,r,b))
            previous = line
        pos += len(token)+1
    return [[x/width,y/height,(r-x)/width,(b-y)/height] for x,y,r,b in result]


def _positive_size(size):
    return (len(size) == 2 and
            all(type(n) in (int, float) and isfinite(n) and n > 0 for n in size))


def _pdf_boxes(info, page):
    prefix = rf'^Page\s+{page}\s+'
    boxes = []
    for box in ('MediaBox', 'CropBox'):
        match = re.search(prefix + box + r':\s+(-?[\d.]+)\s+(-?[\d.]+)\s+(-?[\d.]+)\s+(-?[\d.]+)\s*$', info, re.M)
        if not match:
            return None
        boxes.append(tuple(map(float, match.groups())))
    rotation = re.search(prefix + r'rot:\s+(-?\d+)\s*$', info, re.M)
    if rotation:
        return dict(rotation=int(rotation[1]), MediaBox=list(boxes[0]), CropBox=list(boxes[1]))


def _pdf_geometry_matches(info, page, size):
    """Unqualified legacy words require an identical unrotated page."""
    geometry = _pdf_boxes(info, page)
    if not geometry or geometry['rotation'] or geometry['MediaBox'] != geometry['CropBox']:
        return False
    left, bottom, right, top = geometry['MediaBox']
    return (left == bottom == 0 and
            all(isclose(n, bound, abs_tol=.02) for n, bound in zip(size, (right, top))))


def _pdf_info(row, *, crop_words=False):
    from archive_research.unit_config import UNIT_FOLDERS
    from archive_research.workbench_inputs import _stat_stamp
    from archive_research.evidence_files import open_evidence, verify_evidence

    source = row['payload']['source']
    with open_evidence(settings.MACHINE['source_roots']['archive'], source['path'],
               'units/' + UNIT_FOLDERS[row['unit']]) as handle:
        stamp = verify_evidence(handle, source['sha256'])
        page, fd = source['page'], handle.fileno()
        info = subprocess.run(
            ['pdfinfo', '-box', '-f', str(page), '-l', str(page), f'/proc/self/fd/{fd}'],
            capture_output=True, timeout=15, check=True, text=True, pass_fds=(fd,),
            env={**os.environ, 'LC_ALL': 'C'},
        ).stdout
        cropped = None
        if crop_words:
            data = subprocess.run(
                ['pdftotext', '-bbox', '-cropbox', '-f', str(page), '-l', str(page),
                 f'/proc/self/fd/{fd}', '-'], capture_output=True, timeout=15, check=True,
                pass_fds=(fd,), env={**os.environ, 'LC_ALL': 'C'}).stdout
            cropped, = ElementTree.fromstring(data).findall('.//{*}page')
        if _stat_stamp(os.fstat(fd)) != stamp:
            raise ValueError('PDF changed during geometry check')
        return info, cropped


def _pdf_space_matches(row, size):
    info, _ = _pdf_info(row)
    return _pdf_geometry_matches(info, row['payload']['source']['page'], size)


def _display_words(value, cropped):
    """Poppler reports unrotated page size but already rotates the word boxes."""
    geom = value['pdf_geometry']
    left, bottom, right, top = geom['MediaBox']
    x0, y0, x1, y1 = geom['CropBox']
    rot = geom['rotation']
    if not (left == bottom == 0 and rot in (0, 90, 180, 270)
            and left <= x0 < x1 <= right and bottom <= y0 < y1 <= top
            and all(abs(n-ref) <= .02 for n,ref in zip(value['size_points'], (right, top)))
            and (not rot or geom['CropBox'] == geom['MediaBox'])):
        raise ValueError('Unsupported PDF frame')
    width, height = x1-x0, y1-y0
    if rot in (90, 270):
        width, height = height, width
    # CropBox can remove or split a word. Match both token and position,
    # never zip the two streams by ordinal or move the original offsets.
    by_token = {}
    if cropped is not None:
        if any(abs(float(cropped.attrib[k])-n) > .02 for k,n in (('width', width), ('height', height))):
            raise ValueError('Unexpected cropped size')
        for w in cropped.findall('.//{*}word'):
            by_token.setdefault(w.text, []).append([float(w.attrib[k]) for k in ('xMin','yMin','xMax','yMax')])
    elif geom['CropBox'] != geom['MediaBox']:
        raise ValueError('Missing crop comparison')
    words = []
    for i, word in enumerate(value['positioned_words']):
        x, y, r, b = word['box_xyxy']
        box = [x-x0, y-(top-y1), r-x0, b-(top-y1)]
        if cropped is not None:
            matches = [other for other in by_token.get(word['text'], ())
                       if all(abs(a-b) < .03 for a,b in zip(box,other))]
            box = matches[0] if len(matches) == 1 else None
        if box and all(map(isfinite, box)):
            x, y, r, b = box
            box = [max(0,x), max(0,y), min(width,r), min(height,b)]
            if box[0] >= box[2] or box[1] >= box[3]:
                box = None
        else:
            box = None
        words.append(dict(text=word['text'], box_xyxy=box, flow=0, block=0, line=i))
    return words, (width, height)


def _transport_words(payload):
    source, raster, value = (payload[k] for k in ('source', 'raster', 'value'))
    size = [value['width'], value['height']]
    original, scale = raster['source_size_xy'], raster['oriented_pixel_edge_scale_xy']
    # The reading viewer shows the original image, frame zero. Only the
    # recorded full-frame resize with zero presentation rotation is supported.
    if not (source['path'].lower().endswith(('.tiff', '.tif', '.jpg', '.jpeg', '.png'))
            and source.get('frame') in (None, 0)
            and raster['source_root'] == source['root'] == 'holdings'
            and raster['source_relative_path'] == source['path']
            and raster['source_sha256'] == source['sha256']
            and raster['leaf_sequence'] == source['page']
            and raster['page_key'] == value['key']
            and raster['raster_sha256'] == value['raster_sha256']
            and size == [raster['width'], raster['height']]
            and raster['presentation_rotation_cw'] == 0
            and all(_positive_size(s) for s in (size, original, scale))
            and all(isclose(n / m, factor) for n, m, factor in zip(original, size, scale))):
        return [], size
    words = []
    for word in value['words']:
        x, y, w, h = word['box']
        words.append(dict(text=word['text'], box_xyxy=[x, y, x + w, y + h],
                          flow=word['block'], block=word['paragraph'], line=word['line']))
    return words, size


def extract_marks(row, query):
    """Mark a literal extraction hit on its source-validated reading page."""
    try:
        payload = row['payload']
        checked = False
        if row['kind'] == 'extract.ocr' and payload.get('coordinate_space') == 'page transport pixels (xywh)':
            words, size = _transport_words(payload)
        elif (row['kind'] == 'extract.native_text'
              and (payload.get('coordinate_space') == 'PDF page points, Poppler bbox' or
                   (payload.get('coordinate_space') is None and payload.get('geometry_issues')
                    and payload.get('raw_coordinate_space') == 'PDF page points, Poppler bbox'
                    and payload['recipe']['engine'] == 'pdftotext'))):
            source, value = payload['source'], payload['value']
            size = value['size_points']
            if not (source['root'] == 'holdings' and source['path'].lower().endswith('.pdf')
                    and type(source['page']) is int and source['page'] > 0
                    and source['page'] == value['pdf_leaf']
                    and value['word_count'] == len(value['positioned_words'])
                    and _positive_size(size)):
                raise ValueError('Unbound PDF text geometry')
            # The retained PDF words have no reliable line grouping. A
            # separate rectangle for each avoids joining across text columns.
            words = [dict(text=w['text'], box_xyxy=w['box_xyxy'], flow=0, block=0, line=i)
                     for i, w in enumerate(value['positioned_words'])]
            if payload.get('coordinate_space') is None:
                geometry = value['pdf_geometry']
                info, cropped = _pdf_info(row, crop_words=geometry['CropBox'] != geometry['MediaBox'])
                if _pdf_boxes(info, source['page']) != geometry:
                    raise ValueError('Changed PDF frame')
                words, size = _display_words(value, cropped)
                checked = True
        else:
            raise ValueError('Unsupported extract coordinates')
        marks = word_marks(words, size, row['text'], query)
        if marks and (checked or row['kind'] != 'extract.native_text' or _pdf_space_matches(row, size)):
            return marks, ''
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, OSError, subprocess.SubprocessError,
            ElementTree.ParseError):
        pass
    return [], 'Keine gesicherte Wortposition. Textauszug prüfen.'


def page_marks(passage, query):
    from ..research.article_reading import positioned_words, retained_words
    page = passage['page']['payload']
    method = passage['payload']['method']
    if method in ('native-pdf-text','pdf-text'):
        try:
            root = settings.MACHINE['workbench']['research_root']
            if method == 'pdf-text':
                words,size = retained_words(passage,root), (1,1)
            else:
                words,size = positioned_words(page,root), page['pdf_dimensions_pt']
            marks = word_marks(words, size, passage['text'], query)
            if marks:
                return marks, ''
        except (ValueError, KeyError, TypeError, IndexError, OSError):
            pass
    box = passage.get('box_percent')
    if box and spans(passage['text'], query):
        return [[box[k]/100 for k in ('left','top','width','height')]], 'Textbereich'
    return [], 'Keine gesicherte Wortposition. Textauszug prüfen.'
