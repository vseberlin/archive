# WF archive · Unified Codex plan

31 December 2026 · [Current search baseline](https://github.com/vseberlin/archive/commit/db5c4fcca39d31d1fe0d6c47d25b7b7542937ac5) · [Numeric search audit](https://github.com/vseberlin/archive/blob/51213a348f77524dcd9824027e33fea9d7bdd882/docs/archive-numeric-search-audit-2026-12-31.md) · [Graph review](https://github.com/vseberlin/archive/blob/51213a348f77524dcd9824027e33fea9d7bdd882/docs/archive-graph-link-fix-2026-12-31.md)

**Extract entities and the relationships stated in each source during ingestion.** At search time, interpret the question once, retrieve passages and follow supported links across collections. Measure recovered misses, independently supported answers and archivist time. Keep the existing release and G0 default throughout the pilot.

## 1. Freeze the comparison before changing code

Use a disposable PostgreSQL restore of the same 14 collections. Verify the permissions audit, mixed-media tests and current review ledger before processing private material. Keep journals isolated and originals read-only. Never move, rename, delete or rewrite holdings. Keep real queries, judgments and private evidence outside Git.

1. Pin [db5c4fc](https://github.com/vseberlin/archive/commit/db5c4fcca39d31d1fe0d6c47d25b7b7542937ac5) as the regex control, including its existing import rules, query parsing, retries and graph checks. Rerun it on the frozen snapshot. The [last full comparison](https://github.com/vseberlin/archive/blob/51213a348f77524dcd9824027e33fea9d7bdd882/docs/archive-numeric-search-review-2026-12-31.md#tests-and-observations) predates the numeric change. Preserve the older replay and its validator separately.
2. Recover **every recorded miss** from the private question, retry and review logs, including empty results, lost sources, wrong answers, failed paths and missing evidence spans. Save the original wording, allowed seeds, source revision, observed failure and case ID. Record the expected fact, citation or abstention separately for the scorer. Link duplicate cases across suites and count each once per panel. List unavailable cases explicitly and mark unresolved expectations as unjudged. Never substitute invented examples for the original misses.
3. Freeze the independent samples in section 4 before tuning. Hold OCR, corrections, permissions, approved links, visual candidates, ranking, search limits and hardware fixed. Extract the entire eligible input independently of the questions. Never pass the answer key, target IDs or expected paths to ingestion or retrieval.

## 2. Extract once per source revision

Start with one synthetic passage in the normal importer.

> Die Kostenstelle 682 produzierte im Mai 1961 insgesamt 1500 Geräte.

Store one production event with actor `Kostenstelle 682`, activity date `1961-05` at month precision, quantity `1500` and product `Geräte`. Bind each value to its actual words. In *pro Jahr 1961 Geräte*, store 1961 as the quantity per year. Leave its activity year unknown. Search both examples through staff and replay. A second identical import and either search must perform **zero source extractions**.

| Stage | Implementation |
|---|---|
| Read | Extend the existing [source adapter](https://github.com/vseberlin/archive/blob/51213a348f77524dcd9824027e33fea9d7bdd882/src/archive_research/web/ingest/graph_sources.py) and [projection](https://github.com/vseberlin/archive/blob/51213a348f77524dcd9824027e33fea9d7bdd882/src/archive_research/web/ingest/graph_population.py). Read eligible catalogue fields, validated captions, directory rows, corrected OCR, documents and supplied transcripts. Preserve page, column, scan box and time boundaries. |
| Extract | Use one local German-language pipeline for sentence boundaries, dates, roles and relations. Reuse trusted structured fields and exact identifier checks. Pin the chosen extractor, weights and settings. Try a local relation model such as GLiNEREL only if the existing tools leave gaps. Record failures or unavailable models explicitly. Avoid a new regex for each missed sentence. |
| Represent | Store typed mentions of people, organisations, brigades, departments, buildings, cost centres, equipment variants and report references. Record directed relations such as *caption describes photo*, *directory lists department in building*, *department tested equipment* and *report cites report*. Keep event arguments together. A shared label alone proves no relationship. |
| Cite | Retain original spelling, normalized value, source ID, field, revision, exact offsets and locator, relation endpoints, date role and precision, negation, uncertainty, extractor version, confidence and review status. Keep issue, catalogue, effective and activity dates distinct. Leave missing roles unknown. Model output is a lead until source checks or an existing approval support it. Never let a model approve its own link or change catalogue data. |
| Maintain | Write a private derived index through the [normal import transaction](https://github.com/vseberlin/archive/blob/51213a348f77524dcd9824027e33fea9d7bdd882/src/archive_research/web/ingest/import_graph.py#L182-L248). Key reuse by source, revision, dependencies and extractor settings. Backfill once. Refresh only changed inputs and dependent links in both directions. Revoke stale evidence and invalidate caches immediately. Preserve rejections and valid approvals. |

**Keep extraction out of the request path.** [Current validation](https://github.com/vseberlin/archive/blob/51213a348f77524dcd9824027e33fea9d7bdd882/src/archive_research/web/ingest/import_graph.py#L250-L267) calls `_facts` again. Separate extraction from validation. Verify stored spans, hashes, current revisions, permissions and review decisions without rerunning the language model. Missing or stale observations cannot support a claim. Use permitted full text as fallback and record the coverage gap.

Use one [search implementation](https://github.com/vseberlin/archive/blob/51213a348f77524dcd9824027e33fea9d7bdd882/src/archive_research/web/research/question_search.py#L829-L868) for staff and replay. Parse the question once into the same types. Retrieve candidates from the indexed mentions, relations and existing full-text index under one budget. Validate the specific passage that supports each result. Share identifier normalization between direct search and [directory discovery](https://github.com/vseberlin/archive/blob/51213a348f77524dcd9824027e33fea9d7bdd882/src/archive_research/web/research/directory_evidence.py). Preserve exact numbers, leading zeroes, variants and date constraints through retries. Keep free-text search available. Never relax a dated identifier to the label alone. Follow a verified link by ID or the new clue without requiring the original terms at every hop. Keep the original question and the full citation path visible.

## 3. Replay the known misses first

Run the complete private miss list and the following development regressions through all four conditions in section 4. Preserve passing neighbours as controls. Never count a tuned example as independent evidence of improvement.

| Case family | Required result |
|---|---|
| [German dates and quantities](https://github.com/vseberlin/archive/blob/51213a348f77524dcd9824027e33fea9d7bdd882/docs/archive-numeric-search-audit-2026-12-31.md) | Recognize *15. Mai 1961* before or after the subject and *15.05.1961*. Keep the complete date in the citation. Reject a 1962 opening as a 1961 event even in a 1961 issue. Test 50, 1500 and 2000 as quantities. |
| Exact identifiers | `Kostenstelle 682 1961`, `Kostenstelle 682, 1961`, `Kostenstelle 682 (1961)` and *im Jahr* variants must retain both constraints. Reject 999 in 1975. Both routes must distinguish `0412` from `412`, `0412 - A`, `0412–A`, `0412 / 1`, `0412,1` and `0412 bis 0414`. |
| [Two real development questions](https://github.com/vseberlin/archive/blob/51213a348f77524dcd9824027e33fea9d7bdd882/docs/archive-numeric-search-review-2026-12-31.md#tests-and-observations) | Preserve the supported affiliation. Revisit the missed abbreviated article using independent, period-specific evidence. Without it, report an unresolved lead. Never invent the omitted number. |
| [Passages and variants](https://github.com/vseberlin/archive/blob/51213a348f77524dcd9824027e33fea9d7bdd882/docs/archive-knn-review-2026-12-31.md#questions-for-review) | Recover the drawing number after `Nr.` in the checked span, including the nine title cases. Test OCR splits, bylines, namesakes, report references and equipment suffixes. Separate a better excerpt from a new source. |
| [Cross-collection path](https://github.com/vseberlin/archive/blob/51213a348f77524dcd9824027e33fea9d7bdd882/docs/archive-directory-review-2026-12-31.md#a-case-reviewers-can-trace) | With no direct hit for `Gebäude B 1965`, follow the checked Prüffeld row, KSt `0412`, to the independent M7 report. Cite both sources. The activity location stays unknown. Vary row order, conflicting boxes, year reuse, copies, corrections, missing grants and withdrawal. |

For each case show the regex result, ingestion result, first failed stage, supporting spans, verdict and review time. Trace source binding → extraction → retrieval → link validation → displayed answer. Keep fixed successes, recovered misses, remaining misses and new regressions in separate counts. Record how often a fallback drops a clue. A timeout is a failure. A correct abstention requires an independently labelled reason. Publish only aggregate results and synthetic examples.

## 4. Benchmark extraction and research separately

### Run the same questions four ways

| Source processing | Graph off | Graph on |
|---|---|---|
| Current regex baseline | Existing G0 | Existing G1 with reviewed links and directory discovery |
| Ingestion candidate | Indexed observations and full text, zero graph traversal | Same observations and full text plus supported G1 traversal |

The primary comparison is ingestion versus regex with G1 enabled. Compare the graph-off pair to measure the change in direct search. Compare across the candidate row to isolate graph benefit. If question parsing changed, replay changed answers with the same parsed constraints on both indexes to distinguish query fixes from facts recovered at ingestion. For each claimed gain, disable the decisive observation or link in a sandbox copy and record any independent alternative. Give no extraction credit to an answer recovered by query normalization alone.

**Extraction quality.** Start with 60 blind, independently labelled passages or rows, 15 each from captions and catalogues, directories, newspaper OCR and reports or diaries. Sample before seeing output and retain examples with no facts. Mark exact mentions, types, normalized identifiers, relations, argument roles, dates and evidence spans. Compare existing regex outputs and the candidate on the same text. Report precision, recall and F1 with raw counts for mentions and relations separately. Score mentions by span, type and normalized value. Credit a relation only with the right type, endpoints, direction, applicable date and supporting spans. Where one method emits no proposals, show zero coverage and mark precision undefined. Report missing coverage and ambiguous labels separately.

**Research quality.** Freeze 18 real cases from independent archival citations. Exclude development cases, related events and copy families from both blind samples. Freeze the questions and permitted clues separately from the answer key. The previous selection filled [0 of 18](https://github.com/vseberlin/archive/blob/51213a348f77524dcd9824027e33fea9d7bdd882/docs/archive-numeric-search-review-2026-12-31.md#questions-for-peer-review). Report any shortfall and keep incomplete results provisional.

| Cases | Evidence required |
|---|---|
| 4 photos | TFA photo through a confirmed WF-Sender caption to a dated unit or equipment detail |
| 4 directories | Building or cost centre through a dated row to an activity in Brigadebücher or WF-Sender |
| 4 documents | Report reference or exact equipment variant across collections to a documented test, date or responsible unit |
| 6 controls | Two date or code conflicts, two ambiguous identities or variants and two withdrawn or inaccessible links |

Every positive must cross collections. At least six must require two hops and end without the original terms, including two without direct hits. Award one point only for a supported answer with all required citations. Blind method and rank. Report correct answers out of 12, false answers out of six, paired gains, losses, unsupported claims and archivist minutes. Score leads and corroboration separately.

**Regression and cost.** Run the original 95 questions in all four conditions. Compare the 45 quick retries separately with zero hops. Check staff and independent replay against each other. For each method, compare the full G1 import with an independent 13-unit build followed by Brigadebücher as unit 14. These incremental runs check equivalence and add no scored conditions. Require identical ordered evidence and paths for full and incremental builds of each method. Revoke a grant, confirm both directions disappear and verify restoration. Report import time, repeat work, storage, candidate coverage, median and p95 search latency, failures and review time.

## 5. Decide from the evidence

- Audit the [331,248 fields without a verified master](https://github.com/vseberlin/archive/blob/51213a348f77524dcd9824027e33fea9d7bdd882/docs/archive-numeric-search-review-2026-12-31.md#questions-for-peer-review) by collection and reason. Distinguish legitimate exclusions, missing bindings, clipped passages and extraction misses. Report the same counts for both methods. Keep access rules fixed. Report input gaps separately from algorithm errors without dropping affected cases.
- Recommend ingestion only if it recovers verified misses and improves held-out relation recall without reducing precision or losing verified answers. Require no new unsupported claims, false control answers or access leaks. Report the trade-off in import cost and reviewer effort. With too few scorable examples, report counts and defer the decision. Keep the regex control available for rollback.
- Recommend G1 separately only with a verified independent two-hop gain over the same graph-off method, no lost answers, passing access and parity tests, and p95 within 30 seconds for full research and 12 seconds for quick retries.
- Return a short decision table, the private case-by-case comparison, input hashes, reproducible commands and rollback steps. **Stop before deployment, catalogue writes or automatic identity merging.**

## Standing constraints and later work

Reuse the existing PostgreSQL store and graph switch. Keep 10 direct results, three direct lookups, three starting parents, two hops, six lookups per hop, 40 eligible candidates per lookup and three additional sources. Preserve the corresponding graph-off results and their order when enabling the graph. Check the rendered parent links, warnings and citations on their own result cards.

Check staff research and automated analysis independently before using derived observations. Check export permission separately. Unknown uses stay blocked. Test a mixed Mediathek unit, including restricted documents and video, in a separate sandbox. Test unchanged imports, interruption and rollback, review conversion, grant rotation and withdrawal. Send only material exceptions for review.

Source-level extraction belongs in this pilot. G2 can later resolve identities across sources. G3 can add spatial evidence. Keep visual retrieval, kNN suggestions, external references, portrait matching and new audio or video processing fixed or outside this comparison.
