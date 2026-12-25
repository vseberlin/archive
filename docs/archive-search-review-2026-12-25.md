# Archive search, photo comparisons and graph follow-ups

25 December 2026 · Offline measurements on a fixed private panel

**Keep the current search in service.** The candidate reproduced the reference
evidence, but photo comparisons took longer in both trials. The one additional
contextual source also appeared with OCR repair alone. These results do not
justify deploying either experiment.

## What changed

The [shared search](../src/archive_research/web/research/question_search.py)
groups equivalent follow-up lookups. Each candidate must satisfy the original
question and one parent's complete passage constraints. The trace records which
parent supplied that evidence. Combining terms from separate parents is invalid.
An unavailable optional workbook now produces a warning while other eligible
corrections remain searchable. The [request probe](../tools/workbench-search-requests.py)
distinguishes partial responses from completed searches and hashes binary media
without decoding it as text.

The application package excludes the benchmark, optional evaluation routes
and workbench tests. The [experiment guide](../experiments/README.md) describes
the separate builds. The [23 December review](archive-search-review-2026-12-23.md)
uses an earlier baseline. Here, **frozen** already includes stored German search
vectors and local eligibility flags. **Candidate** adds the
[restriction and ranking patch](../experiments/search-restrictions.patch).
It checks the current newspaper region and its parent page even when the image
embedding has not changed. It also orders ranked keys before fetching payloads.
The comparison measures these changes together and cannot isolate their costs.

## Search and photo timing

The snapshot contained 2,440,156 records across 14 collections. Each build used
a separate disposable PostgreSQL restore. Both matched all 95 ordered question
traces and all 892 completed request pairs in each run. The replay compares
source order, revisions, spans, follow-up paths and empty results. The probe
checks response content, links and results. The first run also tried 14
collection queries and eight unrestricted queries. Both builds returned hits
for 18 of those 22 queries.

| Run | Build | Sum of 290 lookups | Of which 53 broad retries | Photo p95, full sweep |
| --- | --- | ---: | ---: | ---: |
| 24 Dec | Frozen | 469.67 s | 427.01 s | 3.36 s |
| 24 Dec | Candidate | 484.20 s | 434.25 s | 9.87 s |
| 25 Dec | Frozen | 509.18 s | 460.89 s | 3.69 s |
| 25 Dec | Candidate | 437.43 s | 399.38 s | 8.78 s |

The candidate took 3.1% longer on 24 December and 14.1% less time overnight.
Operating system caches were uncontrolled and the reference ran first. There
is no repeatable overall speedup. The photo regression persisted when the
overnight probe ran 11 focused requests and 38 photo comparisons in both
orders. All 49 matched in each direction. Photo p95 was 3.27 vs 8.77 seconds
forward and 3.13 vs 9.70 seconds in reverse. These figures exclude restore
time. Django RequestFactory omitted browser transport, real logins, writes
and production HNSW indexes. Equality cannot establish access policy correctness.

## Can a graph add evidence beyond OCR repair?

The [existing relationship projection](../experiments/trial_graph.py) had
102,747 nodes and 69,050 directed links, one across collections. It reached
no independent candidates for this panel. The separate provisional entity
screen held 4,668 of 9,465 proposals. Of 95 questions, 90 had direct evidence,
19 touched a provisional pair somewhere in a direct source and five had a
link inside the supporting passage. Only 186 of 230 distinct parent keys
were represented. Missing bindings included 38 newspaper passages and six
catalogue records. Reach depends on these limits.

The first comparison reproduced 285 of 285 empty-input traces. Of 15 candidate
documents, ten passed screening across five questions. Inserting candidates
into existing lookups admitted no new source. A second experiment allowed
a passage-bound compound to prompt a follow-up through the shared engine.

The overnight run rotated four conditions per question across 35 photo and
60 newspaper questions. Direct evidence stayed fixed. All 380 traces were
checked for invalid paths, lost sources and order changes. The
[proposal helpers](../experiments/followup_trial.py) expose the graph and OCR
controls for synthetic testing. Private scan judgments, proposed relationships
and the machine-specific controllers are excluded from this repository.

| Condition | Questions gaining a source | Questions losing a source |
| --- | ---: | ---: |
| Shared search | 0 | 0 |
| Existing relationships | 0 | 0 |
| Provisional relationships and compound repair | 1 | 0 |
| Compound repair without graph input | 1 | 0 |

Both gains were the same newspaper source for one photo question. A caption
added a leadership detail without identifying anyone in the original photo.
The scan was already known to the reviewer. This unblinded observation is
provisional. No identity was merged or catalogue decision adopted. A fresh
blind review would be needed to estimate historical accuracy.

## Verification and limits

The corrected candidate passed 11 PostgreSQL tests, including the region and
page restriction regression that failed on an earlier build. Its Django suite
ran 551 tests with one PostgreSQL-only skip covered by integration testing.
An initial overnight invocation failed to import the external tests package.
Explicitly adding the build directory to the import path allowed all 87
targeted tests to run and pass.
The scoring check rejected an injected evidence loss. Three temporary database
instances were removed and all 37 output checksums verified.

To repeat the targeted checks, use an isolated installation, a synthetic project
and the matching development tree as the working directory. Supply the synthetic
project and machine configuration as described in the
[workbench guide](../src/archive_research/web/README.md).

```sh
python -IBm archive_research web test \
  tests.workbench.test_followup_context tests.workbench.test_correction_isolation \
  tests.workbench.test_baseline_checks tests.workbench.test_offline_baseline \
  tests.workbench.test_archive_research tests.test_search_request_outcomes --pythonpath . -v1
python -IBm archive_research web test tests.workbench.test_followup_trial --pythonpath . -v1
```

The second command covers the exported helpers and preservation of graph
outputs with synthetic data. These tests were added for publication and are
separate from the overnight count.
Private replays require the original reviewed snapshot and receipts.
