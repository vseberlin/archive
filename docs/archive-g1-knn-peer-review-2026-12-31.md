# G1 directory discovery and visual kNN review

31 December 2026 · [Reviewed commit 4b1b0ac](https://github.com/vseberlin/archive/commit/4b1b0ac9046427a3519792827b58506e1f4c9bf5) · [Directory tests](archive-directory-review-2026-12-31.md) · [Visual neighbour experiments](archive-knn-review-2026-12-31.md)

**Keep G0 as the default.** G1 can now reach a report through a dated directory entry without a direct text hit. Ordinary graph traversal still checks for the original search terms at the destination. An upgrade can also make previously approved links disappear. Resolve that regression before rebuilding a reviewed index.

## What the new route proves

In the [synthetic example](https://github.com/vseberlin/archive/blob/4b1b0ac9046427a3519792827b58506e1f4c9bf5/tests/test_g1_directory.py#L100-L138), `Gebäude B 1965` finds two checked rows. Only *Prüffeld, KSt 0412* supports the second hop to the M7 report. The report omits the building and year from its text. Independently supplied metadata establishes the year. The evidence supports an activity by the department. Its location remains unknown.

The [directory parser](https://github.com/vseberlin/archive/blob/4b1b0ac9046427a3519792827b58506e1f4c9bf5/src/archive_research/web/research/directory_evidence.py#L7-L15) requires the whole query to match a building or cost centre and year. Adding ordinary question wording, as in `Was geschah im Gebäude B 1965?`, bypassed this route. In a separate [ordinary graph check](https://github.com/vseberlin/archive/blob/4b1b0ac9046427a3519792827b58506e1f4c9bf5/src/archive_research/web/research/graph_search.py#L252-L285), the filter accepted a candidate linked through *Werk für Fernsehelektronik* when its passage repeated `SRS 461`. Removing that identifier caused the filter to reject the same link.

For verified relationships, fetch the bound destination and validate the specific link, permissions, source revision and citation at each hop. Keep the question in the trace and the existing word checks for ordinary text search. Test a photo linked to a confirmed caption and a report linked by an exact identifier.

## Findings to turn into regression tests

### High priority

1. **An unchanged approval disappears after upgrade.** On [c46aaec](https://github.com/vseberlin/archive/commit/c46aaec78a3ae43010c00cff926e5b5bb21405b5), approve an ordinary organisation link between two documents. Give one document a metadata year of 1965 before approval. With directory context disabled, both directions disappeared on upgrade and stayed absent after recomputing the index facts. The control without a year retained both directions. [Source construction](https://github.com/vseberlin/archive/blob/4b1b0ac9046427a3519792827b58506e1f4c9bf5/src/archive_research/web/ingest/graph_sources.py#L206-L210) adds `metadata_year` to the [mention proof](https://github.com/vseberlin/archive/blob/4b1b0ac9046427a3519792827b58506e1f4c9bf5/src/archive_research/web/ingest/graph_population.py#L51-L59), changing the [pair review key](https://github.com/vseberlin/archive/blob/4b1b0ac9046427a3519792827b58506e1f4c9bf5/src/archive_research/web/ingest/import_graph.py#L287-L306). Preserve reviews for demonstrably unchanged evidence or flag affected pairs for re-review. Changing the underlying year must invalidate the old approval.
2. **Row order hides the only complete path.** Put Messlabor and Fertigung before Prüffeld on the same scan. Only Prüffeld leads to M7. The report disappeared, with zero truncations recorded. Moving Prüffeld first restored it. [Question search](https://github.com/vseberlin/archive/blob/4b1b0ac9046427a3519792827b58506e1f4c9bf5/src/archive_research/web/research/question_search.py#L679-L707) spends two of three display slots on starting rows before testing their links. Explore up to the existing parent limit, prefer complete paths, then apply the display cap. Preserve G0 results and log omitted candidates.
3. **One disputed box suppresses unrelated rows.** Give the Messlabor box two checked readings with different departments in the same building and year. The independent Prüffeld row and M7 both disappeared. [Directory lookup](https://github.com/vseberlin/archive/blob/4b1b0ac9046427a3519792827b58506e1f4c9bf5/src/archive_research/web/research/directory_evidence.py#L59-L84) discards the entire batch on a conflict. Withhold the disputed region and retain independent rows. Repeat with the conflict across a batch boundary.

### Medium priority

4. **Near matches can create a false link.** The [matcher](https://github.com/vseberlin/archive/blob/4b1b0ac9046427a3519792827b58506e1f4c9bf5/src/archive_research/web/research/directory_evidence.py#L7-L8) rejected `0412-A` but accepted `0412–A` with an en dash. The [department check](https://github.com/vseberlin/archive/blob/4b1b0ac9046427a3519792827b58506e1f4c9bf5/src/archive_research/web/research/directory_evidence.py#L87-L94) accepted `Anderes Prüffeld` for `Prüffeld`. Test both dash forms and longer department names alongside the exact positive case.
5. **The rendered citation can be wrong while comparison passes.** With the expected context unchanged, [capture_staff](https://github.com/vseberlin/archive/blob/4b1b0ac9046427a3519792827b58506e1f4c9bf5/benchmarks/graph_comparison.py#L28-L59) accepted HTML linking M7 to Messlabor and HTML missing the parent link entirely. Check the actual parent URL, fields and warning within the corresponding [rendered section](https://github.com/vseberlin/archive/blob/4b1b0ac9046427a3519792827b58506e1f4c9bf5/src/archive_research/web/templates/research_web/full_evidence.html#L1-L16). Both altered versions should fail.

## Research benchmark

The [independent selection](archive-directory-review-2026-12-31.md#real-data-limits) filled **0 of 18 cases**. After exclusions, 1,169 directory rows and 8,146 newspaper fields shared no year in that comparison. No pair reached the matcher. There is no accuracy estimate.

1. Count eligible sources across all 14 collections by year, site and relationship type, including shared identifiers. Show where permissions, missing metadata and exclusions remove potential links.
2. Freeze 12 independently documented positives split evenly between photos, directories and report references, plus six controls. Require six two-hop cases whose final passage omits the original terms, including two with no direct hit. Keep target answers and citations hidden from search. Count every miss.
3. Compare G0 with full and incremental G1 builds. Score supported facts, correct citations, required abstentions and lost G0 evidence. Disable the supporting link to verify each claimed gain. Check that the 67 previously reviewed pairs still work in both directions where approval remains valid. Repeat the 95-question regression and 45 retries before rollout.

## Where kNN helps

The [reported OpenCLIP neighbour votes](archive-knn-review-2026-12-31.md#how-we-selected-terms) agreed with catalogue tags on 92.9% of suggestions versus 89.0% for frequency. Nine technical terms yielded 17/25 versus 3/25, covering only 23 of 320 photos. This warrants a larger independent test.

Across eight development cases, substituting the suggested expansion gained nine sources and lost 19. Manual and suggested expansions found the same extra newspaper page after fallback dropped the added word. Neither verified a new fact about a photographed specimen. No query reached a reviewed graph endpoint.

**Keep suggestions optional.** Preserve original results and compare equally specific manual and kNN follow-ups against a quoted-identifier-only control at equal lookup budgets. Record new sources, improved passages and retries that dropped the suggestion separately. Add a passage test for `Zeichnung Nr. 4711`. The [evidence scope](https://github.com/vseberlin/archive/blob/4b1b0ac9046427a3519792827b58506e1f4c9bf5/src/archive_research/web/research/question_search.py#L157-L182) ended at `Nr` in a synthetic check even though the displayed excerpt retained the number.

## Verification scope

All 15 directory graph tests passed. The 13 comparison tests also passed with Django setup bypassed and the comparison logic loaded in isolation. The review probes used synthetic records, in-memory lookups and altered HTML. The upgrade check compared both revisions with the same review decisions. The PostgreSQL integration suite, private archive selection and kNN experiments were not independently rerun.
