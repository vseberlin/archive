"""Shared question retrieval, bounded evidence checks, retries and follow-ups."""
from collections import Counter
from itertools import combinations
import json
import re

from archive_research.vocabulary import key as normalized
from ..search import archive_search, text_evidence
from ..history import caption_review
from . import description_leads, directory_evidence, evidence_search, wf_directory


# A group explicitly named in the question is an identity constraint. Preserve
# the ordinal in names such as "Brigade 8. März" and "Kollektiv IX. Parteitag".
GROUP_NAME = re.compile(
    r'\b(Patenbrigade|Brigade|Gruppe|Kollektiv)(?:\s+der\s+sozialistischen\s+Arbeit)?\s+[„"»]?'
    r'(?:(\d{1,2}|[IVXLCDM]+)\.?\s+)?([A-ZÄÖÜ][a-zäöüß-]+)'
    r'(?(2)|(?:\s+([A-ZÄÖÜ][a-zäöüß-]+))?)\b')
POSTFIX_GROUP = re.compile(r'\b([A-ZÄÖÜ][a-zäöüß]+)-([A-ZÄÖÜ][a-zäöüß]+)-(Gruppe|Brigade|Kollektiv)\b')
ORDINAL_DOT = re.compile(r'\b(?:\d{1,2}|[IVXLCDM]+)\.(?=\s+[A-ZÄÖÜ])')
NUMBER_DOT = re.compile(r'\bNr\.(?=[ \t]+\d)', re.I)
YEAR = r'(?:1[89]|20)\d\d'
STATED_YEAR = re.compile(rf'(?<!\w){YEAR}(?!\w|[.,]\d)')
# A period inside "15. Mai 1961" or "Okt. 1961" does not end a sentence.
DATE_DOT = re.compile(rf'\b(?:\d{{1,2}}\.(?=\s?(?:Jan|Feb|März|Apr|Mai|Jun|Jul|Aug|Sep|Okt|Nov|Dez|\d{{1,2}}\.\s?\d))|'
                      rf'(?:Jan|Febr?|Apr|Aug|Sept?|Okt|Nov|Dez|(?<=\d\.\s)\d{{1,2}})\.(?=\s?{YEAR}))')
# Best first. Only pages dated as asked may start a follow-up search.
YEAR_ORDER = ('text', 'issue', 'undated', 'other')
AS_ASKED = YEAR_ORDER[:2]
BOUNDARY = re.compile(r'[.!?][“”»"’«)]*(?:\s+|$)|[;\n]')
STOP = frozenset('der die das den dem des ein eine einer eines einem einen und oder '
                 'mit auf aus für von vom im in ist sind war waren zu zum zur bei '
                 'wie was wer welche welcher welches über foto bild werk archiv '
                 'zeitung aufnahme dokument information durch zwischen unter sowie '
                 'werden wird seiner seinem seinen ihrem ihren auch sich'.split())


def _pattern(phrase):
    phrase = phrase.strip('"')
    if group := GROUP_NAME.fullmatch(phrase):
        label, ordinal, first, last = group.groups()
        name = re.escape(first)
        if ordinal:
            name = re.escape(ordinal) + r'\.?\s+' + name
        elif last:
            name += r'[\s-]+' + re.escape(last)
        prefix = r'Kollektiv(?:e?s)?' if label == 'Kollektiv' else re.escape(label)
        prefix += r'(?:\s+der\s+sozialistischen\s+Arbeit)?\s+[„"»]?'
        return re.compile(r'(?<!\w)(?:' + prefix + name + '|' + name + '-' + re.escape(label) + r')(?!\w)', re.I)
    if code := text_evidence.code_parts(phrase):
        prefix, *parts = code
        if not prefix:
            return re.compile(text_evidence.code_pattern(parts), re.I)
    if description_leads.CODE.fullmatch(phrase):
        return re.compile(r'(?<![\w-])' + re.escape(phrase) + r'(?!\w|[-./,]\d)', re.I)
    return re.compile(r'(?<!\w)' + r'\s+'.join(map(re.escape, phrase.split())) + r'(?!\w)', re.I)


def _phrase_key(phrase):
    return normalized(phrase.replace(' ', '') if text_evidence.full_code(phrase) else phrase)


def _full_names(text, names):
    spans = [(m['span'], m['name']) for m in wf_directory.mention_spans(text, names)
             if len(wf_directory.tokens(m['name'])) == 2 and not wf_directory.initial(m['name'])]
    # Preserve paired full names in explicit question patterns, including
    # uncommon given names absent from the telephone directory.
    pair = r'([A-ZÄÖÜ][a-zäöüß-]+ [A-ZÄÖÜ][a-zäöüß-]+)'
    joined = re.fullmatch(pair + r' (?:im Kollektiv mit|und|mit) ' + pair, text)
    if joined:
        return [(joined.span(i), joined[i]) for i in (1, 2)]
    # Keep a complete name indivisible even if absent from the directory.
    for match in re.finditer(r'\b([A-ZÄÖÜ][a-zäöüß-]+) ([A-ZÄÖÜ][a-zäöüß-]+)\b', text):
        if match[1] in wf_directory.GIVEN and not any(a <= match.start() < b for (a, b), _ in spans):
            spans.append((match.span(), match[0]))
    return spans


def _group_terms(query):
    for match in GROUP_NAME.finditer(query):
        label, ordinal, first, last = match.groups()
        yield match.span(), ' '.join(filter(None, (label, ordinal and ordinal + '.', first, last)))
    for match in POSTFIX_GROUP.finditer(query):
        yield match.span(), f'{match[3]} {match[1]} {match[2]}'


