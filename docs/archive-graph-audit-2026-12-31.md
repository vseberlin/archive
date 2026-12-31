# Graph and search audit

31 December 2026 · Audit by Claude of `c46aaec` and `4b1b0ac`, with open items from `39977d2` · Complements the [peer review](archive-g1-knn-peer-review-2026-12-31.md)

**Keep the graph (G1) off.** The published test results reproduce and the access checks held in every test. But an approved link is followed only when the target repeats the words of the question, and approvals can disappear without any change to the evidence. Fix both before reviewing more links or running another benefit trial.

## What was checked

All suites ran from a clean checkout with synthetic records and a disposable database.

| Suite | Result |
|---|---|
| Graph import, search, policy, context and directory | 28 passed |
| Comparison harness | 13 passed |
| Directory graph | 15 passed |
| Workbench | 582 run, 580 passed, 2 skipped |
| Search isolation, outcomes and reviews | 14 passed |
| PostgreSQL integration, including the passage test | 16 passed |

The second workbench skip is the optional private location sheet. The database was PostgreSQL 16 with pgvector 0.6. The project uses 17. Private timings, the 95-question run and the kNN experiments could not be checked. The peer review did not run the PostgreSQL suites, so this audit repeated its main findings against the database.

## High priority

### 1. Approved links rarely add anything, by design

Two documents shared an approved organisation link. The question was `Prüfstand`.

| Target passage | Approved link | Followed |
|---|---:|---|
| Repeats `Prüfstand` | 1 | Yes |
| Does not repeat it | 1 | No |

`GraphSearch.bound` in [graph_search.py](../src/archive_research/web/research/graph_search.py) requires the question's words in the target passage. This is the same rule as for ordinary text follow-ups. A link is most useful when the target uses different words, and those are the cases it rejects.

**Fix:** for an approved link, check the link, both permissions, both revisions and the citation at each hop. Keep the question in the trace, but do not require its words in the target. Keep the word check for ordinary text follow-ups.

This is a second reason the 95 questions could not show a benefit. The first is that none of their 641 direct results was a reviewed endpoint.

### 2. Approvals disappear although the evidence is unchanged

A pair was approved on `c46aaec` and reopened with `4b1b0ac` on the same database.

| Case | Link after the change |
|---|---|
| Upgrade, no metadata year | Kept |
| Upgrade, metadata year present | Back to pending at once, also after a rebuild |
| Same version, permission re-signed by another reviewer | Back to pending |

The review key is built from every field property, including `metadata_year` and the digest of the permission decisions. Any new property or renewed permission therefore changes the key.

**Immediate fix, tested:** in `GraphPolicy.permits` in [graph_policy.py](../src/archive_research/web/ingest/graph_policy.py), add `allowed.pop('metadata_year', None)` beside the two existing `pop` calls. The approved link then survived the upgrade and all 28 graph tests passed.

**Lasting fix:** build the key only from the evidence, meaning record, revision, field, text position, text hash and source hash. Permissions are checked again on every use and do not belong in it. A changed source must still withdraw the approval.

### 3. A valid directory path depends on row order

Three rows shared one scan, and only Prüffeld leads to the report.

| Order | Report found |
|---|---|
| Prüffeld first | Yes |
| Prüffeld third | No |

Starting rows use two of the three result slots before their links are tried. **Fix:** try all permitted starting rows, prefer complete paths, then apply the display limit and record what was left out.

### 4. One disputed row hides unrelated rows

Two conflicting readings of the Messlabor box removed every result, including the independent Prüffeld row and its report. `starts` in [directory_evidence.py](../src/archive_research/web/research/directory_evidence.py) discards the whole batch on a conflict. **Fix:** withhold only the disputed box.

## Medium priority

5. **Supplement imports skip the graph.** `append_supplements` in [postgres_projection.py](../src/archive_research/web/ingest/postgres_projection.py) added a record that received no graph entries, with no warning. A normal import correctly refuses when the graph exists and no policy is supplied. Apply the same rule here.
6. **Near matches create false links.** `0412-A` with a hyphen was rejected, but `0412–A` with an en dash was accepted as `0412`. `Anderes Prüffeld` was accepted as `Prüffeld`.
7. **The comparison passes wrong citations.** `capture_staff` in [graph_comparison.py](../benchmarks/graph_comparison.py) accepted a page whose parent link was missing and one whose link led to the wrong row. Check the link inside each result.
8. **Newspaper search is slower.** Each passage now checks its parent page during ranking. The table shows medians from a synthetic index with 12,000 passages.

   | Search | `39977d2` | `4b1b0ac` | `4b1b0ac` without the page check |
   |---|---:|---:|---:|
   | One term | 0.03–0.05 s | 0.33–0.38 s | 0.06 s |
   | Two terms with OR | 0.13–0.14 s | 0.43–0.56 s | 0.15 s |

   This may contribute to the missed 12-second target. Confirm it on the real index. Keep the check, but move its stable part into a stored column.

## Still open from 27 December

- **Photo comparison is slow.** The medians were 3.9–4.5 s before these commits and 4.1–5.0 s after. On 28 December, with the same number of synthetic crops, it took about 0.45 s before the access check was added, 3.4 s with it and 0.9 s in [build E](archive-search-review-2026-12-26.md). Build E had one timeout and slower photo studies, so retest it before adopting it.
- **There is no limit per request.** The 12-second limit applies to each database statement. Ranking in batches gives every batch a new 12 seconds. With a 40 ms limit, a synthetic search ran for about 300 ms and completed. The full search allows 90 seconds per statement.
- **Three safeguards have no test.** All suites still passed after removing the isolation check in `_score_batches`, removing the one for deferred word coordinates, or returning partial results at the 32 MB limit. The full suites were run with these faults on 28 December. On `4b1b0ac` only the PostgreSQL suites were repeated.
- **Location decisions are not saved.** They stay in the browser and a JSON export without reviewer or date. Save them to the authored journal with both image IDs and revisions.

One earlier recommendation is done. Staff can now run the full two-hop search.

## What the experiments show

- **Graph:** the 67 reviewed pairs connect 96 records, and 38 pairs cross collections. The trial showed that the import, permissions and withdrawal work. It says nothing about research value.
- **Directory:** 1,169 rows and 8,146 newspaper fields had no year in common. More code will not change that. Check first whether Brigadebücher and R&D reports carry matching years and cost-centre codes.
- **Visual neighbours:** agreement with the catalogue was 92.9%, against 89.0% for simple frequency. The technical terms look better at 17 of 25 against 3 of 25. However, the nine terms were chosen from what the method itself proposed, which may favour it. Making a suggested word mandatory lost 19 sources and gained nine. Offer suggestions only as optional follow-ups.

## Order of work

1. Fix findings 1 and 2, with regression tests, before anyone reviews more links.
2. Fix findings 3 to 7 and add the three missing safeguard tests.
3. Add a time limit per request. Then retest newspaper search and photo comparison on the real index.
4. Save location decisions to the journal.
5. List pending links for the 641 records that the questions already find, using `neighbours(review=True)`. They need analysis permission first. If there are almost none, stop work on the graph for these questions.
6. Otherwise review those links and test on new questions. The 95 will have shaped the selection and serve only as a regression set.

Turn the graph on only when it finds supported sources that the two-hop text search misses, judged by a reviewer who does not know which method found them.
