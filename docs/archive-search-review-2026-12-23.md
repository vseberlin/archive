# Peer review of shared archive search

See the [24–25 December follow-up](archive-search-review-2026-12-25.md) for the repeated photo comparisons and graph-free OCR control.

23 December 2026 · PostgreSQL 17.12 · Django 5.2.19 · Python 3.13.5

**The shared implementation matched all 95 ordered reference traces.** Reusing stored German text vectors in a separate experiment reduced summed lookup time from 907 to 555 seconds. One staff request still timed out in the full sweep. Seven of the eleven previously interrupted requests completed on both trial passes.

The source in this revision runs against the existing expression index. The [stored-vector patch](stored-search-vector.patch) is the code under evaluation. It changes the same search function for all callers and requires a fresh projection. Applying it to the application alone would leave an existing database without the required column.

## What to inspect

1. [Question retrieval](../src/archive_research/web/research/question_search.py) owns the retry expressions, evidence checks, source limits and follow-ups. The archive view tries alternatives on an empty first page. The offline replay can fill ten direct slots and explore two hops. The separate offline implementation has been removed.
2. [Evidence resolution](../src/archive_research/web/research/evidence_search.py) combines corrections with ranked records, validates current readings and counts independent sources. [Photo suggestions](../src/archive_research/web/research/photo_suggestions.py) retain their own clue selection and explanations.
3. [Ranking](../src/archive_research/web/search/archive_search.py) and [record reads](../src/archive_research/web/search/workbench_records.py) use one forward-only cursor per ranked stream and batch the evidence reads. Fetch size is 80. Rejected candidates do not spend the eligible-source budget. The tests include an eligible hit beyond 320 rejected rows.
4. [The archive view](../src/archive_research/web/ui/archive_view.py) keeps fully screened earlier results when PostgreSQL cancels a later retry. The warning remains visible. Check that no partial batch leaks into the response and that other database errors remain distinguishable.

## Measurements

The private snapshot contained 2,440,156 records across 14 collections. The panel grouped 98 cases into 95 questions with 38 photo seeds. Each replay made 290 lookups. The [comparison](../benchmarks/baseline_checks.py) checks ordered traces including revisions, evidence spans, empty results and paths. Equality measures reproducibility. It cannot establish that a historical attribution is correct.

| Private run | Ordered traces matched | Sum of lookup times | Time in ranked statements | Time in 53 broad retries |
| --- | ---: | ---: | ---: | ---: |
| Frozen reference before consolidation | Reference | 2,274.84 s | 1,585.39 s | 2,090.48 s |
| Shared retrieval and batched reads | 95/95 | 907.37 s | 616.23 s | 782.88 s |
| Same retrieval with stored vectors | 95/95 | 555.05 s | 241.89 s | 503.88 s |

The last two timing columns overlap. The broad retry column includes evidence screening. These are individual runs with different cache conditions. The 38.8% reduction is for the sum of lookup times, excluding database preparation. The 12-second workbench limit applies per SQL statement. The offline replay used a longer budget.

### Staff views

The [request probe](../tools/workbench-search-requests.py) used Django RequestFactory with an unsaved staff principal. Both full sweeps scheduled 646 base requests. Links exposed by those responses determined which comparisons and media requests followed. The expression-index sweep preceded the cancellation display fix. A targeted repeat on the corrected build confirmed all 11 interruptions and retention of two earlier hits.

| Sweep | Total requests | Reported errors | Incomplete requests |
| --- | ---: | ---: | ---: |
| Shared search, expression index | 878 | 0 | 11 |
| Stored vectors | 892 | 0 | 1 |

All 867 requests complete in both sweeps had identical URLs and captured result rows. Normalized response digests differed on 35 archive responses. The comparison does not establish byte-for-byte response equality. Seven new comparison links and their seven page images account for the additional requests. No previously completed request became incomplete.

| Mode, complete pairs only | Pairs | Earlier median / p95 | Trial median / p95 |
| --- | ---: | ---: | ---: |
| Archive first page | 88 | 0.234 / 11.523 s | 0.212 / 6.809 s |
| Local photo clues | 34 | 8.404 / 16.703 s | 5.270 / 9.145 s |
| Photo comparison | 38 | 3.796 / 4.157 s | 3.717 / 6.886 s |
| Newspaper comparison | 59 | 0.372 / 17.098 s | 0.317 / 3.788 s |