_NUMBER = r'(\d{1,12}(?:/\d{1,3})?[a-z]?)'
_ASKED = {kind: directory_evidence.labelled(kind, _NUMBER) for kind in directory_evidence.LABELS}
_CLUE = re.compile(rf'(Kostenstelle|Gebäude) {_NUMBER}(?: ({YEAR}))?', re.I)
# Anything else after a label, such as a range, is kept as written.
_OTHER_NUMBER = re.compile(r'\b(?:Kostenstellen?|KSt\.?|Gebäudes?|Geb\.)\s*(?:Nr\.?\s*)?\d[^\s,;?!()]*', re.I)


def _numbered(term):
    """Read back the constraint written by _numbered_terms."""
    if match := _CLUE.fullmatch(term):
        kind = 'kst' if match[1][0] in 'Kk' else 'building'
        return kind, match[2], match[3] and int(match[3])


def _numbered_terms(query):
    """Return each labelled number with the question's year, and the other text."""
    text = re.sub(rf'(?<=\d)[,/](?={YEAR}(?!\d))', ' ', query)
    terms = []
    for kind, pattern in _ASKED.items():
        terms.extend((m.start(), ('Kostenstelle ' if kind == 'kst' else 'Gebäude ') + (m[1] or m[2]))
                     for m in pattern.finditer(text))
        text = pattern.sub(lambda m: ' ' * len(m[0]), text)
    others = [(m.start(), m[0].rstrip('.')) for m in _OTHER_NUMBER.finditer(text)]
    text = _OTHER_NUMBER.sub(lambda m: ' ' * len(m[0]), text)
    if terms:
        years = re.findall(rf'(?<!\w){YEAR}(?!\w)', text)
        # Several years form no single constraint. The number still applies.
        if len(years) == 1:
            terms = [(start, f'{term} {years[0]}') for start, term in terms]
    return [term for _, term in sorted(terms + others)], text


def _strong_pattern(term):
    clue = _numbered(term)
    return directory_evidence.labelled(*clue[:2]) if clue else _pattern(term)


def _year_basis(passage, identifiers, year, row):
    """Say where the asked year comes from. This labels and orders, it does not prove a date.

    A four-digit quantity can pass as a year here. The reader sees the passage.
    An issue year dates the mention, not the activity. Metadata years are ignored.
    """
    for pattern in identifiers:
        passage = pattern.sub(' ', passage)
    years = {int(y) for y in STATED_YEAR.findall(passage)}
    if years:
        return 'text' if year in years else 'other'
    if row and row['kind'] == 'passage' and archive_search.catalogue(row['unit']) == 'issue':
        page = row['payload'].get('page_key')
        if isinstance(page, str) and re.fullmatch(r'WFS-\d{4}-\d+-p\d+', page):
            return 'issue' if wf_directory.year_of(page) == year else 'other'
    return 'undated'


def question_terms(query, names):
    """Keep names/codes whole and choose meaningful independent word anchors."""
    numbered, rest = _numbered_terms(query)
    if not numbered:
        return _literal_terms(query, names)
    if directory_evidence.question(query) or not rest.strip(' ,?!.()'):
        return numbered, []
    strong, words = _literal_terms(rest.strip(), names)
    return list(dict.fromkeys([*numbered, *strong])), [w for w in words if w.casefold() not in ('jahr', 'jahre')]


def _literal_terms(query, names):
    if text_evidence.code_parts(query) and text_evidence.full_code(query):
        return [query], []
    if wf_directory.name_query(query) and len(wf_directory.tokens(query)) == 2:
        return [query], []
    spans = [(m.span(), m[0]) for m in description_leads.CODE.finditer(query)]
    spans.extend((m.span(), m[0]) for m in re.finditer(r'(?<!\w)[A-Z] ?\d{1,2}(?!\w)', query)
                 if not any(start <= m.start() < end for (start, end), _ in spans))
    groups = list(_group_terms(query))
    spans.extend(groups)
    spans.extend((span, name) for span, name in _full_names(query, names)
                 if not any(start <= span[0] < end for (start, end), _ in groups))
    strong = list(dict.fromkeys(value for _, value in sorted(spans)))
    words = [m[0] for m in re.finditer(r'[^\W_]+(?:-[^\W_]+)*', query)
             if len(m[0]) >= 3 and not m[0].isdecimal() and m[0].casefold() not in STOP
             and not any(a <= m.start() < b for (a, b), _ in spans)]
    return strong, list(dict.fromkeys(words))


def fallbacks(query, strong, words):
    """Spend at most two retries. The longest word can be missing in OCR."""
    if len(query.split()) <= 2 and not any(map(_numbered, strong)):
        return []
    if strong:
        alternatives = []
        for term in strong:
            if clue := _numbered(term):
                kind, number, _ = clue
                label, short = ('Kostenstelle', 'KSt.') if kind == 'kst' else ('Gebäude', 'Geb.')
                # The index keeps "KSt.682" and "Nr.682" as single words. The year
                # can come from the issue page, so only screening requires it.
                alternatives.append(f'{label} {number} OR {short} {number} OR {short}{number} OR {label} Nr.{number}')
            else:
                alternatives.append(f'"{term}"')
    elif words:
        # Try the original pair first. The last query also tests other pairs
        # of distinctive terms in one indexed OR, with the same scope check.
        ranked = sorted(words, key=len, reverse=True)
        first = ' '.join(ranked[:2])
        clauses = [ranked[0]]
        # A long noun can survive an OCR break in the other anchor. Short
        # terms need a second word even at the index, before passage checks.
        clauses.extend(word for word in ranked[1:3] if word[0].isupper() and len(word) >= 10)
        others = [word for word in ranked[1:] if len(word) >= 4 and word not in clauses]
        clauses.extend(f'{a} {b}' for a, b in combinations(others[:4], 2)
                       if len(a) >= 6 and (a[0].isupper() or b[0].isupper()))
        alternatives = [first, ' OR '.join(clauses)]
    else:
        return []
    return [term for term in dict.fromkeys(alternatives) if term != query][:2]


