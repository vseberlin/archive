# Dated building and cost-centre search

31 December 2026 · Fixes the findings of the [numeric search audit](archive-numeric-search-audit-2026-12-31.md) and the two date errors in the [candidate review](archive-numeric-search-review-2026-12-31.md)

**The number decides. The year only labels and orders.** Search no longer tries to understand German dates. This changes ordinary search with the graph off, but only for questions with a labelled building or cost-centre number. Rerun the 95 questions and 45 retries before release.

## How it works

For `Kostenstelle 682 1961`, every result must contain exactly `682` with its label. Results then appear in this order, each with its label on the page:

| Label | Meaning |
|---|---|
| Jahr 1961 im Text | The asked year stands in the cited passage |
| Jahr 1961 nur aus der Ausgabe | The passage names no year, the newspaper issue is from 1961 |
| Ohne Jahresangabe | Neither names a year |
| Anderes Jahr als 1961 | The passage or issue names only other years |

- **One simple rule finds years.** It is `STATED_YEAR` in [question_search.py](../src/archive_research/web/research/question_search.py): any four digits from 1800 to 2099 that are not part of a longer number. An earlier version of this branch used a 48-line date module, which is removed.
- **The text comes before the issue.** A 1974 article about 1961 is found for 1961. An issue year dates the mention, not the activity.
- **Only the first two groups start follow-up searches,** and their targets must be dated the same way. The other two are context. They do not stop a checked directory row or reviewed link from reaching the same page.
- **The limits are unchanged:** ten direct results and three direct lookups. The second and third lookup screen the same expression, first for the asked year and then for the rest.
- **Each result records its basis** in `year.basis` as `text`, `issue`, `undated` or `other`. Staff and replay use the same value, and the comparison checks it on the rendered card.

Two corrections from the audit remain. Commas, brackets, `im Jahr`, `KSt.682` and `Nr. 682` no longer drop the number. Direct search and the directory route share one number rule, so `0412 - A`, `0412 / 1`, `0412 bis 0414` and `0412,1` are not `0412` in either.

## Results on synthetic records

- Four wordings of one question each return the six pages with the asked year first, then the undated page, then the other year. Pages with another number never appear.
- With 45 better-ranked pages from another year, the three pages from the asked year still come first.
- Ten questions without a labelled number gave identical traces to `f3a0a6b` on 600 random records.
- On the same records a dated question took 55–71 ms, against 32–35 ms before.

| Suite | Result |
|---|---|
| Graph and directory | 45 passed |
| Workbench | 592 run, 590 passed, 2 skipped |
| Comparison | 18 passed |
| Directory semantics | 15 passed |
| Search isolation, outcomes and reviews | 14 passed |
| PostgreSQL integration | 16 passed |

The database was PostgreSQL 16. Three existing comparison tests and one directory test expected the year to filter. They now check the order and the labels.

## For the [unified plan](https://github.com/vseberlin/archive/blob/main/docs/archive-unified-codex-plan.md)

- **Control.** The plan pins `db5c4fc` as the regex baseline. That commit rejects most ordinary date wordings, so an ingestion candidate would look better than it is. Measure against this version as well.
- **Scoring.** Count only `text` and `issue` as answers to a dated question. `undated` and `other` are visible context. Otherwise a correct abstention would be scored as a false answer.
- **Later.** Dates extracted at ingestion can replace `_year_basis` without changing the labels or the order.

## Limits

- A quantity can pass as the asked year, as in `pro Jahr 1961 Geräte`. The page then ranks too high, and the reader sees the sentence.
- Two-digit years, decades and OCR errors such as `l961` count as no year.
- A line break or sentence end still closes a passage, so a year in the next sentence is not used.
- If a question names several years, only the number applies.
- Lettered buildings such as `Gebäude B` keep their previous direct search.
- The stricter number rule also applies when graph facts are imported. Rebuild an existing test graph.
