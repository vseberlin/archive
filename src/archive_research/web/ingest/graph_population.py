"""Private, streaming projection of current source fields. No search inputs.

project accepts one already access-checked row per field. key, revision, unit,
field, path, text and origin (copy family) are required alongside explicit
eligible/current/located flags. Caller verifies source bindings and supplies
only source metadata, including correction, page, box and year when available.
Offsets are half-open Unicode indices into the exact supplied field. Context
must be independently bound to that observation. No candidate grants traversal.
"""
import hashlib
import re
from functools import lru_cache
from pathlib import PurePosixPath
from unicodedata import normalize

# Finite discovery vocabulary from the prior extraction. These expressions
# describe source wording, never collection IDs or inferred employers. Codes
# stay strings throughout, including their leading zeros.
org=re.compile(r'(?<![\w-])(?:Werk für Fernsehelektronik|Werk für Fernmeldewesen|Kabelwerk Oberspree|Kabelwerk Oberschöneweide|Transformatorenwerk Oberschöneweide|Transformatorenwerk Karl Liebknecht|Oberspreewerk|Allgemeine Elektricitäts-Gesellschaft|AEG|Kombinat Mikroelektronik(?: Erfurt)?|Kombinat Robotron|Berliner Glühlampenwerk|Hochschule für Technik und Wirtschaft Berlin|Industriesalon Schöneweide|Akademie der Wissenschaften der DDR|Technische Universität Dresden|Humboldt-Universität zu Berlin|Gesellschaft für Deutsch-Sowjetische Freundschaft|Freie Deutsche Jugend|Freier Deutscher Gewerkschaftsbund)(?![\w-])')
department=re.compile(r'\b(?:Abt\.|Abteilung|Hauptabteilung|Bereich)\s+([A-ZÄÖÜ]{2,5}[ -]?\d{1,3}[a-zA-Z]?|[A-ZÄÖÜ][a-zäöüß]{9,})(?![\w/-])')
technical=re.compile(r'\b(?:[A-ZÄÖÜ][a-zäöüß-]*)?(?:röhre[n]?|Röhre[n]?|transistor\w*|diode\w*|thyristor\w*|bildschirm\w*|gleichrichter\w*|gerät\w*|schaltkreis\w*|Typ(?:en)?|Baureihe|Halbleiter\w*|Mikroprozessor\w*|LED|Oszillo\w*|Senderöhr\w*)\b',re.I)
families=re.compile(r'(?:E(?:CC|CF|CH|BF|BC|CL|F|L|C|ABC|AA|Z|M)|PC[CFHL]|PCL|PL|UL|UCH|UCL|VQ[A-Z]|SRS|SRL|BC|SF[AT]?|SC|AC|AD|AF|GD|OC|SMY|KT|BU|B[AD]|TDA|U|A|Z|DL|DS|KC|SM|B) ?\d{2,5}[a-zA-Z]?(?:[-./,]\d+[a-zA-Z]?)?(?: [A-Z])?')
role=re.compile(r'\b(?:[A-Za-zÄÖÜäöüß-]*(?:leiter|direktor|sekretär|meister|ingenieur|technologe|brigadier|fotograf|schlosser|mont(eu)?r|entwickler|redakteur|vorsitzende|mechaniker|prüfer|laborant)(?:in|s|n|r)?|Prof\.|Dr\.|Dipl\.-Ing\.)\s*$',re.I)
memorial=re.compile(r'(?:[Bb]rigade|[Kk]ollektiv|[Gg]ruppe|[Ss]chule|[Ww]erk|[Kk]ombinat|[Kk]lub|[Hh]aus|[Pp]reis|[Pp]ionierorganisation|[Uu]niversität|VEB)\s*[„"»]?\s*$')
BUILDING = re.compile(r'\b(?:Gebäude|Geb\.|Bau|Haus)\s+([0-9]{1,4}[a-zA-Z]?)(?![\w/.-]\w|\w)')
INITIAL = re.compile(r'(?<![\w-])[A-ZÄÖÜ]\.\s+[A-ZÄÖÜ][a-zäöüß-]{2,}(?![\w-])')
EXCLUDE = set('Berlin Kollegen Genossen Brigade Abteilung Bild Foto Werk Vorsitzender Kollektiv Jahre Straße Leiter'.split())


