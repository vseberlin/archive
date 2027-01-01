# Passage review, source checks and browser tests

1 January 2027 · Controlled offline evaluation

**The working review still has 38 passages.** Fourteen additional diary passages passed automated checks for a separate follow-up. The directory investigation found no new qualifying entries. Eight independent directory sources are still needed to reach a balanced set of 60, even if all 14 diary passages pass human review. The two annual reports are alternatives within the same group.

The [search evaluation](archive-search-validation-2027-01-01.md) covers the dated controls, experimental ingestion, graph comparison and original sample. This report follows the evidence from the candidate files to the reviewer’s screen. Counts describe the frozen inputs. They cannot establish extraction accuracy.

## What counted as a source

We matched the unit, exact relative file path and digest. We kept each record key and revision alongside the physical leaf or image member and the original character offsets. The file registry and catalogue use different keys. The first inventory check stopped on that distinction. Subsequent checks verified each reference separately against the same source. A title, similar path or repeated catalogue identifier alone could not qualify a passage.

The initial source audit compared 16,815 record keys and revisions in the two candidate groups with their sampling frames. The retained inventory contained 30,183 eligible Master file references and 432 excluded digests. The evaluation also checked earlier examples, questions, traces, proposals, confirmed copy families, authored restrictions and dismissals. A separate cross-record comparison examined 30,483 identifiers to catch cases in which another record exposed the same file.

## Directory investigation

Of 23 files with located, ordinary directory rows, seven supplied the existing sample. Nine more had earlier exposure in comparison inputs. The remaining seven also had prior use through other identifiers or proposals. Keeping the original exclusions therefore left no spare file in this pool.

The follow-up searched catalogue titles and types for directory terms and linked them to paged OCR or embedded text. This produced 614 readings in 22 files. Thirteen files were already represented among the located directory sources. The other nine contributed 68 pages.

| Material confirmed | Files | Physical pages | Ordinary entries admitted |
|---|---:|---:|---:|
| Covering letter | 1 | 1 | 0 |
| Tables comparing consecutive editions | 2 | 61 | 0 |
| Building plans and legends | 6 | 6 | 0 |
| Total | 9 | 68 | 0 |

The two comparison volumes contained 246 and 755 indexed observations. Old and new sides share their source. All 1,001 fell outside the ordinary-entry rule. The other files contained no usable, independently located directory row. The filter requires a nonempty reading, its own valid rectangle, matching edition and physical page, and no comparison side or pair. A volume title mentioning a directory was insufficient.

## Diary investigation

| Step | Result |
|---|---:|
| Draft transcript records | 3,394 |
| Paged drafts from one PDF | 23 |
| Image records without PDF page numbers | 3,371 |
| Empty image transcripts excluded | 4 |
| Image transcripts with text | 3,367 |
| Earlier use excluded | 59 |
| Already represented in the review | 7 |
| Remaining readings | 3,301 |
| Distinct file digests | 3,300 |

The first local validation expected all image records to have text. It failed before selection. Comparing the complete local and remote identifier, revision and eligibility lists isolated exactly four empty readings. All 3,371 flags agreed. The difference between the remaining row count and file count comes from repeated file content.

The retained references covered 143 JPEG and 3,157 TIFF digests. For each of the 3,301 candidates, the job checked the preparation and result references, source member, selected Master digest, original assessment lines and exact draft text. Image index zero identified the prepared view. It supplied no printed page number. This was a metadata and text check. No visual verification of the full diary pool took place.

Catalogue, transcript and prepared-object identifiers formed a one-to-one mapping for 71 books. Prior use and restrictions ruled out 37 whole books and 1,799 candidate rows. The remaining 1,502 readings covered 34 books. The frozen seed ordered candidates. The selection allowed one passage per book and checked aliases, shared bytes, equivalent text and earlier dismissals against the original 38 and between selections. A second lookup verified all 14 selected references, revisions and text spans. One came from a JPEG and 13 from TIFF files. All still require visual and event review.

## Annual reports and text reconstruction

A filename filter had missed the report candidates. Seven files with report terms in their catalogue title or type linked to 90 physical pages. Prior-use and catalogue-level checks left 54 readings across four files. The archive describes these as two reporting years.

| Reporting year | Material | Pages | Interpretation |
|---|---|---:|---|
| 1945 | Two overlapping versions | 13 + 11 | The date 22 January 1946 appears on one version. Retain both versions and count one reporting event. |
| 1947 | Main report and six charts | 24 + 6 | The report is dated 19 March 1948. The chart text layer omits much of the visual information. |

