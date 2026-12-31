# Review of dated search and cross-collection evidence

31 December 2026 · Follow-up to [approved graph links and directory search](archive-graph-link-fix-2026-12-31.md)

**Keep G0 active.** The candidate removes generic results from two development questions. The graph added no evidence on those questions. We also reproduced two errors in the new date check. The independent panel is still empty. This review covers the candidate code and private offline observations. No release or graph activation took place.

## What changed since aee9b2e

[Shared search](../src/archive_research/web/research/question_search.py) now treats a dated, numeric building or cost-centre question as one constraint. The retry searches the expanded and abbreviated label with the original digits, including leading zeroes. It can omit the year from retrieval because screening can obtain it from a bound issue page. Screening rechecks the corrected text, labelled number and year. Short requests keep the previous eligibility rule for a quick retry. [Graph search](../src/archive_research/web/research/graph_search.py) passes the row into the same passage check. Reviewed links and directory starts still have their own proof requirements.

The code uses the existing directory grammar and issue-page convention. It adds no archive unit list, grant, graph import rule or catalogue enrichment. The date and reach experiments below were offline diagnostics. Their candidate years never entered the application.

## Two reproducible errors to review first

The following three synthetic calls exercised the candidate's actual `scopes` function without a database. The first two results are wrong. They are outside the passing regression assertions.

| Query | Passage | Observed | Expected |
|---|---|---|---|
| Kostenstelle 682 1961 | Die Kostenstelle 682 produzierte pro Jahr 1961 Geräte. | Accepted | Reject. The number is annual output. |
| Gebäude 12 1961 | Gebäude 12 fertigte im Mai 1961 insgesamt 1500 Geräte. | Rejected | Accept. The month establishes the year and 1500 is a quantity. |
| Gebäude 12 1961 | Gebäude 12 fertigte im Mai 1961 insgesamt 50 Geräte. | Accepted | Accept. Only the quantity changed. |

In a configured test process, call `bool(list(search.scopes(passage, [query], [])))` with `question_search` imported as `search`. In `_year_matches`, the expression matching a year after *Jahr* also matches *pro Jahr*. The conflict check runs first and treats a separate four-digit quantity as a second year. Review how to distinguish these contexts while continuing to reject mixed dates, numeric extensions, code ranges and unsupported dates. Separately check whether an issue year should support only the date of the mention when the activity itself is undated.

## Tests and observations

- The installed candidate suites recorded 690 successful executions including repeats. One database-only test skipped in the general workbench suite passed in the separate PostgreSQL fixture. See [comparison tests](../tests/test_graph_comparison.py) and [directory integration](../tests/test_g1_directory.py). Public fixtures use substituted identifiers and invented passages. The real questions, individual results and review decisions remain private.
- A separate synthetic check covered eight scenarios. A checked directory entry could reach a report with a matching department and labelled number. Alias alone, a byline and a conflicting year did not establish the report path. Withdrawing and restoring the support removed and restored the path. Without a starting row the path was absent.
- On the frozen 14-collection copy, two development questions previously returned the same ten generic results. After the change both G0 and G1 returned one correct page for one question and no direct result for the other. The page supports an affiliation only. The missed article used an abbreviation without the required number. All four staff results matched replay. The observed staff times were 85–136 ms versus 905–1,001 ms previously. Four observations cannot establish a general speedup.
- The previous full comparison used 95 questions and 45 retries **before** the numeric change. Its G0 and G1 results agreed on all 95. No full post-change comparison has run. The later diagnostics reused earlier traces and did not rerun searches.

### How far could additional dates reach?

An earlier audit found zero overlap between 641 distinct direct results and the endpoints of 2,143 proposed organisation pairs. To check whether missing dates could split common labels, we compared existing source-bound mentions across collections.

| Stage | Result |
|---|---:|
| Indexed text rows screened | 761,039 |
| Fields with eligible source bindings | 426,915 |
| Prior mentions verified again | 199,666 |
| Additional fields with a candidate year | 8,236 |
| Label, type and year groups across collections before adding candidate years | 0 |
| Groups after adding candidate years in memory and checking copies, dismissals and aliases | 97 |
| Groups with a mention in an eligible starting citation | 1 |
| Groups with a matching second clue under the diagnostic rules anywhere | 0 |

All extra years came from catalogue fields. The same descriptive date repeated in a payload and its metadata counts once. A catalogue date can describe a photograph or a document without dating the activity. The 97 groups comprise 52 person, 28 organisation, 8 brigade, 7 department and 2 equipment-type groups. A group is a possible overlap. It establishes neither identity nor a traversable link.

Of 233 distinct possible starting records, 132 had a matching field and usable citation window. Of these, 37 contained a prior mention inside the window. Only one of the 37 also had a new year. The single overlap with the 97 groups came from an organisation mention on an **already dated** starting record. Its possible counterpart gained a candidate year. No new year on the starting side reached such a group.

The second-clue test required a shared printed organisation, department, brigade, labelled cost centre, building or report reference on both sides. It excluded clues of the same type as the primary mention, overlapping or nested strings, spans exceeding 140 characters and common sentence or column boundaries. Both clues on a starting record had to lie inside one cited passage for the scoped count. The check did not resolve synonyms or inspect page layouts. Zero qualifying groups under these rules leaves open how many real connections a different method could substantiate.

## Questions for peer review

1. Can date screening distinguish a stated year from a quantity in the examples above, without weakening correction, range and mixed-year checks?
2. Which losses are attributable to source binding or clipped reading order? The audit excluded 331,248 fields without an independently verified Master. Some exclusions are legitimate. Investigate representation identity before widening access.
3. Would independently documented abbreviations, reference numbers or edition-specific department names recover real paths? Keep weak lexical matches and visual neighbours provisional.
4. Is the benchmark independent enough to detect gains? **0 of 18** cases have qualified. The planned split is four photos, four directory cases, four documents and six abstention controls. Select from independent citations before inspecting ranks. Exclude prior examples, shared events and copies. Freeze questions separately from the answer key. Require six two-hop positives whose final passage lacks the original terms, including two without direct hits.

Keep all misses in the comparison. Report gains, losses, unsupported claims and timings. Repeat each gain with the decisive link disabled. Require full and incremental agreement, staff and replay parity, preserved access decisions and a verified independent gain before recommending activation.

## Reproducing the portable checks

With the application and web dependencies installed, run from the repository root in separate processes.

```sh
python -B -m tests.test_graph_comparison
python -B -m unittest tests.test_wf_graph
```

The [directory test setup](archive-directory-review-2026-12-31.md) describes the disposable PostgreSQL fixture. Confirm discovery of `test_numeric_question_retries_on_exact_label_and_number` in both graph settings. The private corpus results are aggregate observations and cannot be reproduced from the public fixtures alone.