def norm(value):
    return ' '.join(normalize('NFC', value).lower().split())


@lru_cache(maxsize=4)
def names(given):
    return re.compile(r'(?<![\w-])(?:' + '|'.join(map(re.escape, given)) +
                      r')[ \t]+[A-ZÄÖÜ][a-zäöüß]{2,}(?:-[A-ZÄÖÜ][a-zäöüß]+)?(?![\w-])')


def valid(row):
    path = row.get('path')
    return (all(row.get(k) is True for k in ('eligible', 'current', 'located'))
            and all(isinstance(row.get(k), str) and row[k].strip()
                    for k in ('key', 'unit', 'origin', 'field', 'path', 'text'))
            and re.fullmatch('[a-f0-9]{64}', row.get('revision') or '')
            and not PurePosixPath(path).is_absolute() and '..' not in path.split('/')
            and '\\' not in path and str(PurePosixPath(path)) == path
            and not row.get('held') and not row.get('rejected'))


def project(row, *, given, group_terms, code_leads):
    if not valid(row):
        return
    s = row['text']
    proof = {k: v for k, v in row.items() if k != 'text'}
    proof.update(box=list(row['box']) if isinstance(row.get('box'), (list, tuple)) else row.get('box'),
                 text_hash=hashlib.sha256(s.encode()).hexdigest(),
                 context=sorted(set(map(norm, row.get('context') or ()))),
                 traversable=False)

    def emit(kind, span, role_name, reason='candidate', match=None):
        a, b = span
        if not 0 <= a < b <= len(s):
            raise ValueError('invalid extractor span')
        return dict(proof, type=kind, label=s[a:b], start=a, end=b,
                    excerpt=s[max(0, a-60):b+60], role=role_name,
                    reason=reason, match=norm(match or s[a:b]))

    if row['field']=='directory_row':
        # These are typed printed fields. No name matching over joined fields.
        fields = row['directory']
        order = ('dept','unit','kst','building','floor','person')
        if s != '\n'.join(fields[k] for k in order):
            raise ValueError('Directory text changed')
        start=0
        for key in order:
            value=fields[key]
            if key=='dept' and len(value.strip())>=4:
                yield emit('Abteilung',(start,start+len(value)),'Organisationseinheit')
            if key=='person' and value.strip():
                complete=bool(given and names(tuple(sorted(given))).fullmatch(value))
                yield emit('Person',(start,start+len(value)),'Verzeichniseintrag',
                           'candidate' if complete else 'incomplete_name')
            start+=len(value)+1
        return

    groups = list(group_terms(s))
    for span, label in groups:
        a, b = span
        if b-a <= 140 and (len(label.split()) >= 3 or re.search('[„"»]', s[a:b])):
            yield emit('Brigade', span, 'Gruppenname', match=label)
    if given:
        for pattern in (names(tuple(sorted(given))), INITIAL):
            for m in pattern.finditer(s):
                a, b = m.span()
                prefix = s[max(0, a-55):a]
                if any(c <= a < d for (c,d), _ in groups) or memorial.search(prefix):
                    continue
                if m[0].split()[-1] in EXCLUDE:
                    continue
                cue = role.search(prefix)
                yield emit('Person', (a,b), cue[0].strip() if cue else 'Erwähnung',
                           'initial' if '.' in m[0] else 'candidate')
    for m in org.finditer(s):
        yield emit('Organisation', m.span(), 'Erwähnung',
                   'abbreviation' if m[0]=='AEG' else 'candidate')
    for m in department.finditer(s):
        yield emit('Abteilung', m.span(1), 'Organisationseinheit')
    for m in BUILDING.finditer(s):
        yield emit('Gebäude', m.span(1), 'Gebäudeangabe', 'site_unbound')
    for m in code_leads(s):
        a, b = m.span()
        if families.fullmatch(m[0]) and technical.search(s, max(0,a-85), b+85):
            partial = re.match(r'[-./]\w| [a-zA-Z]\d| [A-Z]\b', s[b:])
            yield emit('Typenbezeichnung', (a,b), 'Gerätetyp',
                       'partial_variant' if partial else 'candidate', m[0].replace(' ',''))


