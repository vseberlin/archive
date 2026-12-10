"""Rebuildable projections of installed, source-bound research lookups."""

from collections import Counter
from contextlib import contextmanager
import hashlib
import json
from functools import lru_cache
from pathlib import Path, PurePosixPath
import re
from zipfile import BadZipFile, ZipFile

from .workbench_inputs import (
    OFFLINE_ERRNOS, InputIntegrityError, InputOfflineError, _Research, _clip_space,
    _locator, _relative, _require_same, _row, _stamp,
)


_RESEARCH = "indexes/research-lookup.jsonl"
_PHOTO = "indexes/photo-lookup.jsonl"
_FIGURE = "indexes/figure-lookup.jsonl"
_LOOKUPS = {
    "archiv-wf": (_RESEARCH,),
    "baeckerhandwerk": (_PHOTO,),
    "bibliothek": (_RESEARCH,),
    "brigadebuecher": (_RESEARCH,),
    "feb": (_RESEARCH,),
    "kurt-schwarz": (_PHOTO,),
    "objektsammlung": (_RESEARCH,),
    "paragon": (_RESEARCH,),
    "pressebildarchiv-wf": (_PHOTO,),
    "wf-alben": (_PHOTO, _FIGURE),
}
RETAINED_LOOKUP_UNITS = frozenset(_LOOKUPS)
_PHYSICAL_FEB = "FEB_ Forschungs-und-Entwicklungsberichte_aus_dem_WF"
_SHA256 = re.compile(r"[0-9a-f]{64}")
_METHOD_COUNT = re.compile(r"^- (\S+) · ([0-9,]+) rows?$", re.MULTILINE)
_FEB_PILOT = "evidence/positioned-extraction-trial-20261116/outputs/"


def _indexed(rows, key_field):
    indexed = {}
    for row in rows:
        key = row[key_field]
        if not key or key in indexed:
            raise InputIntegrityError(f"Missing or duplicate returned result key: {key!r}")
        indexed[key] = row
    return indexed


