"""Frozen one-hop display policy. Both lists preserve Lupe order."""
from collections import Counter, defaultdict

def frequencies(documents, tokens):
    words = defaultdict(set)
    for doc in documents:
        words[doc['leaf']].update(tokens(doc['text']))
    return len(words), Counter(word for group in words.values() for word in group)


def reasons(lead, shared, counts):
    if 'previous' in lead:
        raise ValueError('Only first-hop results are eligible')
    pages, df = counts
    found = []
    if lead.get('relation'):
        found.append(('relation', lead['term']))
    if lead['hint'] == 'technical stem':
        found.append(('stem', lead['term']))
    for word in sorted(shared):
        if 100 * df[word] < pages:
            found.append(('rare', word))
    return found


def partition(query, ranked, counts, engine):
    significant = engine['significant'](query) - engine['WEAK']
    groups = {'priority': [], 'additional': []}
    for rank, item in enumerate(ranked, 1):
        words = engine['tokens'](engine['excerpt'](item['doc']))
        why = reasons(item['lead'], significant.intersection(words), counts)
        groups['priority' if why else 'additional'].append(dict(rank=rank, reasons=why))
    return groups