def _word_pattern(word):
    if word.replace('-', '').isalpha() and len(word) >= 7:
        # Verify split OCR words in situ so citation offsets stay in the
        # original string. Do not apply fuzzy matching to names or codes.
        letters = word.replace('-', '')
        join = r'(?:[-¬\u00ad][ \t]*)?'
        literal = join.join(map(re.escape, letters))
        suffix = r'[^\W\d_]*' if len(word) >= 8 else r'(?:e[nrms]?|s)?'
        forms = [literal + suffix]
        stem = re.sub(r'e[nrms]?$', '', letters, flags=re.I)
        if len(stem) >= 6 and stem != letters:
            forms.append(join.join(map(re.escape, stem)) + r'(?:e[nrms]?)?')
        return re.compile(r'(?<!\w)(?:' + '|'.join(forms) + r')(?!\w)', re.I)
    return _pattern(word)


def anchored(text, match, anchor, *, boundaries=None):
    """An independent literal clue must occur near the lead, outside its span."""
    start, end = match.span()
    left = max(0, start - 140)
    right = end + 140
    if boundaries is None:
        boundaries = NUMBER_DOT.sub('Nr ', text)
    for clue in _pattern(anchor).finditer(text, left, min(len(text), right + 1)):
        if clue.end() > right:
            continue
        if clue.end() <= start:
            gap = boundaries[clue.end():start]
        elif end <= clue.start():
            gap = boundaries[end:clue.start()]
        else:
            continue
        if not re.search(r'[.!?]\s', gap):
            return True
    return False


def scopes(text, strong, words, lead=None, *, row=None):
    """Require independent question evidence in the same bounded context.

    Complete names/codes are indivisible. A secondary search needs matching
    question anchors independent of the shared lead. A direct search can use
    a distinctive code/name alone or two meaningful words in one passage.
    """
    patterns = [_strong_pattern(term) for term in strong]
    clues = [(pattern, clue[2]) for pattern, term in zip(patterns, strong) if (clue := _numbered(term))]
    word_patterns = [_word_pattern(word) for word in words]
    # Mask punctuation only in the boundary map. All spans address the original.
    boundaries = NUMBER_DOT.sub('Nr ', text)
    if clues:
        boundaries = DATE_DOT.sub(lambda m: m[0][:-1] + ' ', boundaries)
        for pattern, _ in clues:
            for found in pattern.finditer(text):
                start, end = found.span()
                boundaries = boundaries[:start] + re.sub(r'[.\n]', ' ', found[0]) + boundaries[end:]
    named_group = any(GROUP_NAME.fullmatch(term) for term in strong)
    if named_group:
        boundaries = ORDINAL_DOT.sub(lambda m: m[0][:-1] + ' ', boundaries)
    anchors = [_pattern(lead)] if lead else patterns or word_patterns
    for pattern in anchors:
        for match in pattern.finditer(text):
            left = max(0, match.start() - 140)
            right = min(len(text), match.end() + 140)
            start = left
            for boundary in BOUNDARY.finditer(boundaries[left:match.start()]):
                start = left + boundary.end()
            end_boundary = BOUNDARY.search(boundaries[match.end():right])
            end = match.end() + end_boundary.start() if end_boundary else right
            if end_boundary and end_boundary[0].startswith('?'):
                end += 1  # Retain uncertainty for lead screening.
            passage = text[start:end]
            matched_words = {word: found.span() for word, regex in zip(words, word_patterns)
                             if (found := regex.search(passage))}
            if patterns and not all(regex.search(passage) for regex in patterns):
                continue
            if clues:
                # Direct results are labelled and ordered by year. A follow-up
                # has no such label, so it must be dated as asked.
                outside = _pattern(lead).sub(' ', passage) if lead else passage
                identifiers = [identifier for identifier, _ in clues]
                if not all(identifier.search(outside) for identifier in identifiers):
                    continue
                if lead and any(year and _year_basis(outside, identifiers, year, row) not in AS_ASKED
                                for _, year in clues):
                    continue
            if not strong and len(set(matched_words.values())) < min(2, len(words)):
                continue
            if (lead and len(strong) == 1 and not clues and not named_group
                    and not anchored(text, match, strong[0], boundaries=boundaries)):
                continue
            if lead and named_group and strong != [lead]:
                # A person or a code cannot supply the group identity. For
                # group-only context the explicit group is itself the lead.
                outside = text[start:match.start()] + ' ' + text[match.end():end]
                if not all(regex.search(outside) for regex in patterns):
                    continue
            elif lead and words and not any(_phrase_key(word) != _phrase_key(lead) for word in matched_words):
                continue
            yield (start, end), match.span()


DIRECT_LIMIT = 10
DIRECT_LOOKUPS = 3
ADDITIONAL_LIMIT = 3
PARENT_LIMIT = 3
LOOKUPS_PER_HOP = 6
CANDIDATES_PER_LOOKUP = 40
HOPS = 2
FULL_TIMEOUT_SQL = "SET LOCAL statement_timeout = '90s'"

# A printed named group is a useful search phrase, not a personnel assertion.
GROUP = re.compile(r'\b(?:(?:Gruppe|Brigade|Kollektiv(?:e?s)?)\s+[„"»]?'
                   r'[A-ZÄÖÜ][a-zäöüß-]+\s+[A-ZÄÖÜ][a-zäöüß-]+|'
                   r'[A-ZÄÖÜ][a-zäöüß]+-[A-ZÄÖÜ][a-zäöüß]+-(?:Gruppe|Brigade|Kollektiv))\b')


def _evidence(row, identity, scope, match, *, year=None):
    text = row['text']
    start, end = text_evidence.excerpt_span(text, scope)
    return dict(key=row['key'], unit=row['unit'], kind=row['kind'], score=row.get('score'),
                revision=row['revision_hash'], correction=row.get('correction', ''),
                source=json.loads(json.dumps(identity)), span=[start, end], scope_span=list(scope),
                text=text[start:end], match_span=list(match), match=text[slice(*match)],
                **({'citation':row['graph_citation']} if 'graph_citation' in row else {}),
                **({'year': year} if year else {}))


