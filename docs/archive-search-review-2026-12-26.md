# Search timeouts and newspaper photo access

26 December 2026 · Peer review of the 25 December experiment

**Use D as the next offline reference.** It completed both focused passes and
the full staff sweep. A second machine reproduced all 11 previously incomplete
responses against D, including ranked evidence, visible text, links and
normalized response digests. Two questions still took about 20 seconds there.
No build was deployed.

## How to reproduce the code

The [builder](../experiments/search_matrix.py) exports commit `1e4ec6e` and
applies the measured changes in a new directory. It verifies all Python
files under the application, experiments, tools, benchmarks and tests against
the measured trees. The check covers 499 files per build, 501 for T. It does
not verify the interpreter, native dependencies, database or external inputs.
Use a full clone with that commit available, Python 3.12 or newer, Git and
GNU patch. On the archive workstation run tests and helpers through the
archive job guard. Keep review builds separate from the staff runtime.

From the repository root, in a disposable test environment, run the following.

```sh
python3 -B -m unittest -v experiments.test_search_matrix
trial=$(mktemp -d)
python3 -IB experiments/search_matrix.py D "$trial/D"
python3 -IB experiments/search_matrix.py T "$trial/T"
```

For a synthetic test, install the chosen build in its own environment.
Repeat for another build with a new environment and runtime. Install Node.js
and Poppler for the browser logic and document fixtures.

```sh
cd "$trial/D"
python3 -m venv "$trial/venv-D"
py="$trial/venv-D/bin/python"
"$py" -m pip install '.[web,postgres]'
mkdir -m 700 "$trial/runtime-D"
"$py" -IBm archive_research web configure "$trial/runtime-D" --username tester
"$py" -IBm archive_research web --project "$trial/runtime-D/project.toml" \
  --machine "$trial/runtime-D/machine.toml" test tests/workbench --top-level-directory . -v2
```

