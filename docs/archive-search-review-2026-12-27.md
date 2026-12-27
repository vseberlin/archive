# Search regression and performance review

27 December 2026 · Follow-up to the [search matrix](archive-search-review-2026-12-26.md)

**The completed run preserved the order and content of the tested results.**
The sum of median times for 11 expensive requests fell from 171.96 to
111.65 seconds. Seven request types had a higher 95th percentile in the
staff sweep. Investigate comparison requests before a live switch.
The installed release and its database stayed unchanged.

## What changed

- The [importer](../src/archive_research/web/ingest/postgres_projection.py)
  creates a stored German text vector and two row-level eligibility flags.
  Search still checks linked records and current permissions at query time.
- [Ranked search](../src/archive_research/web/search/workbench_records.py)
  can fetch scores in batches before applying global ordering and deduplication.
  It falls back to the original SQL when the transaction or score precision
  is unsuitable or the transfer exceeds the size limit.
- [Question screening](../src/archive_research/web/research/evidence_search.py)
  can defer large word coordinates for eligible alternative queries.
  The selected records regain their full payload within the same snapshot.
- [Staff search and replay](../src/archive_research/web/research/question_search.py)
  share the empty-page retry. Tests cover ordering, the ten-source limit and
  ineligible queries. Only complete batches are presented.

## Evidence and timing

The sandbox restored a private snapshot with 14 collections. The first
attempt stopped on the first scored control. One local study returned
HTTP 200 with incomplete evidence after a database statement reached the
12-second limit. That run supplies no candidate comparison. The retry
used the same build and timeout on a fresh restore. Its initial unscored
pass and all four measured passes completed.

| Completed comparison | Result |
|---|---|
| 95 archive questions and replay | Ordered pages and research evidence matched |
| 45 empty-page fallbacks within those questions | Independent comparisons matched |
| 11 requests in control, candidate, candidate, control order | 44 complete responses with matching ordered output |
| 49 focused requests | All matched the reference |
| 892 staff requests | All matched the reference |

These sets overlap. They measure agreement with frozen responses.
They cannot establish historical correctness or recall for unseen questions.
The request harness excludes browser rendering and network time.

For the timed comparison the control used the full payload during
question screening on the same installed build. Each request contributed
the median of its two measurements per variant. The 35.1% reduction
applies to the sum of those medians. The independent staff sweep compares
each request type with a previously recorded reference.

| Staff request type | Count | Reference p95 (s) | Retry p95 (s) |
|---|---:|---:|---:|
| Archive, first page | 95 | 12.208 | 7.376 |
| Archive, second page | 95 | 0.139 | 0.160 |
| Catalogue, first page | 95 | 1.991 | 2.001 |
| Comparison | 38 | 8.816 | 12.367 |
| Crop media | 38 | 0.942 | 0.946 |
| Catalogue study | 38 | 2.184 | 2.187 |
| Workspace | 38 | 0.357 | 0.382 |
| Newspaper comparison | 66 | 2.609 | 2.932 |

The table includes archive first pages and every observed p95 increase.
Comparison requests had the largest increase, about 3.55 seconds, while
their median changed from 8.45 to 8.43 seconds. Repeat slow comparisons
under controlled load and inspect individual SQL timings. The small
samples do not distinguish timing variation from a persistent slowdown.

## Verification and release boundary

The private integration build passed 561 of 562 synthetic workbench tests
with one skip. The publication build excludes two unrelated extraction
tests and their local changes. It passed 559 of 560 with the same skip.
The skipped PostgreSQL passage test passed in the database suite. Both
builds passed all 14 database tests and 14 additional tests covering
search isolation, request outcomes and review.
The full private timing run used the integration build. The search and
review files in this change matched that build byte for byte.

Use the [test environment instructions](archive-search-review-2026-12-26.md#how-to-reproduce-the-code)
with this checkout as the build source. Run the synthetic workbench suite
and the following tests in the same disposable project.

```sh
"$py" -IBm archive_research web --project "$trial/runtime-D/project.toml" \
  --machine "$trial/runtime-D/machine.toml" test tests.test_search_isolation \
  tests.test_search_request_outcomes tests.test_workbench_reviews --pythonpath . -v2
```

Use a separate disposable PostgreSQL 17 cluster for
[database regression tests](../tests/test_workbench_postgres.py) and the
passage test. See the [location review](archive-location-review-2026-12-27.md)
for the optional private sheet. Exact historical replay also requires
the original private inputs and reference responses.

**Existing projections require a separate rebuild.** Initialization leaves
existing tables in place. Before switching releases, verify the stored
vector, its GIN index and both generated eligibility columns on a separate
projection. Keep the staff release paired with its current database until
verification. The [offline restore](../tools/workbench_offline.py) prepares
the new columns before loading data.