def _scope_text(evidence):
    # Display context can include a different caption or unrelated speaker.
    start, end = evidence['scope_span']
    offset = evidence['span'][0]
    return evidence['text'][start-offset:end-offset]


def _shared_context(text, lead, strong, words):
    """Return original question terms supported independently of the lead."""
    outside = _pattern(lead).sub(lambda match: ' ' * len(match[0]), text)
    if strong:
        # A complete identifier, group or name can establish identity.
        return set(strong) if all(_strong_pattern(term).search(outside) for term in strong) else set()
    # Distinct spellings that match a single inflected word count only once.
    matches = {}
    for word in words:
        match = _word_pattern(word).search(outside)
        # An event noun can be the head of a German compound. This is
        # corroboration only, after the normal passage check on each side.
        if not match and len(word) >= 8 and word.isalpha() and word.casefold().endswith('ung'):
            match = re.search(r'\b[^\W\d_]{3,}' + re.escape(word) + r'\b', outside, re.I)
        if match:
            matches.setdefault(match.span(), word)
    return set(matches.values())


def _supported(terms, strong, words):
    if strong:
        return bool(terms)
    # Preserve explicit organization acronyms even when two generic words
    # would otherwise pass, e.g. a new leadership in a different organization.
    return len(terms) >= min(2, len(words)) and all(w in terms for w in words if w.isupper() and len(w) <= 5)


def _eligible_code(match):
    return ((not description_leads.NOISE_CODE.match(match[0]) or description_leads.REPORT_CODE.fullmatch(match[0]))
            and not description_leads.CODE_CONTEXT.search(match.string[max(0,match.start()-45):match.start()])
            and not description_leads.UNCERTAIN.search(match.string[max(0,match.start()-24):match.start()]))


def code_leads(text):
    for match in description_leads.CODE.finditer(text):
        if _eligible_code(match):
            yield match


def followup_query(anchor, expression):
    """Preserve the original anchor in each alternative of a focused lookup."""
    return ' OR '.join(f'"{anchor}" {term}' for term in expression.split(' OR '))


def _leads(evidence, names):
    """Use shared code parsing and every name mention, including third mentions."""
    text = _scope_text(evidence)
    if description_leads.UNCERTAIN.search(text):
        return
    for match in GROUP.finditer(text):
        phrase = match[0].replace('„', '').replace('"', '').replace('»', '')
        phrase = re.sub(r'^Kollektiv(?:e?s)\b', 'Kollektiv', phrase)
        if postfix := re.fullmatch(r'([\w]+)-([\w]+)-(Gruppe|Brigade|Kollektiv)', phrase):
            phrase = f'{postfix[3]} {postfix[1]} {postfix[2]}'
        yield ('named_group', phrase, match.span())
    for match in code_leads(text):
        yield ('code', match[0], match.span())
    # Use the same full-name recognizer as the question, even for people
    # missing from the telephone directory. Do not follow credits or eponyms.
    body = wf_directory.CREDIT.sub(lambda m: ' ' * len(m[0]), text)
    groups = [span for span, _ in _group_terms(body)]
    for span, name in _full_names(body, names):
        if (len(wf_directory.surname(name)) >= 3 and wf_directory.surname(name) not in wf_directory.NON_NAMES
                and not any(start <= span[0] < end for start, end in groups)):
            yield ('person', name, span)
    # Reuse explicit description labels for other supported contextual leads.
    for clue in description_leads._field_clues(text):
        phrase = clue['phrase']
        if clue['asserted'] and len(phrase) >= 3 and not wf_directory.initial(phrase):
            if match := _pattern(phrase).search(text):
                yield ('label', phrase, match.span())


def _dated_witness(passage, lead, directory):
    # Mask all lead occurrences without moving offsets. A cost centre printed
    # as a four-digit number must never double as its own publication year.
    text = _pattern(lead).sub(lambda m: ' ' * len(m[0]), passage)
    label = _pattern(directory['label'])
    matches = list(label.finditer(text))
    if not matches or any(re.match(r'[-./–]\w|,\d', text[m.end():]) for m in matches):
        return False
    if directory.get('field') == 'unit' and any(re.match(r'\s+\d{1,3}\b', text[m.end():]) for m in matches):
        return False
    text = label.sub(' ', text)
    # A range (including an abbreviated end year) is not an exact edition.
    if re.search(r'\b(?:18|19|20)\d{2}\s*(?:[-–—/]|bis\b)\s*\d', text, re.I):
        return False
    if re.search(r'\b(?:Kostenstelle|Kst\.?|Durchwahl|Gebäude|Bau|Telefon|Tel\.?)\s*:?\s*\d{4}\b',
                 text, re.I):
        return False
    years = re.findall(r'(?<![\w/–—-])(?:18|19|20)\d{2}(?!\w)', text)
    return set(years) == {str(directory['year'])}