The PostgreSQL passage test skips in synthetic mode. Run it separately with
`tests.test_workbench_postgres` and
`tests.workbench.test_passage_batches.PostgresPassageBatchTests` using the
[disposable database instructions](../src/archive_research/web/README.md#postgresql-workbench-and-retrieval-checks)
in the workbench guide. Use a fresh PostgreSQL 17
database with pgvector and pg_trgm. The integration tests create and drop
fixture tables. Never use a staff database or a live socket.

The full measurements require private inputs. The [staff probe](../tools/workbench-search-requests.py)
uses an authenticated test principal and Django RequestFactory. The
[question replay](../benchmarks/baseline_checks.py) uses the same retrieval
engine. Pin the snapshot, case projection, journals, workbook, directory,
vocabulary and cross-unit comparison receipt. Verify the input bindings before
attributing any difference to code. Keep the log directory private, including
stderr. The T evidence comparator includes the difference in its exception
when a result changes. The replay excludes browser transport,
login sessions, write workflows and production HNSW indexes.

## Builds and controls

| Build | Difference | PostgreSQL checks | Focus first | Focus reversed | Full sweep | Photo p95 in sweep |
|---|---|---:|---:|---:|---:|---:|
| A | Published code with a new crop regression | Expected failure | 38/49 | 38/49 | 871/882 | 4.93 s |
| B | A plus current-source access checks | 9 passed | 38/49 | 38/49 | 871/882 | 9.37 s |
| V | B plus stored German text vectors | 10 passed | 49/49 | 46/49 | — | — |
| C | V with row-local eligibility and corresponding access checks | 11 passed | 49/49 | 49/49 | — | — |
| D | C with ranked key ordering | 11 passed | 49/49 | 49/49 | 892/892 | 8.66 s |
| E | D with newspaper page and region eligibility columns | 11 passed | 48/49 | 49/49 | 892/892 | 3.89 s |
| F | B with revised rank-first crop handling | 10 passed | 38/49 | 38/49 | 871/882 | 1.26 s |
| T | B with graph witness tests and retry controls | 9 passed | — | — | — | — |

The synthetic suite discovered 555 tests each for D, E and F and 560 for T.
Each skipped only the PostgreSQL passage test, which passed in the corresponding
database suite. T adds three graph tests and two retry tests. The three
reconstruction checks verify the pinned builds and refuse both an existing
destination and a path inside the checkout. The PostgreSQL counts above
include overlapping tests across builds.

The [regression](../experiments/search-matrix/crop-regression.patch) exercises
a current restriction with unchanged embedding data. In A the blocked nearest
crop displaced the eligible second crop. [B](../experiments/search-matrix/access-only.patch)
isolates the access change. D combines the existing [stored vectors](stored-search-vector.patch),
[local eligibility](../experiments/local-predicates.patch) and
[ranking and restrictions](../experiments/search-restrictions.patch) patches.
C omits the ranking change. [E](../experiments/search-matrix/wf-eligibility.patch)
retains the live parent join. [F](../experiments/search-matrix/rank-first.patch)
includes the source identity and cursor-boundary corrections tested with the
proposal. Its results describe this revision only.

The snapshot held 2,440,156 records across 14 collections. The focus set
included seven archive requests, four local photo studies and 38 photo
comparisons. Each sweep began with the same 646 base requests. A, B and F
had the same 11 partial responses, each HTTP 200 with SQLSTATE 57014. Ten
dependent requests were never reached. D and E matched on all 892 completed
pairs. D matched B on the 871 completed pairs. That comparison leaves 11
partial and ten unpaired requests. V lost Q40, Q63 and Q79 in reverse order.
E lost Q48 once. Its photo p95 improved, but the four local studies were
slower than D in both focused passes. The [previous review](archive-search-review-2026-12-25.md)
used a different control.

## What timed out

The 12-second limit applies to a statement. A completed page can take much
longer. The archive view tries broader terms after an empty exact result.
A local photo study also searches the text index for phrases. Both reach the
same ranked cursor. We associated each FETCH with its DECLARE before comparing
SQL, since the cursor names change per call.

In the second-machine replay, B again timed out on three broad retries and
three photo studies. All six cancellations occurred fetching ranked text.
The remaining five completed and matched D. V completed its three targeted
retries and E completed Q48 and Q67. D and E shared a disposable projection
with E's extra newspaper eligibility column. D ignored that column. Timings
are diagnostic because cache order, hardware and projection layout differ.

| Read-only full SELECT | Index candidates | Output rows | B | D |
|---|---:|---:|---:|---:|
| Q40 broad retry | 17,029 | 14,921 | 32.68 s | 15.59 s |
| Q15 photo phrase | 26,205 | 13,356 | 20.12 s | 6.65 s |

Both plans used the German text index. These EXPLAIN ANALYZE runs used a
longer diagnostic timeout and consumed the entire result. A staff view can
stop early. B estimated two final rows for each statement. D estimated 435
and 2,378. D reduced temporary blocks written from 24,740 to zero for Q40
and from 23,091 to 563 for Q15. Several changes contribute to these plans.

Q48 and Q67 still examined 5,448 and 5,580 ranked rows in the broad retry.
Their complete D staff responses took 43.81 and 40.10 seconds on the first
machine. Profile decoding and repeated evidence checks alongside SQL. Keep
the original question, ordered results, corrections, access checks and
independent-source exclusions when testing batching.

## Evidence and retry tests

Each paired application comparison preserved all 95 ordered question traces.
The [T tests](../experiments/search-matrix/graph-and-retries.patch) exercise
parent order, mixed or missing witnesses, second-hop reuse, evidence
differences and attribution of OCR discoveries to retries. The normal T0
control spent 868.85 of 998.60 lookup seconds on 55 broad retries. Removing
those retries in T1 changed 55 traces and 50 direct result lists. Questions
with direct results fell from 90 to 63. Keep the broad retry. T2 ran the same
logic as T0 and matched all 95 traces. Fixed order on a shared restore makes
the timing difference inconclusive. The graph example remains unscored.

A separate location diagnostic found that 120 apparent duplicates were
different pages sharing one volume-level description. Repeated catalogue
metadata cannot establish independent photographic evidence. The test did
not inspect images or adopt a location claim.

## Questions for review

- Do current page, crop and source checks remain correct when only a
  restriction changes, or when several embeddings refer to one crop?
- Can the broad lookup batch evidence checks while preserving every
  completed response, accepted witness and retry boundary?
- Can we make missing external inputs fail the comparison before timing?
  Omitting the vocabulary changed three photo studies. Omitting the
  comparison receipt added an unresolved notice to seven archive pages.
  Restoring both inputs recovered all 11 exact D responses.
