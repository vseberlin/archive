# Archive extractor benchmarks, 14–30 November 2026

The tested extractors can supply source-linked search results, candidate regions and draft readings for operator review. In the reproduction test, saved SIFT features supported both known print-to-original pairs and rejected the two crossed pairs. The weakest results involved obscured roof edges, exact technical fields and automatic links between newspaper photographs and captions. The next qualification should cover one bounded archive unit before increasing scan volume.

## Coverage and interpretation

| Runner tasks | Evidence and current use |
| --- | --- |
| `pdf-text`, `ocr` | Native text availability, clean print, historical print, newspapers and held-out R&D pages. Keep both readings when useful for search. |
| `pdf-layout`, `scan-layout`, `document-layout`, `document-text` | Figure location, page regions, reading order, assembled text and source geometry. Review omissions and associations on the original. |
| `text-regions`, `line-ocr`, `spelling` | Inscription proposals, line recognition and correction trials. Preserve literal readings and unresolved alternatives. |
| `scientific-region`, `scientific-table`, `ruled-table` | Formula crops, table structure and cell assignments. Verify signs, indices, units and values. |
| `handwriting`, `handwriting-decode` | Line and block benchmarks plus comparisons with existing whole-page drafts. Independently check names, dates and page completeness. |
| `faces` | Anonymous proposals, operator counts, missed or occluded faces, documentary caption attribution. |
| `visual`, `dinov3` | Separate OpenCLIP and DINOv3 vector spaces. The image and text retrieval trials below report page rank and detail localization separately. |
| `object-regions`, `object-outlines`, `sift-features` | Prompted detection, visible masks and geometric reproduction checks. Outputs carry source coordinates and evidence receipts. |

The 29 November readiness inventory covered 16 existing task types. The visual work extended `visual` and benchmarked four additional task types, for 20 in this inventory. Model comparisons, OCR service trials and supporting tools also appear where they were measured. Samples overlap across experiments. A software pass verifies behavior of the code. A reference-based score measures the selected material. Replaying an existing receipt verifies reuse. None of these counts supplies a collection-wide accuracy estimate.

