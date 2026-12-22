"""Literal search links for the current photo description. No inferred attributions."""
import re

from django.db import DatabaseError, transaction

from archive_research import unit_config
from archive_research.vocabulary import key
from archive_research.workbench_inputs import _key
from ..search import archive_search, vocabulary
from . import lead_rules
from ..links import _url

# Keep punctuation and suffixes such as the (1) in LU18340 (1).
CODE = re.compile(r'(?<![\w-])(?:\d{1,2} [A-Z]{1,3} \d{1,3}|(?:[A-ZÄÖÜ]{2,8}|[A-ZÄÖÜ](?= ?\d{3,6}\b|\d+/\d))(?:/[A-Z]{1,3}|[ -]?)'
                  r'\d{1,6}(?:[./x,-]\d+)*[A-Za-z]?)(?: [A-Z](?=[,;.\n)"“]| (?:und|oder)\b|$))?(?: \([A-Z0-9]+\))?(?!\w)')
UNCERTAIN = re.compile(r'\b(?:nicht|kein\w*|vermutlich|wohl|vielleicht|unbekannt|unklar|'
                       r'unsicher|fraglich|möglicherweise|wahrscheinlich|früher|statt|dürfte\w*|'
                       r'womöglich|angeblich|soll(?:en|te)?)\b|\?', re.I)
MISSING = re.compile(r'^(?:k\.?\s*a\.?|n\.?\s*n\.?|ohne angabe|unbekannt|entfällt|[-–])$', re.I)
_EXCLUDED = lead_rules.PREPARATION['exclude_code_prefixes'] + [
    u.inventory_prefix for u in unit_config.UNITS.values() if u.inventory_prefix]
NOISE_CODE = re.compile(r'^(?:(?:' + '|'.join(map(re.escape,_EXCLUDED)) + r')(?:\b|(?=\d))|IS(?=\d{5,6}\b))')
REPORT_CODE = re.compile(r'(?:' + '|'.join(lead_rules.PREPARATION['report_prefixes']) + r') \d{1,2}/\d{1,6}')
CODE_CONTEXT = re.compile(r'(?:Nr\.?|Nummer|Regal|Fach|Etikett|Schild|Jahr|Inventar(?:nummer)?|'
                          r'Signatur|Fabriknummer|Seriennummer|Abteilung|Abt\.)\s*:?\s*$', re.I)
ABBREVIATION = re.compile(r'(?:\b(?:Koll|Abt|Nr|Fabr|Dr|Prof|Dipl\.-Ing|elek|phys|z\.B|v\.l\.n\.r)|\d)\.$', re.I)


def label_pattern(labels):
    alternatives = '|'.join([*(re.escape(v) for v in labels), r'Fabr\.\s*-?\s*Nr\.?'])
    return re.compile(r'(?:^|[.;,\n“"()]\s*)(' + alternatives + r')'
                      r'\s*(?::\s*|\s+)(?:(?:Prof|Dr|Dipl\.-Ing)\.\s+){0,2}'
                      r'([^,;\n.():]{1,65}?)(?:\s*\((?:Abteilung|Abt\.)\s*:?\s*([^);\n]{1,65})\))?'
                      r'(?=[,;\n.)]|$)', re.I)


LABEL = label_pattern(lead_rules.LABELS)
DATE = re.compile(r'(?:^|[.;\n“"]\s*)(Foto,|Aufnahmedatum:|Aufnahme vom)\s*'
                  r'((?:(?:\d{1,2}\.\s*)?(?:\d{1,2}\.|Januar|Februar|März|April|Mai|Juni|Juli|'
                  r'August|September|Oktober|November|Dezember)\s*)?(?:18|19|20)\d{2})(?=\.?(?:\s*$|[.;\n]))')
ISSUE = re.compile(r' Nr\.? ?\d+(?:/\d+)?\b')
PAGE = re.compile(r'\b(?:HF|WF)-Sender Nr\.? (\d{1,2}) (?:im |vom (?:\d{1,2}\. )?)'
                  r'[A-ZÄÖÜ][a-zäöüß]+ (19\d{2}) auf (?:S\.|Seite) (\d{1,2})\b')