def run_topic(topic, *, search=None, resolve=None, exclude=None, names=None,
              identity=None, replay=None, alternatives_only=False, hops=HOPS, on_direct_batch=None,
              supplements=(), blocked=None, on_evidence=None, graph_accept=None, on_followup_batch=None,
              graph_path=None, observe_graph=None):
    """Run one sanitized question and optionally verify an earlier complete trace.

    ``search`` implements text_hits(query, limit=..., exclude=...). ``resolve``
    returns the current row, including any corrected text, or None if unusable.
    ``exclude`` is the caller's frozen copy/seed/dismissal policy on current rows.
    ``identity`` returns a hashable independent-source identifier. The default
    uses current page/photo equivalence; the frozen caller may extend it across
    collections. ``names`` is the validated directory surname mapping.
    Optional, pre-screened lead providers run in order after ordinary recursion.
    Each receives one cited parent and returns literal leads scoped to that
    parent. A graph lead also pins the permitted target occurrence. Providers
    cannot supply search results or extend the per-hop or source limits.
    A provider marked ``linked`` is the exception. It follows individually
    approved links and fetches exactly their pinned targets, which need not
    repeat the question. It runs last, within the same limits.
    A provider may expose dated, source-bound directory starts for explicit
    queries. These are lookup parents only and never enter direct results.
    """
    if not 0 <= hops <= HOPS:
        raise ValueError('Invalid question depth')
    if set(topic) != {'id', 'query', 'kind', 'seeds'}:
        raise ValueError('Expected sanitized question with id, query, kind and seeds')
    if not isinstance(topic['query'], str) or not topic['query'].strip():
        raise ValueError('Empty question')
    if not isinstance(topic['seeds'], list) or not all(isinstance(s, str) for s in topic['seeds']):
        raise ValueError('Expected seed record keys')
    topic = dict(topic, seeds=list(topic['seeds']))
    query = topic['query']
    search = search or archive_search.text_hits
    resolve = resolve or (lambda row: row)
    exclude = exclude or (lambda row: False)
    identity = identity or evidence_search.leaf
    names = names or {}
    seeds = set(topic['seeds'])
    strong, words = question_terms(query, names)
    clues = [(_strong_pattern(term), clue[2]) for term in strong if (clue := _numbered(term))]
    identifiers = [pattern for pattern, _ in clues]
    asked_year = next((year for _, year in clues if year), None)
    question_people = {_phrase_key(name) for _, name in _full_names(query, names)}
    if not strong and not words:
        words = [query]
    seen = set()
    trace = []

    def collect(expression, anchor, lead=None, *, parents=(), hop=0, limit=PARENT_LIMIT, lookup=None,
                linked=None, dated=None):
        # Count each distinct indexed candidate once, before the result limit.
        # The second pass below can see cleaned OCR or a substituted excerpt.
        decisions = {}

        def candidate(raw):
            # Directory candidates stay out of G0. Only an exact, current,
            # checked graph occurrence can admit the source-bound reading.
            row = (dict(raw) if lookup and not lookup.parent and raw['kind'] == 'extract.directory_candidate'
                   else resolve(dict(raw)))
            if not row or not row.get('revision_hash') or not row.get('text'):
                return 'unavailable'
            payload = row['payload']
            if seeds.intersection((row['key'], payload.get('object_key'), payload.get('page_key'),
                                   payload.get('region_key'), payload.get('prior_record'))):
                return 'excluded'
            if graph_path and graph_path.is_mixed(row):
                # Only a verified target may introduce a mixed follow-up.
                if not hop or row['key'] not in graph_path.mixed_targets:
                    return 'excluded'
            else:
                row = evidence_search.located(row)
            if not row:
                return 'unavailable'
            leaf = identity(row)
            if lookup:
                leaf = lookup.identity(row, leaf)
            if leaf in seen:
                return 'already_seen'
            if leaf in seeds or exclude(row):
                return 'excluded'
            if lookup:
                evidence = lookup.bind(row, leaf)
                return (leaf, evidence, row, 0) if evidence else 'outside_question'
            if dated:
                # Take the best dated of several mentions in the same source.
                bases = [(YEAR_ORDER.index(_year_basis(row['text'][slice(*bind[0])], identifiers, asked_year, row)), bind)
                         for bind in scopes(row['text'], strong, words)]
                if not bases:
                    return 'outside_question'
                order, bind = min(bases)
                basis = YEAR_ORDER[order]
                if basis not in dated:
                    return 'other_date'
                return leaf, _evidence(row, leaf, *bind, year=dict(asked=asked_year, basis=basis)), row, 0
            # One ranked lookup can have several independent parent witnesses.
            # Keep each parent's anchors and passage checks together. Reserve
            # the source only after finding a complete qualifying witness.
            for index, parent in enumerate(parents or (None,)):
                current_anchor = parent['anchor'] if parent else anchor
                current_lead = parent['binding']['phrase'] if parent else lead
                context = parent['context'] if parent else None
                anchor_strong, anchor_words = ((strong, words) if current_anchor == query
                                               else ([current_anchor], []))
                if linked:
                    # The exact target occurrence and every link are checked below.
                    anchor_strong, anchor_words = [], []
                directory = parent['path'][0].get('directory') if parent else None
                if directory:
                    # An exact typed start requires both its identifier and its
                    # year on every independent witness, including hop two.
                    anchor_strong, anchor_words = [directory['label'], str(directory['year'])], []
                    source = archive_search.source_of(row)
                    if (row['key'] in (directory['pdf'], parent['path'][0]['key'])
                            or (source.get('sha256') or '').removeprefix('sha256:') == directory['sha256']
                            or row.get('path') == directory['path']):
                        continue
                for bind in scopes(row['text'], anchor_strong, anchor_words, current_lead, row=row):
                    if directory:
                        passage = row['text'][slice(*bind[0])]
                        if not _dated_witness(passage, current_lead, directory):
                            continue
                    if parent and graph_accept and (directory or parent['binding'].get('target')
                            or any(link.get('target') for link in parent['links'])):
                        if not graph_accept(row, parent['path']):
                            continue
                    target = parent['binding'].get('target') if parent else None
                    if target and (row['key'] != target['key'] or row['revision_hash'] != target['revision']
                                   or (row.get('correction') or '') != target['correction']
                                   or list(bind[1]) != target['span']
                                   or row['text'][slice(*bind[1])] != target['quote']):
                        continue
                    if context is not None:
                        passage = row['text'][slice(*bind[0])]
                        shared = context & _shared_context(passage, current_lead, strong, words)
                        if not _supported(shared, strong, words):
                            continue
                    # The eponym of an explicitly named group is not a mention of
                    # a member. Skip competing personnel-only contexts and check
                    # later occurrences before rejecting the entire document.
                    if current_anchor != query and question_people:
                        passage = row['text'][slice(*bind[0])]
                        people = {_phrase_key(name) for _, name in _full_names(
                            _pattern(current_anchor).sub(' ', passage), names)}
                        if people and not question_people.intersection(people):
                            continue
                    if parent and graph_path and (target or any(link.get('target') for link in parent['links'])):
                        if not graph_path.check(parent, row):
                            continue
                    return leaf, _evidence(row, leaf, *bind), row, index
            return 'outside_question'

        # Apply eligibility and independent-source deduplication before the
        # search cutoff. Recheck the returned row (e.g. cleaned OCR) below.
        offered = {}

        def skipped(row):
            found = candidate(row)
            key = row['key']
            if isinstance(found, str):
                decisions[key] = found
                return True
            leaf, evidence, _, _ = found
            duplicate = not evidence_search.reserve(offered, leaf, evidence['key'])
            decisions[key] = 'duplicate' if duplicate else 'eligible'
            return duplicate

        if graph_path:
            graph_path.mixed_targets = {p['binding']['target']['key'] for p in parents
                                        if p['binding'].get('target', {}).get('link')}
        retrieve = search
        if lookup:
            retrieve = observe_graph(lookup.search) if observe_graph else lookup.search
        elif linked:
            retrieve = linked.search(parents)
            retrieve = observe_graph(retrieve) if observe_graph else retrieve
        rows = retrieve(expression, limit=CANDIDATES_PER_LOOKUP, exclude=skipped)
        accepted, witnesses, display = [], [], []
        screened = (candidate(raw) for raw in rows[:CANDIDATES_PER_LOOKUP])
        if dated:
            screened = sorted((found for found in screened if not isinstance(found, str)),
                              key=lambda found: YEAR_ORDER.index(found[1]['year']['basis']))
        for found in screened:
            if not isinstance(found, str) and found[0] not in seen:
                leaf, evidence, resolved, index = found
                # A checked route may still reach a page listed without the asked year.
                if as_asked(evidence):
                    seen.add(leaf)
                if on_evidence is not None:
                    on_evidence(resolved, evidence)
                accepted.append(evidence)
                witnesses.append(index)
                if on_direct_batch and not hop:
                    display.append((resolved, evidence))
                if len(accepted) == limit:
                    break
        if display:
            on_direct_batch(display)
        step = dict(hop=hop, question=query, query=expression, anchor=anchor,
                    lead=lead, parent=parents[0]['path'] if parents else [],
                    examined=len(decisions), screening=dict(Counter(decisions.values())),
                    accepted=accepted)
        if len(parents) > 1:
            step['parents'] = [parent['path'] for parent in parents]
            step['accepted_parent_indexes'] = witnesses
        trace.append(step)
        if dated:
            step['dated'] = list(dated)
        if linked:
            step['relation'] = 'approved_link'
        if lookup:
            step['relation'] = lookup.clue[0]
            step['parent'] = [lookup.parent] if lookup.parent else []
            if len(rows) > len(accepted):
                step['omitted'] = len(rows) - len(accepted)
                graph_path.truncated += step['omitted']
        return list(zip(accepted, witnesses))

    # Fallback hits must not mutate the record of the first lookup.
    alternatives = fallbacks(query, strong, words)[:DIRECT_LOOKUPS - 1]
    if asked_year:
        # The number is always required. The year only decides the order, so
        # screen the same lookup twice and fill the list from the best dated.
        lookups = [(query, ('text',)), (alternatives[0], AS_ASKED), (alternatives[0], YEAR_ORDER[2:])]
    else:
        lookups = [(query, None), *((expression, None) for expression in alternatives)]
    # Multi-term historical questions may have no exact indexed AND match.
    # Use up to two explicitly recorded fallback lookups, retaining the same
    # question evidence checks and aggregate direct-source budget.
    direct = []
    for expression, wanted in lookups[1 if alternatives_only else 0:]:
        if len(direct) == DIRECT_LIMIT:
            break
        direct.extend(evidence for evidence, _ in collect(expression, query, limit=DIRECT_LIMIT - len(direct),
                                                          dated=wanted))
    used_terms = [_phrase_key(term) for term in [query, *strong, *words]]
    group_context = bool(words) and any(GROUP_NAME.fullmatch(term) for term in strong)
    frontier = [(query, [evidence], used_terms, []) for evidence in direct if as_asked(evidence)][:PARENT_LIMIT]
    additional = []
    searched = set()
    spent = Counter()

    def leads(parent, provider):
        if (graph_path and provider is not graph_path and not getattr(provider, 'linked', False)
                and graph_path.is_mixed(graph_path.seen.get(parent['key']))):
            return
        if provider is None:
            for role, phrase, span in _leads(parent, names):
                yield role, phrase, span, None
            return
        text = _scope_text(parent)
        if description_leads.UNCERTAIN.search(text):
            return
        if 'directory' in parent:
            yield 'directory', text, (0, len(text)), None
            return
        for proposal in provider(parent):
            start, end = proposal['span']
            offset = parent['scope_span'][0]
            if not offset <= start < end <= parent['scope_span'][1]:
                continue
            raw = text[start-offset:end-offset]
            role = proposal['role']
            phrase = proposal['phrase']
            target = proposal.get('target')
            if role == 'ocr_compound':
                if target is not None or raw == phrase or re.sub(r'[-¬\u00ad][ \t]*', '', raw) != phrase:
                    continue
            elif role == 'graph':
                if not target or raw != phrase or target['key'] == parent['key']:
                    continue
            else:
                raise ValueError('Unknown supplemental lead')
            if not re.fullmatch(r'[\w .ÄÖÜäöüß-]{3,80}', phrase) or ' OR ' in phrase:
                continue
            yield role, phrase, (start-offset, end-offset), target

    def expand(front, hop, provider):
        following = []
        linked = getattr(provider, 'linked', False)
        graph_lookup = linked or graph_path is not None and provider is graph_path
        grouped = {}
        starts = getattr(provider, 'starts', None)
        if hop == 1 and starts is not None:
            # This provider serves only the separately labelled WF panel. Its
            # roots replace its input frontier. All actual lookups and accepted
            # sources still spend the remaining shared budget.
            front = []
            for root in starts(query, seeds, PARENT_LIMIT):
                proof = root['directory']
                if (proof['query'] != query or proof['checked'] is not True
                        or root['key'] in seeds or proof['pdf'] in seeds
                        or not root['revision'] or not proof['pdf_revision']
                        or not re.fullmatch(r'[\w .-]{2,80}', root['text'])
                        or ' OR ' in root['text'] or not root['text'].strip()):
                    continue
                front.append((query, [root], used_terms, []))
                if len(front) == PARENT_LIMIT:
                    break
        for anchor, path, used, bindings in front:
            for role, phrase, span, target in leads(path[-1], provider):
                normalized = _phrase_key(phrase)
                # The question itself may name the approved relationship.
                # Only a pinned, unseen target can bypass term deduplication.
                if (normalized in used and not (linked and target)) or '"' in phrase:
                    continue
                # A named group can be followed by its exact printed name.
                # Other shared codes/names need the original scoped context.
                group_question = (len(question_people) >= 2 and words
                                  and all(w.casefold() in ('kollektiv', 'gruppe', 'brigade') for w in words))
                new_anchor = phrase if role == 'named_group' and anchor == query and group_question else anchor
                # The named-group detour remains explicitly context only.
                # Otherwise the lead cannot also supply its own corroboration.
                context = None
                if new_anchor == query and 'directory' not in path[0] and not linked:
                    context = _shared_context(_scope_text(path[-1]), phrase, strong, words)
                    if not _supported(context, strong, words):
                        continue
                search_key = (_phrase_key(new_anchor), normalized)
                signature = (search_key, None if context is None else frozenset(context))
                if 'directory' in path[0]:
                    signature += ('directory', path[0]['key'])
                # Identical text can lead to different pinned destinations.
                if target:
                    signature += (target['key'], target['revision'], tuple(target['span']))
                if signature in searched:
                    continue
                # Retain later parents even after selecting the last permitted
                # lookup for this hop. New lookup keys still obey the limit.
                if ((not graph_lookup and search_key not in grouped
                     and spent[hop] + len(grouped) >= LOOKUPS_PER_HOP)
                        or len(additional) >= ADDITIONAL_LIMIT):
                    if provider is not None and blocked:
                        blocked(hop, path[-1]['key'], role, phrase)
                    continue
                parents = grouped.setdefault(search_key, [])
                if any(parent['path'] is path and parent['binding'].get('target') == target for parent in parents):
                    continue
                expression = (f'"{phrase}"' if linked or new_anchor == phrase or len(anchor.split()) > 2
                              else followup_query(anchor, f'"{phrase}"'))
                binding = dict(role=role, phrase=phrase, span=[path[-1]['scope_span'][0] + n for n in span])
                if target:
                    binding['target'] = target
                parents.append(dict(anchor=new_anchor, path=path, used=used, links=bindings,
                                    binding=binding, context=context, expression=expression,
                                    signature=signature))
        for parents in grouped.values():
            if graph_lookup:
                parents = provider.bound(parents, hop, CANDIDATES_PER_LOOKUP)
                if not parents:
                    continue
            if len(additional) == ADDITIONAL_LIMIT or (graph_lookup and spent[hop] >= LOOKUPS_PER_HOP):
                if provider is not None and blocked:
                    for parent in parents:
                        binding = parent['binding']
                        blocked(hop, parent['path'][-1]['key'], binding['role'], binding['phrase'])
                continue
            spent[hop] += 1
            searched.update(parent['signature'] for parent in parents)
            first = parents[0]
            remaining = min(PARENT_LIMIT, ADDITIONAL_LIMIT - len(additional))
            before = len(additional)
            for evidence, index in collect(first['expression'], first['anchor'], first['binding']['phrase'],
                                           parents=parents, hop=hop, limit=remaining,
                                           linked=provider if linked else None):
                parent = parents[index]
                binding = parent['binding']
                new_anchor = parent['anchor']
                next_path = [*parent['path'], evidence]
                links = [*parent['links'], binding]
                following.append((new_anchor, next_path, [*parent['used'], _phrase_key(binding['phrase'])], links))
                context_only = new_anchor != query or (group_context and not any(
                    _word_pattern(word).search(_scope_text(evidence)) for word in words))
                scope = 'named_group_context' if context_only else 'question'
                if 'directory' in next_path[0]:
                    scope = 'directory_context'
                elif linked:
                    scope = 'approved_link'
                additional.append(dict(hop=hop, question=query, lead=binding, links=links, path=next_path,
                                       scope=scope))
            if on_followup_batch and len(additional) > before:
                on_followup_batch(additional[before:])
        return following[:PARENT_LIMIT]

    # Reserve the original follow-ups and their second hops before considering
    # a new source. Revisit the same parents for each successive control.
    levels = [frontier] + [[] for _ in range(hops)]
    providers = (None, *supplements)

    def sweep(position, provider):
        # A newly reached parent still gets ordinary text and earlier controls
        # on its next hop. Each older parent sees only the newly added provider.
        fresh = []
        for hop in range(1, hops + 1):
            reached = []
            if fresh:
                for earlier in providers[:position]:
                    reached.extend(expand(fresh, hop, earlier))
            reached.extend(expand(levels[hop - 1], hop, provider))
            levels[hop].extend(reached)
            fresh = reached
            if provider is None and len(additional) == ADDITIONAL_LIMIT:
                break

    for position, provider in enumerate(providers):
        if not getattr(provider, 'linked', False):
            sweep(position, provider)
    # Explore the bounded parent set before assigning display slots. A report
    # always needs a slot for its own checked parent as well as for itself.
    def dated(lookup, phrase, hop, limit):
        if not lookup or spent[hop] >= LOOKUPS_PER_HOP:
            return []
        spent[hop] += 1
        hits = collect(phrase, query, phrase, hop=hop, limit=limit, lookup=lookup)
        batch = []
        for evidence, _ in hits:
            path = [lookup.parent, evidence] if lookup.parent else [evidence]
            link = dict(role=lookup.clue[0], phrase=phrase, span=evidence['match_span'])
            batch.append(dict(hop=hop, question=query, path=path, lead=link,
                              links=[link] if lookup.parent else [], scope='directory_context'))
        return batch

    if hops and graph_path and len(additional) < ADDITIONAL_LIMIT and spent[1] < LOOKUPS_PER_HOP:
        remaining = ADDITIONAL_LIMIT - len(additional)
        starts = dated(graph_path.directory_lookup(), query, 1, PARENT_LIMIT)
        reports = []
        if starts:
            start_trace = trace[-1]
            if hops > 1 and remaining >= 2:
                # With at most three display slots only one distinct parent
                # and its reports can form a complete path.
                for step in starts:
                    root = step['path'][0]
                    row = root['observation']
                    reports = dated(graph_path.directory_lookup(root),
                                    f"{row['dept']}, KSt {row['kst']}", 2, remaining - 1)
                    if reports:
                        break
            chosen = starts[:remaining - len(reports)]
            if reports and step not in chosen:
                chosen[-1] = step
            omitted = len(starts) - len(chosen)
            if omitted:
                graph_path.truncated += omitted
                start_trace['omitted'] = start_trace.get('omitted', 0) + omitted
                start_trace['accepted'] = [item['path'][0] for item in chosen]
            batch = chosen + reports
            graph_path.check_directory(batch)
            additional.extend(batch)
            if on_followup_batch:
                on_followup_batch(batch)
    for position, provider in enumerate(providers):
        if getattr(provider, 'linked', False):
            sweep(position, provider)
    result = dict(topic=topic, direct=direct, additional=additional[:ADDITIONAL_LIMIT], trace=trace,
                  budget=dict(direct=DIRECT_LIMIT, direct_lookups=DIRECT_LOOKUPS, additional=ADDITIONAL_LIMIT,
                              parents=PARENT_LIMIT, hops=hops,
                              lookups_per_hop=LOOKUPS_PER_HOP,
                              candidates_per_lookup=CANDIDATES_PER_LOOKUP,
                              lookups=len(trace)))
    if replay is not None and replay != result:
        raise ValueError('Question replay differs from the frozen question evidence')
    return result


