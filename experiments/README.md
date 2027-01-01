# Offline experiments

The staff application has no dependency on this directory. Keep one search
engine. Use a disposable build of the application for each change. Experimental
routes, fixtures, and measurements stay outside the wheel and portable package.
Never point a trial at the staff environment, socket, writable journals or backups.

## 1 January 2027

The [dated search trial](../docs/archive-search-validation-2027-01-01.md)
includes the full [experimental patch](dated-ingestion.patch) based on
`fe69f89`. Check it with `git apply --check --whitespace=error experiments/dated-ingestion.patch`
in a disposable source copy. Keep G0 as the reference.

The [passage review report](../docs/archive-passage-review-2027-01-01.md)
describes the private input contract, offline packaging and synthetic tests.
The [publication review](../docs/archive-publication-review-2027-01-01.md)
records which changes reached main and which remain experiments.

## Reconstruct the 25 December builds

The [peer review](../docs/archive-search-review-2026-12-26.md) lists the eight
variants, test commands, coverage and open questions. Use
[search_matrix.py](search_matrix.py) from a full clone to prepare a fresh
tree for one variant. It reads a fixed Git commit and checks the resulting
Python sources against the measured build before reporting success.

## Search comparison

Use two private installations named `corrected/env` and `vector/env` in a fresh
run under the private sandbox. Build each wheel from its own clean copy of
`src/` and `pyproject.toml`. Apply [the vector patch](../docs/stored-search-vector.patch)
only in the disposable vector copy. Put the matching tools, benchmarks, tests and
experiment code alongside each environment. Use the same frozen panel, case
snapshot, manual workbook, database dump and original replay and staff receipts
in the run's private retained directory. Use copied evidence, a new machine
secret, a deliberately unbound test socket and private writable paths.

Launch `corrected/env/bin/python -IBu experiments/search_trial.py --root RUN
--dump-sha256 DIGEST` through the archive guard. The runner checks both installed
packages and uses verified socket-only restores. The first and repeated passes
alternate build order. The shared machine's operating system cache remains
intact. First fetch timing includes ranking and the server's first batch.
Decode timing measures driver retrieval and JSON conversion. Screening includes
nested current-reading calls, so avoid summing overlapping phases.

A completed run is a measurement. Review evidence changes, unfinished requests,
photo comparisons, storage costs, real sessions, save and undo, stale writes and
HNSW before adoption. Keep the original application and projection available.
No benchmark switches the staff launcher. Defer graph and storage reduction.

### Follow-up on cancellations and exact photo comparisons

Use a third disposable installation named `tuned`. Start from the stored-vector
source, apply [the local predicate patch](local-predicates.patch) with `patch -p1`
inside that copy and rebuild its wheel. Include the current binary-safe staff
probe. The patch also changes the disposable restore helper in that copy.
Use a fresh projection. Generated column names depend on the rules and unit
folders. Rebuild if either changes. TFA ownership, selected Paragon masters and
crop revision checks still run at query time.

After both earlier runs and media verification, launch
`tuned/env/bin/python -IBu tuned/experiments/predicate_trial.py` from the private
run directory through the archive guard. It requires the checked control
receipts, runs all 38 exact comparisons twice around the replay, two focused
passes and a complete staff sweep, then writes `retained/tuned-review.md` after
database cleanup. Preserve the `tuned*` receipts. A repeat needs a new directory.

### Current target restrictions and follow-up controls

For the [24–25 December comparison](../docs/archive-search-review-2026-12-25.md),
keep a frozen copy of the tuned build. In a separate disposable copy of that
build apply the following change before rebuilding the wheel and running the
PostgreSQL regressions against a fresh test database.

```sh
patch --batch --fuzz=0 -p1 < experiments/search-restrictions.patch
```

Use the same inputs for both builds. A restriction on a current page or
region must exclude the corresponding image even when its digest and vector
remain unchanged. The candidate increased photo latency in both trials.
The three patches belong only in disposable builds.

The [relationship trial](trial_graph.py) runs inside a guarded read-only
snapshot with a pinned reference and an empty private graph directory.
The [follow-up trial](followup_trial.py) accepts screened mentions from
such a study. Supply an empty mapping for an empty graph or omit mentions
for the independent OCR control. In a single-threaded test process, enter
`proposed_leads(plan)` around the shared search call, then use `additions`
to reject lost or reordered sources. Check editions, copies, revisions
and scan evidence separately before interpreting a new source.

## Other studies

Run `python -m experiments.geomatching` or
`python -m experiments.reference_diagnostics` from the development tree with
the installed application. The evaluation URL configuration is for an isolated
Django test environment only. The regression suite demonstrates it with
a separate template directory. There is no staff URL switch.

## Roof tracing evaluation

Set `ARCHIVE_ROOF_TRACE_PACKET` to an explicitly prepared manifest under the private trial’s `inputs` directory in the isolated test environment. Use the separate evaluation URL configuration with the experiment template directory. The packet pairs a practice photograph with a different photograph for an independent reading.

Click along the visible edge, adding corners around vertical chimney sides. Use **Mark hidden span** between the two points where the edge disappears and reappears. It also supports an obstruction at either end. **Start separate span** starts another section without scoring the space between. Ctrl+wheel zooms at the pointer. Shift+drag pans. Drag a vertex to correct it or choose **Undo**. Drafts are kept in this browser profile. **Save human trace** writes the first completed reference to a source-bound JSON file in the trial’s `outputs` directory. The saved reference reopens from disk. **Reveal prediction** then compares it with the frozen extractor output. The fresh case requires its own saved reference.

Comparison measures the arc length of the human’s visible lines within or beyond the tolerance, and the horizontal width of predicted edges across explicitly marked hidden spans. Mean distance samples along the human line and uses the nearest predicted edge in native pixels. The comparison highlights out-of-tolerance and hidden-span claims. Selecting a mismatch zooms to its image location.

Each manifest case specifies its id, role, title, native width and height, tolerance in native pixels, Master SHA-256, and the flat names and SHA-256 digests of its prepared full-size JPEG and frozen profile JSON. Use `python -m experiments.roof_trace_profile MASK NATIVE_WIDTH NATIVE_HEIGHT PROFILE_JSON` in the existing image-processing environment to prepare the sky-facing profile of a registered, full-frame binary mask. The web request only needs the prepared files.

For a focused follow-up on a reviewed practice photograph, set `ARCHIVE_ROOF_TRACE_OCCLUSION` to its case id at launch. The additional case accepts a separate pair of endpoints for each hidden span and reports the horizontal width claimed by the frozen prediction within their union. Reappearing roof between pairs is excluded from that measurement. Its case id and receipt name use the suffix `-hidden`. Existing references retain their original bindings.
