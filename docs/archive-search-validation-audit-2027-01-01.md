# Audit of offline passage review and dated search

1 January 2027 · [Reviewed commit 6997efb](https://github.com/vseberlin/archive/commit/6997efb099c6c6e41352ca35a09af58749b3de59) · [Search results](archive-search-validation-2027-01-01.md) · [Passage review](archive-passage-review-2027-01-01.md)

**Pause relationship annotation on both review screens. Keep G0 in use and hold the dated-search merge.** Selecting supporting text can change which entities the reviewer links. The dated candidate reproduced all 88 expected decisions, yet it can still assign the wrong year, quantity or activity. The commit publishes the candidate as an experimental patch. It leaves staff search unchanged.

## 1. Selecting evidence changes the relationship

**High priority for human review.** Reproduced in Chromium on both the [desktop](https://github.com/vseberlin/archive/blob/6997efb/experiments/templates/research_web/passage_desktop.html#L188-L205) and [mobile](https://github.com/vseberlin/archive/blob/6997efb/experiments/templates/research_web/passage_mobile.html#L151-L168) templates with invented data.

1. Use the [synthetic review fixture](https://github.com/vseberlin/archive/blob/6997efb/experiments/test_passage_review.cjs#L10-L23) with the text `1961 arbeitete Müller bei AEG.` and the matching character span.
2. Mark `1961` as Datum, `Müller` as Person and `AEG` as Organisation, in that order.
3. Set Von to Müller, Zu to AEG, Beziehung to `arbeitete bei` and Zeitbezug to 1961.
4. Select the words from `arbeitete` through `AEG` and press **Als Beleg für Verbindung**. Accept the relationship, wait for the local save, reload and unlock.

The selection changed from Müller → AEG with date 1961 to 1961 → Müller with no date. The verb stayed in place. Both screens still displayed **1961 → arbeitete bei → Müller** after reload.

The support button calls `list()`, which rebuilds all three selectors and restores their defaults. Update just the evidence preview when the support span changes. Add the sequence above to both browser tests and assert the stored endpoints, date and support span after reload and backup import. If anyone has already used this workflow, recheck those links against the source before scoring. The audit used no real reviewer answers.

## 2. A correct year can conceal a wrong fact

The [extractor](https://github.com/vseberlin/archive/blob/6997efb/experiments/dated-ingestion.patch#L247-L261) recognizes a run of digits followed by a noun. It can start after a thousands or decimal separator. It also treats `stellte` as production without checking the rest of the verb. These additional probes all received the expected year 1961.

| Synthetic passage | Candidate observation | Expected handling |
|---|---|---|
| Die Kostenstelle 682 produzierte im Mai 1961 1.500 Geräte. | 500 Geräte | 1,500 devices |
| Die Kostenstelle 682 produzierte im Mai 1961 1 500 Geräte. | 500 Geräte | 1,500 devices |
| Die Kostenstelle 682 produzierte im Mai 1961 1,5 Tonnen. | 5 Tonnen | 1.5 tonnes |
| Die Kostenstelle 682 stellte im Mai 1961 250 Arbeiter ein. | Production of 250 workers | Hiring, or abstain from assigning an activity |
| Gebäude 12 wurde wahrscheinlich im Mai 1961 eröffnet. | May 1961 with `uncertain=False` | Preserve the qualification |

These are [unreviewed observations](https://github.com/vseberlin/archive/blob/6997efb/experiments/dated-ingestion.patch#L332-L347). The risk arises if downstream code treats them as established facts. Parse the entire numeric expression once, retain its original span and abstain on ambiguous units or predicates. Score quantity, product, activity and uncertainty separately from the year. Avoid adding one exception per sentence.

## 3. A truncated date lets the issue year override the event

Ask `Gebäude 12 1961` on a synthetic WF-Sender page with key `WFS-1961-99-p099`. Use the sentence `Gebäude 12 wurde am 15. Mai 1962 eröffnet.` and vary only the printed date.

| Printed date | Result | Effect |
|---|---|---|
| `15. Mai 1962` | `other` | Correctly keeps the 1962 event as context |
| `15.` followed by two spaces and `Mai 1962` | `issue` | The inspected passage ends at `15`. The 1961 issue counts as an answer. |
| `15. Jun. 1962` | `issue` | The inspected passage ends at `Jun`. The 1961 issue counts as an answer. |

Without issue metadata, `15. Jun. 1961` returned `undated` for the same question. The [sentence boundary rule](https://github.com/vseberlin/archive/blob/6997efb/experiments/dated-ingestion.patch#L441-L449) and the date extractor recognize different forms. Once the year falls outside the passage, the [issue fallback](https://github.com/vseberlin/archive/blob/6997efb/experiments/dated-ingestion.patch#L514-L558) can admit it to the [follow-up search](https://github.com/vseberlin/archive/blob/6997efb/experiments/dated-ingestion.patch#L818-L838).

Use the same date spans for passage boundaries and extraction. Keep publication and activity dates separate. Test conflicting issue years, extra OCR whitespace and abbreviated months together. The original 88 cases exercised no issue-year answers.

## 4. What the benchmark establishes

The isolated replay matched the [published totals](archive-search-validation-2027-01-01.md#dated-decisions). Each case supplied one passage at zero hops. The first 88 [input pairs](https://github.com/vseberlin/archive/blob/6997efb/experiments/dated-ingestion.patch#L1148) matched the [earlier labels](archive-tagger-comparison-2027-01-01.md#5-all-passage-decisions) in order. The ten supplemental probes stayed separate.

| Decision path | Hits / 23 | Misses | False answers / 65 | Correct abstentions |
|---|---:|---:|---:|---:|
| Historical passage check, db5c4fc | 9 | 14 | 2 | 63 |
| Patched search without the dated reader | 23 | 0 | 33 | 32 |
| Patched search with ingestion observations | 23 | 0 | 0 | 65 |

The 65 abstentions comprised 37 undated results, 10 other-year results and 18 empty responses. Only five distinct query strings occur, including two spellings of the same cost-centre query. These are useful regression tests. They leave ranking, unseen OCR and relationship accuracy open. Also test the actual [policy setting](https://github.com/vseberlin/archive/blob/6997efb/experiments/dated-ingestion.patch#L826-L838) before enabling the candidate. Applying the patch alone leaves the weaker path available.

The [private comparison](archive-search-validation-2027-01-01.md#graph-comparison) reports 134 directed edges. G0 and G1 returned the same 679 direct slots, five empty searches and zero additional results across 97 development questions. Zero of 18 independent research cases qualified. The [reported staff median](archive-search-validation-2027-01-01.md#response-time-and-cutoff-behavior) with the graph off rose from 40.1 ms on the dated branch to 76.9 ms on the candidate.

**Next graph test.** Count how many questions reach an eligible starting record, encounter an approved edge, resolve a current target and display a new citation. Record the first exclusion reason at each failed step. Include a verified cross-collection path whose target omits the original search terms and a revoked counterpart. This separates missing coverage from traversal failures.

## Verification scope

The patch checksum matched the published SHA-256 and the patch applied cleanly in a disposable copy. All 32 repository guard tests, three passage-validation tests and two Node tests passed. A separate Chromium test reproduced the selector reset and persisted result in both layouts.

The date replay used the historical passage check and patched `run_topic` with in-memory candidates, with and without observations from `dated_observations.extract`. The private PostgreSQL installation, full suite, source holdings, graph traces and latency measurements were unavailable for independent replay. All new probes used synthetic text. This audit changes documentation only.