ISSUE_PAGE = re.compile(r'\b(?:HF|WF)-Sender[“”"»]?\s+Nr\.?\s*(\d{1,2})/(19\d{2})\b'
                        r'(?:,\s*\d+\.?\s*[A-Za-zäöüÄÖÜ]+ausgabe)?,\s*(?:S\.|Seite)\s*(\d{1,2})\b', re.I)
TITLE = re.compile(r"""\b([\w-]*bericht(?: Nr\.? ?\d+)?|Reihe|Serie|Findbucheintrag:)\s+[„"']([^“"'\n]{6,145})[“"']""", re.I)
ORDER = re.compile(r'\bDie Fotobestellung kam aus (?:der|dem|des) '
                   r'((?:Abt\.|Abteilung|Bereich|Gerätelabor \d+|Labor|Werkstatt)\s+[^,;\n]{2,110})', re.I)
PROSE = (
    ('Abteilung (Text)', re.compile(r'\b(?:der|die|in der) (?:Abt\.|Abteilung)\s+([^,;\n]{2,80})', re.I)),
    ('Hersteller', re.compile(r'\bhergestellt (?:vom|im|von der|bei) ((?:VEB |Werk )[^,;\n]{2,80})', re.I)),
    ('Zuständigkeit', re.compile(r'\b(?:Verantwortlicher|zuständig) für ([^,;\n]{3,80})', re.I)),
)
FINDING_AID = re.compile(
    r"""\bim Findbuch (bezeichnet als|mit|lediglich|als) """
    r"""(?:„([^“”"\n]{4,95})“|"([^"\n]{4,95})"|'([^'"\n]{4,95})')""")
GENERIC = {'foto', 'negativ', 'fotoabzug', 'digitalisat', 'aufnahme', 'ansicht', 'frau', 'mann', 'kind',
           'portrait', 'porträt', 'arbeiter', 'arbeiterin', 'geräts', 'gerätes', 'gerät',
           'bauteil', 'gruppenfoto', 'blick', 'rückseite', 'vorderseite', 'arbeitsraum', 'maschine',
           'blatt', 'skizze', 'repro', 'koll', 'veb werk', 'verbleib', 'hintergrund', 'vorderansicht', 'rückansicht', 'seitenansicht', 'schrägansicht',
           'sachaufnahme', 'beschriftung', 'produktion', 'ausstellung', 'industrie', 'arbeitsplatz'}


def _sentence_end(text, start):
    for match in re.finditer(r'\.(?=\s|[A-ZÄÖÜ]|$)|[;\n]', text[start:]):
        end = start + match.start()
        if match[0] == '.' and ABBREVIATION.search(text[start:end + 1]):
            # A numbered designation can end a sentence, an ordinal cannot.
            if not re.search(r'\d\.$', text[start:end + 1]) or (
                    re.search(r'(?<!\w)\d{1,2}\.$', text[start:end + 1])
                    and not re.search(r'\b[A-ZÄÖÜ]{1,8} \d{1,2}\.$', text[start:end + 1])):
                continue
        return end
    return len(text)


def _clause(text, pos):
    start = 0
    while (end := _sentence_end(text, start)) < pos:
        start = end + 1
    return text[start:end].strip()


def _opening(text):
    quoted = re.match(r'Technische Sachaufnahme;\s*im Findbuch bezeichnet als „([^“]+)“', text)
    if quoted:
        return quoted[1]
    text = text.partition('Die Fotobestellung kam aus ')[0].rstrip()
    text = re.sub(r'^Überarbeiteter Findbucheintrag:\s*', '', text)
    text = text[:_sentence_end(text, 0)]
    opening = re.split(r'(?<!\d),|,(?!\d)|\s+(?:Nr\.|Besteller:)|(?<=\d):', text, 1)[0].strip()
    return re.sub(r'^(?:Gruppenfoto|Teilansicht|Gesamtansicht) (?:von|des|der|eines|einer) (?:den )?', '', opening).rstrip('.')


def _clue(role, phrase, quote, uncertain=False):
    return dict(role=role, phrase=phrase, quote=quote, uncertain=bool(uncertain), asserted=not uncertain)


def _valid_field(value):
    return (len(value) >= 2 and not MISSING.fullmatch(value) and not value.isdecimal()
            and re.fullmatch(r'[\w /()\-?\[\]]+', value) and len(value.split()) <= 5
            and key(value) not in {'k', 'o', 'n', 'nn', 'dr', 'prof', 'dipl'})