class _Lookups:
    def __init__(self, unit, holdings_root, research_root):
        self.unit = unit
        self.physical = _PHYSICAL_FEB if unit == "feb" else unit
        self.holdings = Path(holdings_root).resolve(strict=True)
        base = Path(research_root).resolve(strict=True)
        self.root = self.path(base, self.physical)
        try:
            manifest = self.path(self.root, "SHA256SUMS")
            stamp = _stamp(manifest)
            self.research = _Research(base, unit, physical_name=self.physical)
        except (FileNotFoundError, ValueError) as error:
            raise InputIntegrityError(f"Missing or invalid checksum manifest: {self.unit}/SHA256SUMS") from error
        _require_same(self.research.index_stamps[manifest], stamp, manifest.name)
        self.verified_zips = set()
        self.documents = lru_cache(maxsize=6)(self._document)
        self.results = lru_cache(maxsize=10)(self._results)
        self.archive_members = lru_cache(maxsize=4)(self._archive_members)
        self.source = lru_cache(maxsize=2048)(self._source)
        self.figure_index = lru_cache(maxsize=1)(self._figure_index)
        self.feb_visual_manifest = lru_cache(maxsize=2)(self._feb_visual_manifest)
        self.caption_index = lru_cache(maxsize=2)(self._caption_index)

    @staticmethod
    def path(root, name):
        path = (root / _relative(name)).resolve(strict=True)
        if not path.is_relative_to(root):
            raise InputIntegrityError(f"Path escapes its configured root: {name}")
        return path

    def _research_file(self, name):
        digest = self.research.checksums.get(name)
        if not digest:
            raise InputIntegrityError(f"Result missing from retained research manifest: {self.unit}/{name}")
        if not _SHA256.fullmatch(digest):
            raise InputIntegrityError(f"Invalid digest in retained research manifest: {self.unit}/{name}")
        path = self.research.path(name)
        stamp = _stamp(path)
        _require_same(stamp, self.research.index_stamps.setdefault(path, stamp), name)
        return path

    @contextmanager
    def _zip(self, name):
        path = self._research_file(name)
        stamp = self.research.index_stamps[path]
        if name in self.verified_zips:
            with ZipFile(path) as package:
                yield package
        else:
            with self.research.open_verified_zip(name) as package:
                yield package
            self.verified_zips.add(name)
        _require_same(_stamp(path), stamp, name)

    def _source(self, root, name, digest, member=None, page=None):
        parts = PurePosixPath(_relative(name)).parts
        if root != "holdings" or parts[:2] != ("units", self.physical):
            raise InputIntegrityError(f"{self.unit} source outside its holdings: {name}")
        if not digest or not _SHA256.fullmatch(digest):
            raise InputIntegrityError(f"Invalid source digest: {name}")
        self.path(self.holdings, name)
        selectors = {k: v for k, v in (("member", member), ("page", page)) if v is not None}
        return _locator(root, name, digest, **selectors)

    def _document(self, archive, member=None, digest=None):
        if member is None:
            data = self._data(archive)
        else:
            with self._zip(archive) as package:
                data = package.read(_relative(member))
        if digest:
            _require_same(hashlib.sha256(data).hexdigest(), digest, archive)
        return json.loads(data)

    def _data(self, name):
        path = self._research_file(name)
        data = self.research.data(name)
        _require_same(_stamp(path), self.research.index_stamps[path], name)
        return data

    def _results(self, archive, member, selector):
        document = self.documents(archive, member)
        if selector:
            result = document["methods"][selector]
            model = result.get("model")
            return _indexed(result["rows"], "id"), model
        return _indexed(document["rows"], "key"), document.get("model")

    def _figure_index(self, name):
        pages = self.documents(name)["pages"]
        entries = (
            {"id": figure["id"], "page": page, "figure": figure}
            for page in pages for figure in page["figures"]
        )
        return _indexed(pages, "id"), _indexed(entries, "id")

    def _feb_visual_manifest(self, archive, member):
        manifest = self.documents(archive, member)
        return _indexed(manifest["rows"], "id"), manifest["models"]

    def _caption_index(self, name):
        entries = (
            {"id": page["draft_reading"]["page_id"], "ordinal": ordinal, "page": page}
            for ordinal, page in enumerate(self.documents(name)["pages"])
        )
        return _indexed(entries, "id")

    def _archive_members(self, archive):
        with self._zip(archive) as package:
            members = package.namelist()
        if len(set(members)) != len(members):
            raise InputIntegrityError(f"Duplicate ZIP members: {archive}")
        return frozenset(members)

    def result(self, archive, key, member=None):
        if member and _relative(member) not in self.archive_members(archive):
            raise InputIntegrityError(f"Missing ZIP member {archive}:{member}")
        return self.research.locator(archive, key=key, archive_member=member)

    def verify_member(self, archive, member, expected):
        with self._zip(archive) as package, package.open(member) as file:
            digest = hashlib.file_digest(file, "sha256").hexdigest()
        _require_same(digest, expected, f"{archive}:{member}")
        return digest

    def feb_figure_features(self, archive, record, figure):
        features = figure["features"]
        manifest_member = features["model_manifest_member"]
        _require_same(PurePosixPath(archive).name, features["crop_sift_clip_archive"], archive)
        records, models = self.feb_visual_manifest(archive, manifest_member)
        page = records[record["id"]]
        _require_same(page["sha256"], record["raster_sha256"], archive)
        returned = _indexed(page["figures"], "id")[figure["id"]]
        _require_same(returned["crop"], figure["crop"], archive)
        _require_same(returned["crop_sha256"], figure["crop_sha256"], archive)
        sift = returned["sift"]
        _require_same(sift, features["sift"], archive)
        sift_result = self.result(archive, figure["id"], sift["member"])
        sift_result["member_sha256"] = self.verify_member(archive, sift["member"], sift["sha256"])
        return {
            **features,
            "sift": {**sift, "model": models["sift"], "result": sift_result},
            "clip": {
                "model": models["clip"],
                "embedding": returned[features["clip_values_key"]],
                "result": self.result(archive, figure["id"], manifest_member),
            },
        }

    def transcript(self, lookup, source):
        archive = lookup["result_archive"]
        response = self.documents(archive, None, lookup["receipt_sha256"])
        preparation = self.documents(lookup["preparation_member"], None, lookup["preparation_sha256"])
        context = f"{archive}: response and prepared source"
        _require_same(preparation["source"]["path"], source["path"], context)
        _require_same(preparation["source"]["sha256"], source["sha256"], context)
        _require_same(preparation["member"], source["member"], context)
        _require_same(preparation["transport"]["request_sha256"], response["request_sha256"], context)
        assessment = response["assessment"]
        _require_same(assessment["page_id"], lookup["result_key"], context)
        _require_same(assessment["text_status"], lookup["status"], context)
        requested_model = preparation["transport"].get("model")
        return {
            "assessment": assessment,
            "provider": response["provider"],
            "requested_model": requested_model,
            "model": response["model"],
            "model_basis": response["model_basis"],
            "model_matches_request": response["model"] == requested_model if requested_model else None,
            "qualified": False,
            "preparation": self.research.locator(lookup["preparation_member"]),
            "prepared_view": {
                name: preparation.get(name) for name in ("source", "kind", "index", "member")
            },
        }

    def row(self, method, lookup_name, lookup, source, result, content, text=""):
        kind = f"extract.{method}"
        clip = content if method == "clip" else (content.get("features") or {}).get("clip")
        embedding = space = None
        if isinstance(clip, dict):
            record = clip.get("record", clip)
            model = record.get("model") or clip.get("model") or {}
            values = record.get("embedding")
            if isinstance(values, list) and isinstance(model, dict) and model.get("name") == "OpenCLIP ViT-B-32":
                space = _clip_space(len(values), model.get("sha256"), model.get("frame"))
                embedding = values if space else None
        return _row(self.unit, kind, (result["path"], result["archive_member"], result["key"]), {
            "record_key": lookup["record_key"],
            "metadata_adopted": False,
            "method": method,
            "source": source,
            "result": result,
            "lookup": self.research.locator(lookup_name),
            "lookup_record": lookup,
            "content": content,
            "text": text,
        }, text, embedding, space)

    def brigade_captions(self, draft, lookup):
        name = lookup.get("caption_sidecar")
        if not name:
            return
        entry = self.caption_index(name)[lookup["result_key"]]
        page = entry["page"]
        source = draft.payload["source"]
        _require_same(page["source"]["path"], source["path"], name)
        _require_same(page["source"]["sha256"], source["sha256"], name)
        _require_same(page["master_member"], source.get("member"), name)
        _require_same(page["pdf_leaf"], source.get("page"), name)
        _require_same(page["draft_reading"]["sha256"], draft.payload["result"]["sha256"], name)
        selector = f'/pages/{entry["ordinal"]}'
        for ordinal, candidate in enumerate(page["caption_candidates"]):
            result = self.result(name, candidate["id"])
            result["selector"] = f"{selector}/caption_candidates/{ordinal}"
            content = {"candidate": candidate, "page_key": page["page_key"],
                       "page_raster_sha256": page["page_raster_sha256"],
                       "source_display_dimensions": page["source_display_dimensions"]}
            yield self.row("caption_candidate", _RESEARCH, lookup, source, result, content)
        if positioned := page["retained_positioned_regions"]:
            result = self.result(name, page["page_key"])
            result["selector"] = f"{selector}/retained_positioned_regions"
            text = "\n".join(line["text"] for block in positioned["blocks"] for line in block["lines"]
                             if line.get("text"))
            yield self.row("positioned_regions", _RESEARCH, lookup, source, result, positioned, text)

    def research_row(self, lookup):
        method, key = lookup["method"], lookup["result_key"]
        archive, member = lookup["result_archive"], lookup["result_member"]
        source = self.source(lookup["source_root"], lookup["source_path"], lookup["source_sha256"],
                             lookup.get("source_member"), lookup.get("page"))
        digest = lookup.get("result_sha256") or lookup.get("receipt_sha256")
        result = self.result(archive, key, member)
        text = lookup.get("text") or ""
        if method == "draft_transcript":
            content = self.transcript(lookup, source)
            text = "\n".join(line["text"] for line in content["assessment"]["lines"])
        elif self.unit == "feb":
            pages, figures = self.figure_index(lookup.get("index") or archive)
            if method == "figure":
                record, figure = figures[key]["page"], figures[key]["figure"]
                _require_same(member, figure["crop"], archive)
                result["member_sha256"] = self.verify_member(archive, member, figure["crop_sha256"])
                content = {**figure, "features": self.feb_figure_features(archive, record, figure)}
            else:
                record = pages[key]
                content = {name: value for name, value in record.items() if name != "figures"}
            _require_same(record["source_path"], source["path"], key)
            _require_same(record["source_sha256"], source["sha256"], key)
        elif method == "figure":
            regions, _ = self.results(archive, "regions.json", None)
            region = regions[key]
            _require_same(result["sha256"], lookup["result_sha256"], archive)
            result["member_sha256"] = self.verify_member(archive, member, region["raster_sha256"])
            content = {"region": region, "features": {
                name.removesuffix(".json"): self.results(archive, name, None)[0][key]
                for name in lookup["feature_manifests"]
            }}
        elif member:
            content = self.results(archive, member, None)[0][key]
        else:
            content = self.documents(archive, None, digest)
            if self.unit == "bibliothek":
                receipt_page = content["result"]["page"]
                _require_same(receipt_page["source"]["path"], source["path"], archive)
                _require_same(receipt_page["source"]["sha256"], source["sha256"], archive)
                artifacts = []
                for artifact in lookup["artifacts"]:
                    name = artifact["member"]
                    _require_same(self.research.checksums.get(name), artifact["sha256"], name)
                    artifacts.append({"kind": artifact["kind"], "result": self.research.locator(name)})
                content = {**content, "bound_artifacts": artifacts}
        return self.row(method, _RESEARCH, lookup, source, result, content, text)

    def research_rows(self, lookup):
        row = self.research_row(lookup)
        yield row
        if row.kind == "extract.draft_transcript":
            yield from self.brigade_captions(row, lookup)

    def photo_rows(self, lookup):
        ref = lookup["source"]
        source = self.source(ref["root"], ref["path"], ref["sha256"])
        if not lookup["methods"]:
            raise InputIntegrityError(f"Photo lookup has no returned methods: {lookup['key']}")
        for method, ref in lookup["methods"].items():
            archive, member, key = ref["archive"], ref["member"], ref["key"]
            result = self.result(archive, key, member)
            selector = method if member == "results.json" else None
            records, model = self.results(archive, member, selector)
            record = records[key]
            digest = record.get("transport_sha256", record.get("raster_sha256"))
            _require_same(digest, lookup["transport_sha256"], f"{archive}:{key}")
            content = {"record": record, "model": model}
            text = (lookup.get(f"{method}_text") or "") if method in {"ocr", "paddle"} else ""
            yield self.row(method, _PHOTO, lookup, source, result, content, text)

    def figure_row(self, lookup):
        ref = lookup["page_source"]
        source = self.source(ref["root"], ref["path"], ref["sha256"])
        archive, key = lookup["archive"], lookup["key"]
        result = self.result(archive, key, lookup["raster_path"])
        region = self.results(archive, "regions.json", None)[0][key]
        _require_same(region["raster_sha256"], lookup["raster_sha256"], key)
        result["member_sha256"] = self.verify_member(archive, lookup["raster_path"], lookup["raster_sha256"])
        content = {"region": region, "features": {
            name: self.results(archive, lookup[f"{name}_member"], None)[0][key]
            for name in ("clip", "sift")
        }}
        return self.row("figure", _FIGURE, lookup, source, result, content)

    def feb_source(self, name, digest, page):
        # These installed pilot records use both unit-relative Master paths
        # and the full path at preparation time.
        name = name.removeprefix("/mnt/volume/iss-archive/")
        if name.startswith("masters/"):
            name = f"units/{self.physical}/{name}"
        return self.source("holdings", name, digest, page=page)

    def feb_pilot_rows(self):
        pages_name = _FEB_PILOT + "feb-20261205-search-pages.jsonl"
        raw_name = _FEB_PILOT + "feb-20261205-raw-evidence.jsonl"
        for name in (pages_name, raw_name):
            self._research_file(name)
        raw = {}
        with self.research.open_index(raw_name) as lines:
            for ordinal, line in enumerate(lines):
                row = json.loads(line)
                key = row["page_key"]
                if key in raw:
                    raise InputIntegrityError(f"Duplicate FEB word evidence: {key}")
                raw[key] = {"ordinal": ordinal, "data": row}
        bindings = {}
        with self.research.open_index(pages_name) as lines:
            for ordinal, line in enumerate(lines):
                row = json.loads(line)
                key = row["page_key"]
                if key in bindings:
                    raise InputIntegrityError(f"Duplicate FEB pilot page: {key}")
                bindings[key] = row
                evidence = raw.pop(key, None)
                text = row.get("search_text") or ""
                if not evidence and not text and not row.get("regional_entries"):
                    continue
                source = self.feb_source(row["master_path"], row["source_sha256"], row["page"])
                result = self.result(pages_name, key)
                result["row"] = ordinal
                content = {"reading": row}
                if evidence:
                    content["word_evidence"] = evidence["data"]
                    content["word_evidence_result"] = self.research.locator(raw_name, row=evidence["ordinal"])
                yield self.row("prior_ocr", pages_name, {"record_key": row["inventory"]},
                               source, result, content, text)
        _require_same(set(raw), set(), raw_name)

        name = _FEB_PILOT + "feb-20261205-language-corrections.json"
        for ordinal, correction in enumerate(self.documents(name)["pages"]):
            key = correction["page_key"]
            bound = bindings[key]
            source = self.feb_source(bound["master_path"], bound["source_sha256"], bound["page"])
            _require_same(correction["source_sha256"], source["sha256"], name)
            result = self.result(name, key)
            result["selector"] = f"/pages/{ordinal}"
            yield self.row("prior_language_correction", pages_name, {"record_key": bound["inventory"]},
                           source, result, correction, correction.get("search_text") or "")

        for name in sorted(self.research.checksums):
            if not name.startswith(_FEB_PILOT + "feb-20261205-regions-batch-") or not name.endswith(".json"):
                continue
            review_name = name.replace("-regions-batch-", "-regions-review-main-")
            reviews = (_indexed(self.documents(review_name), "key")
                       if review_name in self.research.checksums else {})
            for ordinal, row in enumerate(self.documents(name)):
                key = row["key"]
                bound = bindings[row["page_key"]]
                source = self.feb_source(row["source_path"], row["source_sha256"], row["page"])
                prior = self.feb_source(bound["master_path"], bound["source_sha256"], bound["page"])
                _require_same(source, prior, name)
                result = self.result(name, key)
                result["selector"] = f"/{ordinal}"
                content = {"region": row}
                if key in reviews:
                    content["review"] = reviews[key]
                    content["review_result"] = self.research.locator(review_name, key=key)
                yield self.row("prior_region", pages_name, {"record_key": bound["inventory"]},
                               source, result, content, row.get("draft") or "")

        name = _FEB_PILOT + "rd-final-test-predictions-20261129.json"
        document = self.documents(name)
        for ordinal, row in enumerate(document["pages"]):
            source = self.feb_source(row["pdf_path"], row["source_sha256"], row["physical_page"])
            result = self.result(name, row["id"])
            result["selector"] = f"/pages/{ordinal}"
            content = {field: row[field] for field in ("status", "source_frame", "display")}
            for method in ("native", "ocr"):
                content[method] = {field: value for field, value in row[method].items() if field != "command"}
            content["recipe"] = document["recipe"]
            content["box_convention"] = document["box_convention"]
            content["reading_order"] = document["reading_order"]
            text = " ".join(word["text"] for method in ("native", "ocr") for word in content[method]["words"])
            yield self.row("prior_test_prediction", name, {"record_key": row["object"]},
                           source, result, content, text)

    def verify_lookup_counts(self, entries, methods):
        if _RESEARCH in entries:
            name = "indexes/source-bound-lookup.md"
            summary = self._data(name).decode("utf-8")
            expected = {method: int(count.replace(",", "")) for method, count in _METHOD_COUNT.findall(summary)}
            observed = {method: count for method, count in methods.items()
                        if method not in {"caption_candidate", "positioned_regions"}}
            _require_same(expected, observed, name)
        else:
            name = "indexes/photo-coverage.json"
            summary = self.documents(name)
            _require_same(summary["photos"] + summary["support"], entries[_PHOTO], name)
            figures = entries[_FIGURE]
            _require_same(summary["figure_crops"], figures, name)
            if figures:
                _require_same(methods.pop("figure"), figures, name)
                methods.update({"clip": figures, "sift": figures})
            _require_same(summary["methods"], dict(methods), name)

    def rows(self):
        seen = set()
        entries = Counter()
        methods = Counter()
        readers = {
            _RESEARCH: self.research_rows,
            _PHOTO: self.photo_rows,
            _FIGURE: lambda lookup: (self.figure_row(lookup),),
        }
        for name in _LOOKUPS[self.unit]:
            self._research_file(name)
            read = readers[name]
            previously_seen = len(seen)
            with self.research.open_index(name) as file:
                for number, line in enumerate(file, 1):
                    entries[name] += 1
                    try:
                        for row in read(json.loads(line)):
                            if row.key in seen:
                                raise InputIntegrityError(f"Duplicate projected result: {row.key}")
                            seen.add(row.key)
                            methods[row.kind.removeprefix("extract.")] += 1
                            yield row
                    except (KeyError, TypeError, ValueError, BadZipFile) as error:
                        raise InputIntegrityError(f"{self.unit} {name}:{number}: {error}") from error
            if len(seen) == previously_seen:
                raise InputIntegrityError(f"Empty retained lookup: {self.unit}/{name}")
        self.verify_lookup_counts(entries, methods)
        if self.unit == "feb":
            yield from self.feb_pilot_rows()
        self.research.verify_indexes()


def iter_retained_extracts(unit, *, holdings_root, research_root):
    """Read installed extracts. Consume fully before committing a refresh."""
    if unit not in RETAINED_LOOKUP_UNITS:
        return
    try:
        yield from _Lookups(unit, holdings_root, research_root).rows()
    except UnicodeError as error:
        raise InputIntegrityError(f"{unit} retained input is not valid UTF-8: {error}") from error
    except OSError as error:
        if isinstance(error, FileNotFoundError) or error.errno in OFFLINE_ERRNOS:
            raise InputOfflineError(f"{unit} retained input unavailable: {error.filename or error}") from error
        raise
