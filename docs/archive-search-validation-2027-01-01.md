# Dated search and blind benchmark readiness

1 January 2027

**Keep G0 as the reference and hold the merge.** Ingestion03A recovered all 14 historical misses and preserved all 65 required abstentions. The candidate took roughly twice as long as the dated branch at median staff latency. Bench03A found identical evidence with graph expansion off and on across 97 development questions. The independent sample yielded zero qualified questions, leaving the effect on blind retrieval accuracy open.

## Dated decisions

Dates01 established two controls on the same 88 labelled cases. The earlier comparison supplied one candidate per query at zero hops without issue metadata. Repeated wording and overlap with development examples limit generalization. Ingestion03A scored the same decisions with a patched build based on `6bea00c`. The [reconstructed candidate](../experiments/dated-ingestion.patch) includes the dated branch changes and trial tests relative to db5c4fc and fe69f89. The original run tested an isolated installation. Production activation remains pending.

Count `text` and `issue` as dated answers. Treat `undated` and `other` as context. An empty response also abstains. A positive requires supported dated evidence. A negative requires abstention even when the interface offers useful context.

| Version | Hits / 23 | Misses | False answers / 65 | Correct abstentions | Correct / 88 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Historical control db5c4fc | 9 | 14 | 2 | 63 | 72 |
| Dated branch 6bea00c | 23 | 0 | 33 | 32 | 55 |
| Ingestion03A | 23 | 0 | 0 | 65 | 88 |

Paired checks found zero lost hits against either control. The candidate corrected both historical false answers and all 33 branch false answers. Its output comprised 23 text answers, 37 undated results, 10 other results and 18 empty responses. The 47 contextual results explain how a search can abstain while still returning evidence. No candidate answer exercised the issue category on this set.

Ten supplemental probes stayed outside the 88. The historical control recorded one hit, one miss, three false answers and five abstentions. The branch recorded two hits, three false answers, two abstentions and three unclassified outcomes. The candidate recorded two hits and eight abstentions. Keep the unclassified outcomes visible when comparing totals.

## Response time and cutoff behavior

Each path contributed 88 observations per version and graph setting. Times are milliseconds from the Ingestion03A comparison. Each cell gives median / 95th percentile. Switching on the graph left all three sets of decision counts unchanged.

| Version | Staff off | Replay off | Staff on | Replay on |
| --- | ---: | ---: | ---: | ---: |
| Historical | 32.4 / 49.0 | 24.95 / 44.2 | 41.85 / 68.6 | 35.9 / 47.1 |
| Dated branch | 40.1 / 63.9 | 33.75 / 51.9 | 57.55 / 87.9 | 45.55 / 64.6 |
| Candidate | 76.9 / 103.7 | 80.3 / 99.9 | 108.4 / 129.5 | 86.3 / 102.2 |

With the graph off, the candidate added 36.8 ms to the branch staff median and 46.55 ms to the replay median. These measurements cover the labelled workload. Larger synthetic pools exercised a separate ordering risk when many distractors precede relevant evidence.

Both text and undated targets passed the 40-result cutoff checks with 39, 40, 45, 127, 128 and 321 distractors. At 127 and 128 distractors the run recorded 416 and 418 observation reads respectively. At 321 distractors it recorded 804 reads for 322 distinct observations. The recorded previous and current timings for this largest pool show the effect of batching.

| Target | Previous staff ms | Staff ms | Previous replay ms | Replay ms |
| --- | ---: | ---: | ---: | ---: |
| Text | 3086.4 | 1100.9 | 3311.1 | 1064.7 |
| Undated | 2898.5 | 1206.3 | 3974.3 | 1154.5 |

These are individual trial timings. The previous trial has its own baseline separate from the two dated controls. The run also passed revoked ordering at 41, batch binding, scope checks and repeat backfill checks. Both legacy and versioned backfills reported zero writes on repetition.

## Evidence changes

Each cell counts affected inputs across all 98 cases, including the ten probes. Counts were identical in both graph settings. A case can gain one citation and lose another. Reordering compares only shared identities. A change to the first result's date classification requires a result on both sides. A card change counts only when the ordered identities stayed the same.

| Candidate compared with | Gained | Lost | Reordered | First classification changed | Cards changed |
| --- | ---: | ---: | ---: | ---: | ---: |
| Historical | 65 | 4 | 0 | 13 | 11 |
| Dated branch | 0 | 3 | 0 | 36 | 54 |
| Ingestion01G | 0 | 0 | 0 | 0 | 18 |

Within the 88 labelled cases the candidate gained evidence on 60 and lost evidence on one against the historical control. All three losses against the branch concerned supplemental probes. No supported hit was lost. Against Ingestion02D, all 196 ordered evidence lists matched exactly across the two graph settings. The stress table uses that same earlier trial for the previous times.

## Regression coverage

