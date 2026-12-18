"""Literal search links for the current photo description. No inferred attributions."""
import re

from django.db import DatabaseError, transaction

from archive_research import unit_config
from archive_research.vocabulary import key
from archive_research.workbench_inputs import _key
from . import archive_search, lead_rules, vocabulary
from .workbench import _url

# Keep punctuation and suffixes such as the (1) in LU18340 (1).
CODE = re.compile(r'(?<![\w-])(?:\d{1,2} [A-Z]{1,3} \d{1,3}|(?:[A-ZÄÖÜ]{2,8}|[A-ZÄÖÜ](?= ?\d{3,6}\b))(?:/[A-Z]{1,3}|[ -]?)'
                  r'\d{1,6}(?:[./x-]\d+)*[A-Za-z]?)(?: \([A-Z0-9]+\))?(?!\w)')
UNCERTAIN = re.compile(r'\b(?:nicht|kein\w*|vermutlich|wohl|vielleicht|unbekannt|unklar|'
                       r'unsicher|fraglich|möglicherweise|wahrscheinlich|früher|statt)\b|\?', re.I)


def label_pattern(labels):
    alternatives = '|'.join([*(re.escape(v) for v in labels), r'Fabr\.\s*-?\s*Nr\.?'])
    return re.compile(r'(?:^|[.;,\n“"]\s*)(' + alternatives + r')'
                      r'\s*(?::\s*|\s+)(?:(?:Prof|Dr|Dipl\.-Ing)\.\s+){0,2}([^,;\n.]{1,65})(?=[,;\n.]|$)', re.I)


LABEL = label_pattern(lead_rules.LABELS)
DATE = re.compile(r'(?:^|[.;\n“"]\s*)(Foto,|Aufnahmedatum:|Aufnahme vom)\s*'
                  r'((?:(?:\d{1,2}\.\s*)?(?:\d{1,2}\.|Januar|Februar|März|April|Mai|Juni|Juli|'
                  r'August|September|Oktober|November|Dezember)\s*)?(?:18|19|20)\d{2})(?=\.?(?:\s*$|[.;\n]))')
ISSUE = re.compile(r' Nr\.? ?\d+(?:/\d+)?\b')
PAGE = re.compile(r'\b(?:HF|WF)-Sender Nr\.? (\d{1,2}) (?:im |vom (?:\d{1,2}\. )?)'
                  r'[A-ZÄÖÜ][a-zäöüß]+ (19\d{2}) auf (?:S\.|Seite) (\d{1,2})\b')
TITLE = re.compile(r"""\b([\w-]*bericht(?: Nr\.? ?\d+)?|Reihe|Serie|Findbucheintrag:)\s+[„"']([^“"'\n]{6,145})[“"']""", re.I)
ORDER = re.compile(r'(?:^|[.;\n]\s*)Die Fotobestellung kam aus (?:der (Abt\. )|dem (Bereich ))'
                   r'([^.,;\n]{2,110})(?=[.,;]|$)')
FINDING_AID = re.compile(
    r"""\bim Findbuch (bezeichnet als|mit|lediglich|als) """
    r"""(?:„([^“”"\n]{4,95})“|"([^"\n]{4,95})"|'([^'"\n]{4,95})')""")
GENERIC = {'foto', 'negativ', 'fotoabzug', 'digitalisat', 'aufnahme', 'ansicht', 'frau', 'mann', 'kind',
           'portrait', 'porträt', 'arbeiter', 'arbeiterin', 'geräts', 'gerätes', 'gerät',
           'bauteil', 'gruppenfoto', 'blick', 'rückseite', 'vorderseite', 'arbeitsraum', 'maschine',
           'verbleib', 'hintergrund', 'vorderansicht', 'rückansicht', 'seitenansicht', 'schrägansicht',
           'sachaufnahme', 'beschriftung', 'produktion', 'ausstellung', 'industrie', 'arbeitsplatz'}


def _opening(text):
    # Some local descriptions begin with a catalogue formula before the quoted title.
    quoted = re.match(r'Technische Sachaufnahme;\s*im Findbuch bezeichnet als „([^“]+)“', text)
    if quoted:
        return quoted[1]
    text = text.partition('Die Fotobestellung kam aus ')[0].rstrip()
    text = re.sub(r'^Überarbeiteter Findbucheintrag:\s*', '', text)
    return re.split(r'[,;\n]|\s+(?:Nr\.|Besteller:)|(?<!\d)\.(?=\s|$)|(?<=\d):|'
                    r'(?<=\d)\.(?=\s+(?:Besteller|Foto|Abteilung)\b|$)', text, 1)[0].strip()


def _fields(text):
    for match in LABEL.finditer(text):
        label, value = match[1], match[2].strip()
        if (':' not in match[0] and not label.startswith('Fabr.')) or UNCERTAIN.search(value):
            continue
        if key(value) in {'k', 'o', 'n', 'nn', 'dr', 'prof', 'dipl', 'ohne angabe', 'entfällt', '-'} or value.isdecimal():
            continue
        if re.fullmatch(r'[\w /()-]+', value) and len(value.split()) <= 5:
            yield label, value


