"""Offline proposals for the matched graph and OCR control, using shared search.

Pass only already screened origin mentions for the graph arm. The graph-free
control derives its anchors from the question and its direct evidence alone.
Run in a dedicated single-threaded test process, never in the staff application.
"""
from contextlib import contextmanager
import re
from unittest.mock import patch

from archive_research.web.research import question_search as search


TOKEN = re.compile(r'[^\W\d_]+(?:[-¬\u00ad][ \t]*[^\W\d_]+)*')
JOIN = re.compile(r'[-¬\u00ad][ \t]*')


def variants(text, anchor, words, *, repair):
    """Keep offsets in the original passage, including the OCR separator."""
    for match in TOKEN.finditer(text):
        if match.start() < anchor[1] and match.end() > anchor[0]:
            continue
        phrase = JOIN.sub('', match[0])
        if not 8 <= len(phrase) <= 45 or (not repair and phrase != match[0]):
            continue
        folded = phrase.casefold()
        for word in words:
            if len(word) < 5 or not word.isalpha() or len(folded) < len(word) + 3:
                continue
            if folded.startswith(word.casefold()) or folded.endswith(word.casefold()):
                yield phrase, match.span()
                break


def proposals(topic, direct, names, *, mentions=None, repair=True):
    """None selects the OCR control. An empty graph supplies no leads.

    Graph mentions use document offsets, with key, revision, field, label and
    span checked against the direct source. Screen access, copies and both
    endpoints before passing any graph path to this experiment.
    """
    query = topic['query']
    strong, words = search.question_terms(query, names)
    plan = {}
    for parent in direct[:search.PARENT_LIMIT]:
        text = search._scope_text(parent)
        if search.description_leads.UNCERTAIN.search(text):
            continue
        anchors = [m.span() for term in strong for m in search._pattern(term).finditer(text)]
        options = []
        if mentions is None:
            for span in anchors:
                options.extend((phrase, pos) for phrase, pos in variants(text, span, words, repair=repair)
                               if phrase != text[slice(*pos)])
        else:
            for mention in mentions.get(parent['key'], ()):
                if (mention['revision'] != parent['revision']
                        or mention['field'] not in ('current_reading', 'search_text', 'cleaned_paddle')):
                    continue
                a, b = (offset - parent['scope_span'][0] for offset in mention['span'])
                if not 0 <= a < b <= len(text) or text[a:b] != mention['label']:
                    continue
                if re.fullmatch(r'[\w .ÄÖÜäöüß-]{4,65}', text[a:b]):
                    options.append((text[a:b], (a, b)))
                if (a, b) in anchors:
                    options.extend(variants(text, (a, b), words, repair=repair))
        used = {search._phrase_key(s) for s in (query, *strong, *words)}
        used.update(search._phrase_key(phrase) for _, phrase, _ in search._leads(parent, names))
        leads = []
        for phrase, span in options:
            key = search._phrase_key(phrase)
            if key in used or not search._supported(search._shared_context(text, phrase, strong, words),
                                                    strong, words):
                continue
            used.add(key)
            leads.append((phrase, span, text[slice(*span)]))
            if len(leads) == 2:
                break
        if leads:
            plan[parent['key']] = (parent['revision'], tuple(parent['scope_span']), leads)
    return plan


@contextmanager
def proposed_leads(plan):
    """Offer extra spans to the existing lookup budget and evidence checks."""
    original = search._leads

    def leads(parent, names):
        yield from original(parent, names)
        if parent['key'] in plan:
            revision, scope, extra = plan[parent['key']]
            if revision != parent['revision'] or scope != tuple(parent['scope_span']):
                return
            for phrase, span, raw in extra:
                if search._scope_text(parent)[slice(*span)] == raw:
                    yield 'graph_context', phrase, span

    with patch.object(search, '_leads', leads):
        yield


def additions(reference, result):
    """Require the full earlier citations, order, and independent source identities."""
    if any(result.get('locators', {}).get(key) != value
           for key, value in reference.get('locators', {}).items()):
        raise ValueError('Evidence locator changed')
    original = reference['additional']
    current = result['additional']
    if (reference['topic'] != result['topic'] or reference['direct'] != result['direct']
            or current[:len(original)] != original):
        raise ValueError('Direct evidence changed or a previous source was lost or reordered')
    observed = list(result['direct']) + [item['path'][-1] for item in current]
    keys = set()
    identities = []
    for item in observed:
        if item['key'] in keys or item['source'] in identities:
            raise ValueError('Duplicate evidence')
        keys.add(item['key'])
        identities.append(item['source'])
    return [item['path'][-1]['key'] for item in current[len(original):]]