def _field_clues(text):
    for match in LABEL.finditer(text):
        label, raw, department = match.groups()
        if ':' not in match[0] and not label.startswith('Fabr.'):
            continue
        quote = match[0].lstrip(' .;,\n“"()')
        raw = raw.strip()
        if MISSING.fullmatch(raw) or re.match(r'k\.?\s*a\.?$', raw, re.I):
            continue
        people = key(label) in {'besteller', 'bestellerin', 'auftraggeber', 'auftraggeberin'}
        values = raw.split('/') if people else [raw]
        for value in values:
            value = value.strip()
            if not _valid_field(value):
                continue
            if people and len(values) > 1 and re.fullmatch(r'[A-ZÄÖÜ]{1,4} ?\d{0,3}', value):
                yield _clue('Qualifikator (Rolle unklar)', value, quote, True)
            else:
                yield _clue(label, value, quote, UNCERTAIN.search(raw))
        if department and _valid_field(department.strip()):
            yield _clue('Abteilung', department.strip(), quote, UNCERTAIN.search(department))


def _fields(text):
    for clue in _field_clues(text):
        if clue['asserted']:
            yield clue['role'], clue['phrase']


def _code_clues(text, opening, *, draft=False):
    """Keep codes tied to their printed contexts, including report mentions."""
    blocked = [m.span() for m in LABEL.finditer(text)]
    blocked += [(m.start(), _sentence_end(text, m.start())) for m in ORDER.finditer(text)]
    blocked += [m.span() for m in FINDING_AID.finditer(text)]
    reports = [m.span(2) for m in TITLE.finditer(text) if 'bericht' in key(m[1])]
    listing = re.search(r'v\.l\.n\.r\.\s*([^\n]{1,250})', text, re.I)
    if listing:
        for entry in re.split(r';', listing[1]):
            match = re.match(r'\s*(\d?[A-Z]{1,6}\d{1,5})\s*\([^()]+\)', entry)
            if match:
                yield _clue('Kennung in Aufzählung', match[1], entry.strip(), UNCERTAIN.search(entry))
    code_matches = list(CODE.finditer(text))
    code_matches.extend(re.finditer(r'(?<=Typ: )([A-ZÄÖÜ][a-zäöü]{1,5} \d{1,6}(?: [A-Z])?)(?!\w)', text))
    for match in sorted(code_matches, key=lambda match: match.start()):
        if listing and listing.start(1) <= match.start() < listing.end(1):
            continue
        code = match[0]
        clause = _clause(text, match.start())
        report_reference = (REPORT_CODE.fullmatch(code)
                            and re.search(r'\b[\w-]*bericht\b', clause, re.I))
        context = text[max(0, match.start()-45):match.start()]
        if (not report_reference and (NOISE_CODE.match(code) or CODE_CONTEXT.search(context))
                or any(start <= match.start() < end for start, end in blocked)):
            continue
        if re.match(r'^(?:Regal|Inventar|Signatur|Besteller|Fotograf|Abteilung|Bestellung|Abzug|Aufnahmedatum|Foto,)\b',
                    clause, re.I):
            continue
        if draft and not re.fullmatch(r'[A-ZÄÖÜ]{2,6} ?\d{2,5}', code):
            continue
        if all(len(token) == 1 for token in code.split()):
            suffix = re.match(r' (?:WF|RFT)\b', text[match.end():])
            if not suffix:
                continue
            code += suffix[0]
        role = ('Kennung im Bericht' if report_reference or any(start <= match.start() < end for start, end in reports)
                else 'Kennung im Text' if code in opening else 'Kennung im Beschreibungstext')
        if role != 'Kennung im Bericht' and re.search(r'\b(?:Bericht|veröffentlicht|Zeitung)\b', clause, re.I):
            continue
        yield _clue(role, code, clause, UNCERTAIN.search(clause))


def _prose_clues(text):
    for role, pattern in PROSE:
        for match in pattern.finditer(text):
            clause = _clause(text, match.start())
            if role == 'Abteilung (Text)' and ORDER.search(clause):
                continue
            value = match[1][:_sentence_end(match[1], 0)].strip()
            value = re.split(r'\s+(?:gearbeitet|tätig|beschäftigt|nachweisbar|im Werkteil|im Bereich)\b', value, 1)[0]
            if len(value) >= 3 and not MISSING.fullmatch(value):
                yield _clue(role, value, clause, UNCERTAIN.search(clause))