- [Five visual extractor pilots and workstation measurements](#visual-extractor-pilots-2930-november)
- [Historical OCR, layout, handwriting, caption, face and retrieval benchmarks](#historical-extraction-benchmarks-1429-november-2026)
- [Release verification and next qualification](#release-verification-and-next-qualification)

## Visual extractor pilots, 29–30 November

### Object regions with Grounding DINO

Three hash-bound TIFF photographs showed a lathe with two plates and a control panel, a street facade, and a wiring diagram used as a negative. An assistant marked five targets from the source before scoring. The vocabulary was building, lathe, nameplate, control panel, vehicle, sign and gauge. The Tiny checkpoint ran locally with Transformers 4.55.4, two CPU threads, 320-pixel short edge and 480-pixel long-edge limit. Four overlapping native tiles per image had side lengths of 5,400, 2,000 and 1,550 pixels respectively, with overlaps of 800, 350 and 300. Box and text thresholds were 0.30 and 0.25. Duplicate suppression used same-phrase IoU 0.50. A match required IoU ≥0.50. [Pinned model](https://huggingface.co/IDEA-Research/grounding-dino-tiny/tree/a2bb814dd30d776dcf7e30523b00659f4f141c71)

| Matches / extra proposals in reviewed classes | Whole image | Whole image plus tiles |
| --- | ---: | ---: |
| Equipment, four targets | 0 / 2 | 3 / 7 |
| Facade, one target | 1 / 2 | 1 / 3 |
| Diagram, zero targets | 0 / 2 | 0 / 5 |
| Total | 1/5 matched, 6 extras | 4/5 matched, 15 extras |

The two plate boxes reached about 0.84 and 0.95 IoU. The whole lathe remained missing. The whole-image output also had one unreviewed-class and one ambiguous proposal; the tiled output had two and three respectively. The prepared-page run took 161.6 s and replay took 13.4 s, with all three receipt hashes reused. Peak worker RSS was 1,715 MiB. Prepared images and detector outputs referenced 114.0 MiB, excluding the 658.3 MiB model bundle. The pilot build passed 64 focused software tests. Tune machine vocabulary on fresh photos and count extras on negatives.

### Object outlines and operator roof traces

The runner applied three fixed-seed GrabCut iterations to a padded crop, with a 1,024-pixel maximum analysis edge. Three boxes came from the detector. An assistant supplied the missed whole-lathe box and a second version of the building with explicitly marked occlusions. Five runs covered four objects in two photographs. The assistant selected the foreground and background probe points before seeing the masks.

| Target | Inside points retained | Outside points excluded | Source inspection |
| --- | ---: | ---: | --- |
| Building, with and without supplied occlusions | 10/10 each | 8/10 each | Initial mask included four of five occlusion points. The marked variant excluded all five. Both cut off pale tiles and included wire or sky. |
| Small dark data plate | 4/4 | 4/4 | The tilted perimeter followed the visible plate. |
| Light maker plate | 0/5 | 5/5 | Letters, screws and a lever were selected. |
| Whole lathe | 9/10 | 7/10 | Background joined the machine and upper detail fragmented. |

The five receipts reused identical evidence. Their original runtimes were 5.35, 5.56, 5.62, 28.16 and 15.02 s respectively in table order. Peak RSS was about 480 MiB. Outline JSON totaled 245,301 bytes. The pilot build passed 65 focused tests.

A separate image-specific experiment kept the released GrabCut recipe fixed and corrected its roof profile. It improved two groups of exposed-roof probes from 1/6 and 2/10 to 6/6 and 10/10. On a fresh photograph it reached 7/7 versus 2/7 for the boxed outline. The operator still found a tree-following edge, fluctuations and a truncated chimney. In the tracing workbench the practice trace had 22 vertices, 60.76% of its arc length within 25.494 source pixels and mean nearest-edge distance 23.78 px. It included some foliage. The independently drawn trace had 24 vertices, 73.48% within 42.375 px and mean distance 33.05 px. It subsequently became a regression reference.

The operator marked two disjoint hidden intervals on the practice photograph. Widths below are horizontal source pixels. Smaller is better inside each gap, and larger is better on the visible strip. The texture trials were tuned on this crossing. Two SegFormer-B0 models were tested at 512 pixels, whole frame and with four overlapping crops of 60% of each source dimension. A final trial applied seeded GrabCut where the tiled models disagreed.

| Roof profile or visibility filter | Left gap claimed / 389.32 | Visible strip retained / 92.38 | Right gap claimed / 263.95 |
| --- | ---: | ---: | ---: |
| Frozen profile | 389.32 | 92.38 | 263.95 |
| Texture near edge | 101.93 | 15.29 | 81.55 |
| Texture above edge | 117.22 | 0 | 122.32 |
| Near-edge texture plus short-line support | 142.71 | 40.77 | 81.55 |
| Cityscapes, whole or tiled | 0 | 0 | 0 |
| ADE20K, whole | 68.14 | 0.73 | 263.95 |
| ADE20K, whole plus tiles | 68.14 | 72.08 | 253.76 |
| Both tiled models plus GrabCut | 0 | 0 | 0 |

All semantic variants retained the independent 73.48% trace score, 16/16 exposed probes and six clear sky/wire checks. On one sparsely labelled crop both models recognized 8/8 building points, Cityscapes recognized 8/8 foliage points, tiled ADE20K recognized 5/8, and both missed all four sky points. Full class maps replayed pixel-for-pixel. No tested filter met the visible-strip and hidden-gap requirements together. The released extractor supplies the mask and explicit unknown geometry. The experimental filters stay outside its default recipe. [Cityscapes checkpoint](https://huggingface.co/nvidia/segformer-b0-finetuned-cityscapes-1024-1024) · [ADE20K checkpoint](https://huggingface.co/nvidia/segformer-b0-finetuned-ade-512-512)

### Multiscale OpenCLIP

ViT-B/32 with LAION-2B weights produced a 512-component unit vector for the full image and each of nine half-frame tiles on a 3 × 3 grid. Adjacent tiles overlap by half their width or height. The extractor mapped the rounded source rectangle through a 224 × 224 letterbox and retained the inverse mapping. The run used two CPU threads with MKLDNN disabled. All 36 saved tile crops matched the source pixels exactly. All 42 vectors passed space and norm checks and all 42 receipts replayed. The pilot build passed 40 focused tests.

Six fixed text descriptions queried three photographs. Whole views ranked the correct object first for 5/6 descriptions. Adding tiles gave 6/6 by moving the control-panel query from the wiring diagram to the lathe. The winning tile contained the centers of all three machine details, though all three queries picked the same central tile. The top facade tile missed the building center. In a separate four-object gallery, two originals each retrieved the right newspaper page at rank 1 with and without tiles. Both selected the same tile. It contained only one of the two correct inset centers.

The 30 photograph views took approximately 757 s end to end and 104.6 s on replay. The 12 newspaper and original views took approximately 125 s and 41.5 s. Peak worker RSS was 1,546 MiB. Referenced artifacts totaled 374.0 and 134.2 MiB respectively, including prepared images. The first run included cold model import and concurrent disk reads. [Model and view contract](../src/archive_research/README.md)

### Standalone SIFT features

Two printed photo crops used 800-pixel proxies. Two corresponding originals used 1,600-pixel proxies. A flat synthetic image was the negative feature control. The extractor retained native transforms, proxy dimensions, point coordinates and 128-component float32 descriptors in compressed NPZ files. The direct-orientation matcher used mutual nearest-neighbour ratio 0.70, minimum 12 inliers and 0.50 inlier fraction, 4 px reprojection threshold, and coverage limits 0.15 and 0.01. Matching reopened saved features with both source and prepared images offline.

| Pair | Mutual matches | Geometric inliers | Median symmetric error, proxy px |
| --- | ---: | ---: | ---: |
| Printed crop A and its original | 155 | 116 | 1.31 |
| Printed crop B and its original | 129 | 105 | 1.34 |
| A and the other original | 1 | 0 | — |
| B and the other original | 3 | 0 | — |
| Blank and original A | 0 | 0 | — |

The two known pairs passed, both crossed pairs failed, and the blank produced a valid empty feature file. All keypoints remapped to the source selection. Identical-frame fresh and persisted arrays reproduced the same geometry. An earlier 641-target study had measured 128/160 and 103/128 inliers/matches on the known pairs with different crop rounding and target JPEG decoding. The five feature receipts took 31.34 s with prepared inputs, replayed in 3.19 s and peaked at 467.5 MiB. Feature files totaled 962,176 bytes. The pilot build passed 52 focused tests including legacy cache compatibility. These are reproduction matches. Same-site, different-viewpoint accuracy is open.

### DINOv3 and workstation comparison

DINOv3 ViT-S/16 LVD-1689M produced one normalized 384-component CLS vector for each selected view through a 256-pixel bicubic letterbox with ImageNet normalization. The locally verified safetensors loaded strictly from the pinned checkpoint. The pilot compared 49 DINOv3 views to the same 49 OpenCLIP prepared views and verified their source transforms. A mixed 98-entry index returned only compatible vectors for each query. Dense spatial patch features were deferred. [Pinned DINOv3 weights](https://huggingface.co/timm/vit_small_patch16_dinov3.lvd1689m/tree/3bf4720a82ec2066db88137180ff1f83a675cef0)

| Image-to-image task | OpenCLIP | DINOv3 |
| --- | --- | --- |
| Correct object's rank for three known print/album reproductions among seven gallery objects, whole views | 3, 3, 4 | 4, 4, 1 |
| Same queries and gallery with tile views | 3, 2, 4 | 1, 1, 1 |
| Correct inset centers in the smaller four-object gallery | 1/2 | 2/2 |
| Same-photo machine detail queries whose winning tile contained the right center | 1/3 (maker plate) | 2/3 (maker plate and control panel) |

DINOv3 ranked the wiring diagram ahead of the lathe for the ruled plate. The detail crops were excluded from the gallery. Testing recognition across independent photographs of machines still requires new pairs. Fifty focused tests covered planner, model-space isolation, geometry, retrieval and receipts.

Linux reported an AMD Phenom II X6 1100T, five online CPU IDs available to the process, 7.76 GiB RAM, SSE4a, and no AVX or AVX2. Both encoders actually ran under the installed PyTorch 2.15.0+cpu build with default CPU dispatch and MKLDNN disabled. The installed visual environment used torchvision 0.29.2+cpu, timm 1.0.31, safetensors 0.8.0, open_clip_torch 3.3.0, Pillow 11.1.0, NumPy 2.2.6 and headless OpenCV 4.12.0.88. Batch size was one. Each timing below is the median of seven warmed forward passes on the same photograph. It excludes source reads, resize and queueing.

| Encoder | 1 thread, s | 2 threads, s | 4 threads, s | First prepared image to vector, 2 threads, s | Isolated peak RSS, MiB |
| --- | ---: | ---: | ---: | ---: | ---: |
| OpenCLIP | 0.502 | 0.292 | 0.185 | 1.16 | 1,546 |
| DINOv3 | 0.812 | 0.473 | 0.305 | 1.42 | 605 |

Four threads gave the lowest single-image forward time among the settings tested. Full extraction used two threads. The first 46 DINOv3 tasks took 148.1 s and 53.3 s on replay. Four additional OpenCLIP comparison views took 41.9 s and 14.0 s on replay. Six additional detail queries, three per encoder, took 57.7 s and replayed in 12.9 s. All replayed hashes matched. DINOv3 full-worker peak RSS was 974 MiB. The two sets of 49 vector JSONs occupied 430,460 bytes for DINOv3 and 572,312 for OpenCLIP. They shared 549.0 MiB of prepared images. These totals describe referenced files and do not estimate marginal storage or archive throughput.

## Historical extraction benchmarks, 14–29 November 2026

Character and word error rates (CER and WER) are the edits needed to reach the reference divided by its length. Insertions can push either rate above 100%. Intersection over union (IoU) measures the overlap of two rectangles divided by their combined area. Word accuracy, box overlap, correct associations, retrieval rank and review time have separate denominators. Text references and normalization differed by trial, so percentages are comparable within each matched experiment. Pilot completion means the selected inputs returned receipts or drafts. It leaves recognition quality to the content checks.

### Positioned text, page layout and reading order

| Trial | Conditions and measured results |
| --- | --- |
| Input preparation and coverage, 16–17 Nov | Poppler and Tesseract at 300 dpi on PDF pages, with native pixels retained for TIFF/JPEG and explicit mappings for orthogonal rotation and crops. The first 13 tasks produced six text-bearing results, five no-text results and two deliberate errors. All 11 usable or partial receipts were reused, and three synthetic label tokens were recovered. A synthetic 16-bit ramp exposed a naïve conversion that left 99.61% of pixels white. All 21 audited real image frames were 8-bit. An operator confirmed one source-word highlight. A two-region assistant-reference check gave 3/6 word edits on the rotated reading and 2/6 upright. |
| Bounded expansion, 16 Nov | All 51 readable views from 16 cases had extraction results. One undecodable TIFF remained explicitly unavailable. The combined 91-task selection returned 53 text-bearing receipts, 36 no-text receipts and two intentional errors. The extension reused 73 prior results. Retained raw and image artifacts totaled 589.67 MiB. One worker recorded 1,449 s of summed extraction, with 1.169 GiB peak worker RSS and 508.7 MiB peak child RSS measured separately. |
| Native text and clean print, 20–21 Nov | Poppler screened 106 R&D PDFs with 1,102 pages in 25.67 s. Of these, 438 had embedded characters, 382 had at least 100 and 664 had none. Three selected clean-print headings were exact. Heading results leave general body-text accuracy and paragraph order open. |
| Newspaper text, 19–20 Nov | On seven development passages (2,008 characters, 253 words), CER/WER was 12.75%/30.43% for native text, 2.19%/6.72% for whole-page OCR, 1.94%/5.14% for regional page segmentation mode (PSM) 4, and 0.65%/3.95% for regional PSM 6. The regional reading recovered an omitted heading. On four passages from another issue, CER was 0.98% native, 3.41% whole page and 0.49% regional. A separate regional spot check reached 157.69% CER where native text was exact. |
| R&D development and assembly, 20–21 Nov | A 24-page trial covered six PDF members and 14 reference regions on six pages. Caption-order inversions fell from 147 and 192 on two pages to zero on each. Coordinate checks covered 7,594 words from 82 receipts. One footer was misclassified and one figure missed. On a faint page, regional assembly raised CER from 34.96% to 50.81%, with both variants missing a critical identifier. A contrast variant changed a previously correct year. |
| Typed layout and region routing | Ordinary-text processing took 30/38 detected parts on one newspaper page and 6/10 on a faint R&D page, yielding 1,013 and 215 assembled words. Routing took 2.60 s and 0.90 s, excluding detection and recognition. In the two labelled newspaper regions, the initial detector found a photograph at 0.966 IoU and missed a table. A border-aware revision found that table at 0.973 and preserved the photograph match and selected OCR scores. Nine ALTO assemblies passed schema validation. Full-page omission and article interleaving still require labels. |
| Figure and inscription proposals, 17 Nov | Native PDF placement found five figures on two book views. Two other tested pages were full-page rasters. OpenCV texture and Tesseract illustration proposals matched 8/8 assistant-marked coarse scan targets at IoU ≥0.50, with nine extras across four pages. A text-only page returned no proposals after adaptive preparation. Above/below caption bands sometimes clipped lines or included adjacent figures. On a tube photograph, ordinary OCR returned zero words. Tiled and rotated PP-OCRv3 proposed seven regions and found both marked regions at diagnostic IoU ≥0.25. Incomplete labels leave precision unknown. Four human-selected inscriptions generated 144 attempts using Tesseract, including Russian/English, and Latin/digit CRNN. The complete type, Cyrillic prefix and disputed final digit remained unreliable. A second tube diagnostic took 47.4 s and yielded nine regions and 72 OCR attempts, with six conflicting regions and two unreadable. Testing seven grayscale preparations on two previously inspected tubes yielded 504 and 392 OCR attempts in 184.3 s and 133.5 s. Several variants recovered a handwritten print annotation, but all 16 regions had conflicting alternatives and the known full type remained unresolved. |

An eight-page technical-report excerpt received unreviewed German/English OCR with source links. Its missing pages and unverified formulas and caption order leave it useful as a reading aid. The six-page development evaluator scored 43 retained readings against 28 provisional regions and checked six PAGE references for consistency. The reference labels included ten formulas, seven quantities, five ranges, three identifiers and one number. Critical names and dates were outside that set. Most early reference text came from assistant transcription.

**Preparation and correction comparisons.** Over 2,120 reference characters in 14 fixed R&D regions, 300 dpi RGB had 132 edits (6.23%), grayscale 76 (3.58%) and light morphological closing 74 (3.49%). Closing damaged one critical value. The tested 400 dpi grayscale, enlargement and Sauvola variants gave 4.39%, 4.58% and 44.53%. Across 31 matched German/English traineddata tasks, Tesseract best reduced selected-caption CER from 5.66% to 4.98% but raised WER from 32.68% to 35.29%. Whole-page contrast-adjusted CER worsened from 6.23% to 7.22%, and best took 3.88 times as long on four timed images. Eynollah CPU layout hit its memory limit at 19.97 s without a scorable page. Learned binarization tied grayscale on one heading and raised caption CER from 5.71% to 11.43%. Conservative German spelling proposals reduced edits from 60/1,182 to 44/1,182 on ten captions that informed the vocabulary. The original text and positions remained available. Errors introduced into unseen names and units remain unmeasured.

### R&D validation and held-out decision

On 28 November, the operator supplied one passage per page on twelve pages from six validation reports. Ten readings were complete and two were partially illegible. The latter contributed to coverage alone. The complete references contained 423 characters, 63 words and ten marked critical items. Both engines ran without reference boxes. Scoring selected emitted word centres inside source-bound polygons, accounted for rotated pages and preserved case, digits, punctuation and units after Unicode and whitespace normalization. The operator's table reading standardized some units and capitalization, and terminal punctuation was partly uncertain. Operator reading time was unrecorded.

| Validation method | Text in all / fully legible passages | Character edits | Word edits | Exact passages / critical items, each of 10 |
| --- | --- | ---: | ---: | ---: |
| Whole page, 300 dpi grayscale, German/English Tesseract PSM 3 | 10/12 and 9/10 | 192 (45.4%) | 51 (81.0%) | 0 / 2 |
| DocLayout-YOLO regions, eligible text blocks with grayscale PSM 6 | 5/12 and 3/10 | 334 (79.0%) | 56 (88.9%) | 1 / 1 |
| Regional with overlapping duplicate words suppressed | 5/12 and 3/10 | 303 (71.6%) | 52 (82.5%) | 1 / 1 |
| Regional plus automatic figure and table OCR | 11/12 and 9/10 | 202 (47.8%) | 58 (92.1%) | 1 / 1 |
| Also reread the one date field located by whole-page OCR | 12/12 and 10/10 | 187 (44.2%) | 56 (88.9%) | 2 / 2 |
| Two development pages replaced with detected line crops, unrotated or deskewed | 12/12 and 10/10 | 170 (40.2%) | 46 (73.0%) | 2 / 2 |
| Same unrotated crops after grid-line removal | 12/12 and 10/10 | 168 (39.7%) | 45 (71.4%) | 2 / 2 |
| Intact known fields on those two pages, unchanged grids | 12/12 and 10/10 | 172 (40.7%) | 45 (71.4%) | 2 / 2 |

Whole-page OCR had fewer character edits on eight of ten passages. It emitted 1,707 words on 299 lines in 464 s. Regional OCR detected 91 blocks and sent 32 to recognition, of which 30 yielded words. Six pages produced partial assemblies, totaling 592 words. Its page durations summed to about 752 s with a cold start and one cached development page. The concurrent runs limit timing comparisons. All seven legible regional omissions intersected detected blocks that were ineligible for ordinary OCR. Regional OCR alone read one cover identifier exactly. Native text was present on four pages, with invalid positions on two of those pages and an incorrect standards identifier.

In the 29 November replay, identical literal words with source-box IoU ≥0.80 were suppressed, removing 24 overlapping duplicates on one page while retaining repeated wording at distinct positions. One letter of the surviving organization name remained wrong. Sparse-text PSM 11 on 15 detected figure and table crops returned 1,636 words in 138 s, increasing coverage and adding noise to one resistor passage. Two Tesseract modes agreed on the corrected drawing date in the single eligible locator case. The two automatic line variants used the same 194 source-bound segments and took 149 s together. Rotating them recovered one character on one field and lost one on another. Grid removal took 179 s, altered 159 of 194 unrotated segments and produced 171 character edits and 45 word edits when paired with deskew. The tested line and cleanup variants still missed the second remark and every complete resistor quantity, while whole-page OCR preserved two marked quantities. Manually located remark lines took eight character edits and the selected date crop became exact. For the intact-field check, separate crops in the same modes gave 171/46 edits and additional horizontal margin gave 174/46. These are development replays using two intervention pages, one tuned date rule and known fields in the final diagnostic.

**Forms, contents pages and numeric destinations.** A four-page diagnostic used two forms and two contents lists. All four pages had empty PDF text layers. Whole-page OCR reached all 15 row bands in one list and all 19 in the other. It returned to five earlier rows in the first list, read 0/15 destination cells exactly there, and misread a confirmed identifier in the second. Regional output covered 0/34 body bands. For six form fields, whole page had 1/6 exact and regional extraction had 0/6. A known-box single-line pass had 0/6 fields and 0/15 destinations exact. A separate column reader using ordinary grayscale, local contrast and Sauvola reached 24/26, 25/26 and 26/26 development destinations. The frozen winner reached 2/15 on the faint validation list. With supplied row boundaries and speckle removal, a single-word reader reached 25/26 on development versus 23/26 for ordinary line OCR, then 3/15 on validation with nine empty and three wrong. Both operator-confirmed duplicates in the destination column still failed.

**Final test, 29 November.** Six different reports supplied twelve held-out pages, two per report. Tesseract 5.5.0 used the frozen 300 dpi grayscale German/English PSM 3 recipe. Native Poppler text ran separately. After an interrupted attempt, the completed two-worker run took 228.9 s, excluding the interruption and review. OCR emitted words on 10/12 pages and native text on 4/12. Both OCR-empty pages contained native words, although the tested native passages met no search-lead criterion there. Two assistants selected substantive lines and eligible fields from source images ahead of engine output. One uncertain line and one absent critical field were excluded from literal scoring and retained in page coverage. A lead required two consecutive literal reference words or one exact word for a single-word line.

| Held-out position-based result | Whole-page OCR | Native layer |
| --- | ---: | ---: |
| Legible first lines with a search lead | 3/11 | 0/11 |
| Exact first lines | 2/11 | 0/11 |
| Empty first-line readings | 5/11 | 8/11 |
| Character edits / 286 | 194 (67.8%) | 287 (100.3%) |
| Word edits / 34 | 27 (79.4%) | 45 (132.4%) |
| Exact critical values in supplied boxes | 1/11 | 0/11 |
| Empty critical-value boxes | 5/11 | 9/11 |

The one exact value was an identifier. Neither reading matched any of the three completion dates. This recipe qualifies for source-linked assisted text discovery on selected R&D pages, with source inspection for structured fields. The held-out score uses assistant references and supplied positions. The planned 100–150 independently reviewed regions are still outstanding, as are automatic field selection, full-page completeness and independently scored retrieval.

### Technical formulas and tables

PaddleOCR-VL-1.5 ran on five supplied scientific regions from three pages. Two crops retained the two subscripts of a repeated compound, while an illuminance unit was confused with digits and a form result split a row and dropped a column. Conversion from retained table tokens to display HTML preserved spans and empty cells as well as upstream errors. Rendering the wrong compound subscript produced 0.9378 overlap with the correct rendering, showing why visual overlap cannot validate scientific text. Token routing located 8/10 known formula occurrences in ten development captions, versus zero on whole-page OCR. All eight paired OCR/model readings needed review or disagreed. Six proposals could be rediscovered with both plain and subscript search forms. Median CPU generation time was 32.1 s per crop before model-start and review overhead.

The ruled-table prototype recovered six synthetic cells, including an empty cell, and missed all three numeric body columns on a real materials table. It left 36 OCR words between the proposed regions. A revision using positioned words, ruling and column alignment recovered four columns and 16 text bands, assigned 56/70 words and retained the 14 outside cells. Grouping wrapped labels into seven logical body rows assigned 57/70 and retained 13. On the newspaper table the first revision assigned 291/300 words to 27 × 6 cells, with nine outside cells and unchanged cell geometry in the grouping revision. Five accepted technical findings remain case-level evidence. Headers, spans, missed words and exact numeric cells need independent row-by-row scoring.

### Mixed album pages and handwriting

Four manually annotated album scans yielded 27 parts, including nine photos, three clippings and fourteen handwriting regions, plus four proposed caption links. Seven supplied regions contained 24 reference lines (870 characters, 125 words), half in development and half from different books for validation. Repeated evaluation makes this a regression set. The references were provisional assistant readings, with two disputed readings still affecting exact scores.

| Same 24 lines | CER / WER | Conditions and outcome |
| --- | ---: | --- |
| Tesseract German, single-line control | 49.31% / 91.20% | Six empty lines. |
| TrOCR-small-de | 17.93% / 52.00% | No validation line improved on dehtr-v2. |
| dehtr-v2, greedy | 10.92% / 44.80% | CER was 14.54% on 18 cursive lines. |
| dehtr-v2, frozen lexicon | 10.34% / 38.40% | Eight improved, three worsened, 13 tied. Exact critical items stayed at 5/8. Adding explicit confusions gave no further gain. |
| Mannheim ONNX, straight baseline | 36.78% / 84.80% | Improved on 48.28% CER with centre normalization. No line improved on raw dehtr-v2. |
| GPT-6.2 Astra/high, supplied lines isolated or in context | 0.69% / 4.00% each | 21/24 exact lines and 6/8 exact critical tokens in each condition, with different line errors. |
| GPT-6.2 Astra/high, supplied blocks | 1.03% / 7.20% | 19/24 exact lines and 5/8 critical tokens. Seven blocks in four requests returned 22 further, unscored lines. |

Seven-task totals were 66.7 s for dehtr-v2, 118.1 s for TrOCR-small-de and 38.5 s for Tesseract, including load and evidence overhead. Recognition alone took 12.7, 56.5 and 9.8 s respectively. Frozen lexicon reranking added 3.61 s for 24 lines, excluding dictionary loading. The Mannheim straight-baseline run used one thread, with 40.90 s total and 313.4 MiB peak process RSS. In the Astra comparison, 24 isolated requests plus four contextual requests took 261.17 summed call seconds. Four block-only requests took 84.32 s and consumed 19.9% fewer reported input tokens than the contextual condition. These tests supplied the line or region and leave writer independence, page completeness, hallucination rate and operator correction time unmeasured.

**Whole-page draft and spot checks.** The separate full-page run saved responses for 3,394/3,394 selected views across 72 objects. GPT-6.2 Astra/high supplied the first 23 and GPT-6.2 Sol/medium supplied 3,371. One 32-scan album remained reserved. A six-page same-image Sol comparison took 235.56 inference seconds and exposed disagreement about names, quantities, tiny lettering and a footer. The 24-line scores cannot be extrapolated to these page drafts. On 29 November, an operator-confirmed date and a four-word caption matched exactly in separate blind checks. Another caption matched after the operator viewed the proposed reading and rechecked the scan, while the original blind reading was preserved. On one 15-row contribution table, an assistant reading agreed with all 30 numeric cells by value after row association was reconstructed from ordered output, including both amounts in the independently checked operator row. Two independent surname checks resolved one as the primary draft reading and one as an already recorded alternative. Matching totals check numeric consistency. Full-run CER, omissions and association accuracy remain unmeasured.

### Newspaper photographs, captions and anonymous faces

The newspaper evaluation froze issue selections and compared whole-region references and links against predictions. The baseline used DocLayout-YOLO at 1,024 input pixels, confidence 0.20 and a 200-region limit. One-to-one photo and caption matches required IoU ≥0.50. A complete pair additionally required ≥95% coverage of each reference box and the correct link.

| Caption experiment | Outcome |
| --- | --- |
| Six development pages, 24–26 Nov | The detector matched 14/15 photo regions and 1/7 caption regions. The original linking rule found zero correct links. Text/layout cues found 3/7 captions and two links. Counting photo credits yielded 4/7 and three. Grouping speaker headings and quotations with duplicate filtering yielded 6/7 captions, three extra captions, four correct links and one false link. One pair passed both the link and 95% region coverage tests. All seven positive captions came from two pages of one issue. |
| Six held-out pages, 26 Nov | Frozen rules matched 5/7 photographs, 1/5 captions and 0/5 links while proposing nine extra photos, two extra captions and one false link. A photo-absent puzzle page drew false proposals. A nearby-OCR replay after opening these pages for development offered a suitable passage for 5/5 links, with only one reaching 95% reference-caption coverage. There were 68 menu choices from 64 passages, 30 of them on one photo-absent page. |
| Twelve fresh pages from six issues, 27 Nov | The blind operator reference covered front and interior pages across three date bands. All 22 reviewed photos matched and 13 photo proposals were extra. Menus supplied geometrically qualifying captions for 13/19 links, 11 at rank 1, one at rank 2 and one at rank 7. None reached 95% caption area. The 281 photo–passage choices came from 265 passages. A photo-absent page drew two false photo proposals and 24 choices. The most overlapping passage was already in the correct photo menu for each of the six misses. |
| Same twelve pages, paired human review | Blind annotation took 11:55 of active time and assisted review took 16:25, an increase of 4:30 (37.8%). Assistance was faster on five pages and slower on seven. The assisted export agreed on 16/19 blind links, with three misses and two extras (84.2% recall, 88.9% precision). It retained 11 OCR captions and seven manually drawn captions. Human editing recovered five of six missed menu pairs. No final photo box matched a detector box exactly, and no accepted detector-photo ID was recorded. The measurement used one reviewer in fixed order and includes manual photo marking. |
| Five interior-page misses diagnosed, 29 Nov | The fresh sample originally had 6/7 front-page and 7/12 interior-page geometry passes. A replay reproduced all 59 stored candidates on the three affected interior pages. The five missed captions were already in the correct photo menu, four at rank 1 and one at rank 5. IoU was 0.214–0.462, with 97.2%–100% of each proposal inside the human box. The smaller boxes covered 21.4%–46.2% of the human regions. All printed words were represented. Three preserved their wording under punctuation-insensitive scoring, one altered a year and one omitted an umlaut in a name. Rereading the five known regions recovered the year, still lost the umlaut and introduced new errors. |

**Face boxes.** An early YuNet test on six sources produced six anonymous proposals, including zero on a newspaper crop with visible faces. In a later matched development screen, one of seven native crops was uncertain and excluded, leaving eight marked faces across six images. The first detector found 0/8 and returned no extras. Untreated SCRFD-10G matched 2/8 with eight extras. Grayscale plus levels matched 2/8 with four extras. Gaussian smoothing at σ=2 pixels matched 8/8 with 20 extras. Local contrast and smaller tiles did not improve the trade-off. A nine-strength sweep selected σ=4 for review after matching 8/8 with eight extras, six in one blurred crowd. Zero reached 0.75 IoU.

The frozen σ=4 run used 176 detector views across 24 photographs on 14 pages from nine issues. The independent operator reference completed 22 photos and marked two uncertain. Of 38 marked faces and 49 proposals on completed photos, seven matched at IoU ≥0.50, with 31 misses and 42 extras (18.4% recall, 14.3% precision). Zero matched at 0.75. Twenty-six additional proposals each lay at least 95% inside distinct human rectangles, with median IoU 0.349. Their position warrants checking box dimensions, and their targets remain unverified. The fresh run had no paired untreated baseline. On one standalone group photograph, unsmoothed SCRFD-10G returned 26 boxes from 28 views. The operator counted 28 people and reported two misses and zero extras. One very hidden miss remained unlocalized. That is a manual count without independent reference rectangles.

### Search, source reopening and reference retrieval

**Bounded library selection, 29 November.** Three objects, four members and 13 views produced 25 planned bindings. All returned receipts, 13 complete and 12 partial. OCR had words on 13/13 views and native text on 0/12 PDF pages. A cold run took 418.38 s, with 236.3 MiB sampled peak process-tree RSS. The unchanged warm run took 8.51 s with 63.4 MiB peak and reused all 25 result and evidence hashes. The isolated work root was on tmpfs. Persisted extraction used 273.1 MiB in 206 distinct inodes, counting hard links once. Storage excludes the search index, and the cold receipt cache does not establish a cold OS cache. The planner and index retained 25 catalogue and 25 extraction entries, all missing canonical mappings in that projection and with zero failed inputs.

One known search term per view returned the expected page on 13/13, and the generated links returned the bound preview and original bytes with the correct PDF page fragment for 12/12 PDFs. Initial aggregate links highlighted 0/13 words, while supplying a known word index highlighted 13/13. The isolated candidate highlighted 13/13 automatically, with a two-word case and viewport scrolling checked separately. Stale revisions and invalid word indices returned HTTP 409. Changing one word in a disposable copy invalidated just its page citation, leaving the other twelve usable. Restoring the receipt recovered all thirteen. Known-term probes measure the link path and leave general retrieval recall open.

In the same selection, one independently read sentence of decorated historical print gave 17/174 character edits and 10/26 word edits. An alternate source reading of a disputed phrase yields 15/173 and 9/26. The body order and grouping passed this spot check, but an OCR-corrupted heading blocked the heading search. The operator identified this uncommon print as a one-off. In a separate two-page spread, 741 positioned words flipped sides 59 times and reversed a reviewed heading transition. Splitting at the observed gutter recovered the transition. A frozen whitespace diagnostic proposed splits on 5/13 views and abstained on eight, recovering that known transition and correctly leaving a portrait cover intact. A synthetic single two-column page falsely triggered. Another spread switched sides 75 times. On its checked contents row, the correct four-digit destination remained associated with the label, whose spelling was wrong.

**Documentary search.** In the earlier pilot, all nine known-name probes found the expected source within the top 20 and eight ranked first. A subsequent saved-caption check reopened two named newspaper positions at rank 1 and a page-level credit at rank 3, with two group captions retaining no individual attribution. On 28 November, three independently confirmed newspaper names reopened at ranks 1, 1 and 5, all with the correct face position and printed caption. An album-caption search reopened the unnamed group at rank 1. An earlier confirmed control reopened again. These checks support name retrieval from documentary evidence and human-confirmed position links. They leave identity inference from faces untested.

**Historical candidate retrieval.** The 17 November end-to-end extraction index contained 138 available receipts over 55 source views, including 68 OCR, 33 native text, eight layout and 29 visual results. Two visual and five literal queries exercised the source links. The later research index contained 14,048 entries, of which 171 were extraction receipts, 13,833 catalogue records and 44 findings. It reported zero failed inputs and 13,308 entries without canonical mappings. An example contents reference reopened when the cited printed page was absent. Several OCR variants may represent one source witness.

| Reference benchmark | Conditions and measured results |
| --- | --- |
| Building reference discovery, 14 Nov | Six fixed photos were paired across two versions using GPT-6 Astra/high, two adaptive discovery rounds, native detail crops and a 500,000-token threshold per item. Each version supported 2/3 independently checked identities and three metadata fields. Three unknown photos were unscored. From the earlier version to the later one, distinct downloaded images rose from 42 to 66, inspected images from 34 to 52 and distinct document URLs from 7 to 14. Queries fell from 60 to 47 and reported input plus output tokens from 2.73M to 2.50M. One stochastic trial per version and image leaves efficiency uncertain. Incomplete galleries and subject drift persisted. One earlier case with a known identity was unresolved in both versions. |
| Local reproduction candidates, 17–19 Nov | Early OpenCLIP and SIFT examples included cosine 0.9518 with 119 inliers and 0.8481 with 86 inliers. In a later 641-target search, the two known originals both failed the geometric threshold at raw scale. At 800 pixels they ranked first with 128/160 and 103/128 inliers. The raw scan took 834.75 s. The scaled run resumed after 250 targets, leaving full runtime unknown. No other target passed in the selected pool, whose negatives lacked independent labels. Those two positives informed scale selection. |
| Catalogue neighbour agreement, 17 Nov | Embedded 7,588/11,170 catalogue records with eligible previews, with zero processing errors. On 400 queries using near-series exclusions, object type agreed on 361/400 against 277/400 for the pool majority. Agreement for proposed tags was 1,548/2,376 and for places 419/538. High-support subsets reached 90.21% and 95.32% respectively at lower coverage. Date mean absolute error was 3.57 years versus the median baseline of 6.75 on 386 comparable queries. These are catalogue-field agreements, with independent metadata accuracy still open. |
| Related sources and incoming image, 17–29 Nov | One building case used caption OCR and a dated address to support a research lead, with same-view geometry unresolved. Two equipment assessments shared seven images and used GPT-6.1 Sol. Documentary context added support for an equipment designation while leaving the exact specimen and manufacturer unresolved. A later TIFF comparison yielded a geographic false positive at rank 2. Its visible heading and caption led to 14 catalogue records, five with the subject in the title. Reviewer interpretation distinguished the relevant historical plans from the false geographic match. |
| Catalogue and vocabulary pilot, 24 Nov | All eight purposively selected records matched expected catalogue identities and passed LIDO schema validation. Extraction proposed 31 entities and six seed candidates. Some vocabulary links resolved to the wrong meaning for their source context. |

**Support-tool coverage.** The dated document inventory counted 42,087 records, including 6,868 header extractions, 14,761 text extractions, 20,322 deliberate skips, 108 errors and 28 pending. Document discovery defaults to three PDF pages with native text or 200 dpi German/English OCR and lacks stored word boxes. An earlier batch of 111 photograph proposals has no independent accuracy score. A separate perceptual-hash index recorded 224,442 asset occurrences per hash type and 2,126 error rows. Audio/video tooling has no independently scored speech WER or field-level accuracy in these trials.

**Engineering checks on the historical builds.** Foundation qualification exercised 185 core and 69 Django tests, six installed commands and a 2,051-receipt synthetic scale fixture. On 24 November, 107 focused source tests passed. In disposable save-route tests, moving the refresh point cut two save-and-next paths from a 6.35 s save dominated by refresh to paired operations of 0.069 + 0.056 s and 0.073 + 0.052 s. Stale replay returned HTTP 409. The first subsequent nonblank search took 2.923 s and published once. The fourth took 0.079 s. The 27 November checkout exercised 15 save controls and passed 144 Django tests. A separately built wheel passed 141 Django and 29 search-projection tests. The 28 November isolated install passed 20 focused tests and exercised PDF planning, TIFF exclusion, source-bound figure layout and cache reuse. A 29 November isolated wheel passed 99 focused regression tests, reused all eight synthetic PDF/TIFF receipts and reproduced five ranked searches after interruption, retry and rebuild. Supervisor crashes, power loss and interruption during launch stayed outside these checks.

## TFA equipment subject search

The follow-up compared literal German labels and synonyms with Annif 1.4.0 using the Omikuji backend. Both methods received the same catalogue titles and descriptions for three equipment subjects. The comparison covered 3,940 photographs in 2,211 dated finding-book groups, with whole years held out and near-duplicate captions screened across folds. These groups approximate photographic series.

Each method returned 30 group representatives per subject. Annif recovered 53 existing catalogue labels across 90 suggestions and literal matching recovered 51. Averaging over tied rankings reversed that small difference. Annif also surfaced 18 already-tagged photographs in groups containing none of the literal search terms, including 12 for measuring instruments and six for teleprinters.

In a blind review of six suggestions from groups unique to one method’s shortlist, the reviewer kept all three Annif leads in 12 seconds and two of three literal leads in 17 seconds. Two accepted Annif leads came from groups the full literal search missed. Keep literal matching first and use Annif for supplementary measuring-instrument and teleprinter leads. The small review measures effort on these six decisions. The next planned task is curatorial review of ambiguous GND mappings and missing equipment terms.

## Release verification and next qualification

The recorded pilot figures above come from the November runs. This release check used synthetic and temporary test fixtures. It did not repeat the recognition experiments or the 3,394-page album job. The core suite requires the layout and evaluation dependencies, including RapidFuzz, Dinglehopper and ONNX Runtime. The web suite requires the configured Django test environment. A layout-only run lacked those evaluation dependencies and returned seven errors. The complete environment was used for the release checks below.

| Release check | How to run from the source checkout | Result |
| --- | --- | --- |
| Core, extractor contracts, retrieval and evaluation | `PYTHONPATH=src:tests:Archive-tools python -B -m unittest discover -s tests -p 'test_*.py'` | 368 passed |
| Django workbench, including passage reopening, newspaper packets and blinded roof traces | With the project and machine TOMLs selected, `PYTHONPATH=src python -B -m django test archive_research.web --settings=archive_research.web.settings` | 152 passed |
| Legacy SIFT cache and matching | `PYTHONPATH=src:Archive-tools python -B -m unittest discover -s Archive-tools -p 'test_sift.py'` | 13 passed |

For the next scan decision, select one material unit and record its eligible objects, members and views before running. Measure completed, empty, failed and reused tasks against that inventory. Check whether each sampled search result reopens the correct page and passage or image region. Score missed targets and extra results against fresh, independently reviewed references. Record cold and warm elapsed time, peak memory, additional storage and operator review time. Include source pages where the target is absent. This will show what coverage and review cost a larger scan would buy. The subsequent two-area geometry benchmark is recorded below.

The measurements are drawn from the private November 28 consolidated research tests, the November 29 scan-readiness and final R&D decisions, and the named Grounding DINO, object outline, multiscale OpenCLIP, standalone SIFT and DINOv3 pilot reports. Those records retain input bindings, score sheets and run receipts. This public report contains the aggregate results. The repository includes the [extractor implementations](../src/archive_research/extractors), [runner and result contract](../src/archive_research/runner.py), [reusable tests](../tests) and [evaluation workbench guide](../src/archive_research/web/README.md).

### Berlin geometry follow-up, 1 December 2026

Twelve manually traced edges from one historical illustration were compared with
Berlin ALKIS and LoD2 data. The same 2,160 projection settings were tried in each
candidate area. Kabelwerk Oberspree and the known wrong-site control, Pfefferberg,
each matched three edges. Their score margin was 0.000152 against a required
0.10. Geometry was inconclusive. The facing text and caption identify Kabelwerk.
The geometry is contemporary, and the historical roof survey date is unknown.

**Method and assumptions.** The 409 × 246 illustration crop came from a hash-verified
overview. The tracer knew the caption and froze the twelve ridge and eave strokes
before inspecting the candidate projections. Each site used the same 12 bearings,
four elevations, five scales and nine offsets. One-to-one edge pairing scored
orientation, distance and overlap. An unpaired stroke contributed zero. The
Berlin provider retained the monument perimeter, cadastral footprints and LoD2
roof edges. Coincident cadastral and model edges counted once. [Berlin LoD2 feed](https://gdi.berlin.de/data/a_lod2/atom/0.atom)

| Site | ALKIS features | LoD2 buildings contributing edges | Unique segments | Paired strokes | Score |
|---|---:|---:|---:|---:|---:|
| Kabelwerk Oberspree | 70 | 34 | 300 | 3/12 | 0.132628 |
| Pfefferberg | 56 | 22 | 79 | 3/12 | 0.132477 |

**Failure and mitigation.** Both scores fell below the 0.60 agreement threshold.
The historical factory extent may differ from the modern monument perimeter.
The orthographic projection does not model perspective distortion or occlusion.
The matcher returned an inconclusive result and retained overlays of both sites
for inspection. Keep the printed caption as the identification evidence. A
period-matched plan and examples traced without the caption would be needed to
test independent identification. The initial comparison took 1.959 seconds and
an identical replay took 1.761 seconds, preserving output bytes and modification
times. Peak child memory was 40,644 KiB. Timings exclude tracing and data acquisition.

### Documented-name retrieval and correction, 1 December 2026

**Method.** A fresh instance of the installed workbench queried a frozen selection
against its 865-receipt index. For each expected hit, the test followed the rendered
link, checked the cited source and preview, and checked a saved position or caption
highlight where available. Newspaper PDF text and TIFF photographs were compared
in normalized page coordinates. This was a known-source retrieval test. The
counts below do not estimate name-search accuracy across the collection.

| Acceptance target | Observed result |
|---|---|
| Literal extraction passages | 5/6 reopened. Three names from one newspaper caption ranked 3, 3 and 80. The photographer credit ranked 2 and a separate caption ranked 5. |
| Reviewed documentary findings | 4/4 reopened, including an unnamed group with its photo and caption at rank 1. |
| Accepted photo-position attribution | 1/1 reopened at rank 3, with the saved marker at 74.5% across and 47.4% down the source photograph. |
| Catalogue control | The expected TFA photograph ranked 2. Source hashes verified the photograph and its newspaper reproduction. Both show the same exposure. This previously used development case supplies no independent identity corroboration. |

The primary replay took 33.801 seconds including source and box verification.
The active configuration, index, evidence and assertion history had identical
hashes before and after the replay.

**Handwritten caption failure.** The sixth expected extraction passage was
missing. Positioned German Tesseract (PSM 6) on the reviewed caption crop
produced zero words in 11.74 seconds. A separate one-receipt index accepted the
result and reopened the correct crop, isolating the failure to recognition.
The reviewed transcript remains searchable as a documentary finding linked to
the whole caption region. Word-level highlights are unavailable and the group
identities remain unresolved.

**Correction failure and fix.** Reopening a saved attribution preselected
automatically attached evidence as though the reviewer had chosen it. A
subsequent save could overstate the reviewer's selections. The correction form
now restores the separately saved reviewer selections and retains the other
evidence links. A regression reproduced the failure and exercised search, edit,
save and reopening, including subsequent unresolved and rejected revisions.
Nine focused Django tests passed against source. Eight existing tests passed
against the installed baseline. The installed retrieval replay used that baseline.
[Correction handling](../src/archive_research/web/views.py) · [Regression tests](../src/archive_research/web/tests.py)

### Anonymous face detection on newspaper photographs

The December review verified an earlier frozen SCRFD-10G run with smoothing
(sigma 4). It checked hashes and source bounds for 24 crops across 14 pages in
nine issues. Of the 24 photos, 22 had completed independent reviews and two
were marked uncertain. Across the 22 scored photos, the detector returned 49
boxes for 38 marked faces. Seven matched at intersection-over-union (IoU) 0.50,
with 31 misses and 42 extras. Recall was 18.4% and precision was 14.3%. No
match reached IoU 0.75. The earlier run used 176 views and took 324.464 seconds
for inference plus 5.026 seconds for preparation. Reviewer time was unavailable.

**Failure and mitigation.** A diagnostic paired 26 unmatched proposals with
distinct manual boxes that contained at least 95% of the proposal. Their median
IoU was 0.349. This warrants reviewing box sizes. The seven official matches
stand. The holdout had no paired unsmoothed control, so the effect of smoothing
remains unknown. Keep these detections as review proposals. The documented-name
retrieval results above depend on cited captions and reviewed attributions.

### Repeating the release checks

The committed pilot snapshot passed the following 12 focused checks. The
geometry suite includes a synthetic known fit, ties, period gaps, provider
validation and interrupted publication. The real-image replays described above
require retained local inputs. The repository includes synthetic fixtures.

```sh
PYTHONPATH=src:tests python -B -m unittest test_geomatching test_berlin_building_geometry
PYTHONPATH=src python -B -m django test \
  archive_research.web.tests.PilotTests.test_attribution_correction_reopened_from_search_preserves_reviewer_sources \
  --settings=archive_research.web.settings
```

Run the first command with NumPy, Pillow and the GDAL Python bindings installed.
The second uses the pilot's Django environment and configured project and
machine TOMLs. The two commands cover eleven geometry tests and one citation
regression. The nine source and eight installed Django checks above are separate
runs with overlapping cases.
