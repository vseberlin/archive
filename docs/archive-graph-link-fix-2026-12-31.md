# Approved graph links and directory search

31 December 2026 · [Peer review](archive-g1-knn-peer-review-2026-12-31.md) · [Earlier tests](archive-directory-review-2026-12-31.md)

**Keep G0 as the default.** The changes below are source and test changes. They do not authorize deployment, catalogue updates or changes to existing reviews.

## Which results can change

A final pass in [question search](../src/archive_research/web/research/question_search.py) follows individually approved links using the remaining lookup and result slots. It runs after ordinary text follow-ups, graph targets that repeat the question, and dated directory discovery. The destination can omit the question terms. A reviewed label may itself be a term in the question. Each link still needs the exact cited source and destination occurrences, current revisions and permissions. Exclusions, copy checks and previously visited sources still apply. The interface labels these results as leads reached through a reviewed link.

Directory discovery checks up to three eligible starting rows before allocating the three display slots. A report and its supporting row have priority over an unrelated row when space runs out. The trace records omissions. A conflicting scan box withholds that box, including conflicts found in another batch. The report matcher requires an exact department heading and labelled cost centre. A longer department name or a code with a dash suffix cannot establish the link. A constrained German question such as `Was geschah im Gebäude B 1965?` can start this lookup. The result still cannot place the activity in that building.

One shared passage correction also applies with the graph off. The period in `Zeichnung Nr. 4711` no longer separates the identifier from its clue. The original characters and offsets stay intact. Check this behavior against the frozen baseline before rollout.

## Review conversion before changing permissions

1. Preserve the authenticated ledger and its original bound index. Work only on a disposable copy with the original grants, current source revisions and known endpoints. Never infer a decision from the list of visible links.
2. With the earlier ledger loaded in the isolated policy, call `graph.convert_reviews(cursor, identities)` on its bound graph. Supply at least one endpoint per decision, including refusals. The method returns a separate mapping. It does not update the input ledger. It checks complete prior proof pairs, including the metadata-year form from `4b1b0ac`, and the earlier unprefixed evidence keys from `9739e80`.
3. Stop on unmatched proofs, ambiguous mappings, malformed bindings or duplicate decisions. Review conflicts individually. A missing original grant or changed source can require a new review. Never copy a positive decision over a refusal.
4. Verify the decision counts, reviewer, provenance, both directions, withdrawals and holds. Use the complete converted mapping **by itself** on the disposable policy, then rebind the affected records. Do not mix key formats. Any permanent conversion requires separate authorization.

The [policy](../src/archive_research/web/ingest/graph_policy.py) accepts only the new `review:` keys during traversal. A ledger containing legacy keys cannot authorize a link. The [review key](../src/archive_research/web/ingest/import_graph.py) covers the evidence and its revision. Renewing a grant cannot change the judgment. Withdrawing either grant blocks use. Deleting the new decision cannot fall back to an old approval.

## Verification

The installed isolated build passed 57 graph, policy, comparison and integration tests, 15 directory semantics tests, 581 workbench tests and 14 search isolation, outcome and review tests. One workbench database-only test skipped. The standalone repeat of 15 comparison tests is counted once.

- [Approval and traversal tests](../tests/test_g1_links.py) cover two hops without repeated terms, a query label outside the direct results, grant rotation, contradictory decisions, changed years, conversion and withdrawal.
- [Directory tests](../tests/test_g1_directory.py) compare staff rendering with independent replay. They cover a third supporting row, a fourth omitted row, conflicting boxes within and across batches, code variants, dates, holds and incremental imports.
- [Comparison tests](../tests/test_graph_comparison.py) alter parent links, rendered fields and notices. Each citation must match its own result section. Portable checks run with the web dependencies installed via `python -B -m tests.test_graph_comparison` and `python -B -m unittest tests.test_wf_graph`. The remaining integration checks need the disposable PostgreSQL fixture.

These results measure behavior on invented records. The separate frozen comparison checks 67 reviewed pairs, 95 questions and 45 retries. It cannot establish research benefit for questions that reach no reviewed endpoint. An independent positive panel, new relationship types without a shared indexed mention and any rollout decision remain separate.
