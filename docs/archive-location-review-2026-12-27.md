# Visual location review

27 December 2026 · [Search regression](archive-search-review-2026-12-27.md)

Two rounds covered 48 groups and 118 pairs. The reviewer saw images
without place names, dates or catalogue descriptions. The exercise
measured which relationships a person could recognize from the pictures
alone. It provides no retrieval accuracy estimate for SuperGlobal.

| Round | Groups | Pairs reviewed | Marked unclear |
|---|---:|---:|---:|
| First | 21 | 53 | 7 |
| Second | 27 | 65 | 9 |

The second round used 73 additional photographs. Catalogue descriptions
supplied the location hypotheses. The curator also selected similar-looking
scenes from different places. No visual model selected or ranked these groups.
Pictures within a group contribute several related pairs, so the counts
should not be treated as independent trials.

## What the pictures could establish

A distinctive building in the background can link photographs with very
different subjects. An event inside a hall and a street scene beside it
can share a documented location while offering few common visual details.
A place name can also persist after demolition and reconstruction.
These cases need separate judgments about the visible structure, the
site and the individual exposure.

For a future comparison, freeze the queries and eligible image pool.
Rank the same queries independently with image-only methods, catalogue
text and combined evidence. Preserve each method's ranked list before
review. Show the reviewer captions, dates, source identifiers and the
specific evidence for each proposed link while hiding method names.
Keep the original image-only judgments separate. Report coverage,
uncertain cases and unique verified matches for each method.

## Optional staff review

The [review view](../src/archive_research/web/ui/workbench.py) requires a
staff account, a local review workbench and an explicit
`ARCHIVE_LOCATION_REVIEW` setting. Point it at an absolute path to a
private JSON file with group names such as `G01` and at least two
lettered images per group. Each image value is a base64-encoded JPEG.
Keep the catalogue key separate. Leave the setting unset to disable the view.

Open `/recherche/ortsvergleich/` to compare images, enlarge a view and
record pair decisions. Browser drafts are scoped to the user and sheet
digest. Export the JSON before closing the session. Keep sheets, exports
and research evidence in private storage. The
[tests](../tests/workbench/test_location_review.py) cover access control,
the image-only input structure and rendering. The optional configured-sheet
test expects the original review fixture containing group `G21`.
