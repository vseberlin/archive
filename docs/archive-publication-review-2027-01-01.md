# What reached main in the last two days

**The graph-link fix was merged. The dated-search branch remained separate.** G0 remains the reference for staff searches. Source publication alone does not activate a graph, install a release, convert existing reviews or accept a proposed reading.

This review covers 30 December 2026 at 20:00 through 1 January 2027 at 20:00 CET, before this publication. The [comparison from the preceding baseline to the reviewed tip](https://github.com/vseberlin/archive/compare/c46aaec...fe69f89) contains eight reachable commits, seven on the first-parent path, and one merge. The net change touched 22 files with 2,118 lines added and 76 removed. The GitHub pull request search for updates since 30 December returned no matches. The evidence for integration is the commit graph. The linked reviews record test and release decisions. No formal pull request approval was established.

## Commit history

All times are Berlin time. The 30 December baseline at 10:20 precedes the window. It introduced permission checks and incremental graph imports. Its [comparison](archive-graph-review-2026-12-30.md) found equal full and incremental output, no reachable reviewed links on 95 questions and a retry timing overrun.

| Date and time | Commit | What entered the history | Decision or remaining limit |
|---|---|---|---|
| 31 Dec 09:31 | [4b1b0ac](https://github.com/vseberlin/archive/commit/4b1b0ac) | Opt-in dated directory discovery, tests and two reports | [Directory route](archive-directory-review-2026-12-31.md) demonstrated on a fixture. [Visual suggestions](archive-knn-review-2026-12-31.md) remained optional. |
| 31 Dec 09:49 | [e2b689c](https://github.com/vseberlin/archive/commit/e2b689c) | [Peer review](archive-g1-knn-peer-review-2026-12-31.md) | Identified lost approvals on upgrade and a limit on following links. Documentation only. |
| 31 Dec 10:05 | [9739e80](https://github.com/vseberlin/archive/commit/9739e80) | Branch implementation of reviewed traversal and changes to grant handling | Entered main through the next merge. The merge modified nine files relative to this branch tip. |
| 31 Dec 10:26 | [aee9b2e](https://github.com/vseberlin/archive/commit/aee9b2e) | Merged `fix/graph-links` with [review conversion and citation safeguards](archive-graph-link-fix-2026-12-31.md) | Accepted in source. Permanent conversion of reviews and graph activation remained separate decisions. |
| 31 Dec 22:15 | [db5c4fc](https://github.com/vseberlin/archive/commit/db5c4fc) | Preserved numeric building and cost-centre constraints across retries | [Tests and open errors](archive-numeric-search-review-2026-12-31.md). This is the historical control for the dated trial. |
| 31 Dec 22:32 | [51213a3](https://github.com/vseberlin/archive/commit/51213a3) | [Numeric search audit](archive-numeric-search-audit-2026-12-31.md) | Documented German date and punctuation failures, including with G0. |
| 31 Dec 22:56 | [f3a0a6b](https://github.com/vseberlin/archive/commit/f3a0a6b) | [Extraction and benchmark plan](archive-unified-codex-plan.md) | Proposed a controlled comparison. The plan retained G0 and independent qualification requirements. |
| 1 Jan 01:26 | [fe69f89](https://github.com/vseberlin/archive/commit/fe69f89) | [German tagger comparison](archive-tagger-comparison-2027-01-01.md) | No dependency added. Component diagnostics leave end-to-end benefit open. |

## What remains open

- At review time [fix/dated-search at 6bea00c](https://github.com/vseberlin/archive/commit/6bea00c) and main each had two commits after their shared ancestor `51213a3`. The branch recovered all 23 supported dates but produced 33 false answers in 65 negative cases. The [isolated ingestion experiment](archive-search-validation-2027-01-01.md) corrected those decisions at higher latency. Its code is supplied as a patch for isolated testing. No application files change in this publication.
- Graph expansion left ordered evidence unchanged across 97 development questions. Zero of 18 independent research cases qualified. A blind accuracy claim would be premature.
- The [passage review](archive-passage-review-2027-01-01.md) still requires human comparison with originals. The 38 provisional passages, 14 additional diary candidates and alternative annual reports carry no new human approval. Private images, decisions, keys and generated pages remain outside Git.

## Reconciliation and checks

The local numeric fix and its existing GitHub publication shared the sole parent `aee9b2e` and the complete tree `72a58eaff9ddf3c28248b4a661b833228773c1f8`. The guard retained the local commit under a local recovery tag and aligned the branch to `db5c4fc`. A separate clean fast-forward to `fe69f89` added exactly the three Markdown files above, totaling 397 lines. There was no duplicate numeric fix, history rewrite or extra merge.

The [repository guard tests](../tests/archive-preservation/test_repo_guard.py) ran 32 tests in temporary repositories. All passed. Three historical alignment tests covered preserving the index and local edits, refusing a stale tip, incorrect parent, staged changes and different trees, and requiring a clean checkout before sync. The [passage checks](archive-passage-review-2027-01-01.md#reproducible-checks-and-publication-boundary) added three Python and two browser-packaging tests. The larger search and archive comparisons were reviewed from the completed runs cited in their reports.
