"""Read-only, dated Archiv WF leads. Never infer a person or a room from a name."""
from collections import defaultdict
from functools import lru_cache
import json
import os
import re
import subprocess
from unicodedata import normalize

from django.conf import settings
from django.http import Http404, HttpResponse

from archive_research.evidence_files import open_evidence, verify_evidence
from archive_research.workbench_inputs import _stat_stamp
from archive_research.unit_config import label
from ..ui import workbench_media as media
from ..search import workbench_records as search
from ..links import _media_url, _url


WORD = re.compile(r"[^\W\d_]+(?:-[^\W\d_]+)*")
ISSUE = re.compile(r'\bWFS-(19\d\d)-', re.I)
ROLE = re.compile(
    r'\b(?:Kolleg(?:in|en|e)|Genoss(?:in|en|e)|Herrn?|Frau|Koll\.|Dr\.|Ing\.|Prof\.|'
    r'\w*(?:leiter|meister|sekretär|brigadier|direktor)(?:in)?)\s*$', re.I)
# Deliberately conservative for unprompted mentions in column OCR.
GIVEN = frozenset("""
Andreas Anke Annett Barbara Bernd Birgit Brigitte Christine Dietmar Doris Eberhard Elisabeth
Evelyn Eva Gisela Gabriele Gudrun Hannelore Harald Hartmut Heike Hildegard Ilse Ingeborg Jens
Jörg Karin Katrin Lieselotte Lutz Margit Margrit Martina Monika Norbert Petra Rainer Reinhard
René Roland Rosemarie Sabine Sieglinde Thomas Uwe Volker Wilfried
Adolf Alfred Anna Anne Anneliese Bernd Brigitte Bruno Christa Christian Dieter Eberhard
Edith Elke Erich Ernst Eva Frank Franz Fritz Gerd Gerhard Gertrud Günter Günther Hans
Heinz Helga Helmut Herbert Hermann Horst Inge Ingrid Joachim Jürgen Karl Klaus Kurt
Lothar Manfred Margot Marianne Monika Otto Paul Peter Renate Richard Rolf Rudolf Ruth
Siegfried Ursula Walter Werner Wolfgang
""".split())
# In the directory's phone column 'Werk' is an internal line, not a person.
NON_NAMES = {'werk'}
CREDIT = re.compile(r'(?i:©|\b(?:Fotos?|Aufnahme|Bildnachweis|Bild)\s*(?:[:–-]|von\b)|'
                    r'\bFotograf(?:in)?\b\s*[:–-]?)'
                    r'\s*(?:von\s+)?(?:[A-ZÄÖÜ][\w.-]*\s+)?[A-ZÄÖÜ][\w-]*')
EXTERNAL_TEXT = {'catalogue.objects', 'passage', 'extract.catalogue_paths', 'extract.caption',
                 'extract.native_text', 'extract.ocr', 'extract.paddle', 'extract.prior_ocr',
                 'extract.draft_transcript', 'extract.caption_candidate', 'extract.printed_caption'}


def tokens(text):
    return WORD.findall(normalize('NFC', text))


def surname(person):
    parts = tokens(person)
    return parts[-1].lower() if parts else ''


def initial(person):
    parts = tokens(person)
    if len(parts) > 1 and len(parts[-2]) == 1:
        return parts[-2].lower()
    return ''


def name_query(query):
    """Keep general search phrases, codes and dates out of the name lookup."""
    parts = tokens(query)
    if not re.fullmatch(r'[^\W\d_]+(?:-[^\W\d_]+)*(?:\.?\s+[^\W\d_]+(?:-[^\W\d_]+)*)?', query):
        return False
    return parts[-1].lower() not in NON_NAMES and (
            len(parts) == 1 or len(parts[0]) == 1 or parts[0].capitalize() in GIVEN
            or parts[0].lower() in ('dr', 'prof', 'ing'))


@lru_cache(maxsize=1)
def _load(root, path, digest, stamp):
    from ..ui.incoming import _bound
    packet = json.loads(_bound(path, digest))
    names = defaultdict(list)
    for row in packet['rows']:
        names[surname(row['person'])].append(row)
    return packet, names


def snapshot():
    cfg = settings.PROJECT.get('wf_directory')
    if not cfg or settings.PROJECT.get('mode') != 'local_review':
        return None
    root = settings.RUNTIME_ROOT
    path = cfg['report']
    with open_evidence(root, path, 'sample') as handle:
        stamp = _stat_stamp(os.fstat(handle.fileno()))
    return _load(root, path, cfg['report_sha256'], stamp)


