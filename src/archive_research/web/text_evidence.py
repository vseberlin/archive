"""Keep letter/number codes together and locate literal hits on verified scans."""
import re
import os
import subprocess
from itertools import product
from math import isclose, isfinite

from django.conf import settings


def code_parts(query):
    # Avoid interpreting years after ordinary words or hyphenated inventories as codes.
    match = re.fullmatch(r'((?:[^\W\d_]+\s+)*?)([a-zA-Z]{1,6})\s*(\d{1,3})', query.strip())
    if match and match[2].lower() != 'or' and ' OR ' not in query:
        return match.groups()


def terms(query):
    parts = code_parts(query)
    if not parts:
        return query, ''
    prefix, letters, digits = parts
    spaced, joined = f'{letters} {digits}', letters + digits
    # Index first, then check adjacency in the original text. German stemming
    # and page-level AND matches alone can introduce unrelated numbers.
    return (f'{prefix}"{spaced}" OR {prefix}"{joined}"',
            rf'\m{letters}[[:space:]]*{digits}\M')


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
        match = re.fullmatch(r'([a-zA-Z]{1,6})\s*(\d{1,3})', token.strip('"'))
        if not match and re.fullmatch(r'[a-zA-Z]{1,6}', token) and i + 1 < len(tokens):
            match = re.fullmatch(r'([a-zA-Z]{1,6}) (\d{1,3})', token + ' ' + tokens[i+1])
            if match:
                i += 1
        clauses[-1].append(match.groups() if match else token)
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
                letters, digits = token
                # A GIN phrase recheck for common short letter/number terms
                # can require reading thousands of long OCR records. Indexed
                # AND candidates plus literal adjacency avoid that recheck.
                options.append((f'{letters} {digits}', f'{letters}{digits}'))
                checks.append(rf'\m{letters}[[:space:]]*{digits}\M')
            else:
                options.append((token,))
        pattern = checks[0] if len(checks) == 1 else (
            '^' + ''.join(f'(?=.*{check})' for check in checks) if checks else '')
        result.append((' OR '.join(' '.join(variant) for variant in product(*options)), pattern))
    return result


def catalogue_pattern(query):
    parts = code_parts(query)
    if not parts:
        return ''
    prefix, _, _ = parts
    words = '[[:space:]]+'.join(prefix.split())
    return (r'\m'+words + '[[:space:]:]+' if words else '') + terms(query)[1]


def spans(text, query):
    clauses = _code_clauses(query)
    if clauses:
        patterns = []
        for clause in clauses:
            for token in clause:
                if isinstance(token, tuple):
                    letters, digits = token
                    patterns.append(rf'(?<!\w){letters}\s*{digits}(?!\w)')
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


def _pdf_geometry_matches(info, page, size):
    """Poppler bbox uses page points; the reading scan uses the CropBox."""
    prefix = rf'^Page\s+{page}\s+'
    boxes = []
    for box in ('MediaBox', 'CropBox'):
        match = re.search(prefix + box + r':\s+(-?[\d.]+)\s+(-?[\d.]+)\s+(-?[\d.]+)\s+(-?[\d.]+)\s*$', info, re.M)
        if not match:
            return False
        boxes.append(tuple(map(float, match.groups())))
    rotation = re.search(prefix + r'rot:\s+(-?\d+)\s*$', info, re.M)
    if not rotation or int(rotation[1]) != 0 or boxes[0] != boxes[1]:
        return False
    left, bottom, right, top = boxes[0]
    return (left == bottom == 0 and
            all(isclose(n, bound, abs_tol=.02) for n, bound in zip(size, (right, top))))


def _pdf_space_matches(row, size):
    from archive_research.unit_config import UNIT_FOLDERS
    from archive_research.workbench_inputs import _stat_stamp
    from .workbench_media import _open, _verify

    source = row['payload']['source']
    with _open(settings.MACHINE['source_roots']['archive'], source['path'],
               'units/' + UNIT_FOLDERS[row['unit']]) as handle:
        stamp = _verify(handle, source['sha256'])
        page, fd = source['page'], handle.fileno()
        info = subprocess.run(
            ['pdfinfo', '-box', '-f', str(page), '-l', str(page), f'/proc/self/fd/{fd}'],
            capture_output=True, timeout=15, check=True, text=True, pass_fds=(fd,),
            env={**os.environ, 'LC_ALL': 'C'},
        ).stdout
        return (_stat_stamp(os.fstat(fd)) == stamp and _pdf_geometry_matches(info, page, size))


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
        if row['kind'] == 'extract.ocr' and payload.get('coordinate_space') == 'page transport pixels (xywh)':
            words, size = _transport_words(payload)
        elif (row['kind'] == 'extract.native_text'
              and payload.get('coordinate_space') == 'PDF page points, Poppler bbox'):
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
        else:
            raise ValueError('Unsupported extract coordinates')
        marks = word_marks(words, size, row['text'], query)
        if marks and (row['kind'] != 'extract.native_text' or _pdf_space_matches(row, size)):
            return marks, ''
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, OSError, subprocess.SubprocessError):
        pass
    return [], 'Keine gesicherte Wortposition. Textauszug prüfen.'


def page_marks(passage, query):
    from .article_reading import positioned_words, retained_words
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
