# Archive graph and search test report

30 December 2026 · Follow-up to the [27 December search review](archive-search-review-2026-12-27.md)

**Keep the graph off for live searches.** The full and incremental builds
produced identical results. None of the reviewed links could be reached by
the 95 questions. The trial therefore gives no estimate of the research
benefit of following a link. Quick retries also exceeded their timing target.

## What to review

1. [Import transaction](../src/archive_research/web/ingest/postgres_projection.py)
   and [graph refresh](../src/archive_research/web/ingest/import_graph.py).
   Check that a changed or removed source withdraws dependent facts in both
   directions, and that an interrupted import leaves the original state intact.
2. [Source binding](../src/archive_research/web/ingest/graph_sources.py) and
   [policy](../src/archive_research/web/ingest/graph_policy.py).
   Check independent staff, analysis and export permissions, copy exclusions,
   current revisions and revocation. A title lookup alone grants no traversal.
3. [Question search](../src/archive_research/web/research/question_search.py)
   and [graph traversal](../src/archive_research/web/research/graph_search.py).
   Inspect how existing results retain priority, how the original question
   constrains every hop and how the graph shares the lookup budget.
4. [Comparison checks](../benchmarks/graph_comparison.py). Check whether the
   current panel exercises the behavior it is intended to measure.

The importer takes an optional graph argument. Search uses the optional
`ARCHIVE_GRAPH` setting. No live configuration, rights ledger, database
migration or deployment is included.

## Historical comparison on 14 collections

G0 is the frozen search baseline. G1 adds reviewed organisation links.
One build started with all 14 collections. Another started with 13 and
imported the withheld Brigadebücher records through the normal importer
using frozen rows and existing vectors. Both used the same application
package, input versions and budgets. The panel comprised 35 photo questions
and 60 newspaper questions. Each mode also had a separate staff render.

| Mode | Questions | Median seconds | 95th percentile seconds |
| --- | ---: | ---: | ---: |
| G0 | 95 | 0.836 | 13.388 |
| G1 full | 95 | 0.801 | 13.422 |
| G1 incremental | 95 | 0.822 | 14.316 |

For each of 95 questions the three traces agreed, including order,
scores, spans, paths and empty results. Staff responses matched the replay.
All 95 full pages in each mode matched the frozen normalized HTML. Only the
logout form's per-request CSRF value was normalized. The full-search target
was 30 seconds at the 95th percentile.

The full build checked 765,085 records and wrote 525 graph facts. The
incremental build started with 496 facts, imported 53,092 records including
4,364 vectors, and wrote 29 more facts. An interrupted write rolled back.
Repeating the import changed no records or facts. Final record and graph
digests matched. The full build took 572 seconds. The incremental exercise
took 1,457 seconds including interruption and repeat. Each graph with its
dependencies occupied about 0.75 GB.

### Why there was no gain

The 67 reviewed pairs connected 96 records. Of these pairs, 38 crossed
collection boundaries and 16 involved Brigadebücher. Both builds returned all 134
directed links. On one sampled pair, separately withdrawing the staff grant,
analysis grant or review hid both directions.

Search can follow a link only when a parent record carries the reviewed
occurrence. The first three direct results supplied 230 distinct possible
parents. Only one question had first-hop additions, supplying three more.
None of those 233 records was a reviewed endpoint. Even across all 641
distinct direct results there was no overlap. Raising the parent limit
alone would not help. There was neither a new detail nor an observed loss
on this panel.

Keep the 95 questions as a regression set. Separately test questions with
independently specified reachable targets, including revoked and withheld
controls. Record where a link is rejected and verify gains on an untouched
set before drawing conclusions about search quality.

## Staff regression review

All 892 requests completed, including 246 follow-ups. This broader sweep
used the earlier staff interface from the 27 December review as its
reference. It had 445 differences, grouped below.

| Requests | Difference from the earlier interface |
| ---: | --- |
| 190 catalogue pages | Each grew by the 56 bytes of the new full-search option. |
| 190 archive pages | The option and one query-specific full-search link accounted for each size increase. The previous links retained their order. |
| 65 newspaper comparisons | Only internal passage row digests changed. Visible text, response hashes and navigation matched. |
| 447 other requests | No reported change. |

All 3,484 recorded rows retained their order and the separately captured
identity, revision, citation, binding, text and destination fields where
present. No media or follow-up request changed. Across 158 requests, 1,100
whole-row digests differed. These requests overlap the groups above.
Returning a ranking score is a likely explanation. In a separate comparison
of saved quick answers, omitting only the newly recorded evidence score
reproduced all 45 earlier answer digests. The saved row hashes cannot
identify every changed field. Matching byte counts cannot rule out text
substitutions of the same length.

The 45 quick pages also differed from the restricted G0 check by exactly
145 bytes each. A synthetic denied read reproduced a notice of that length
for an unavailable comparison receipt. The historical cause remains
unconfirmed. Future tests should record notice state and per-field changes
under matching access conditions.

### Timing checks

The 38 photo controls alternated order evenly. Outputs matched. With G1
off and on, p95 was 9.368 and 9.268 seconds respectively. Half of the pairs
were slower with G1. The median paired change was −0.002 seconds. The
earlier 12.37-second result did not recur.

**Quick retries missed the 12-second p95 target.** The 45 isolated G0
retries measured 10.822 seconds. The corresponding requests in the mixed
staff sweep measured 12.484 seconds, with three over 12 seconds. Quick
retries use zero hops. They cannot establish a graph traversal cost.
SQL execution accounted for 10.153 of the additional 11.248 seconds in
aggregate. Each request retained its SQL call count, though statement
fingerprints differed. Repeat with matched ordering, cache conditions and
access before attributing the difference to a particular change.

## Synthetic verification and reproducibility

A fresh installation reproduced the application wheel used in the comparison.
The following suites used synthetic fixtures with holdings inaccessible.

| Suite | Outcome |
| --- | --- |
| [Import](../tests/test_g1_import.py) | 7 passed |
| [Graph search](../tests/test_g1_search.py) | 9 passed |
| [Policy and staff](../tests/test_graph_policy.py) | 9 passed |
| [Comparison](../tests/test_graph_comparison.py) | 13 passed |
| [Directory graph](../tests/test_wf_graph.py) | 15 passed separately |
| PostgreSQL integration | 16 passed |
| Workbench | 581 passed, 1 database-only skip covered in the PostgreSQL suite |
| Search isolation, outcomes and reviews | 14 passed |

The installed checks included eight staff/replay scenarios and a quick
retry check. A clean discovery check exposed premature Django model imports.
Four test modules now defer setup or skip when their fixture is absent.
All 38 focused import, search, policy and comparison tests were repeated
after this test-only change. The application wheel stayed identical for that test-only change.
The final source cleanup removed trailing blank lines in one graph module
and one test. The Python syntax trees were unchanged.

To run the portable checks from a fresh checkout, use a virtual environment
with the package and its web and PostgreSQL dependencies installed.
The comparison module initializes Django in its own process. These two
commands require neither an archive database nor a private replay.

```sh
python -B -m tests.test_graph_comparison
python -B -m unittest tests.test_wf_graph
```

The database tests require a separately provisioned disposable PostgreSQL
fixture with pgvector, pg_trgm, a synthetic mixed collection, unbound
workbench settings and private scratch space. Do not point them at a live
database. Ordinary discovery skips these modules without the fixture.

The historical comparison used a private frozen replay, reviewed evidence
and permission records. Only aggregate findings are published here.
The synthetic tests use invented data and exercise the comparison rules
independently. They cannot recreate the historical timings or validate
the underlying archive decisions.