We checked 122 physical pages across the two follow-up groups. Plain text extraction changed word order on some leaves. Repeating the original Poppler positioned-word extraction through the shared PDF reader matched the indexed character sequence after removing whitespace on **119 of 119** leaves with embedded words. That includes all 54 report leaves. The remaining three were plans with separate OCR and no embedded words. They remain outside that denominator.

The geometry check did not qualify report word positions on any of the 54 pages. Their references stop at the physical page. A character-sequence match cannot detect an OCR error already present in the embedded layer. The visual check covered report page overviews, enlarged printed headings and selected directory examples. No decision about a final report version was made.

## Desktop and mobile verification

The private comparison bound 38 review revisions, 15 newspaper parent pages, 122 follow-up readings and 13 catalogue records against an isolated snapshot. Only counts, hashes and dimensions came back from the second machine. A local read-only check verified each of the 38 selected source files before rendering the corresponding image.

| Review group | Scans | Highlighted | Location used |
|---|---:|---:|---|
| Captions and catalogues | 15 | 0 | Exact single-image TIFF, with catalogue context separated from visible evidence |
| Newspaper OCR | 15 | 15 | Physical PDF leaf and displayed page dimensions, converted from PDF point bounds |
| Directory rows | 7 | 7 | Physical PDF leaf and normalized row rectangle, checked against the earlier scan aspect ratio |
| Diary | 1 | 0 | Physical PDF leaf, full page |

The desktop page keeps editable corrections separate from the source string. Mentions and supporting offsets still address the original text. Importing mobile answers preserves saved desktop corrections and reopens affected decisions. Desktop backups include those corrections and use a separate format. Each review remains local to its browser until the reviewer transfers a backup.

The offline Chrome run opened all 38 images and compared each encoded preview with its receipt. All 22 expected highlights intersected the viewport. It checked the overlay toggle, zoom, panning, layouts at widths of 1,280, 960 and 390 pixels, mobile import, corrections, raw annotations, reload, encrypted export, restoration and invalid backup rejection. There were zero external requests or JavaScript errors.

The first comparison exposed browser newline normalization in eight editable passages. The raw display matched all eight original strings. The editor now compares values using browser line endings. Undoing a change and returning from a saved correction to the original both passed on every affected passage. A simulated mobile backup supplied the test decisions. No reviewer’s actual answers were imported.

## Reproducible checks and publication boundary

The [validation functions](../benchmarks/passage_validation.py) isolate the directory, text and book identity checks for caller-supplied records. The [review packager](../experiments/passage_review.cjs) uses separate mobile and desktop templates and a shared local unlock page. It accepts a pre-authorized set and already-rendered JPEG previews. It does not retrieve material from a database or decide access.

In an authorized offline environment, keep the input, key and output outside the checkout. The key file contains 32 hexadecimal characters. Use a fresh output name. The mobile package omits the scans. Keep the unlock key separate from the page.

```sh
node experiments/passage_review.cjs desktop "$PRIVATE_INPUT" "$KEY_FILE" "$DESKTOP_OUTPUT"
node experiments/passage_review.cjs mobile "$PRIVATE_INPUT" "$KEY_FILE" "$MOBILE_OUTPUT"
```

The JSON input contains a 64-character lowercase hexadecimal `version`, a base64-encoded 32-byte backup `secret`, and parallel arrays of 38 `rows` and 38 `scans`. Each row supplies a unique 64-character hexadecimal `binding`, group, unit, file, id, text, physical page or null, and a half-open character span counted in Unicode code points. Each scan repeats the matching binding and supplies a label, a JPEG data URL and either a normalized left/top/right/bottom box or null. The [synthetic fixture](../experiments/test_passage_review.cjs) shows the format. Verify the image and source digests independently before packaging.

Run these checks in an approved test environment. The browser test uses an existing Playwright installation with Chromium. Set `CHROME_CHANNEL=chrome` when testing with installed Chrome.

```sh
python3 -B -m unittest discover -s tests -p test_passage_validation.py -v
node --test experiments/test_passage_review.cjs
```

Three Python tests passed. Two Node tests passed with no skips. The latter reject misbound images, unsafe sources, repeated rows, invalid coordinates and wrong spans, then exercise the encrypted mobile-to-desktop round trip with invented data. The browser fixture includes CRLF, non-ASCII text, a supplementary Unicode character and an embedded closing script tag.

The full private runs were Bench03A, Gap03E/F, Diary04D, Report04A/B, Review05A–D, Desktop05B and Check05C. The private evidence includes the source rows, decisions, receipts and scan comparisons needed for an exact repeat. Only code, synthetic checks and aggregate findings are included here. The original 38-row digest and staging artifact stayed unchanged. Temporary test databases shut down, the archive remained read-only and the main database remained stopped. No deployment, adoption or scoring followed.