def research(topic, corpus, names, *, observe=None, **options):
    """Apply the same source, correction, and evidence rules at every lookup."""
    exclude = corpus.policy(topic)
    if options.get('hops', HOPS):
        from django.conf import settings
        factory = getattr(settings, 'ARCHIVE_GRAPH', None) if settings.configured else None
        if factory is not None:
            from .graph_search import ApprovedLinks, GraphSearch
            instance = factory(corpus)
            if getattr(instance, 'resolve_mixed', None):
                # Request-local and never enabled on quick retries or G0.
                from copy import copy
                corpus = copy(corpus)
            graph = GraphSearch(instance, corpus, topic, names, exclude, options.get('on_evidence'))
            if getattr(instance, 'resolve_mixed', None):
                corpus._mixed_graph = graph.pinned_excerpt
            options.update(supplements=(*options.get('supplements', ()), graph, ApprovedLinks(graph)),
                           on_evidence=graph.remember, graph_path=graph, observe_graph=observe)
    search = corpus.question_candidates
    if observe:
        search = observe(search)
    return run_topic(topic, search=search, names=names, resolve=corpus.resolve,
                     identity=corpus.identity, exclude=exclude, **options)


def as_asked(evidence):
    return 'year' not in evidence or evidence['year']['basis'] in AS_ASKED


