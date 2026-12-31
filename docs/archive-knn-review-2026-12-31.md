# Can visual neighbours improve archive research?

31 December 2026 · Peer review of two offline experiments on 30 December · [Directory search tests](archive-directory-review-2026-12-31.md)

**Keep the original question and G0 search.** A suggested term sometimes surfaced a better passage. Making it mandatory lost 19 source identities across eight cases. We verified no new fact about an individual photograph. Neither experiment demonstrated a gain from graph traversal.

## How we selected terms

We reused the cached top 12 OpenCLIP neighbours of 320 photographs with known catalogue tags. We kept eligible neighbours with cosine similarity of at least 0.50. We excluded the query itself, duplicate images, matching numbered titles and inventory neighbours within 20 numbers, including between voters. We left gaps in the list. This heuristic can miss related photographs.

We used temperature 0.05 for the weighted votes and required at least three voters and support of 0.75 or higher. An independent recomputation matched all 1,133 qualifying votes. The frequency control proposed the same number of terms per photo, excluding the query and its series. For the technical comparison we restricted both methods to nine terms selected from the proposal distribution before checking the hidden tags.

| Selection | Photos covered | Suggested terms matching catalogue | Frequency control |
|---|---:|---:|---:|
| All qualifying terms | 287/320 | 1,052/1,133 (92.9%) | 1,008/1,133 (89.0%) |
| Nine technical terms | 23/320 | 17/25 (68%) | 3/25 (12%) |

Agreement measures how often a suggestion appears in the catalogue. Catalogue omissions, repeated terms and residual series overlap limit the conclusions. Only 7.2% of photos contributed to the technical comparison. Eight distinct follow-up examples qualified after excluding related cases. Seven of the eight suggestions matched a catalogue tag. This selected development panel cannot estimate general performance.

## What changed in search

Each experiment used the same eight photos and three queries per photo. Each query ran once with the graph off (G0) and once with the reviewed graph enabled (G1) on an isolated copy of the 14-collection index. The comparisons used the same search implementation, exclusions and limits in both modes. Neighbour suggestions supplied search words only. They created no graph links.

**Experiment A, terms alone.** We compared a common collection clue, a frequent control term and the suggested term. The suggested terms surfaced 83 additional source identities across ten collections, including three ordinary follow-ups. Both modes found them. This comparison confounds specificity with the method of choosing a word. Review of the underlying evidence established no additional fact about any of the eight photos.

**Experiment B, specific clues.** We compared the original identifier or clue with two expansions, one manual and one suggested. Counts below cover eight cases in one mode. Source identity is counted within each case. Fallback results are included in totals.

| Measure | Clue alone | Manual term + clue | Suggested term + clue |
|---|---:|---:|---:|
| Results | 48 | 48 | 38 |
| From fallback lookups | 0 | 32 | 15 |
| Added sources against clue alone | — | 9 | 9 |
| Sources lost if substituted | — | 9 | 19 |
| Document or newspaper hits | 16 | 15 | 15 |
| Additional documentary sources containing the clue | — | 1 | 1 |

Both expansions found the same extra newspaper page through the same fallback to a quoted identifier. In another case the suggested word surfaced a fuller passage on a page already found. Inspection of the two original scans supported historical context for the models. Neither reading identified a photographed specimen.

**Graph comparison.** All 24 paired traces matched in A and all 24 matched in B, including order. Checks covered both directions of 67 reviewed pairs and withdrawal. No result reached a reviewed endpoint. No dated directory route fired. These panels cannot tell us whether following a reachable link helps.

## Questions for review

1. Should suggested words appear only as optional follow-ups that preserve the original results? Test against equally specific manual terms on an independent panel.
2. How should the [search comparison](../benchmarks/graph_comparison.py) distinguish a new source, a better excerpt on an existing page and a retry that dropped the added word?
3. Can the passage extractor retain numbers after abbreviations such as `Nr.` and preserve drawing identifiers? In one case nine full titles carried the number while every selected span missed it. A separate match highlighted the tag and omitted the drawing number.

These are aggregate results from private runs. The source material, case keys, photo-level votes and operational scripts remain private. No metadata was adopted, no new features were extracted and no live search was changed.
