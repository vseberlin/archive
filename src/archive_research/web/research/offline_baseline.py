"""Bounded, question-scoped text retrieval for the offline comparison.

The caller supplies the frozen corpus, current reading resolver and exclusion
policy. No authored findings, graph or target labels are read here.
"""
from collections import Counter
import json
import re

from ..search import archive_search, text_evidence
from . import description_leads, photo_suggestions, wf_directory
from .question_search import (GROUP_NAME, _full_names, _group_terms, _pattern, _phrase_key, _word_pattern,
                              fallbacks, question_terms, scopes)

DIRECT_LIMIT = 10
DIRECT_LOOKUPS = 3
ADDITIONAL_LIMIT = 3
PARENT_LIMIT = 3
LOOKUPS_PER_HOP = 6
CANDIDATES_PER_LOOKUP = 40
HOPS = 2

# A printed named group is a useful search phrase, not a personnel assertion.
GROUP = re.compile(r'\b(?:(?:Gruppe|Brigade|Kollektiv(?:e?s)?)\s+[„"»]?'
                   r'[A-ZÄÖÜ][a-zäöüß-]+\s+[A-ZÄÖÜ][a-zäöüß-]+|'
                   r'[A-ZÄÖÜ][a-zäöüß]+-[A-ZÄÖÜ][a-zäöüß]+-(?:Gruppe|Brigade|Kollektiv))\b')


def _default_identity(row):
    return photo_suggestions._leaf(row)


def _evidence(row, identity, scope, match):
    text = row['text']
    start, end = text_evidence.excerpt_span(text, scope)
    return dict(key=row['key'], unit=row['unit'], kind=row['kind'],
                revision=row['revision_hash'], correction=row.get('correction', ''),
                source=json.loads(json.dumps(identity)), span=[start, end], scope_span=list(scope),
                text=text[start:end], match_span=list(match), match=text[slice(*match)])


def _scope_text(evidence):
    # Display context can include a different caption or unrelated speaker.
    start, end = evidence['scope_span']
    offset = evidence['span'][0]
    return evidence['text'][start-offset:end-offset]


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
    for match in description_leads.CODE.finditer(text):
        if photo_suggestions._eligible_code(match):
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