def bindings(packet):
    """Match both parts of split books independently, even with one inventory number."""
    books = packet['books']
    records = search._rows('workbench', """
        SELECT record_key AS key, content_sha256 AS digest, (payload->'content')::text AS payload
        FROM workbench.record WHERE unit='archiv-wf' AND kind='extract.catalogue_paths'
            AND payload->'content'->>'source_path' = ANY(%s)
    """, [[b['source'] for b in books.values()]])
    bound = {}
    for i, book in books.items():
        matches = [r for r in records if r['payload'].get('source_path') == book['source']
                   and r['payload'].get('sha256') == book['sha256']
                   and r['payload'].get('record_key') == book['key']
                   and media.finding_format('archiv-wf', r['payload']) == 'pdf']
        if len(matches) == 1:
            bound[i] = matches[0]
    return bound


def scan(key, page):
    """Called only inside the staff media route's revision-pinned transaction."""
    try:
        packet, _ = snapshot()
        book_id, leaf = page.split('/')
        size = packet['sizes'][page]
        book = packet['books'][book_id]
        if bindings(packet)[book_id]['key'] != key or not 1 <= int(leaf) <= book['pages']:
            raise Http404()
        root = settings.MACHINE['source_roots']['archive']
        with open_evidence(root, book['source'], 'units/archiv-wf') as handle:
            verify_evidence(handle, book['sha256'])
            return HttpResponse(media._render_page(handle, int(leaf), size), content_type='image/png')
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as error:
        raise Http404() from error


def year_of(source):
    match = ISSUE.search(source or '')
    return int(match[1]) if match else None


def external_names(text, query, names):
    """Other collections can mention the same people. Never use a byline or bare surname."""
    for name in mentions(text, query, names):
        words = tokens(name)
        if len(words) == 2 and len(words[0]) > 1:
            yield name


def source_issue(hit):
    payload = hit['payload']
    if payload.get('page_key'):
        return payload['page_key']
    content = payload.get('content') or {}
    result = content.get('result')
    page = result.get('page') if isinstance(result, dict) else None
    page_source = page.get('source') if isinstance(page, dict) else None
    source = content.get('source_identity') or page_source or payload.get('source')
    return source.get('path', '') if isinstance(source, dict) else ''


def window(text, query):
    """Only use the immediate printed context of a hit, never the entire issue."""
    if len(text) <= 310:
        return text
    pos = max(0, text.lower().find(query.lower()) - 90)
    return text[pos:pos + 310]


def mentions(text, query, names):
    """Return no more than two exact name leads in this displayed passage."""
    requested = tokens(query)
    target = surname(query) if name_query(query) else ''
    focused = target in names or (bool(target) and len(requested) == 2)
    text = CREDIT.sub(' ', normalize('NFC', text))
    found = {}
    previous = None
    for match in WORD.finditer(text):
        word = match[0]
        key = word.lower()
        prefix = text[:match.start()]
        before = previous[0] if previous and re.fullmatch(r'\.?\s+', text[previous.end():match.start()]) else ''
        previous = match
        if key not in names or key in NON_NAMES or len(key) < 3:
            continue
        direct = key == target and (len(requested) == 1 or before.lower() == requested[0].lower())
        if focused and not direct:
            continue
        title = ROLE.search(prefix)
        given = (before in GIVEN or (len(before) == 1 and prefix.rstrip().endswith('.'))
                 or (not title and before.istitle() and ROLE.search(prefix.rpartition(before)[0])))
        if not direct and not (word.istitle() and (given or title)):
            continue
        if direct and not word[0].isupper() and not given and not title:
            continue
        if title and not given and word in GIVEN and re.match(r'\s+[A-ZÄÖÜ][a-zäöüß]', text[match.end():]):
            continue
        label = f'{before} {word}' if given or (direct and len(requested) == 2 and not title) else word
        if direct:
            return [label]
        found.setdefault(key, label)
    return list(found.values())[:2]


def _support(row, text):
    unit = row['unit']
    if ((len(unit.replace(' ', '')) >= 3 or re.fullmatch('[A-ZÄÖÜ]{2}', unit)) and
            re.search(r'(?<!\w)' + re.escape(unit) + r'(?!\w)', text)):
        return 'Gleiches Kürzel · ' + unit
    for word in tokens(row['dept']):
        if len(word) >= 6 and word.lower() not in ('abteilung', 'leitung', 'leiter', 'bereich'):
            if re.search(r'\b' + re.escape(word) + r'\b', text, re.I):
                return 'Gleicher Begriff · ' + word
    return ''


