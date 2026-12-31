# Dated building and cost-centre search

31 December 2026 · Fixes the findings of the [numeric search audit](archive-numeric-search-audit-2026-12-31.md) and the two date errors in the [candidate review](archive-numeric-search-review-2026-12-31.md)

**This changes ordinary search with the graph off.** It affects only questions with a labelled building or cost-centre number. Rerun the 95 questions and 45 retries before release.

## What changed

- **Dates.** [stated_dates.py](../src/archive_research/web/research/stated_dates.py) reads ordinary German wording such as `1961 wurde …`, `15.05.1961`, `15. Mai 1961`, `Sommer 1961`, `seit 1961` and `(1961)`. Periods inside a date no longer end the passage. Citation offsets are unchanged.
- **Quantities.** A number before a capitalised noun or a unit is a quantity, unless a date word comes before it. `pro Jahr 1961 Geräte` is no longer a date, and `1500 Geräte` no longer conflicts with one.
- **Issue year.** The year in the text comes first. The issue year applies only when the passage states none. A 1974 article about 1961 is now found for 1961.
- **Questions.** Commas, brackets, `im Jahr`, `KSt.682`, `Nr. 682` and additional words no longer drop the number. If a question names several years, only the number is required.
- **Printed labels.** `KSt.682`, `KSt: 682`, `Kostenstelle Nr. 682` and a label broken across two lines are found.
- **Number boundaries.** Direct search and the directory route share one rule. `0412 - A`, `0412 / 1`, `0412 bis 0414` and `0412,1` are not `0412` in either. The graph route accepted all four before.

## Results on synthetic records

Six correct and four wrong pages were searched with four wordings of the same question. All four now return the six correct pages and no others. On `db5c4fc` this test fails for every wording.

| Suite | Result |
|---|---|
| Graph and directory | 44 passed |
| Workbench, including 8 new tests | 590 run, 588 passed, 2 skipped |
| Comparison | 18 passed |
| Directory semantics | 15 passed |
| Search isolation, outcomes and reviews | 14 passed |
| PostgreSQL integration | 16 passed |

The database was PostgreSQL 16. The new [wording tests](../tests/workbench/test_dated_search.py) run in the workbench suite. The [directory test](../tests/test_g1_directory.py) needs the PostgreSQL fixture.

## Limits

- The rules were written against invented sentences. Check them on real pages, above all on poor OCR.
- Unclear cases are rejected. `1961 Kollege Meier` reads as a quantity because a noun follows the number. Text without capitals needs a date word.
- A line break still ends a passage, so a date on the next line is not used.
- Two-digit years such as `15.5.61` are not read.
- A code such as `EF 1961` can still pass as a year.
- An issue year dates the mention, not the activity. The result does not yet show which of the two was used.
- Lettered buildings such as `Gebäude B` keep their previous direct search.
- The stricter number rule also applies when graph facts are imported. Rebuild an existing test graph.
