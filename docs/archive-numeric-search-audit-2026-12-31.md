# Audit of dated building and cost-centre search

31 December 2026 · [Reviewed commit db5c4fc](https://github.com/vseberlin/archive/commit/db5c4fcca39d31d1fe0d6c47d25b7b7542937ac5) · [Candidate results](archive-numeric-search-review-2026-12-31.md) · [Previous graph audit](archive-g1-knn-peer-review-2026-12-31.md)

**Keep the existing G0 release active.** The candidate preserves the number and year for a question such as `Kostenstelle 682 1961`. A comma can still make search drop both constraints. The new date check also rejects some correctly dated passages. Both problems affect ordinary search with the graph disabled.

## Findings and regression cases

### 1. German dates can be split before the year

For `Gebäude 12 1961`, the position of the date changes the result. The first four examples have no issue metadata.

| Passage | Observed | Expected |
|---|---|---|
| Gebäude 12 wurde im Mai 1961 eröffnet. | Accepted | Accept |
| Gebäude 12 wurde am 15. Mai 1961 eröffnet. | Rejected | Accept |
| Am 15. Mai 1961 wurde Gebäude 12 eröffnet. | Accepted | Accept |
| Gebäude 12 wurde am 15.05.1961 eröffnet. | Rejected | Accept |
| Gebäude 12 wird am 15. Mai 1962 eröffnet. | Accepted on a 1961 issue page | Reject as evidence of a 1961 opening |

[Passage selection](https://github.com/vseberlin/archive/blob/db5c4fcca39d31d1fe0d6c47d25b7b7542937ac5/src/archive_research/web/research/question_search.py#L219-L249) treats the period after `15` as a sentence boundary. In the last example the checked span ends at `Gebäude 12 wird am 15`. The [year check](https://github.com/vseberlin/archive/blob/db5c4fcca39d31d1fe0d6c47d25b7b7542937ac5/src/archive_research/web/research/question_search.py#L93-L117) then accepts the issue year without seeing the conflicting activity date. The numeric form `15.05.1961` stays together but fails the date check.

The [two reported quantity errors](archive-numeric-search-review-2026-12-31.md#two-reproducible-errors-to-review-first) also reproduced. Search interpreted `pro Jahr 1961 Geräte` as a date and rejected `im Mai 1961 insgesamt 1500 Geräte` because it treated 1500 as another year.

**Fix first.** Recognize complete German dates before splitting sentences, preserve the original citation offsets and distinguish quantities from dates before checking for conflicts. Record whether the year comes from the passage or the issue. An issue date establishes when the mention appeared. It cannot establish when the activity happened.

### 2. Punctuation can silently remove both numeric constraints

The table uses the same unrelated candidate, `Kostenstelle 999 im Jahr 1975.`, for every query.

| Query | Retry expression | Candidate accepted |
|---|---|---|
| Kostenstelle 682 1961 | `Kostenstelle 682 OR KSt. 682` | No |
| Kostenstelle 682, 1961 | `Kostenstelle` | Yes |
| Kostenstelle 682 (1961) | `Kostenstelle` | Yes |

The [directory grammar](https://github.com/vseberlin/archive/blob/db5c4fcca39d31d1fe0d6c47d25b7b7542937ac5/src/archive_research/web/research/directory_evidence.py#L8-L17) matches the entire question. When it fails, [ordinary term extraction](https://github.com/vseberlin/archive/blob/db5c4fcca39d31d1fe0d6c47d25b7b7542937ac5/src/archive_research/web/research/question_search.py#L120-L154) discards standalone numbers. Comparing with [aee9b2e](https://github.com/vseberlin/archive/commit/aee9b2eb85fe9cc2141478b26da13af6e52a9a00) confirmed that the plain form improved while the punctuation variants retained the old failure.

Parse common separators and `im Jahr` once. Preserve the labelled number, leading zeroes and date constraint through every retry. A query that still contains an unresolved identifier should never silently become a label-only search.

### 3. Direct search and G1 disagree on cost-centre boundaries

Use a checked 1965 Prüffeld row for `0412` and an independent report from the same site and year. Vary only the code in `Prüffeld, KSt 0412 im Jahr 1965.` Search for `Kostenstelle 0412 1965`.

| Printed code | Direct passage | G1 report link |
|---|---|---|
| `0412` | Accepted | Accepted |
| `0412–A` | Rejected | Rejected |
| `0412 - A` | Rejected | Accepted |
| `0412 / 1` | Rejected | Accepted |
| `0412 bis 0414` | Rejected | Accepted |
| `0412,1` | Rejected | Accepted |

The [direct matcher](https://github.com/vseberlin/archive/blob/db5c4fcca39d31d1fe0d6c47d25b7b7542937ac5/src/archive_research/web/research/question_search.py#L85-L90) checks more suffixes than the [directory report extractor](https://github.com/vseberlin/archive/blob/db5c4fcca39d31d1fe0d6c47d25b7b7542937ac5/src/archive_research/web/research/directory_evidence.py#L8-L10). Share the identifier boundary rule and run these cases through both routes. Only the exact code should support this link.

## Reproducing the first two findings

In a configured application test process, this probe exercises the parser, retry builder and passage checks without querying the archive. It returns the retry expressions and the exact spans used for screening.

```python
from archive_research.web.research import question_search as search

def inspect_query(query, text, page=None):
    row = None
    if page:
        row = dict(kind="passage", unit="wf-sender", payload=dict(page_key=page))
    strong, words = search.question_terms(query, {})
    spans = search.scopes(text, strong, words, row=row)
    return search.fallbacks(query, strong, words), [text[a:b] for (a, b), _ in spans]

print(inspect_query("Kostenstelle 682, 1961", "Kostenstelle 999 im Jahr 1975."))
print(inspect_query("Gebäude 12 1961", "Gebäude 12 wurde am 15. Mai 1961 eröffnet."))
print(inspect_query("Gebäude 12 1961", "Gebäude 12 wird am 15. Mai 1962 eröffnet.",
                    "WFS-1961-99-p099"))
```

## Previous findings and research coverage

The [earlier graph fixes](archive-graph-link-fix-2026-12-31.md) held in the cases retested. Explicit review conversion restored both directions of unchanged approvals. Withdrawing a grant blocked both. A third directory row could support a report, a disputed box left independent rows available, and the comparison tests detected misplaced citations. [Approved links](https://github.com/vseberlin/archive/blob/db5c4fcca39d31d1fe0d6c47d25b7b7542937ac5/src/archive_research/web/research/graph_search.py#L279-L307) could reach a target that omitted the original question terms. The cost-centre variants above remain unresolved.

The [private diagnostics](archive-numeric-search-review-2026-12-31.md#how-far-could-additional-dates-reach) found 97 potential cross-collection groups after adding 8,236 candidate years in memory. Only one group intersected a usable starting citation. None met the second-clue rule. **Zero of 18 independent cases qualified**, so these figures cannot estimate research accuracy.

Before further tuning, break down the 331,248 fields excluded for lack of a verified master by collection and reason. Sample the source bindings and reading order while retaining existing access checks. Freeze independent photo, directory and document cases plus abstention controls. Repeat each claimed gain with the decisive link disabled. Rerun the 95 questions and 45 retries against the revised code.

**Verification scope.** All 15 directory graph tests passed. All 18 comparison tests passed in isolation with Django setup bypassed. Additional probes used synthetic passages, in-memory lookups and review records. The PostgreSQL integration suite and private archive experiments were not independently rerun.