def _catalogue_clues(text):
    """Keep the ordering unit distinct from the requester and the subject."""
    for m in ORDER.finditer(text):
        name = m[1][:_sentence_end(m[1], 0)].strip()
        name = re.split(r' im (?:Bereich|(?:dem )?Werkteil)\b', name, 1)[0].rstrip()
        if (not UNCERTAIN.search(name) and not re.search(r'\bk\.\s*a\.?', m[1], re.I)
                and len(name) >= 6 and not MISSING.fullmatch(name)):
            yield 'Fotobestellung', name
    for m in FINDING_AID.finditer(text):
        if re.search(r'\b(?:nicht|vermutlich|vielleicht|wohl)\s*$', text[max(0, m.start()-24):m.start()], re.I):
            continue
        if m[1] != 'bezeichnet als' and not re.match(r' bezeichnet\b', text[m.end():]):
            continue
        phrase = (m[2] or m[3] or m[4]).strip()
        if not UNCERTAIN.search(phrase) and re.search(r'[^\W\d_]{3}', phrase):
            yield 'Findbuch', phrase


def technical(text, terms):
    if re.match(r'Portr(?:ai|ä)t\b', text, re.I):
        return
    for m in re.finditer(r'(?<![\w-])[A-ZÄÖÜ][a-zäöüß]{5,}(?![\w-])', text):
        word = m[0]
        if (key(word) in GENERIC or word.endswith('ansicht')
                or re.search(r'\b(?:Frau|Herrn?|Prof\.|Dr\.)\s*$', text[:m.start()])):
            continue
        entries = terms.get(key(word), ())
        if not isinstance(entries, (list, tuple)):
            continue
        sources = [r.get('source') for r in entries if isinstance(r, dict)]
        if 'places' not in sources and ('iss' in sources or 'technik' in sources):
            yield 'Technikthesaurus' if 'technik' in sources else 'ISS', word


def candidates(text, terms):
    publications = unit_config.publications()
    names = '|'.join(re.escape(name) for name in sorted(publications, key=len, reverse=True))
    publication = re.compile(r'(?<!\w)(?:' + names + r')(?!\w)' if names else r'(?!)')
    opening = _opening(text)
    usable = opening and not UNCERTAIN.search(opening) and not re.search(
        r'^(?:Im Hintergrund|Auf dem Tisch|Besteller|Fotograf|Auftraggeber|Foto\b|Abteilung|'
        r'Aufnahme(?:datum)?\b|Bestellung|Abzug|Regal|Inventar|Signatur|Fabr\.|Seriennummer)', opening)
    if usable:
        for clue in _code_clues(text, opening):
            if clue['asserted'] and clue['role'] == 'Kennung im Text':
                yield clue['role'], clue['phrase']
        activity = re.search(r'\bbeim [„"]?([A-ZÄÖÜ][\w-]{3,}(?:en|eln|ern)\b(?: (?:der|des) [A-ZÄÖÜ][\w-]+)?)', opening)
        if activity:
            yield 'Tätigkeit', activity[1]
        subject = re.split(r'\s+(?:mit|beim|vor|auf|im|aus|in|von schräg)\s+', opening, 1)[0]
        if subject.count('(') > subject.count(')'):
            subject = subject.rsplit('(', 1)[0].rstrip()
        if not publication.match(subject):
            subject = re.sub(r'^(?:(?:Die|Der|Das) |\w*ansicht (?:eines|einer|von|des|der) )', '', subject)
        subject = re.sub(r'\s+(?:des|der|eines|einer)$', '', subject)
        generic_subject = re.match(r'^(?:Blatt|Skizze|Repro) (?:mit|zu|des|der) (.+)', opening)
        if generic_subject:
            subject = generic_subject[1]
        if re.match(r'^Koll\.', subject):
            subject = ''
        brigade = re.search(r'Brigade [„"][^"“]+["“]', opening)
        if brigade:
            subject = brigade[0]
        if (3 <= len(subject) <= 95 and len(subject.split()) <= 8 and ':' not in subject
                and any(len(token) > 1 for token in subject.split())
                and key(subject) not in GENERIC and key(subject) != 'technische sachaufnahme'
                and not re.fullmatch(r'(?:\w+ ){0,3}(?:Frauen|Frau|Mann|Männer|Kinder|Kind)', subject)
                and not activity and not publication.search(subject) and subject.count('"') % 2 == 0):
            yield 'Textanfang', subject
    for clue in _code_clues(text, opening):
        if clue['asserted'] and clue['role'] != 'Kennung im Text':
            yield clue['role'], clue['phrase']
    yield from _catalogue_clues(text)
    yield from _fields(text)
    for m in publication.finditer(text):
        slug = publications[m[0]]
        issue = ISSUE.match(text, m.end()) if unit_config.catalogue(slug) == 'issue' else None
        end = issue.end() if issue else m.end()
        if unit_config.UNITS[slug].requires_context:
            context = text[max(0, m.start()-32):m.start()]
            quotes = (text[max(0, m.start()-1):m.start()], text[m.end():m.end()+1])
            issue_quotes = (quotes[0], text[end:end+1])
            valid_quotes = {('„', '“'), ('„', '”'), ('"', '"'), ("'", "'"), ('‚', '‘')}
            if (not re.search(r'(?:zeitung|ausgabe)\s*[„"]?$', context, re.I)
                    and quotes not in valid_quotes and issue_quotes not in valid_quotes):
                continue
        if not UNCERTAIN.search(_clause(text, m.start())):
            yield 'Zeitung erwähnt', text[m.start():end]
    for m in TITLE.finditer(text):
        role = {'reihe': 'Reihe', 'serie': 'Serie', 'findbucheintrag:': 'Findbucheintrag'}.get(key(m[1]), 'Berichtstitel')
        if not UNCERTAIN.search(m[2]) and (role in {'Reihe', 'Serie'} or not UNCERTAIN.search(_clause(text, m.start()))):
            yield role, m[2].strip().rstrip('.').strip()
    if not re.search(r'(?:Aufnahmedatum|Foto|Aufnahme)\s*:?\s*(?:ist |bleibt )?unbekannt', text, re.I):
        for m in DATE.finditer(text):
            yield 'Fotodatierung laut Text', m[2]
    for clue in _prose_clues(text):
        if clue['asserted']:
            yield clue['role'], clue['phrase']
    if usable:
        yield from technical(re.split(r'\s+(?:mit|im Hintergrund|vor)\s+', opening, 1)[0], terms)