The first targeted pass with stored vectors still had four cancellations. The full sweep later had one, on a broad second retry. Some completed requests took more than 40 seconds. An HTTP success code alone misses those problems. The tests did not exercise browser JavaScript, session login, transport or writes. The disposable four-table restore omitted the HNSW indexes and used a separate read-only case projection.

### Why test stored vectors?

One broad query found 17,029 candidate locations in the GIN index in 19 ms. Eligibility checks, scoring, deduplication and global ordering had to finish before the first fetch could return. On repeat, normal ranking took 43.59 s to the first row. Replacing the score with the length of the freshly parsed vector still took 41.92 s. Using a constant took 6.36 s. These controls change ordering, so they diagnose cost only.

The patch stores the full positional vector generated from `search_text`, indexes it with GIN and reuses it for matching and ranking. The trial index occupied 139.5 MiB. The table including indexes and out-of-line data occupied 5.79 GiB. Those are total sizes. Incremental storage cost and a safe production migration remain unmeasured.

### When to broaden

Ordinary search terms already use AND first. In the replay, 53 questions reached a broad OR on the second retry. Of these, 31 had no accepted results and 22 had one to five. The staff archive first page issued 30 of those broad queries, including seven after at least one narrower result in the replay. Its eligibility rules and stopping point differ from the replay.

| Broaden only below this many accepted sources | OR retries retained | Known target pages retained | Previously cited supporting examples retained |
| --- | ---: | ---: | ---: |
| 1 | 31 | 47/49 | 45/46 |
| 2 | 44 | 47/49 | 45/46 |
| 3 | 47 | 48/49 | 46/46 |
| 4 | 50 | 49/49 | 46/46 |
| 10, current | 53 | 49/49 | 46/46 |

This is a counterfactual using recorded direct-hit order and provisional labels. Two known targets first appeared at ranks six and ten after narrower searches already had two and three candidates. The experiment leaves the threshold unchanged. Review how to present weak contextual leads and whether the slowest expansions should be user-triggered.

## Reproduction and limits

Use the [workbench setup](../src/archive_research/web/README.md) with a synthetic project. Run the Django tests and the opt-in PostgreSQL tests against an isolated, empty test database. Repeat in a disposable **source copy** with the patch applied from its root.

```sh
patch --dry-run --batch --fuzz=0 -p1 < docs/stored-search-vector.patch
patch --batch --fuzz=0 -p1 < docs/stored-search-vector.patch
```

Build the trial projection from scratch. An existing expression-index dump restored unchanged cannot exercise the patch. For the private trial, the restore created the table definitions, added the generated column before loading the original data, omitted the old expression index, built the new GIN index and analyzed the result. Both application aliases then ran read-only. No migration or deployment is included.

With a configured synthetic project, run `python -IBm archive_research web test tests/workbench --top-level-directory . -v1`. For the [PostgreSQL tests](../tests/test_workbench_postgres.py), use the documented disposable setup with an empty workbench schema, a test-only socket, and `ARCHIVE_WORKBENCH_TEST_DATABASE` set to a distinct test database. The suite creates and drops its own tables.

```sh
DJANGO_SETTINGS_MODULE=archive_research.web.settings \
  python -B -m unittest tests.test_workbench_postgres \
  tests.workbench.test_passage_batches.PostgresPassageBatchTests
```

### Checks on the publication files

| Isolated test | Shared source | With the review patch |
| --- | ---: | ---: |
| Django suite | 542 passed, 1 skipped | 542 passed, 1 skipped |
| PostgreSQL integration suite | 9 passed | 10 passed |

The skipped PostgreSQL-only passage test ran in both integration suites. The additional test checks phrase positions, a repeat import, text replacement, deletion and stale matches. Both source copies excluded unrelated work. The patch applied with zero fuzz. A separate smoke test checked read-only case access, cleanup and rejection of missing or overlapping snapshot arguments. The release preparation replaced some test strings with synthetic equivalents and made the case snapshot path explicit. The large private runs predated those packaging edits.

The archive-scale timings above came from the private trial. Its inputs, media, journals, case database, per-request receipts and search excerpts stay private. The [offline runner](../tools/workbench-baseline.py) validates a specific frozen panel and reference. The published staff probe requires an explicit `--case-snapshot` alongside the dump. Reproducing the archive-scale figures requires the authorized private fixtures. Public reviewers can inspect the code, exercise the synthetic and PostgreSQL regressions, and compare both variants on their own disposable data.
