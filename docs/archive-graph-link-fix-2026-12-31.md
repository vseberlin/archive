# Approved links and review keys

31 December 2026 · Fixes findings 1 and 2 of the graph audit of the same date

**The graph stays off by default.** These changes only take effect when `ARCHIVE_GRAPH` is set. Search without it is unchanged.

## What changed

**Approved links no longer need the question's words in the target.** A last pass in [question search](../src/archive_research/web/research/question_search.py) fetches the approved target directly. It runs after text follow-ups, links whose target repeats the question, and the directory route. It uses only the result and lookup slots they leave. Every hop is still checked for the approval, both permissions, both revisions, copies and exclusions. Ordinary text follow-ups keep their word check. Results found this way have the scope `approved_link` and a note on the page.

**The review key covers only the evidence.** It is built in `review_token` in [import_graph.py](../src/archive_research/web/ingest/import_graph.py) from the record, revision, text position and source. For people, brigades and departments it also includes the year. Renewing a permission or adding a property no longer removes an approval. A changed source still does.

## Before using existing approvals

1. Back up the review ledger. Approvals from `c46aaec` still work, including those with a metadata year.
2. List the links with `neighbours`. Each link still held by an old approval has an `earlier_token`. Copy that review to the new `token`, set `pair` to the new token, and keep the reviewer and decision.
3. Do this **before renewing any permission**. An approval left under its old key returns to pending when a permission changes.
4. Refusals under an old key still block the pair, but `neighbours` does not list them. If a permission is renewed, such a pair returns to pending and needs a new review. It is never approved automatically.
5. Rebuild any graph created with `4b1b0ac`. Its stored entries for records with a metadata year no longer match and stay hidden until then. Approvals made with `4b1b0ac` for such records need a new review.

After renewing a permission, run `rebind` for the affected records, as before.

## Tests

[New tests](../tests/test_g1_links.py) cover both hops, withdrawal, priority, renewed permissions, changed years and old approvals. The staff test also covers a restricted record reached only by a link. Two existing search tests were updated because they expected the old rule or a single check.

All suites passed on PostgreSQL 16 with synthetic records: 38 graph, 13 comparison, 15 directory, 582 workbench with 2 skipped, 14 isolation and 16 PostgreSQL. A pair approved on `c46aaec` stayed approved after the upgrade, with and without a metadata year. The 95-question comparison, the 67 real pairs and timings on the real index still need to be run.
