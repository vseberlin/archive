"""Pure excerpt ranking policy shared by local search and offline evaluation."""

import collections
from collections.abc import Mapping
import math
import re


def tokens(text):
    text = re.sub(r'(?<=\w)[¬-]\s+(?=\w)', '', text.casefold())
    return re.findall(r'[^\W_]+', text)


class BM25:
    """Index excerpt text and return up to 100 distinct leaves per query."""

    def __init__(self, docs):
        self.docs = docs
        self.lengths = []
        self.postings = collections.defaultdict(list)
        for i, doc in enumerate(docs):
            counts = collections.Counter(tokens(doc['text']))
            self.lengths.append(sum(counts.values()))
            for term, count in counts.items():
                self.postings[term].append((i, count))
        self.mean = sum(self.lengths) / len(self.lengths) if self.lengths else 0

    def search(self, text):
        scores = collections.Counter()
        for term in dict.fromkeys(tokens(text)):
            hits = self.postings.get(term, [])
            weight = math.log(1 + (len(self.docs) - len(hits) + 0.5) / (len(hits) + 0.5))
            for idx, count in hits:
                scores[idx] += weight * count * 2.2 / (
                    count + 1.2 * (0.25 + 0.75 * self.lengths[idx] / self.mean)
                )
        unique = {}
        for idx in sorted(scores, key=lambda j: (-scores[j], j)):
            unique.setdefault(self.docs[idx]['leaf'], idx)
            if len(unique) == 100:
                break
        return [(idx, scores[idx]) for idx in unique.values()]


def shortlist(docs, fused_ids, bm25_ids):
    """Start with seven fused leaves, add the first three BM25 hits, then fill."""
    fused = {}
    for idx in fused_ids:
        fused.setdefault(docs[idx]['leaf'], idx)
    selected = dict(list(fused.items())[:7])
    for idx in bm25_ids[:3]:
        selected.setdefault(docs[idx]['leaf'], idx)
    for leaf, idx in fused.items():
        if len(selected) == 10:
            break
        selected.setdefault(leaf, idx)
    return list(selected.values())


def previews(docs, ranked_ids, e5_scores, *, subject="newspaper"):
    """Return up to three excerpts, favoring a second excerpt from page one.

    Photo research keeps one excerpt per distinct page. Newspaper
    research can spend two slots on the same page.
    E5 scores are indexed by document position (a sequence or mapping). If
    scores for page one are unavailable, retain the original page excerpts.
    """
    pages = {}
    for idx in ranked_ids:
        pages.setdefault(docs[idx]['leaf'], idx)
        if len(pages) == 3:
            break
    original = list(pages.values())
    if subject not in {"photo", "newspaper"}:
        raise ValueError("Unknown preview subject")
    if subject == "photo" or not original or e5_scores is None:
        return original

    first_leaf = docs[original[0]]['leaf']
    candidates = [idx for idx, doc in enumerate(docs) if doc['leaf'] == first_leaf]
    if isinstance(e5_scores, Mapping):
        if any(e5_scores.get(idx) is None for idx in candidates):
            return original
    elif any(idx >= len(e5_scores) or e5_scores[idx] is None for idx in candidates):
        return original

    first = sorted(candidates, key=lambda idx: (-e5_scores[idx], idx))[:2]
    return (first + original[1:])[:3]