def recheck(m, row):
    """Revalidate a projected mention against a freshly bound, current field."""
    if not valid(row):
        return False
    s = row['text']
    a, b = m.get('start'), m.get('end')
    return (type(a) is int and type(b) is int and 0 <= a < b <= len(s)
            and m.get('label') == s[a:b]
            and m.get('excerpt') == s[max(0,a-60):b+60]
            and m.get('text_hash') == hashlib.sha256(s.encode()).hexdigest()
            and m.get('box') == (list(row['box']) if isinstance(row.get('box'), (list, tuple)) else row.get('box'))
            and all(m.get(k) == row.get(k) for k in
                    ('key','revision','correction','field','unit','path','origin','page',
                     'owner','uid','source_sha','year','locator','citation','authored_id','directory','scan_checked','page_key','frame'))
            and m.get('context') == sorted(set(map(norm, row.get('context') or ()))))


def screen(a, b, *, group_size, collision=False, copied=False, verified=False):
    """group_size counts carriers before truncation. Caller checks copy registry and aliases."""
    # Large groups stay closed to automatic proposals. An exact reviewed
    # pair still needs every other check before the search neighbour limit.
    if collision or group_size < 2 or (group_size > 40 and verified is not True):
        return 'collision' if collision else 'group_size'
    if copied or any(a.get(k) and a[k] == b.get(k) for k in
                     ('key','origin','owner','uid','path','source_sha','text_hash','excerpt')):
        return 'copy_or_same_source'
    if (a['type'],a['match']) != (b['type'],b['match']):
        return 'different_labels'
    for m in (a,b):
        if m['reason'] != 'candidate':
            return m['reason']
    if a.get('authored_id') != b.get('authored_id'):
        return 'authority_conflict'
    kind = a['type']
    employers = [{x for x in m['context'] if x.startswith('employer=') and x[9:].strip()}
                 for m in (a,b)]
    if any(len(values) > 1 for values in employers) or (all(employers) and employers[0] != employers[1]):
        return 'employer_conflict'
    if kind == 'Brigade' and a['unit'] != b['unit'] and not all(employers):
        return 'employer_missing'
    if kind in ('Person','Brigade','Abteilung'):
        if not all(type(m.get('year')) is int and 1000 <= m['year'] <= 9999 for m in (a,b)):
            return 'undated'
        if abs(a['year']-b['year']) > {'Person':32,'Brigade':15,'Abteilung':10}[kind]:
            return 'date_gap'
    if kind in ('Person','Abteilung'):
        shared = False
        for prefix in ('dept=', 'unit=', 'kst='):
            if kind == 'Abteilung' and prefix == 'dept=':
                continue
            left, right = [{x for x in m['context'] if x.startswith(prefix) and x != prefix}
                           for m in (a,b)]
            if left and right:
                if left != right or len(left) > 1:
                    return 'department_change'
                shared = True
        if not shared:
            return 'context_missing'
        if norm(a['role']) != norm(b['role']):
            return 'role_change'
    return 'candidate'


def structure(child, parent, relation):
    """Require caller-verified parent binding and revision on the child."""
    if relation not in ('contains_passage','has_representation','contains_page','has_crop','has_caption','confirmed_reproduction'):
        return None
    if not valid(child) or not valid(parent) or child['key'] == parent['key']:
        return None
    if (child.get('parent'),child.get('parent_revision'),child.get('relation')) != (
            parent['key'],parent['revision'],relation):
        return None
    def proof(row):
        return dict({k:v for k,v in row.items() if k != 'text'},
                    text_hash=hashlib.sha256(row['text'].encode()).hexdigest())
    return dict(source=proof(parent), target=proof(child), relation=relation)
