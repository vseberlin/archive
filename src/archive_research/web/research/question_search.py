"""Question terms and bounded passage checks shared by search and offline evaluation."""
from itertools import combinations
import re

from ..search import archive_search, text_evidence
from . import description_leads, photo_suggestions, wf_directory


# A group explicitly named in the question is an identity constraint. Preserve
# the ordinal in names such as "Brigade 8. März" and "Kollektiv IX. Parteitag".
GROUP_NAME = re.compile(
    r'\b(Patenbrigade|Brigade|Gruppe|Kollektiv)(?:\s+der\s+sozialistischen\s+Arbeit)?\s+[„"»]?'
    r'(?:(\d{1,2}|[IVXLCDM]+)\.?\s+)?([A-ZÄÖÜ][a-zäöüß-]+)'
    r'(?(2)|(?:\s+([A-ZÄÖÜ][a-zäöüß-]+))?)\b')
POSTFIX_GROUP = re.compile(r'\b([A-ZÄÖÜ][a-zäöüß]+)-([A-ZÄÖÜ][a-zäöüß]+)-(Gruppe|Brigade|Kollektiv)\b')
ORDINAL_DOT = re.compile(r'\b(?:\d{1,2}|[IVXLCDM]+)\.(?=\s+[A-ZÄÖÜ])')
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
    return photo_suggestions._identity(phrase)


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


def question_terms(query, names):
    """Keep names/codes whole and choose meaningful independent word anchors."""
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
    if len(query.split()) <= 2:
        return []
    if strong:
        alternatives = [f'"{term}"' for term in strong]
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


def scopes(text, strong, words, lead=None):
    """Require independent question evidence in the same bounded context.

    Complete names/codes are indivisible. A secondary search needs matching
    question anchors independent of the shared lead. A direct search can use
    a distinctive code/name alone or two meaningful words in one passage.
    """
    patterns = [_pattern(term) for term in strong]
    word_patterns = [_word_pattern(word) for word in words]
    boundaries = text
    named_group = any(GROUP_NAME.fullmatch(term) for term in strong)
    if named_group:
        boundaries = ORDINAL_DOT.sub(lambda m: m[0][:-1] + ' ', text)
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
            if not strong and len(set(matched_words.values())) < min(2, len(words)):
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


def related_hits(query, unit):
    """Show bounded, clearly labelled alternatives for an empty plain text search."""
    query = query.rstrip('?!').rstrip()
    if (len(query.split()) <= 2 or not re.fullmatch(r'[\w\s.,-]+', query)
            or re.search(r'(?:^|\s)-|\b(?:OR|AND|NOT)\b', query, re.I)):
        return []
    directory = wf_directory.snapshot()
    strong, words = question_terms(query, directory[1] if directory else {})
    if not strong and len(words) < 2:
        return []
    hits, seen = [], set()
    for expression in fallbacks(query, strong, words):
        for row in archive_search.text_hits(expression, unit, limit=40):
            if row['kind'].startswith('extract.') and not row.get('path'):
                continue
            leaf = photo_suggestions._leaf(row)
            if leaf in seen:
                continue
            result = next(scopes(row['text'], strong, words), None)
            if result:
                scope, match = result
                hits.append(archive_search.describe(row, row['text'][slice(*match)], focus=scope))
                seen.add(leaf)
                if len(hits) == 10:
                    return hits
    return hits