Ingestion03A recorded 592 discovered tests in the larger suite, with 591 passes and one skip in 123.702 seconds. The skipped passage batch geometry comparison requires an isolated PostgreSQL database. The smaller suite passed 14 of 14 in 1.279 seconds. Both system checks reported zero issues. Focused runs can overlap discovery, so adding their counts would overstate unique coverage.

The score log also recorded parity on 196 older results, four routes and 20 challenges. The graph comparison group passed 18 tests, including numeric directory retry with identifier and year preservation and numeric issue date handling with quick retry. The graph policy group passed eight tests. Context and search checks passed 20 and nine respectively. The synthetic trial passed in 83.506 seconds. Its withdrawal, restoration and ablation checks exercised evidence changes separately from the later development comparison. The retry checks establish behavior on fixtures. The timing summaries provide no per-query retry frequency.

## Graph comparison

Bench03A checked 778,506 entries across a scope of 96 fields. Initial ingestion wrote 3,266 and removed zero. The build recorded 428 observations and 764,084,224 bytes. Restore took 1,167.13 seconds and build took 590.60 seconds within a 3,256.97-second run.

| Measure | G0 | Full graph |
| --- | ---: | ---: |
| Development questions | 97 | 97 |
| Direct result slots returned | 679 | 679 |
| Questions with zero direct results | 5 | 5 |
| Further results | 0 | 0 |

The full graph contained 134 directed edges with revocation enabled. Staff and replay agreed across both modes, yielding 194 primary comparisons. The evidence comparison reported zero changes and zero incomplete cases. The direct counts include repeated evidence across questions. Five empty searches persisted in both modes. Identical results establish parity on these inputs while leaving the relevance of the returned evidence unscored.

## Independent sampling limits

The frozen sample targeted 15 passages per group. It retained 38 of 60 slots after checking a pool of 7,411 eligible rows.

| Group | Eligible rows | Provisional passages | Shortfall |
| --- | ---: | ---: | ---: |
| Captions and catalogues | 5,823 | 15 | 0 |
| Directories | 907 | 7 | 8 |
| Newspaper OCR | 658 | 15 | 0 |
| Reports and diaries | 23 | 1 | 14 |

The sampler skipped groups once full and recorded 922 copy or alias rejections overall. Consequently the difference between eligible and selected counts includes unexamined rows. In the still-open reports and diaries group, 22 of 23 failed copy or alias checks. The receipt combines both reasons. Located directory readings spanned 560 file and page combinations across 23 distinct files. A one-per-file rule caps this pool at 23 before other exclusions. Multiple parts can share an edition.

The research sample filled zero of 18 slots. Photographs, directories and documents each required four cases. Conflict, ambiguity and withdrawal each required two. Of three confirmed photo pairs, one was held and two overlapped prior events or families. Of 48 directory rows, examples accounted for 21 exclusions, comparisons for 14, unavailable editions for three and prior or held files for ten.

The 38 provisional passages yielded zero independent questions for this comparison. Bench03A recorded no independent qualification, blind score or deployment. Any later sample needs independent source bindings and labels with the original holds and event exclusions preserved.

## Reproducing the checks

1. Start with a disposable copy of `fe69f89`. The combined patch SHA-256 is `77d4274e6fb1f7bc67b497bb9a2e79dd5a32a515b38b706630596be2175081c0`. It changes 16 files. Reconstruction matched all 21 source and test hashes in the Ingestion03A receipt, including five unchanged files. The original wheel SHA-256 was `e3a90ad9d41ae91f0365fa97e1a051164d41893dcf7d4e7ae53b47b542986e31`. Use the same frozen inputs and separate expected labels for all three versions.
2. In an approved isolated test environment, discover both suites and record skips. After applying the experiment patch in isolation, run the focused cases in `tests/workbench/test_dated_search.py`, `tests/test_graph_comparison.py` and `tests/test_graph_policy.py`. Check repeated projection writes, retry inputs and cutoff ordering on both paths.
3. For each control, compare the candidate's decisions row by row. Count recovered and lost supported answers separately from corrected and newly introduced false answers. Verify that positive and negative totals reconcile to 23 and 65. Keep the ten probes separate and collect staff and replay timings independently.
4. For an authorized benchmark repeat, use `benchmarks/graph_comparison.py` with matched question order, access scope and source bindings. Compare ordered evidence within each mode between staff and replay, then across modes. Count further results separately. Record empty searches and incomplete pairs before interpreting changes.
5. Check independent qualification before computing a blind score. The frozen inputs and private receipts are required for an exact repeat. The aggregate tables support arithmetic checks without disclosing questions or evidence.

The implementation under test spans `web/ingest/postgres_projection.py`, `web/research/dated_observations.py`, `web/research/evidence_search.py` and `web/research/graph_search.py` under `src/archive_research/`. The figures above come from the Dates01 review, the Ingestion03A score, suite logs and verification receipt, and the Bench03A summary, execution log and sampling review.