def detailed_candidates(text, terms, *, draft=False):
    """Return source spans and uncertainty while retaining the tuple API above."""
    opening = _opening(text)
    details = list(_field_clues(text)) + list(_code_clues(text, opening, draft=draft))
    if not draft:
        details.extend(_prose_clues(text))
        ordered = []
        for role, phrase in candidates(text, terms):
            matching = next((item for item in details if item['role'] == role
                             and item['phrase'] == phrase and item['asserted']), None)
            ordered.append(matching or _clue(role, phrase, _clause(text, text.find(phrase))))
        ordered.extend(item for item in details if item not in ordered)
        # Reuse the device noun in both study and preparation. A noun preceding
        # a printed designation is a publication search lead in its own right.
        for item in tuple(ordered):
            if item['role'] not in {'Kennung im Text', 'Kennung im Beschreibungstext'}:
                continue
            before = re.search(r'([A-ZÄÖÜ][a-zäöüß]{1,60}(?:-[A-ZÄÖÜa-zäöüß][a-zäöüß]{1,60})*)\s+$',
                               item['quote'].partition(item['phrase'])[0])
            if item['asserted'] and before and len(before[1]) >= 5 and key(before[1]) not in GENERIC:
                ordered.append(_clue('Motiv vor Kennung', before[1], item['quote'], item['uncertain']))
        opening_clue = next((item for item in ordered if item['role'] == 'Textanfang'), None)
        if opening_clue and opening != opening_clue['phrase'] and len(opening) <= 150:
            ordered.append(dict(_clue('Vollständiger Textanfang', opening, opening), asserted=False))
        return ordered
    return details