def year_note(evidence):
    if year := evidence.get('year'):
        return {'text': f"Jahr {year['asked']} im Text", 'issue': f"Jahr {year['asked']} nur aus der Ausgabe",
                'undated': 'Ohne Jahresangabe', 'other': f"Anderes Jahr als {year['asked']}"}[year['basis']]
    return ''


def retry_empty_page(query, unit, *, on_direct_batch=None, observe=None):
    """Run the same bounded retry for staff and replay. None means ineligible."""
    query = query.rstrip('?!').rstrip()
    if (len(query.split()) <= 2 or not re.fullmatch(r'[\w\s.,-]+', query)
            or re.search(r'(?:^|\s)-|\b(?:OR|AND|NOT)\b', query, re.I)):
        return None
    directory = wf_directory.snapshot()
    names = directory[1] if directory else {}
    # Preserve the original eligibility gate. Full screening still uses the typed question.
    strong, words = _literal_terms(query, names)
    if not strong and len(words) < 2:
        return None
    corpus = evidence_search.Corpus(caption_review.configured_store(), unit=unit)
    return research(dict(id='question', query=query, kind='text', seeds=[]), corpus, names,
                    alternatives_only=True, hops=0, on_direct_batch=on_direct_batch, observe=observe)


def related_hits(query, unit, *, completed=None):
    """Publish only complete, formatted batches from an empty-page retry."""
    hits = [] if completed is None else completed

    def present(batch):
        # A cancelled lookup must not publish half a batch. Finish screening
        # and formatting all its rows before exposing any of them to the view.
        rendered = [dict(archive_search.describe(row, evidence['match'], focus=evidence['scope_span']),
                         year_note=year_note(evidence)) for row, evidence in batch]
        hits.extend(rendered)

    retry_empty_page(query, unit, on_direct_batch=present)
    return hits
