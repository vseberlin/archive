# Directory discovery and regression tests

31 December 2026 · Follow-up to the [graph comparison](archive-graph-review-2026-12-30.md) · [Visual neighbour experiments](archive-knn-review-2026-12-31.md)

**Keep G0 as the default.** The opt-in graph (G1) can now find a report through a checked directory entry when the original question has no direct text hit. The positive example is synthetic. We have yet to establish a benefit on independent archive questions. Nothing was deployed.

## A case reviewers can trace

The invented question `Gebäude B 1965` contains neither a starting record ID nor a target. G0 returns no results. With G1 enabled, two checked rows on one scan give two leads. Only the row for Prüffeld, KSt 0412, matches a separate 1965 report about testing equipment. The report mentions neither the building nor the year in its text. Its year comes from independently checked metadata.

The result supports a report of testing by that department. **The location of the test remains unknown.** The [rendered evidence](../src/archive_research/web/templates/research_web/full_evidence.html) shows both citations and the location warning. The [staff and replay test](../tests/test_g1_directory.py) checks that the other row cannot support this path.

## What to inspect

- [Question search](../src/archive_research/web/research/question_search.py) and [graph search](../src/archive_research/web/research/graph_search.py) share traversal limits. Check direct result priority, zero-hop behavior and the empty-lookup budget.
- [Directory evidence](../src/archive_research/web/research/directory_evidence.py) requires a dated building or cost-centre query and independently supplied context. The second hop requires a named department, its exact labelled code, the same site and the same year. This conservative rule can miss alternative wording.
- [Policy](../src/archive_research/web/ingest/graph_policy.py) and [context tests](../tests/test_g1_context.py) check current bindings and separate staff and analysis grants. A shared scan does not make its rows interchangeable. Check how disputed regions, copies and withdrawn evidence are withheld.
- [Comparison harness](../benchmarks/graph_comparison.py) checks the ordered output. Inspect whether a result could survive on the wrong citation even if the answer text still looks plausible.

### Open compatibility question before rollout

[Source construction](../src/archive_research/web/ingest/graph_sources.py) now includes `metadata_year` on ordinary fields carrying a year. [Mention proofs](../src/archive_research/web/ingest/graph_population.py) include field properties. The [importer](../src/archive_research/web/ingest/import_graph.py) rechecks proofs and derives review keys from pairs of them. A previously reviewed link could disappear even with directory context disabled. A fresh import cannot establish upgrade compatibility.

Test a reviewed ordinary pair created on `c46aaec` with and without a metadata year. Compare lookup before and after rebuilding the index, then change the underlying year and verify withdrawal. Check that unchanged evidence retains its review or explicitly requires re-review. Never transfer an approval silently to changed evidence.

## Installed regression run

The pre-change fixture reproduced the missing second hop. We rebuilt the candidate against `c46aaec` in isolation and ran the installed package with invented records and a disposable PostgreSQL cluster. On 31 December the following groups completed without failures.

| Check | Result |
|---|---|
| Import, comparison, policy, context, search and directory integration | 41 passed |
| Directory graph semantics | 15 passed |
| Workbench discovery | 582 run, 581 passed, 1 skipped |
| Search isolation, outcomes and review | 14 passed |
| Ordered staff and replay scenarios within the directory test | 12/12 matched |

The standalone repeat of 13 comparison tests is already counted in the 41. The broader workbench run skipped the PostgreSQL passage-batch geometry test because that runner lacked the isolated database setting. The separate database-backed directory tests ran. The 12 scenarios are assertions within the integration suite.

A clean 14-collection fixture and an incremental build with the last collection added separately yielded the same nonempty ordered trace. A repeat import wrote zero facts. A different year, a conflicting row, removal of the supporting row and revocation of either grant at either endpoint removed the relevant path. Restoring support restored the result. Negative controls covered near-matching codes, other departments and sites, copies, unit filters and 129 irrelevant neighbours.

With the candidate and web dependencies installed, run the portable checks from the repository root in separate processes.

```sh
python -B -m tests.test_graph_comparison
python -B -m unittest tests.test_wf_graph
```

For the integration tests, use a disposable PostgreSQL fixture with pgvector, pg_trgm, a synthetic mixed collection, unbound workbench settings and private scratch space. Set `ARCHIVE_WORKBENCH_TEST_DATABASE` only for that fixture and initialize Django before loading the two new test modules. Both modules skip at import if the fixture is absent. Confirm discovery of `ContextTests`, `DirectoryImportTests` and `DirectoryTests`, and check the positive path and the withdrawal sequence above. Never point these tests at a live catalogue.

## Real-data limits

Independent selection filled **0 of 18** planned cases. A separate private selector passed 37 synthetic checks. Two development leads remained provisional and none qualified. After exclusions the independent follow-up had 1,169 directory rows and 8,146 eligible newspaper fields, with no year in common. No new pair reached the matcher. There is no independent accuracy estimate.

The earlier 95-question benchmark and 45 retries were not repeated for this change. The earlier quick p95 of 12.484 seconds remains above the 12-second target. Synthetic timings cannot resolve that issue. The next comparison needs independently supported cases and a reachable link. Keep G0 and the previous release in place.