class Directory:
    def __init__(self, packet, names):
        self.packet = packet
        self.names = names
        self.bound = bindings(packet)

    def page(self, key, sha):
        i, n = key.split('/')
        book = self.packet['books'][i]
        if (i not in self.bound or key not in self.packet['sizes'] or sha != book['sha256']
                or not 1 <= int(n) <= book['pages']):
            return None
        record = self.bound[i]
        args = record['key'], record['digest']
        return dict(title=book['title'], leaf=int(n),
                    url=_media_url('finding-file', *args) + '#page=' + n,
                    scan=_media_url('wf-directory', *args) + '&page=' + key)

    def display(self, row, reason):
        page = self.page(row['page'], row['sha'])
        if not page or page['leaf'] != row['leaf']:
            return None
        box = dict(zip(('left', 'top', 'width', 'height'), [round(100*x, 5) for x in row['box']], strict=True))
        result = {**row, **page, 'reason': reason, 'box': box}
        plan = self.packet['plans'].get(row['plan'])
        if plan and row['building'] and plan['year'] == row['year']:
            books = self.packet['books']
            i, j = row['page'].split('/')[0], plan['page'].split('/')[0]
            # A second volume can point to the first volume of the same edition.
            if books[i]['key'] == books[j]['key'] and plan['page'] == row['plan']:
                legend = self.page(plan['page'], plan['sha'])
                if legend:
                    legend.update(text=plan['legend'], note=plan['note'], doc=books[j]['key'])
                    point = plan['points'].get(row['building'])
                    if point:
                        legend['point'] = dict(left=round(100*point[0], 5), top=round(100*point[1], 5))
                    result['legend'] = legend
        return result

    def group(self, name, year=None, text='', *, expanded=False):
        parts = tokens(name)
        if not 1 <= len(parts) <= 2:
            return None
        first = parts[0][0].lower() if len(parts) == 2 and parts[0].lower() not in ('dr', 'prof', 'ing') else ''
        candidates = []
        for row in self.names.get(surname(name), ()):
            letter = initial(row['person'])
            if first and letter and first != letter:
                continue
            reason = _support(row, text)
            if first and letter:
                reason = 'Gleicher Anfangsbuchstabe' + (' · ' + reason if reason else '')
            distance = abs(row['year'] - year) if year else 0
            rank = (distance, not reason, not row['checked'], not row['building'], -row['year'])
            candidates.append((rank, row, reason))
        candidates.sort(key=lambda c: c[1]['year'] if expanded else c[0])
        rows = []
        total = 0
        for _, row, reason in candidates:
            if row['page'].split('/')[0] not in self.bound:
                continue
            if expanded or len(rows) < 3:
                entry = self.display(row, reason)
                if not entry:
                    continue
                rows.append(entry)
            total += 1
        if rows:
            lookup = name if name_query(name) else f'{parts[0][0]}. {parts[-1]}'
            listing = _url('archive_research', q=lookup, unit='archiv-wf')
            return dict(name=name, year=year, rows=rows, total=total, listing=listing,
                        more=listing if total > len(rows) else '', expanded=expanded)

    def attach(self, target, text, query, source, *, unit='wf-sender'):
        external = unit != 'wf-sender'
        year = year_of(source) if not external else None
        if unit == 'trafo':
            match = re.search(r'\bTRO-(19\d\d)-', source or '')
            year = int(match[1]) if match else None
        sample = window(text, query)
        candidates = external_names if external else mentions
        target['directory'] = []
        for name in candidates(sample, query, self.names):
            if external and name.casefold() == label(unit).casefold():
                continue
            group = self.group(name, year, sample)
            if group:
                group.update(origin=label(unit), external=external,
                             search=_url('archive_research', q=name, unit='wf-sender'),
                             all_units=_url('archive_research', q=name))
                target['directory'].append(group)

    def attach_hit(self, hit, query):
        unit = hit.get('unit')
        if not unit or unit == 'archiv-wf' or not hit.get('snippet'):
            return
        if unit != 'wf-sender' and hit.get('kind') not in EXTERNAL_TEXT:
            return
        self.attach(hit, hit['snippet'], query, source_issue(hit), unit=unit)


def enrich(context, *, comparison=False):
    """Attach transient suggestions after normal retrieval, outside saved findings."""
    try:
        data = snapshot()
        if not data:
            return
        directory = Directory(*data)
        if comparison:
            passage = context.get('passage')
            line = context.get('review_line')
            if line and line.get('role') not in ('unrelated', 'unsure'):
                directory.attach(context, line['display'], context['text_query'],
                                 context['review_crop']['payload']['page_key'])
            elif not line and passage and passage.get('page'):
                directory.attach(context, context.get('human_reading') or passage['text'],
                                 context['text_query'], source_issue(passage))
            return
        query = context.get('q', '')
        unit = context.get('unit', '')
        if name_query(query) and unit in ('', 'archiv-wf') and not context.get('word_part'):
            group = directory.group(query, expanded=unit == 'archiv-wf')
            if group:
                context['directory'] = [group]
        for hit in (*context.get('hits', ()), *context.get('related', ()), context.get('record')):
            if hit:
                directory.attach_hit(hit, query)
        lines = [line for pair in context.get('matches', ()) for line in pair['lines']]
        for reading in (*lines, *context.get('readings', ())):
            if reading.get('wf_source'):
                directory.attach(reading, reading['text'], query, reading['wf_source'])
            elif reading.get('reading_unit') and reading['reading_unit'] not in ('archiv-wf', 'wf-sender'):
                directory.attach(reading, reading['text'], query, reading['reading_source'],
                                 unit=reading['reading_unit'])
    except (Http404, KeyError, OSError, ValueError, TypeError):
        context['directory_unavailable'] = True
