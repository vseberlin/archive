# Archive research workbench

The workbench provides local login and the original 16 real photograph,
report and relationship review cases, plus three connected research baseline jobs.
These include published book and patent material, publication photographs,
caption-based names, Brigadebuch events and cross-unit photographic evidence.
The local archive opens [Archivsuche](#local-photo-intake). Develop photo
search, comparison, questions and the description draft together in the
single study view. The assessment queue is available under **Weitere
Werkzeuge und Testfälle**. Existing cases retain their direct evidence
links and read-only admin records. Standalone synthetic projects retain
their demonstration and evaluation views.
There are 69 source views: 68 prepared images and one explicitly unreadable TIFF.
Bounded assertion review/correction, readable history and recovery share the
existing authority files. Citation links open a region viewer and bound source.
Generic research administration remains read-only.
All real observations start unreviewed. Review and export remain proposals;
neither adopts catalogue metadata nor authorizes changes to archive holdings.
See the application's [design contracts](../README.md#design-contracts) for
identity, evidence and storage boundaries. Private operating approvals and case
records are not distributed with the application.

## Source layout

Django loads one application. Keep configuration, URL registration, models,
templates and management commands at its root. The five packages share the
same unit definitions, record keys and history.

| Package | Responsibility |
| --- | --- |
| `ingest/` | Import verified records and retained extraction results |
| `search/` | Retrieve text, catalogue entries, similar images and reproductions |
| `research/` | Resolve evidence, prepare photo suggestions and study sources |
| `history/` | Validate and save decisions, findings and their revisions |
| `ui/` | Handle staff requests, navigation, display and media |

Archive and study queries use `search.archive_search.result_page` and
`search.visual_search.for_record`. Catalogue scope stays within catalogue rows.
For an empty first archive page, `research.question_search.related_hits` asks
`question_search.research` for alternatives without following leads. A frozen
question replay calls the same function with the initial query and up to two
hops. Keep retry and follow-up rules there. The replay runner supplies inputs,
measures lookups and compares the resulting evidence.

`research.evidence_search.Corpus` supplies corrected and indexed candidates,
current readings and source identity for both questions and photo clues.
Lokal selects its clues by purpose, explains its order and can follow one
anchored code. Keep SQL ranking in `search.archive_search`. Fetching another
batch from a ranked cursor must preserve the order and logical excerpt groups.
Screen candidates before applying the research limit. Resolve citations again
at save time.

## Run with explicit configuration

Activate the selected private Python environment. The installed
`iss-archive-research[web]` package includes the application,
templates and invented fixture data. `pyproject.toml` pins the web dependencies. Poppler supplies fixture PNGs.
Project and machine TOML files must already exist in the private runtime root.
A real-evidence project selects `mode = "local_review"`; a standalone synthetic
demonstration selects `mode = "synthetic"`. The machine file supplies `runtime_root`
and a private random `secret_key` of at least 50 characters. Do not copy that file
or `operator-login.txt` into Git.

```sh
export ARCHIVE_RESEARCH_PROJECT=/path/to/project.toml
export ARCHIVE_RESEARCH_MACHINE=/path/to/machine.toml
archive-research web check
archive-research web serve
```

Check port 8785 before starting one manually owned process. The launcher refuses
other runserver arguments. Stop the owned foreground process with Ctrl-C.
Open <http://127.0.0.1:8785/> and read credentials locally from
the configured runtime's `operator-login.txt` (mode 0600 on Linux).
Use `archive-research web init` only for a fresh synthetic project.
The installed workbench runs on demand. Its private Python environment loads
the maintained checkout through a `.pth` file. For local review, set
`workbench.django_runtime` in the private machine file to the absolute runtime
root. This binds the project to the existing PostgreSQL account and case tables.

## Unified review workspace

The text panel follows both displayed pages, with fixed Source and Compare with
columns. Explicitly selected OCR blocks retain their source coordinates in the
shared search projection. “Show passage on page” highlights that region on the
corresponding full-page preview; cropped previews do not reuse full-page boxes.
Separately prepared and crop-specific cached readings retain priority. A full-page
cache copied from an indexed extraction follows the currently selected reading
for that exact source page, including its blocks, when the page is reused in a
different case. An older cache must not mask a later selected assembly.
Unreviewed text and possible omissions
are labelled in plain language; extractor settings remain outside the workbench.
A refreshed projection is required to make new extraction results visible.

Explicitly prepared profile examples use the same source-bound cases and review
history. Their per-view cached readings can retain bounded table rows, raw header
text and unassigned words. The shared text panel renders escaped cells, labels
unrecovered words and warns that text-line bands are not verified logical rows.
It does not infer header spans, repair numbers or accept findings. Source/preview
binding changes withhold the cached reading; no processing runs during requests.


The Existing catalogue panel follows the two displayed sources. It shows their
prepared titles, dates, creators, descriptions, subjects, recorded relationships
and inscriptions where available, with catalogue attribution. Links use the
catalogue's exact representation path and named root. Descriptions remain
available without OCR or an online source; missing links and differing accounts
are explicit. This context uses the shared research index and does not adopt or
rewrite a finding. Technical provenance remains in the prepared index and logs.

**Presentation rule, agreed 20 November: one question, one fixed comparison,
one answer.** The workbench is for answering research questions. It presents
relevant evidence, proposed findings, contradictions, uncertainty and review
decisions. Detail, full-page and zoom controls inspect the assigned evidence;
they do not change the question or introduce unrelated sources.

Source and Compare with are fixed by the question. A dropdown is permitted only
when that question requires several report pages, and then selects only the
relevant pages of the assigned report. It cannot select another object, report or
comparison candidate. Give each candidate comparison its own named question.
Questions must ask for an archival answer; page counts and "images inspected"
are evidence limits or activities, not questions or answers. Show relevant gaps
once and make clear which proposed answer Confirm will save.

Processing details belong in existing technical logs and run receipts, not in
the workbench, including collapsed panels. Keep engine/model details, settings,
retries, timings, raw scores and processing failures out of the research view.
Show their research consequence only when relevant: "Transcription available;
uncertain passages need review" or "No transcription available", rather than
"Tesseract returned no words". Preserve source attribution, review history,
alternative readings and evidence limitations; do not imply a draft is verified.
The [canonical presentation contract](../../../docs/architecture/archive-django-consolidation-plan.md#production-research-view-and-experimental-inspection)
and [R/D decisions and acceptance checklist](../../../docs/architecture/archive-django-consolidation-plan.md#agreed-r-and-d-workbench-specification--20-november)
own the requirements and case-specific implementation status. Record future
workbench decisions there. R02's fixed bindings and shared metadata context are
delivered; R01/R03 candidate navigation, D-case restructuring and remaining
technical UI wording still need implementation. Documentation does not mark them
complete.

The case URL keeps a filtered case list, two evidence panes, page text and the
finding form on one screen. The anchor and comparison selectors use only the
case's existing bound views in the legacy layout; their presence does not satisfy
the fixed-question contract. Replace them as specified above. Image/Compare and Enlarge workspace change the
presentation without changing the draft. Zoom fits each prepared image before
magnifying it; the original PDF/image remains available through its source link.
Text/OCR, recorded context, source details and history share an inline drawer.
Existing valid OCR or exact-page text in the selected search projection is reused;
missing, stale or unusable text remains explicit. No extraction runs in HTTP.

Confirm, Reject and Leave unresolved save through the existing review operation.
A reviewer note is optional. Scope, uncertainty and supporting citations remain
editable under an expandable section. Next after decision preserves queue filters
and advances only after a successful save, prioritizing another unreviewed finding
in the same case. Save errors retain the draft; saved-but-stale recovery never
advances or repeats the write. Leaving an edited page warns about unsaved changes.
Drafts live in the current page only; no separate draft store was introduced.

This slice does not implement candidate clustering, overlays, new relationships,
automatic metadata adoption or the full document-preparation gate. Full-page OCR
coverage and quality qualification remain preparation responsibilities. The
workspace reports missing text and does not label these views ready for review.
The standalone review and citation URLs remain available for existing links.

### Questions with fixed evidence

A case may bind existing findings to `finding_views` in its existing evidence
record. Each binding contains `question`, `source_view`, `evidence_view`,
`source_context` and `evidence_context`. Both displayed sources are fixed for
that question; selecting another question changes the finding and its evidence
together. Each context list permits one existing full-page view of that same
source page, exposed as Detail / Full page buttons. Anchors must refer to pages
already cited by the finding. Unrelated sources and unknown findings are refused.
These are presentation bindings, not reproduction decisions or new findings.
Existing review forms, citation choices, stale-draft protection and history apply.

## Documentary people and manual attributions

Cases with explicitly prepared `documentary_people` expose a People link. The
candidate list filters names and documented event/date/department/attendance or
catalogue context; it does not read image features or rank people by appearance.
Each candidate needs a documentary rationale, source-view citations and uncertainty.
Documented portraits need their own attribution text and supporting citations.
Missing portraits are shown explicitly. This is a bounded case selection, not a
global person index or an assertion that all attendees appear in a photograph.

Cases with `documentary_overview` open an event/document view first. It shows
distinct photographs with attributed human count observations and a source-by-source
name table. Full names, surname-only references and absence from a selected passage
remain distinct. Each row links an existing `names_event_participant` finding;
confirmation uses the existing review endpoint without requiring a photo position.
The finding must cite every displayed name source. Document quality notes and other
uncertain readings remain visible. Counts are not attendance totals or identity links.

For optional photo attribution, the reviewer chooses a displayed photograph, describes a person's position, selects
a candidate (or leaves the name unresolved), supplies reasoning/uncertainty and
selects supporting sources. The operation appends a `person_attribution` assertion
to the existing JSONL history under the existing record lock. It retains the
candidate's documentary rationale, portrait context, exact view descriptions and
bindings separately from the reviewer's source choices and attribution reason.
Reviewer/time, accepted/rejected/unresolved outcome and corrections use the existing
history and projection. Earlier versions remain readable. Stale forms and changed
sources are refused; a saved-but-unindexed result uses the existing rebuild flow.

No name is assigned automatically. No facial embeddings, person similarity scores,
biometric matching or additional database is introduced. These manual research
attributions remain unadopted and real-material export remains disabled.

The review page keeps the photograph beside a scrollable evidence/decision pane,
with photo navigation, inline document/portrait/context panels, zoom, a manual
position marker, history and Save & next. Draft text is retained per target in
this browser tab's session storage, never as a saved review. Its original revision
is retained too: restoring an older draft cannot silently bypass stale-form checks.
If browser storage is unavailable, unsaved navigation warns instead. The prototype's
invented detector boxes, hard-coded reviewer, external scripts and browser-only
review history are not used.

### Photograph matches and search feedback

The shared case workspace renders explicit `reproduction_pairs` with one fixed
source in the original two-pane layout. A candidate-only dropdown controls the
right image and its per-pair Match / Not a match / Uncertain controls below. Switching
candidates displays their saved state; saving retains the candidate and current
context finding. The controls submit a bounded decision and optional note; the server generates the
finding and citations from the configured views. No candidate decision changes
another candidate or an event/context finding. This view requires no people data
and has no case-ID branches. Notes retain their original revision in tab drafts.
Both previews share one grid row so their window heights stay equal. Compact
decision toggles sit outside the preview grid, below the candidate. Optional notes
live in the shared Comparison note drawer tab and remain associated with their
pair's form; saved history appears only in the existing History tab.

A combined finding may reference its individual pairs through `component_assertions`.
Its earlier wording/history remains readable, but only the individual pairs are
active in search and review queues. The summary is derived from current pair
decisions; no automatic aggregate approval or inferred transitive link is saved.
Combined findings cannot be independently reviewed after decomposition.

An explicit case `reproduction_pairs` mapping links each reproduction finding to
its query/source view and candidate photograph. The Photograph matches tab uses
the existing review operation; caption-name findings remain separately reviewable.
Confirm/reject/unresolved save exact source stamps, physical page and normalized
region for both sides. This is photograph-reproduction feedback, never a person
blacklist. A change of page, region or source version is a different comparison.

Reviewed matches sort ahead of new leads. Rejected pairs are hidden by default
and remain available through Show rejected, history and corrections. The same
feedback applies to the selected search projection's visual query in either
direction, before pagination. Contradictory reviews remain visible. Raw similarity
scores are unchanged; no retraining or new extraction occurs.

The operational workbench uses the current reviewed cases and their revision
links directly. Searching does not rebuild the file index. Synthetic fixtures
retain their own index refresh tests. Tools that read the durable index
file directly see its most recently published snapshot.

Case pages use verified catalogue and OCR data from the selected base index.
The process reuses those data across case views while the file binding remains
current. A search refresh failure leaves the saved decisions available in the
case history. Correct the index problem and retry the search.

## Prepared page search and image leads

The project may explicitly select `extraction_roots`, `extraction_plan` and
`visual_leads`, pointing to private files in one approved work directory. The
shared [extraction package](../README.md) must be importable
for these optional routes. No extra Python dependency or database is introduced.

In local review, `/research/` forwards queries to `/recherche/`. The archive
and photo studies share `archive_search.result_page` for ranked results.
`workbench_records` resolves photos, pages and linked crops. `extract_detail`
opens existing source links. The file projection still supplies bound citations
and synthetic test searches.

`/research/leads/` shows a bounded projection of retained visual neighbours.
Similarity remains a lead. Each side requires its original source to be available;
the old preview is not silently substituted when the source is offline.

`/research/packet/` presents one locally prepared, profile-guided evidence packet.
Set `research_packet` to its flat JSON filename in the extraction `artifacts`
root. The [package guide](../README.md#source-regions-and-local-evidence-packets)
documents its CLI and explicit selection format. Whole-page views, detail regions,
caption links, competing hypotheses and original OCR variants remain separate.
The four combinable profiles belong to the existing subject routes. Manual
person/face regions do not identify people; documentary links remain proposals.
Packet/source/image routes require the existing operator login and are read-only.
Changed receipts require a rebuild; missing sources withhold their images. No
model or external submission runs here, and research history is never updated.
Whole-page entries with an attached automatic text-discovery receipt show
candidate outlines, retained crops and independent readings. Coverage distinguishes
completed scanning from unreadable, conflicting or unattempted recognition. Views
without discovery say so explicitly; empty whole-page OCR is not marking coverage.
Candidates with retained enhancement variants offer “Compare image preparations”
and list the enhancement beside each independent OCR attempt. Preview routes
accept only variants bound to the selected candidate's current receipt; unknown,
missing or changed variants are refused. Original crops remain visible.
The scanner runs only through the explicit extraction CLI, never a page request.
An attached `line-ocr` receipt instead shows explicitly selected full lines,
their labels and each recognizer's output. It never presents manual regions as
automatic whole-image coverage. Cyrillic-capable Tesseract and Latin/digit CRNN
readings remain distinct; the page does not select or silently correct a result.

The 16 November private trial report and acceptance limits are linked from the
current handoff. Automated request tests and static coordinate figures passed;
the user confirmed the requested browser word highlight after automation failed.
This acceptance is specific to that hit, not all OCR text or all browser flows.

The retained 16-case `web selection prepare --plan PLAN` command prepares only
that explicit selection. Image decoding uses the current interpreter (the
`images` extra), or an explicit `--image-python /path/to/qualified/python`.
It has no hard-coded workstation interpreter and does not run during HTTP requests.

## Authority and limits

When `records/authored-history.json` is present, the PostgreSQL authored tables
hold review and assertion revisions and entity findings. Preserve the switch,
the retained evidence and both frozen legacy journals.
File-only projects use `records/evidence.json` and `records/assertions.jsonl`.
History is scoped by case and retains the nine existing
synthetic revisions, followed by 16 initial unreviewed real observations.
`sample/` contains invented PDFs and PNGs, visibly labelled synthetic. Real
previews live in `cache/`; their exact source bindings point into the declared
archive and protected Elements roots. Original media are not copied or changed.
Every real case and view records private local use and prohibits external redistribution.
Page sequence, printed page, figure, region, source binding and lineage remain
distinct. The running demonstration retains its three original views; isolated
acceptance also exercises rotated prepared PDFs without changing those records.

## Inspect a citation

Open a source card, an assertion's **Reason and citations**, or the history's
**Revision evidence and scope**. Each citation opens its prepared page with an
amber outline for the recorded normalized region. Coordinates are x/y/width/
height from the top-left of the unrotated image, scaled with the image at any
viewport width. The outline identifies a recorded region, not a recognition
result. Prepared images may reflect clockwise PDF rotation of 0/90/180/270
degrees; the viewer maps the unrotated coordinates accordingly. Empty regions
and nonorthogonal rotations are refused. Preparation must supply the correct
PDF rotation and a matching rendered preview; requests do not infer it.

The viewer separates sequence page, printed label, figure/passage and source
identity. **Open source PDF at page …** serves the bound PDF with a `#page=N`
fragment; the browser's PDF viewer determines fragment handling. **Open prepared
image at full size** serves the existing PNG. No rendering, OCR or dependency
installation runs inside requests. Source access requires the same login/staff
check as comparison and is restricted to the exact bound file. Source views
support PDF/PNG/JPEG; readable TIFF originals are downloads. The declared
unreadable TIFF is withheld without substituting either separate JPEG view.

Generated citation, image and source links carry the displayed record revision.
A later change withholds the old link instead of silently displaying a new
snapshot; reload the comparison to get current links. Canonical URLs without a
revision open the current snapshot. History links explicitly resolve current
bound evidence; the workbench does not store past source-file versions. The unified workspace
switches bound evidence and text in place, retaining the draft. Full-source and
standalone citation links open another tab. Citation browsing
does not alter evidence, history or exports.

Optional OCR is displayed separately from manual observations and assertions.
The explicit CLI command below runs an existing Tesseract executable on the
bound prepared image and writes `cache/<citation>-ocr.json`. Missing/failed OCR
leaves the image and manual citation usable. A receipt is withheld if its source,
preview, page or rotation binding no longer matches. Regeneration changes no
record revision, citation locator or reviewed text. A machine configuration may
select `tesseract`; the default is the existing executable on PATH. No processor
is installed automatically. OCR is unreviewed machine text, with no accuracy claim.

An optional `external_reference` unavailable note in evidence is displayed and
exported as such; no external fetch or silent fallback is performed. A case with
`read_only = true` in its JSON evidence permits browsing/export and refuses both
form and direct review saves. There is no new workflow/role or completion button.

## Record and projection authority

Local review uses one PostgreSQL database. The `default` connection selects
the `workbench` schema for Django accounts, permissions, sessions, migration
history, admin log and `research_web_researchcase`. The `workbench` connection
runs search, import and authored queries with their own transaction boundaries.
A read-only search transaction therefore leaves the login connection independent.
Only the case table is rebuildable from the evidence and assertion history.
Django manages the built-in tables through migrations and creates the case
table with `--run-syncdb`. Ordinary rebuilds refresh cases and preserve accounts.
The [operations guide](../../../docs/architecture/archive-workbench-operations.md#django-accounts-and-cases)
describes the separate recovery copies. Standalone synthetic projects keep
their own SQLite database and cannot share a live workbench configuration.

The shared file lock captures evidence and assertion bytes together. The same
captured bytes produce the revision token. Stale projections withhold browsing
until rebuilt. Missing or changed source/preview bindings withhold that image;
there is no fallback. Relative paths remain inside their declared root. External
roots are accepted only in local-review mode with the exact machine mappings;
protected-media access first requires the exact device, mount and read-only
filesystem options enforced by the deployment guard. Keep those values in private
operator configuration; generic examples do not override the guard.
The live assertion history resides in PostgreSQL’s authored tables.

Each comparison includes the review form for its existing assertion, beside the
source and selected evidence. It allows finding wording, scope, uncertainty,
outcome, supporting citations and an optional reviewer note. Blank notes remain
empty in the readable history; the application does not invent a reason. Subject/relation keys remain fixed; reviewer and UTC time
come from the server. CSRF-protected saves require the displayed revision and
unchanged source/preview bindings. Earlier JSONL bytes are retained; a new record
names its superseded revision. A stale form is refused with entered text intact.

A successful workspace save computes its destination from the case queue and selected finding.
A single review updates the changed case payload and stamps the other
cases with the shared revision under the research lock. Search-index publication
takes place on demand as described above.

If the readable decision is saved and a projection fails, the response identifies which
projection needs attention. **Rebuild browsing** recovers a stale projection from the current
history. A missing or invalid base search index first requires restoration or regeneration.
If storage fails after an attempted replacement, the writer checks the exact history bytes.
A matching new history is reported as saved. When the check cannot establish the outcome,
the operator is asked to inspect the finding history before taking further action.

Generic research admin add/change/delete remain disabled, including for the local
superuser. Built-in account administration remains available to that user.
All research records retain `metadata_adopted=false`. The original 16-case load is
complete. Explicitly selected research-baseline additions use the preparation
operation below; arbitrary imports and production deployment remain outside scope. No real case received an automated review.

For the synthetic demonstration, **Download unadopted research JSON** exports evidence, full revision history and
current assertions together. It explicitly omits source media, credentials and
the browsing database; it is not a portable visual demonstration or an accession
input. Export requires current projection and source bindings. The CLI export
below writes the same format to `exports/synthetic-research.json`, replacing the
previous explicit export. Select `--case photo` in the mixed runtime. Generic
mixed/real export and portable packaging are refused, keeping real material out
of the synthetic bundle. No automatic exports or jobs run.

## Prepared local selection

An explicitly requested research baseline can append 1–8 named cases through
`web selection prepare-additions --plan PLAN`, then
`web selection apply-additions`. Preparation records the current research revision;
application refuses changed reviews, duplicate case keys and invalid citations
before replacing either readable authority file. Existing case data and history
are retained; all new findings start unreviewed. Each finding supplies its own
relationship, evidence citations, rationale and uncertainty. This extends the
existing preparation operation; it does not discover or import arbitrary corpora.

Image views may select a normalized `region_xywh` with `preview_crop=true` and
an explicit `preview_clockwise` rotation. The prepared crop retains its original
source binding, full-source link and source coordinates. Text shown beside it is
labelled page context; a crop does not establish caption association. Source
orientation requiring a separate mapping is refused. Crops are research working
views and never new archival derivatives or Master candidates.

Every real case has an optional **Physical museum object** section. Its separate
form records an existing inventory/object reference, catalogue URL, last recorded
location, source/person, date and relationship to the depicted object. All object
fields may remain empty; blank means no object is recorded, not proof of loss or
survival. The relationship distinguishes a type match from the same specimen.

Saving or clearing a reference appends a correction to the case's existing
assessment history, with its own author/date/reason. It preserves the assertion
wording, research outcome and reviewer identity. A later research review retains
the reference. Stale forms, read-only cases, login/staff/CSRF protection and
saved-but-stale recovery use the existing contracts. No new inventory authority,
database/table or files are introduced. Physical location notes do not require
the source media to be online; they do not change source bindings or catalogue
metadata. Reference fields start blank until supplied by an operator.

`load_selection.py` prepares the exact existing P01–P08, D01–D04 and L01–L04
selection from a private plan. The one-time apply step has already completed;
it refuses reloading those cases so saved reviews cannot be overwritten.
Prepared receipts and source details remain private in the runtime cache.
Preparation uses existing Poppler and workstation Pillow, outside HTTP requests.
The application gains no dependency or additional database. Machine source roots
use the `archive` and `elements` keys under `[source_roots]` and must match the
exact deployment allowlist. Consult local operator instructions for those paths;
a fresh clone does not include a configured or authorized real-evidence runtime.

This is local inspection, not a frozen benchmark or permission to redistribute.
Case review outcomes, missing report sections and independent human acceptance
remain open. PDF sequence pages and printed labels remain distinct; real regions
currently describe whole pages/images, not inferred figure crops.

## Rebuild and verify

For an isolated synthetic project with the environment variables above, run

```sh
archive-research web rebuild
archive-research web export --case photo
archive-research web ocr --view report-figure
archive-research web storage-check
archive-research web test -v1
```

Storage checks exercise cross-process lock exclusion, atomic replacement and
transaction rollback on the selected database. Application tests use isolated
synthetic files and a test database. Private browser screenshots and receipts
live in `cache/`; they are not catalogue evidence. Restart does not reset records.

## Portable synthetic package

In a synthetic-only runtime, `archive-research web package` writes `exports/synthetic-pilot.tar.gz` containing
the application, pinned requirements, invented sample files, readable history
and standalone setup instructions. Credentials, machine configuration, database,
venv and caches are omitted. GNU tar extraction preserves PAX nanosecond sample
timestamps; the receiving operator runs `archive-research web configure` to create new private
configuration and secrets, then `archive-research web init` to rebuild SQLite and create a
fresh account. The existing package is the prior synthetic acceptance snapshot;
it has not been regenerated from the mixed runtime. Configuration refuses secret overwrite and protected/symlinked
roots. Settings require explicit private configuration beside its selected
runtime, without a workstation-specific Python path edit.

Local relocation, new-account setup, actual OCR regeneration and the complete
review/correction/export/restart flow were verified in an isolated cache runtime.
This is technical portability evidence on one workstation, not a second human's
usability result or verification on different hardware. Real sample clearance,
curator outcomes and independent operator/machine acceptance remain required.

## Newspaper caption evaluation

The homepage links to the configured, hash-verified blind evaluation packet when the project supplies one.

## Roof tracing evaluation

Set `ARCHIVE_ROOF_TRACE_PACKET` to an explicitly prepared manifest under the private trial’s `inputs` directory before launching the workbench. Open **Roof trace evaluation** on the homepage. The packet pairs a practice photograph with a different photograph for an independent reading.

Click along the visible edge, adding corners around vertical chimney sides. Use **Mark hidden span** between the two points where the edge disappears and reappears. It also supports an obstruction at either end. **Start separate span** starts another section without scoring the space between. Ctrl+wheel zooms at the pointer. Shift+drag pans. Drag a vertex to correct it or choose **Undo**. Drafts are kept in this browser profile. **Save human trace** writes the first completed reference to a source-bound JSON file in the trial’s `outputs` directory. The saved reference reopens from disk. **Reveal prediction** then compares it with the frozen extractor output. The fresh case requires its own saved reference.

Comparison measures the arc length of the human’s visible lines within or beyond the tolerance, and the horizontal width of predicted edges across explicitly marked hidden spans. Mean distance samples along the human line and uses the nearest predicted edge in native pixels. The comparison highlights out-of-tolerance and hidden-span claims. Selecting a mismatch zooms to its image location.

Each manifest case specifies its id, role, title, native width and height, tolerance in native pixels, Master SHA-256, and the flat names and SHA-256 digests of its prepared full-size JPEG and frozen profile JSON. Use `python -m archive_research.web.research.roof_trace_profile MASK NATIVE_WIDTH NATIVE_HEIGHT PROFILE_JSON` in the existing image-processing environment to prepare the sky-facing profile of a registered, full-frame binary mask. The web request only needs the prepared files.

For a focused follow-up on a reviewed practice photograph, set `ARCHIVE_ROOF_TRACE_OCCLUSION` to its case id at launch. The additional case accepts a separate pair of endpoints for each hidden span and reports the horizontal width claimed by the frozen prediction within their union. Reappearing roof between pairs is excluded from that measurement. Its case id and receipt name use the suffix `-hidden`. Existing references retain their original bindings.

## PostgreSQL workbench and retrieval checks

Install the `web` and `postgres` extras in the local runtime environment. The
private machine configuration supplies `workbench.database`, `socket_directory`,
`port`, `research_root` and `django_runtime`, plus `source_roots.archive` for holdings. The staff
interface shares catalogue lookup, comparison, case review and extract search.
Unit catalogues and portable research files supply the read-only inputs.
The PostgreSQL database needs the `vector` and `pg_trgm` extensions and
an existing `workbench` schema writable by the import role. Set
`workbench.review_root` to an existing private directory for saving reviews.

Using the project's guarded launcher, run the web management command
`workbench_import --all` for a cold rebuild. Add `--unit <key>` to refresh
selected units. `--extracts` updates only their extract projections. An offline
unit keeps its preceding projection. The import does not populate or replace
the authored tables. Restore those from their own backup before resuming reviews.

A site can optionally supply source-verified case readings through
`case-bindings.json` in its private runtime root (owner access only).
The caption and handwriting tests illustrate the binding format with synthetic
sources. Without a local binding, ordinary case and catalogue views remain available.

For a guarded comparison on a private copy, run
[`workbench-baseline.py`](../../../tools/workbench-baseline.py) with
`--runtime`, `--dump`, `--sha256`, `--panel`, a separate `--output`, `--run`
and `--reference`. The reference must be a complete, unscored replay.
Add `--requests-output` with a separate receipt path and `--case-snapshot`
with a private SQLite case snapshot alongside the dump to exercise the staff
views after ordered evidence matches. Both aliases stay read-only. Review
request warnings as well as status codes. The view probe uses a staff
principal and omits browser navigation, login and writes. Check saves and
undo on an independent disposable application database.

Run the read-only [retrieval health SQL](../../../tools/workbench-retrieval-health.sql)
with psql against the configured database. It checks import counts, vector
dimensions, zero norms, exact-vector pairs and clipping-to-caption coverage.
Use compatible non-null vector spaces for nearest-neighbour comparisons. Use
current, individually confirmed photo–crop pairs as relevance labels for
Recall@k. Keep unresolved reviews and historical bulk rejections out of the
confirmed labels.

After confirming a reprint, **Weitere Vorschläge ausblenden** collapses
open alternatives on the current comparison page. Expand the list to check
another possible reprint. The control writes no judgments. **Kein Abdruck**
applies to the individual pair. Submitting a retired bulk form returns 409
and a link back to the comparison. Earlier decisions remain readable.

Entity aliases are search terms. New entity records omit them. When checking
an older record, compare its evidence without the saved aliases and retain
the entire original record when calculating the citation binding. A change
to the source, review or cited revision still requires verification.

The optional machine settings `workbench.visual_space` and `workbench.visual_limit`
select the exact named vector space and number of visual candidates per photograph.
They default to the verified OpenCLIP ViT-B/32 letterbox-224-mean space and 20
candidates. Both the photograph and the WF-Sender crops must have vectors in the
selected space. Set the limit to a positive integer and restart the local workbench
after changing either setting.

### Archive-wide visual search

Open an indexed image in Recherche or use **+ Bilder** in the photo study.
Choose a collection or leave all collections selected. **Kombiniert** keeps
the original image fixed. DINOv3 and OpenCLIP use separate pgvector HNSW
indexes to shortlist archive-wide candidates by cosine distance. SIFT searches the retained local
features independently. Its shortlist needs no global similarity score.
All three methods use the same checked image and crop links for display.

The combined list sums reciprocal ranks with a constant of 20, taking at
most 20 candidates per method. Up to five pairs get a live geometry check.
Two places are reserved for the strongest SIFT results and the remaining
places go to the highest combined ranks. Exact mutual descriptor matches
feed deterministic RANSAC with a 12-point minimum. Supported pairs appear
first. A missing check is inconclusive. The separate newspaper comparison
keeps its existing pair reviews and shows saved geometry where available.

Matching descriptive text adds at most 0.006 to a combined rank score. This
requires two distinctive words or a shared full name with a dated Archiv WF
directory lead. Eligible text comes from a current TFA record, a single
WF-Sender caption candidate for the crop or the exact TRAFO page. A caption
proposal, page mention or directory entry still needs human review. These
links do not start a follow-up search or save an attribution.

On 21 December, 75,513 views per method had matching source bindings for
OpenCLIP and SIFT across 14 collections. Other views can still have DINOv3.
PostgreSQL 17 with pgvector 0.8.0 has separate partial cosine indexes for
384-dimensional DINOv3 and 512-dimensional OpenCLIP. The indexed expression
and predicate pin both model and dimension. Candidate discovery is approximate.
The query then checks source revisions and removes duplicates. It retries
with exact search if the shortlist yields too few displayable results.
Collection filters, requests over 20 and the specialist newspaper comparison
use exact vector search throughout. OCR remains in the German full-text GIN
index on `to_tsvector('german', search_text)`.

After rebuilding the PostgreSQL projection, run `manage workbench_hnsw`
through the same guarded workbench command as `manage workbench_import`.
Run it between imports. Readers can continue during construction. The command
builds one index at a time, verifies both definitions and updates planner
statistics. PostgreSQL maintains these indexes during subsequent imports.
Use `EXPLAIN` to check for `record_hnsw_dinov3_384` and
`record_hnsw_openclip_512` on archive-wide searches. A scan on
`record_vector_space` alone means the graph is unused. The build uses
`m=16` and `ef_construction=128`. Search breadth is transaction-local,
400 for DINOv3 and 600 for OpenCLIP.

On 21 December 2026 a local check used one seed per collection, including
a known TFA and WF-Sender pair. At breadth 400 OpenCLIP missed one fifth-place
neighbor. After widening its search, both methods returned all 280 expected
top-20 entries and all 14 first results in their respective display lists.
This tuning sample measures agreement with exact retrieval. Historical
relevance still needs review. Median retrieval time including binding checks
fell from 326 to 148 ms for DINOv3 and from 2,265 to 284 ms for OpenCLIP.
Exact queries ran first in this single pass, so cache warming can affect the
timings. Image rendering, SIFT and geometry are separate costs.

The photo and WF-Sender SIFT caches are reused. The third cache is
`cache/archive-sift-signatures.npz` in the private runtime root. To rebuild
it in the configured Django environment, use the existing guarded
`tools/workbench-sift.py` entry point with `--build-archive`. This reads
retained NPZ members, checks hashes and counts, then atomically replaces the
cache. A changed import or cache file triggers revalidation.

#### Faster independent SIFT search

After all three signature files are current, run `manage workbench_sift_cache`
through the same guarded command as `manage workbench_import`. It reads one
consistent PostgreSQL snapshot, checks all three gallery fingerprints and
atomically publishes `cache/sift-gallery-rows.json` with private permissions.
On the next process start, the first lookup can read these rows directly.
Import timestamps must match and every gallery still passes the original
signature checks. Missing, damaged or stale rows fall back to PostgreSQL.
Search never writes the cache.

The optional CPython module `_sift_scan` scans the same 128-bit signatures
in four independent ranges of views. Both probes per band, the 37-bit
Hamming cutoff, minimum distance per feature and view, and vote order stay
the same. The NumPy implementation handles missing builds, large batches
and requests with progress callbacks. Geometry still uses the original
arrays. Neither implementation uses a DINOv3 or CLIP shortlist.

For a fresh local checkout, build once with the runtime Python headers and
system compiler. Run from the checkout on the qualified workstation with
the existing private cache directory. Restart the manual workbench after
building. The Python ABI-specific binary stays local.

```sh
sudo -n /usr/local/libexec/iss-archive-job-guard launch --cwd "$PWD" -- /bin/bash -ec '
  umask 077
  runtime=/home/vladimir/archive-local/runtime
  export TMPDIR="$runtime/cache" PYTHONDONTWRITEBYTECODE=1
  py="$runtime/.venv/bin/python"
  src=src/archive_research/_sift_scan
  suffix=$("$py" -c "import sysconfig;print(sysconfig.get_config_var(\"EXT_SUFFIX\"))")
  inc=$("$py" -c "import sysconfig;print(sysconfig.get_path(\"include\"))")
  test ! -e "$src$suffix"
  cc -std=c11 -O3 -fPIC -pipe -Wall -Wextra -Werror -shared -I"$inc" "$src.c" -o "$src$suffix"
  PYTHONPATH="$PWD/src" "$py" -c "from archive_research import _sift_scan"
'
```

In the 21 December local check, three searches (TFA, WF-Sender and TRAFO)
gave byte-identical score arrays across all 75,523 indexed views. All 30
known pairs retained their recorded SIFT ranks through the top-50 cutoff
in both directions. The scanner changes lookup time only. Full search also
includes loading, checking source links, geometry and rendering.

For integration tests, use a disposable PostgreSQL instance with a test-only
project and machine configuration. Create a fresh database named
`archive_workbench_test_…` on its local socket, distinct from the project
database, with the extensions above and an empty `workbench` schema. Set
`ARCHIVE_WORKBENCH_TEST_DATABASE` to its name. Run
`python -B -m unittest test_workbench_postgres` with `src` and `tests` on
`PYTHONPATH` and `DJANGO_SETTINGS_MODULE=archive_research.web.settings`.
The tests create and drop their fixture tables. They skip without a test
database. The reading test uses two connections to exercise both lock orders,
checks a changed secondary OCR input, then commits, backs up, reopens and
retries the same correction before another refresh.

## Offline vocabulary for Recherche

The shared directory `<workbench.research_root>/vocabularies/` holds all
five original ZIPs, `sources.json` and the derived `search-terms.json`.
Move the directory together with the research area. The web application
reads the index locally. It does not fetch files, send queries to providers
or require another database. No vocabulary is installed per collection.

Run the existing guarded web command with `manage workbench_vocabulary`
to rebuild from local files. The command expects an existing directory.
The source receipt maps each key below to its ZIP basename in `file`,
the lowercase SHA-256 in `sha256`, the provider or URL in `source`,
the acquisition date in `retained` and attribution and rights notes in
`usage`. Retain the source archives with their notices. Verify a replacement
before updating its receipt. A failed validation leaves the previous index
available. Identical builds keep the existing file. Set
`vocabulary_enabled = false` under `[workbench]` in the machine configuration
and restart to disable hints without removing any files.

| Key | Input and use |
| --- | --- |
| `iss` | Historical ISS workbook bundle with its internal `provenance.json`. Read selected keyword columns and explicit Synonym cells. Each term keeps its workbook, sheet and cell. |
| `technik` | [Technikthesaurus](https://term.museum-digital.de/downloads#other-vocabularies-technikthesaurus) German JSON tags. |
| `tags`, `places` | [museum-digital](https://term.museum-digital.de/downloads) German JSON terms and places. Only records marked `+` enter the index. GND identifiers are supplied cross-references. |
| `open` | [OpenThesaurus](https://www.openthesaurus.de/about/download), Daniel Naber, LGPL 2.1 or later. Keep the text ZIP with LICENSE.txt. Suggest words from individual groups matching ISS or technical terms. |

Use an ordinary whole-term search such as **Messgerät**. Click a suggested
spelling to run the standard search with the current collection filter,
including reviewed readings. The original list and local evidence prompt
stay independent of the extra results. Word-part, quoted, operator and
numbered searches bypass the vocabulary. The spelling hints for Meßgerät
and Meßinstrument come from local rules.

One extra query may show up to five results for at most three alternatives.
Both labels must have a reciprocal, checked museum-digital synonym link,
a single matching GND identifier and local or technical support on each
side. At least one label must occur in the ISS sheets. Conflicting authority
references, place matches and multiple OpenThesaurus groups prevent automatic
expansion. Broader concepts and related processes never supply synonyms.
No variant updates a citation, review, transcription or catalogue field.

On 17 December 2026, 271 Django tests and three ISS reader tests passed.
After excluding unlocated extraction bundles, 31 affected Django checks
and the three reader tests passed again. A read-only comparison with hints
enabled and disabled preserved the original results, order and evidence
prompt in 20 searches. Eight searches displayed 38 additional leads.
Review of the excerpts found 34 plausible uses and four inconclusive
contexts. This selected sample cannot establish archive-wide precision.

## Research leads from TFA descriptions

Open a TFA catalogue record or its linked photograph in **Recherche**.
**Suchspuren aus der Beschreibung** offers up to eight search terms.
Expand **Vollständige Beschreibung und Quelle** for the unabridged text,
record key and revision. The view reads the current description on every
request. No extracted clue is saved or inserted into an evidence prompt.

The local rules inspect the first 12,000 characters. They favour identifiers
and short opening phrases, keep job roles and dates tied to explicit labels
and also look for report titles, series and activities. Only ISS and
Technikthesaurus entries can add technical terms from the opening phrase.
Missing vocabulary files leave the text rules available. A term can still
have another meaning. An orderer may be absent from the photograph, and
a matching type code cannot identify an individual device.

**Fotobestellung** shows the unit explicitly named as ordering the photo.
Keep the printed Abt. or Bereich in the search. A separately labelled
Abteilung can refer to the requester. The workplace shown may be different.
**Findbuch** identifies a quoted historical label. Multiword labels use
phrase search so a leading hyphen inside the label cannot exclude a word.
If the opening already shows the same wording, the label appears once.
A single word in later prose adds no new link. Uncertain readings remain
in the full description. All suggestions follow the current record revision.

Searches run on click across collections. A single explicit HF-Sender or
WF-Sender citation with issue, year and page can also produce a direct link.
The view checks the imported page key, PDF path and page number with one
local lookup. Compare the printed page number and the image before citing it.
No model call, external lookup, catalogue write or OCR update occurs.

On 17 December 2026 the full web suite passed 281 tests. After the last
parsing changes, 55 focused tests passed again. A read-only sample of 22
TFA descriptions yielded 73 suggestions. Each phrase was present in the
description and the panel retained its record key and revision. The sample
helped tune the rules and cannot establish accuracy. Six of ten selected
search links found the literal phrase in at least one other result. The
remaining four produced no additional verbatim match. A short code composed
of single characters timed out in testing. The link now keeps a printed
manufacturer when present and skips the bare code. Manual searches retain
their existing timeout.

## Local photo intake

**Archivsuche** is the start page. Search across all imported collections
by default or choose **Katalog und Findmittel** for catalogue entries.
**Bestand** opens catalogue browsing. **Weiterarbeiten** reopens saved studies.
Photograph results link to the same study view.
The photograph opens directly in **Einzelrecherche**. Click a thumbnail to
add or remove a comparison. The questions, description draft and current
selection remain available during searches. **Zusammenhänge** shows the
larger collection, including saved relationships and ignored results.

The configured study keeps its existing questions and history. Other
catalogue photographs use their own record keys in the same journal
and open through `/recherche/foto/?item=…`. Only the configured study
requires its private plan. A catalogue entry without a Master remains
readable with image comparison unavailable. The first explicit save
binds the questions and source revision. Reopening a changed source requires
review. Confirmed answers update the draft only.
Opening the page and searching do not save any decisions.

A single JPEG or PNG and optional literal phrase still use temporary
preparation. Other indexed images without a catalogue photograph also
use temporary preparation. One preparation runs at a time. Temporary results
have no study journal. Catalogue photos open in the study, including those
selected from the temporary results.

The former separate home page, standalone catalogue preparation report and
December demonstration launcher are obsolete. Their files were retained
outside the application. Do not start a parallel research workbench.
Pair verification, OCR correction, the test cases and prepared enquiries
serve separate purposes and keep their original evidence links.

The local review view uses a read-only database snapshot. It shows the
source, available OCR, up to six similar images and current TFA pair
judgments where applicable. Open the comparison to review a proposed
reproduction. A person or department in an order can lead to related
records without identifying the person or equipment in the photograph.

Choose **Suchziel** to prioritize comparison photos, use and publication,
or people and departments. For a catalogue photo, use **Spuren vorschlagen**
after changing the goal. The study and preparation share a metadata parser.
The optional operator phrase stays literal. Up to three distinct searches
draw from the complete list before the compact display limit. Uncertain
readings of catalogue fields remain available for manual investigation.

Preparation retrieves up to 40 index candidates per search plus corrected
readings. It verifies exact words, explicitly labelled compound prefixes
and bounded code spelling variants against the current text. It ranks
photos using shared subject words, full photo dates and requesters, with
department as a tie breaker. Each search shows up to three additional
pages or objects. A verified page reference can instead bring in up to
ten photographs citing that page. Check the scan before confirming a print. One
further search can use a different code near the match in a displayed
passage. Repeated pages and returns to the starting photo are suppressed.

The study follows the archive result order. It groups duplicate evidence and
hides ignored revisions. Confirmed links and cited answer keywords explain
possible comparisons. Open the archive results to include saved readings and
earlier case findings. The clue list reuses
searches attached to saved evidence and distinguishes open keywords.
Unsaved search history lasts only until reload. Ignored revisions remain
hidden. No automatic search runs when a decision is saved.

Results are suggestions. OCR can mix columns or separate words at line
breaks. Check the linked scan. A timeout is shown separately from an empty
result. Local search performs no catalogue edit, save or language model call.

The optional picker needs absolute paths in the launching environment.
Set `ARCHIVE_INTAKE_PYTHON` to the existing offline image environment's
Python and `ARCHIVE_INTAKE_RUNNER` to its DINOv3 runner ZIP. Only the
checksum-verified safetensors data is loaded from that bundle. Without
both settings the archive search remains available. The approved local
exception accepts a raw body up to 16 MiB and a single frame up to 32 MP.
The processor uses stdin, German Tesseract and the installed CPU encoder.
It composites transparency on white. The workbench keeps the file and
query vector in memory and never adds either to the collection or index.
The separate prepared Bildrecherche reports keep their original bindings.

### Intake verification on 17 December 2026

The development checkout passed 299 Django tests in an isolated synthetic
runtime and five image processor tests in the offline image environment.
Three reference images reproduced the stored DINOv3 query vectors to six
decimal places of cosine similarity. Browser checks covered login, progress,
a second request during preparation, a local PNG, the source photograph,
the follow-up excerpt, six comparison images and a narrow mobile viewport.

Ten catalogue photographs were selected in deterministic order after
excluding known pilot and comparison records. All ten cases opened twice
with six visual candidates each. Nine yielded additional literal text hits.
Six had useful catalogue comparisons by subject or series on inspection.
One follow-up reached the statement timeout and the primary results
remained available. The final pass suppressed a redundant search for a
result's own inventory number. First-pass median preparation took 7.5
seconds. This small exercise measured machine work only. It established
neither recognition time nor an archive-wide identification rate.

## Study search and on-demand research assistance

Open the active study and use **Spuren aus Bildern** to search the local
archive. A noun before an identified type code can be searched on its own.
For single alphabetic terms of 8–40 letters, two ordinary results alternate
with one prefix match from the German full-text index while both streams
have results. This includes newspaper text. It cannot reconstruct arbitrary
OCR gaps or find a word anywhere inside a compound. Simple searches with
up to three short letter-number codes per alternative try spaced and joined
spellings and verify adjacency in the record. An empty combined search can
offer individual searches. The selected scope and collection are preserved.

**Recherchehilfe · Sol** opens a local preview. Select up to twelve notes
from the current comparison, study photographs, pins and links. Review any
title terms before adding them. Remove personal or restricted information
from the notes and optional question. Requester names have temporary aliases
for this request. The browser restores names locally in suggestions and
searches. Only **Geprüfte Notizen an Sol senden** invokes the installed
Codex CLI with ChatGPT authentication. It sends the selected notes, goals
and question with fixed instructions. Account usage applies. There is no
API-key fallback, web search, background submission or automatic resubmission.
Closing the dialog does not cancel a request already sent.

The assistant checks quotations against the submitted notes. A matching
quotation does not establish that the interpretation is correct. Compare
the source image before drawing conclusions. **Suche** starts a local archive
search. **Als Frage** opens the normal editable form with the cited sources
selected. Only saving the form adds an open lead to the entity. Unused
suggestions disappear on reload or replacement. The catalogue stays unchanged.

## M2 workbench test results

### M2.1 verification

On 17 December 2026 the full Django web suite passed 262 tests, the
selected Python suites passed 132, and the isolated PostgreSQL suite
passed all six. Six additional peer-review regressions passed, including
the replacement-crop case on PostgreSQL. These checks overlap in coverage.

The PostgreSQL rehearsal verified both import/save orderings, the saved
revision after reconnecting and the unchanged revision after an identical
retry. A separate disposable rehearsal reopened a cited finding from a
second record after a spelling was added. Revising it to an open question
removed the superseded claim from search and the local evidence prompt.

The following measurements used a temporary PostgreSQL 17 instance and
synthetic photo–clipping decisions. Each column gives the median of three
trials at each starting size. The read includes reconstruction of the review
history. The save includes the synchronous backup, timed separately. The
other two streams held minimal fixtures. No timings include rendering,
human input or recognition.

| Starting decisions | Read | Save including backup | Backup alone |
| ---: | ---: | ---: | ---: |
| 100 | 13 ms | 172 ms | 140 ms |
| 1,000 | 125 ms | 440 ms | 174 ms |
| 5,000 | 642 ms | 1,736 ms | 411 ms |

The save still rereads and validates the history. Keep backups enabled and
profile that work before increasing the review volume.

### Earlier M2 verification

On 17 December 2026, all 137 focused tests passed against the release source.
Django reported no system check issues. This run covered the modules below.
It excluded the optional PostgreSQL integration suite and the full legacy suite.

| Test runner | Modules | Passed |
| --- | --- | ---: |
| Django under `archive_research.web` | `test_entities`, `test_archive_research`, `test_workbench_interface`, `test_page_readings`, `test_incoming`, `test_archive_neighbors`, `test_physical_inventory`, `test_save_integrity` | 86 |
| Python unittest under `tests/` | `test_workbench_inputs`, `test_workbench_reviews`, `test_authored_history`, `test_sift_retrieval`, `test_workbench_dinov3_batch` | 51 |

A separate read-only check found all three previously reviewed comparisons
by inventory number, review text and caption. Each comparison also reopened
from both the photograph and the printed source. The check covered corrected
and unchanged OCR, preserved the distinction between an open question and a
confirmed match, and left the review history unchanged.

### Finding a known photograph or clipping

An earlier retrieval evaluation used 30 known pairs from 26 WF-Sender issues.
Each cell counts queries where the expected counterpart appeared among the
first ten results for the indicated method. The last row combines the two
lists, so it can include up to 20 distinct candidates per query.

| Retrieval method | Photograph to clipping | Clipping to photograph |
| --- | ---: | ---: |
| DINOv3 | 26/30 | 27/30 |
| SIFT | 20/30 | 26/30 |
| Both methods independently | 18/30 | 23/30 |
| Either method | 28/30 | 30/30 |

Across both directions, 37 of 41 SIFT candidates with geometric support in
the first ten positions matched the expected counterpart. The other four
included possible repeat printings and a different exposure. Geometric support
is a reason to compare the sources. These known pairs cannot establish an
archive-wide false match rate. No recognition time was inferred from typing
or clicking during review.