def _catalogue_clues(text):
    """Keep the ordering unit distinct from the requester and the subject."""
    for m in ORDER.finditer(text):
        name = re.split(r' im (?:Bereich|(?:dem )?Werkteil)\b', m[3], 1)[0].rstrip()
        if (re.fullmatch(r'[\w /()-]+', name) and not UNCERTAIN.search(m[3])
                and len(name) >= 2 and not name.isdecimal() and key(name) not in {'nn', 'ohne angabe'}):
            yield 'Fotobestellung', (m[1] or m[2]) + name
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
        for match in CODE.finditer(opening):
            if (not re.search(r'(?:Nr\.?|Nummer|Regal|Fach|Etikett|Schild|Jahr)\s*:?\s*$', opening[:match.start()], re.I)
                    and not re.match(r'(?:TFA|DDR|DIN|JAHR)\b', match[0])):
                code = match[0]
                # Single-character tokens alone can exhaust the full-text search
                # budget. Keep a printed manufacturer when it qualifies the code.
                if all(len(token) == 1 for token in code.split()):
                    suffix = re.match(r' (?:WF|RFT)\b', opening[match.end():])
                    if not suffix:
                        continue
                    code += suffix[0]
                yield 'Kennung im Text', code
        # A labelled left-to-right list can contain a separate code per object.
        listing = re.match(r',\s*v\.l\.n\.r\.\s*([^.\n]{1,250})', text[len(opening):], re.I)
        if listing and not UNCERTAIN.search(listing[1]):
            for entry in listing[1].split(';'):
                code = re.fullmatch(r'(\d?[A-Z]{1,6}\d{1,5})\s*\([^()]+\)', entry.strip())
                if code:
                    yield 'Kennung in Aufzählung', code[1]
        activity = re.search(r'\bbeim [„"]?([A-ZÄÖÜ][\w-]{3,}(?:en|eln|ern)\b(?: (?:der|des) [A-ZÄÖÜ][\w-]+)?)', opening)
        if activity:
            yield 'Tätigkeit', activity[1]
        subject = re.split(r'\s+(?:mit|beim|vor|auf|im|aus|in|von schräg)\s+', opening, 1)[0]
        if subject.count('(') > subject.count(')'):
            subject = subject.rsplit('(', 1)[0].rstrip()
        if not publication.match(subject):
            subject = re.sub(r'^(?:(?:Die|Der|Das) |\w*ansicht (?:eines|einer|von|des|der) )', '', subject)
        subject = re.sub(r'\s+(?:des|der|eines|einer)$', '', subject)
        brigade = re.search(r'Brigade [„"][^"“]+["“]', opening)
        if brigade:
            subject = brigade[0]
        if (3 <= len(subject) <= 95 and len(subject.split()) <= 8 and ':' not in subject
                and any(len(token) > 1 for token in subject.split())
                and key(subject) not in GENERIC and key(subject) != 'technische sachaufnahme'
                and not re.fullmatch(r'(?:\w+ ){0,3}(?:Frauen|Frau|Mann|Männer|Kinder|Kind)', subject)
                and not activity and not publication.search(subject) and subject.count('"') % 2 == 0):
            yield 'Textanfang', subject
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
        yield 'Zeitung erwähnt', text[m.start():end]
    for m in TITLE.finditer(text):
        role = {'reihe': 'Reihe', 'serie': 'Serie', 'findbucheintrag:': 'Findbucheintrag'}.get(key(m[1]), 'Berichtstitel')
        if not UNCERTAIN.search(m[2]):
            yield role, m[2].rstrip('.')
    if not re.search(r'(?:Aufnahmedatum|Foto|Aufnahme)\s*:?\s*(?:ist |bleibt )?unbekannt', text, re.I):
        for m in DATE.finditer(text):
            yield 'Fotodatierung laut Text', m[2]
    if usable:
        yield from technical(re.split(r'\s+(?:mit|im Hintergrund|vor)\s+', opening, 1)[0], terms)


def _page(text):
    """Only try a fully cited issue and page. Printed and PDF numbering can differ."""
    m = PAGE.search(text)
    if not m or PAGE.search(text, m.end()):
        return None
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
    if (payload.get('page_key') == page_key and src.get('page') == page
            and src.get('path') == f'units/wf-sender/export/access/{stem}.pdf'):
        return dict(phrase=m[0], url=_url('workbench_compare', passage=target))


def panel(row):
    if (not row or unit_config.catalogue(row.get('unit')) != 'photo'
            or row.get('kind') != 'catalogue.objects' or not row.get('revision_hash')):
        return None
    text = (row['payload'].get('metadata') or {}).get('description')
    if not isinstance(text, str) or not text.strip():
        return None
    terms = vocabulary.terms()
    leads = []
    for role, phrase in candidates(text[:12000], terms):
        if role == 'Findbuch':
            # Attribute an existing opening once. A lone word in later prose
            # is too broad to justify an additional link.
            opening = next((item for item in leads if item['role'] == 'Textanfang' and item['phrase'] == phrase), None)
            if opening:
                leads.remove(opening)
            elif len(phrase.split()) < 2:
                continue
        if not phrase or any(key(phrase) == key(item['phrase']) and (
                role == item['role'] or role in {'Textanfang', 'ISS', 'Technikthesaurus'}) for item in leads):
            continue
        quoted = (role.startswith('Kennung') or role in ('Zeitung erwähnt', 'Berichtstitel', 'Fotobestellung')
                  or (role == 'Findbuch' and ' ' in phrase))
        query = f'"{phrase}"' if quoted else phrase
        leads.append(dict(role=role, phrase=phrase, url=_url('archive_research', q=query)))
        if len(leads) == 8:
            break
    return dict(leads=leads, page=_page(text[:12000]), text=text, revision=row['revision_hash'], source=row['key'])