def metadata_candidates(metadata, terms, readings=(), *, rules=lead_rules.RULES, fields=('description', 'title', 'caption')):
    """Read only bound metadata and readings, preserving their field and source."""
    inputs = [(field, metadata.get(field), '', '') for field in fields]
    inputs.extend((r['input'], r['text'], r['id'], r.get('revision', '')) for r in readings)
    for field, text, ref, revision in inputs:
        if isinstance(text, str) and text.strip():
            for clue in detailed_candidates(text[:12000], terms, draft=field == 'ocr'):
                yield dict(clue, field=field, ref=ref, revision=revision, unchecked=field == 'ocr')
    for rule in rules:
        for field in rule.get('fields', []):
            value = metadata.get(field)
            if not isinstance(value, str):
                continue
            role = (rule.get('labels') or [rule['name']])[0]
            for part in value.split(';'):
                phrase = part.strip()
                if 2 <= len(phrase) <= 150 and not MISSING.fullmatch(phrase):
                    yield dict(_clue(role, phrase, value, UNCERTAIN.search(phrase)),
                               field=field, ref='', revision='', unchecked=False)


def _page(text):
    """Only try a fully cited issue and page. Printed and PDF numbering can differ."""
    matches = [*PAGE.finditer(text), *ISSUE_PAGE.finditer(text)]
    if len(matches) != 1:
        return None
    m = matches[0]
    issue, year, page = map(int, m.groups())
    stem = f'WFS-{year}-{issue:02d}'
    page_key = f'{stem}-p{page:03d}'
    target = _key('wf-sender', 'passage', 'native', page_key)
    try:
        with transaction.atomic(using='workbench'):
            row = archive_search.lookup(target)
    except DatabaseError:
        return None
    if not row:
        return None
    payload = row['payload']
    src = payload.get('source') or {}
    if m.re is ISSUE_PAGE:
        # A combined spread or cover can shift printed numbers. Only link
        # this catalogue spelling when the printed header agrees as well.
        header = ' '.join(row.get('text', '').split())[:110]
        if not (re.search(rf'\bSeite\s+0*{page}\b(?!\s*[/–-])', header, re.I)
                and re.search(rf'\bNr\.?\s*0*{issue}\s*/\s*(?:{year}|{year%100:02d})\b', header, re.I)):
            return None
    access = src.get('path') == f'units/wf-sender/export/access/{stem}.pdf'
    master = (src.get('root') == 'holdings' and src.get('representation') == 'preservation_master_pdf'
              and src.get('path') == f'units/wf-sender/masters/{stem}/{stem}.pdf')
    if payload.get('page_key') == page_key and src.get('page') == page and (access or master):
        return dict(phrase=m[0], key=target, url=_url('workbench_compare', passage=target),
                    revision=row.get('revision_hash'))


def panel(row):
    if (not row or unit_config.catalogue(row.get('unit')) != 'photo'
            or row.get('kind') != 'catalogue.objects' or not row.get('revision_hash')):
        return None
    metadata = row['payload'].get('metadata') or {}
    text = metadata.get('description')
    text = text if isinstance(text, str) else ''
    if not text.strip() and not any(metadata.get(field) for field in ('title', 'caption', 'requester', 'department')):
        return None
    terms = vocabulary.terms()
    leads = []
    for clue in metadata_candidates(metadata, terms):
        role, phrase = clue['role'], clue['phrase']
        if role == 'Findbuch':
            opening = next((item for item in leads if item['role'] == 'Textanfang' and item['phrase'] == phrase), None)
            if opening:
                leads.remove(opening)
            elif len(phrase.split()) < 2:
                continue
        if not phrase or any(key(phrase) == key(item['phrase']) and (
                role == item['role'] or role in {'Textanfang', 'ISS', 'Technikthesaurus'})
                and clue['field'] == item['field'] and clue['uncertain'] == item['uncertain'] for item in leads):
            continue
        quoted = (role.startswith('Kennung') or role in ('Zeitung erwähnt', 'Berichtstitel', 'Fotobestellung')
                  or (role == 'Findbuch' and ' ' in phrase))
        query = f'"{phrase}"' if quoted else phrase
        leads.append(dict(clue, url=_url('archive_research', q=query),
                          source=row['key'], revision=row['revision_hash']))
    # Preserve the compact description display, with additional sources and
    # device nouns available through the complete candidate list.
    displayed = [item for item in leads if item['field'] == 'description'
                 and item['role'] not in {'Motiv vor Kennung', 'Vollständiger Textanfang'}]
    if not text.strip():
        displayed = leads
    if not text.strip() and not any(item['role'] != 'Textanfang' for item in leads):
        return None
    return dict(leads=displayed[:8], candidates=leads, page=_page(text[:12000]),
                text=text, revision=row['revision_hash'], source=row['key'])