def run_topic(topic, *, search=None, resolve=None, exclude=None, names=None,
              identity=None, replay=None):
    """Run one sanitized question and optionally verify an earlier complete trace.

    ``search`` implements text_hits(query, limit=..., exclude=...). ``resolve``
    returns the current row, including any corrected text, or None if unusable.
    ``exclude`` is the caller's frozen copy/seed/dismissal policy on current rows.
    ``identity`` returns a hashable independent-source identifier. The default
    uses current page/photo equivalence; the frozen caller may extend it across
    collections. ``names`` is the validated directory surname mapping.
    """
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
    identity = identity or _default_identity
    names = names or {}
    seeds = set(topic['seeds'])
    strong, words = question_terms(query, names)
    question_people = {_phrase_key(name) for _, name in _full_names(query, names)}
    if not strong and not words:
        words = [query]
    seen = set()
    trace = []

    def collect(expression, anchor, lead=None, *, parent=(), hop=0, limit=PARENT_LIMIT):
        anchor_strong, anchor_words = ((strong, words) if anchor == query else ([anchor], []))
        # Count each distinct indexed candidate once, before the result limit.
        # The second pass below can see cleaned OCR or a substituted excerpt.
        decisions = {}

        def candidate(raw):
            row = resolve(dict(raw))
            if not row or not row.get('revision_hash') or not row.get('text'):
                return 'unavailable'
            payload = row['payload']
            if seeds.intersection((row['key'], payload.get('object_key'), payload.get('page_key'),
                                   payload.get('region_key'), payload.get('prior_record'))):
                return 'excluded'
            source = archive_search.source_of(row)
            row = dict(row, path=row.get('path') or source.get('path'),
                       page=row.get('page') or source.get('page'))
            if row['kind'].startswith('extract.') and not row['path']:
                return 'unavailable'
            if row['kind'] == 'catalogue.objects' and row['unit'] == 'tfa' and not archive_search.photo_eligible(row):
                return 'unavailable'
            leaf = identity(row)
            if leaf in seen:
                return 'already_seen'
            if leaf in seeds or exclude(row):
                return 'excluded'
            for bind in scopes(row['text'], anchor_strong, anchor_words, lead):
                # The eponym of an explicitly named group is not a mention of
                # a member. Skip competing personnel-only contexts and check
                # later occurrences before rejecting the entire document.
                if anchor != query and question_people:
                    passage = row['text'][slice(*bind[0])]
                    people = {_phrase_key(name) for _, name in _full_names(_pattern(anchor).sub(' ', passage), names)}
                    if people and not question_people.intersection(people):
                        continue
                return leaf, _evidence(row, leaf, *bind)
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
            leaf, evidence = found
            duplicate = offered.setdefault(leaf, evidence['key']) != evidence['key']
            decisions[key] = 'duplicate' if duplicate else 'eligible'
            return duplicate

        rows = search(expression, limit=CANDIDATES_PER_LOOKUP, exclude=skipped)
        accepted = []
        for raw in rows[:CANDIDATES_PER_LOOKUP]:
            found = candidate(raw)
            if not isinstance(found, str):
                leaf, evidence = found
                seen.add(leaf)
                accepted.append(evidence)
                if len(accepted) == limit:
                    break
        trace.append(dict(hop=hop, question=query, query=expression, anchor=anchor,
                          lead=lead, parent=list(parent), examined=len(decisions),
                          screening=dict(Counter(decisions.values())),
                          accepted=accepted))
        return accepted

    # Fallback hits must not mutate the record of the first lookup.
    direct = list(collect(query, query, limit=DIRECT_LIMIT))
    # Multi-term historical questions may have no exact indexed AND match.
    # Use up to two explicitly recorded fallback lookups, retaining the same
    # question evidence checks and aggregate direct-source budget.
    for expression in fallbacks(query, strong, words)[:DIRECT_LOOKUPS - 1]:
        if len(direct) == DIRECT_LIMIT:
            break
        direct.extend(collect(expression, query, limit=DIRECT_LIMIT - len(direct)))
    used_terms = [_phrase_key(term) for term in [query, *strong, *words]]
    group_context = bool(words) and any(GROUP_NAME.fullmatch(term) for term in strong)
    frontier = [(query, [evidence], used_terms, []) for evidence in direct[:PARENT_LIMIT]]
    additional = []
    searched = set()
    for hop in range(1, HOPS + 1):
        following = []
        lookups = 0
        for anchor, path, used, bindings in frontier:
            for role, phrase, span in _leads(path[-1], names):
                normalized = _phrase_key(phrase)
                if normalized in used or '"' in phrase:
                    continue
                # A named group can be followed by its exact printed name.
                # Other shared codes/names need the original scoped context.
                group_question = (len(question_people) >= 2 and words
                                  and all(w.casefold() in ('kollektiv', 'gruppe', 'brigade') for w in words))
                new_anchor = phrase if role == 'named_group' and anchor == query and group_question else anchor
                search_key = (_phrase_key(new_anchor), normalized)
                if search_key in searched:
                    continue
                if lookups == LOOKUPS_PER_HOP or len(additional) == ADDITIONAL_LIMIT:
                    break
                searched.add(search_key)
                lookups += 1
                expression = (f'"{phrase}"' if new_anchor == phrase or len(anchor.split()) > 2
                              else f'"{anchor}" "{phrase}"')
                binding = dict(role=role, phrase=phrase, span=[path[-1]['scope_span'][0] + n for n in span])
                remaining = min(PARENT_LIMIT, ADDITIONAL_LIMIT - len(additional))
                for evidence in collect(expression, new_anchor, phrase, parent=path, hop=hop, limit=remaining):
                    next_path = [*path, evidence]
                    links = [*bindings, binding]
                    following.append((new_anchor, next_path, [*used, normalized], links))
                    context_only = new_anchor != query or (group_context and not any(
                        _word_pattern(word).search(_scope_text(evidence)) for word in words))
                    additional.append(dict(hop=hop, question=query, lead=binding, links=links, path=next_path,
                                           scope='named_group_context' if context_only else 'question'))
            if lookups == LOOKUPS_PER_HOP or len(additional) == ADDITIONAL_LIMIT:
                break
        if len(additional) == ADDITIONAL_LIMIT:
            break
        frontier = following[:PARENT_LIMIT]
    result = dict(topic=topic, direct=direct, additional=additional[:ADDITIONAL_LIMIT], trace=trace,
                  budget=dict(direct=DIRECT_LIMIT, direct_lookups=DIRECT_LOOKUPS, additional=ADDITIONAL_LIMIT,
                              parents=PARENT_LIMIT, hops=HOPS,
                              lookups_per_hop=LOOKUPS_PER_HOP,
                              candidates_per_lookup=CANDIDATES_PER_LOOKUP,
                              lookups=len(trace)))
    if replay is not None and replay != result:
        raise ValueError('Offline replay differs from the frozen question evidence')
    return result
