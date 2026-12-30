"""Read-only projection of retained inputs and explicitly supplied mixed inventories."""
import csv
from collections import Counter, defaultdict
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass
import errno
from functools import lru_cache
import hashlib
import json
import logging
import math
import os
from pathlib import Path, PurePosixPath
import sqlite3
from typing import Iterator
from zipfile import BadZipFile, ZipFile

from .identity import valid_uid
from .unit_config import CORE, UNITS


LOGGER = logging.getLogger(__name__)
PHYSICAL_UNIT = dict(CORE)
CLIP_WEIGHTS = "ac4f8c4b88af6d963118cbf40ad93176d092abbedfcb752601ae1866352656e6"
CLIP_SPACE = f"openclip:ViT-B-32:{CLIP_WEIGHTS}:letterbox-224-mean:512"
FEATURES = "indexes/feature-bindings.csv"
TFA_CLIP_RETURN = "evidence/tfa-extraction/runpod-reviewed-return.json"
TFA_CLIP_PACKAGE = "evidence/tfa-extraction/provisional/tfa-runpod-features"
OFFLINE_ERRNOS = {errno.ENOENT, errno.ESTALE, errno.ENODEV, errno.ENXIO, errno.EIO,
                  errno.EREMOTEIO, errno.ENOTCONN, errno.ETIMEDOUT}
# Alternatives are ordered. Composite keys preserve the declared member order.
CATALOGUE_KEYS = {
    "tfa": {
        "objects": (("record_key",),),
        "representations": (("record_key", "role", "final_relative_path"),),
        "checksums": (("path",),),
        "subdivisions": (("scheme_id", "subdivision_id"),),
        "object_subdivisions": (("record_key", "scheme_id", "subdivision_id"),),
        "reconciliation_decisions": (("record_key",),),
        "source_disposition": (("source_path", "source_role", "final_path"),),
        "drain_list": (("source_path", "source_role", "final_path"),),
        "accession_holds": (("record_key", "accession_state"),),
        "meta": (("key",),),
    },
    "wf-sender": {
        "objects": (("carrier_key",),),
        "representations": (("carrier_key", "role", "sequence", "final_relative_path"),
                            ("carrier_key", "role", "final_relative_path")),
        "source_disposition": (("source_path", "source_role", "final_path"),),
    },
}


class InputOfflineError(RuntimeError):
    """A mandatory source could not be opened; preserve the previous projection."""


class InputIntegrityError(RuntimeError):
    """Retained records disagree or contain ambiguous identities."""


@dataclass(frozen=True)
class ProjectionRow:
    unit: str
    kind: str
    key: str
    payload: dict
    search_text: str = ""
    embedding: list[float] | None = None
    vector_space: str | None = None


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _sha(value):
    return value.removeprefix("sha256:").lower() if value else None


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _key(unit, kind, *parts):
    return f"{unit}:{kind}:{_json(parts)}"


def _row(unit, kind, parts, payload, text="", embedding=None, space=None):
    if embedding is not None and (
        not isinstance(embedding, list) or not embedding
        or not all(type(v) in (float, int) and math.isfinite(v) for v in embedding)
        or not any(embedding)
    ):
        raise InputIntegrityError(f"Invalid embedding for {unit} {parts}")
    return ProjectionRow(unit, kind, _key(unit, kind, *parts), payload, text, embedding, space)


def _relative(value):
    path = PurePosixPath(value)
    if not value or path.is_absolute() or "\\" in value or ".." in path.parts or path == PurePosixPath("."):
        raise InputIntegrityError(f"Invalid relative path: {value!r}")
    return str(path)


def _stamp(path):
    return _stat_stamp(path.stat())


def _stat_stamp(stat):
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def _require_same(left, right, context):
    if left != right:
        raise InputIntegrityError(f"Conflicting source binding: {context}")


def _words(words):
    return " ".join(str(word["text"]).strip() for word in words if word.get("text")).strip()


def _locator(root, path, sha256=None, **selectors):
    return {"root": root, "path": _relative(path), "sha256": _sha(sha256), **selectors}


def _pointer(document, selector):
    current = document
    for component in selector.removeprefix("/").split("/"):
        item = component.replace("~1", "/").replace("~0", "~")
        current = current[int(item)] if isinstance(current, list) else current[item]
    return current


class _Research:
    def __init__(self, base, unit, *, physical_name=None):
        self.base = base.resolve(strict=True)
        self.unit = unit
        self.root = self.base / (physical_name or PHYSICAL_UNIT[unit])
        self.checksums = {}
        self.checksum_file_sha256 = None
        self.index_stamps = {}
        self.remote_clip = None
        self._json_cache = lru_cache(maxsize=3)(self.read_json)
        path = self.path("SHA256SUMS")
        content = path.read_bytes()
        self.index_stamps[path] = _stamp(path)
        self.checksum_file_sha256 = _digest(content)
        for line in content.decode("utf-8").splitlines():
            if line:
                digest, name = line.split("  ", 1)
                name = _relative(name)
                if name in self.checksums:
                    raise InputIntegrityError(f"Duplicate manifest member: {name}")
                self.checksums[name] = digest

    def path(self, name):
        path = (self.root / _relative(name)).resolve(strict=True)
        if not path.is_relative_to(self.root):
            raise InputIntegrityError(f"Research member escapes {self.unit}: {name}")
        return path

    def locator(self, name, **selectors):
        return _locator("research", f"{self.root.name}/{name}", self.checksums.get(name), **selectors)

    def verify_indexes(self):
        for path, stamp in self.index_stamps.items():
            _require_same(_stamp(path), stamp, path.name)

    def data(self, name, expected=None):
        path = self.path(name)
        data = path.read_bytes()
        expected = _sha(expected or self.checksums.get(name))
        if expected and _digest(data) != expected:
            raise InputIntegrityError(f"Retained research checksum mismatch: {self.unit}/{name}")
        return data

    def read_json(self, name):
        return json.loads(self.data(name).decode("utf-8"))

    def cached_json(self, name):
        return self._json_cache(name)

    @contextmanager
    def open_verified_zip(self, name):
        expected = self.checksums.get(name)
        if not expected:
            raise InputIntegrityError(f"Result ZIP missing from retained research manifest: {self.unit}/{name}")
        path = self.path(name)
        with path.open("rb") as handle:
            stamp = _stat_stamp(os.fstat(handle.fileno()))
            _require_same(_stamp(self.path(name)), stamp, name)
            actual = hashlib.file_digest(handle, "sha256").hexdigest()
            _require_same(_stat_stamp(os.fstat(handle.fileno())), stamp, name)
            if actual != expected:
                raise InputIntegrityError(f"Retained result ZIP checksum mismatch: {self.unit}/{name}")
            handle.seek(0)
            try:
                with ZipFile(handle) as archive:
                    yield archive
            finally:
                _require_same(_stat_stamp(os.fstat(handle.fileno())), stamp, name)
                _require_same(_stamp(self.path(name)), stamp, name)
            self.index_stamps[path] = stamp

    @contextmanager
    def open_index(self, name, *, verify_hash=True):
        # Indices are bounded. Hash exactly the bytes consumed by each iterator.
        path = self.path(name)
        self.index_stamps[path] = _stamp(path)
        digest = hashlib.sha256()

        def lines(handle):
            for line in handle:
                digest.update(line)
                yield line.decode("utf-8")

        with path.open("rb") as handle:
            yield lines(handle)
        if verify_hash and name in self.checksums:
            _require_same(digest.hexdigest(), self.checksums[name], name)
        _require_same(_stamp(path), self.index_stamps[path], name)

    def records(self, name):
        with self.open_index(name) as lines:
            if name.endswith((".tsv", ".csv")):
                delimiter = "\t" if name.endswith(".tsv") else ","
                yield from csv.DictReader(lines, delimiter=delimiter)
            else:
                for line in lines:
                    yield json.loads(line)


class _Holdings:
    def __init__(self, base, unit):
        self.base = base.resolve(strict=True)
        self.dir = f"units/{PHYSICAL_UNIT[unit]}"
        self.catalogue = f"{self.dir}/db-restore/RESTORE.sqlite"
        self.path = (self.base / self.catalogue).resolve(strict=True)
        if not self.path.is_relative_to(self.base):
            raise InputIntegrityError(f"Catalogue escapes holdings: {unit}")
        self.stamp = _stamp(self.path)
        self.objects = {}
        self.representations = {}

    def archive_path(self, value):
        name = _relative(value)
        if not name.startswith("units/"):
            return f"{self.dir}/{name}"
        if not name.startswith(f"{self.dir}/"):
            raise InputIntegrityError(f"Source outside selected holdings unit: {value!r}")
        return name

    def source(self, path, digest=None, **selectors):
        return _locator("holdings", self.archive_path(path), digest, **selectors)


def _semantic_identity(columns, metadata, fallback):
    for columns_in_key in columns:
        values = tuple(metadata.get(column) for column in columns_in_key)
        if all(value is not None and value != "" for value in values):
            return columns_in_key, values
    return ("sqlite_rowid",), (fallback,)


def _catalogue(unit, holdings, *, objects_only=False):
    with closing(sqlite3.connect(holdings.path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        db.row_factory = sqlite3.Row
        tables = db.execute(
            "SELECT name FROM sqlite_schema WHERE type='table' AND name NOT GLOB 'sqlite_*' ORDER BY name"
        )
        for (table,) in tables:
            if objects_only and table != "objects":
                continue
            kind = f"catalogue.{table}"
            quoted = '"' + table.replace('"', '""') + '"'
            for item in db.execute(f"SELECT rowid, * FROM {quoted} ORDER BY rowid"):
                meta = {column: item[column] for column in item.keys()[1:]}
                cols, local = _semantic_identity(CATALOGUE_KEYS[unit].get(table, ()), meta, item[0])
                object_id = meta.get("record_key" if unit == "tfa" else "carrier_key")
                object_key = _key(unit, "catalogue.objects", object_id) if object_id else None
                supplied_uid = next((meta.get(k) for k in ("uid", "object_uid", "archival_object_identifier")
                                     if valid_uid(meta.get(k))), None)
                payload = {
                    "source": _locator("holdings", holdings.catalogue, table=table,
                                       key_columns=list(cols), key_values=list(local)),
                    "metadata": meta, "object_key": object_key, "uid": supplied_uid,
                    "key_basis": "rowid_fallback" if cols == ("sqlite_rowid",) else "semantic",
                }
                if table == "objects":
                    holdings.objects[object_id] = (object_key, meta)
                if table == "representations" and meta.get("final_relative_path"):
                    relpath = holdings.archive_path(meta["final_relative_path"])
                    digest = _sha(meta.get("final_sha256"))
                    prior = holdings.representations.setdefault(relpath, (object_key, digest, meta.get("role")))
                    _require_same(prior, (object_key, digest, meta.get("role")), relpath)
                text = ""
                if table == "objects":
                    fields = ("inventory", "title", "description", "creator", "date_text",
                              "object_type", "material", "places", "tags", "collections", "subdivisions")
                    text = "\n".join(str(meta[k]) for k in fields if meta.get(k))
                yield _row(unit, kind, local, payload, text)
    _require_same(_stamp(holdings.path), holdings.stamp, holdings.catalogue)


def _metadata_except(mapping, *fields):
    return {key: value for key, value in mapping.items() if key not in fields}


def _inventory(unit, research):
    for index, row in enumerate(research.records("inventory.csv"), 1):
        key = (row["member"],) if unit == "wf-sender" else tuple(
            row.get(name) for name in ("source_root", "object_key", "kind", "source_path",
                                       "result_root", "result", "row_index")
        )
        payload = {"metadata": row, "result": research.locator("inventory.csv", record=index)}
        yield _row(unit, "inventory", key, payload)


def _tfa_master(holdings, binding):
    record_key = binding["record_key"]
    if record_key not in holdings.objects:
        raise InputIntegrityError(f"TFA feature has no catalogue object: {record_key}")
    object_key, catalogue = holdings.objects[record_key]
    name = holdings.archive_path(binding["master_relative_path"])
    digest = _sha(binding["source_sha256"])
    _require_same(name, holdings.archive_path(catalogue["master_relative_path"]), record_key)
    _require_same(digest, _sha(catalogue["master_sha256"]), record_key)
    frame = int(binding["frame_index"]) if binding["frame_index"] else None
    return object_key, holdings.source(name, digest, representation="master", frame=frame)


def _clip_space(dimensions, weights, framing, preprocess=None):
    if dimensions != 512 or _sha(weights) != CLIP_WEIGHTS:
        return None
    # The retained WF recipe and TFA local recipe both use 224-pixel,
    # mean-padded letterboxing before the stock OpenCLIP normalization.
    if framing == "letterbox-224-mean" or (
        framing == "letterbox" and isinstance(preprocess, str)
        and "Resize(size=224, interpolation=bicubic" in preprocess
        and "Normalize(mean=[0.48145466, 0.4578275, 0.40821073]" in preprocess
        and "std=[0.26862954, 0.26130258, 0.27577711]" in preprocess
    ):
        return CLIP_SPACE
    return None


def _tfa_returned_clip(research, binding, citations):
    features_name = TFA_CLIP_PACKAGE + "/features.json"
    worker_name = TFA_CLIP_PACKAGE + "/worker.py"
    if research.remote_clip is None:
        receipt = research.read_json(TFA_CLIP_RETURN)
        manifest_digest = receipt["input_binding"]["features_sha256"]
        worker_digest = receipt["runtime"]["worker_sha256"]
        manifest = json.loads(research.data(features_name, manifest_digest))
        research.data(worker_name, worker_digest)
        inputs = {item["id"]: item for item in manifest["items"]}
        _require_same(len(inputs), len(manifest["items"]), features_name)
        research.remote_clip = receipt, manifest, inputs
    receipt, manifest, inputs = research.remote_clip
    selector = binding["selector"]
    output = _pointer(receipt, selector)
    row = _pointer(receipt, selector.removesuffix("/outputs/visual"))
    _require_same(row["record_key"], binding["record_key"], selector)
    _require_same(row["source"]["path"], citations["source"]["path"], selector)
    _require_same(_sha(row["source"]["sha256"]), citations["source"]["sha256"], selector)
    _require_same(_sha(output["sha256"]), citations["artifact"]["sha256"], selector)
    _require_same(Path(output["path"]).name, Path(binding["artifact_member"]).name, selector)
    image = inputs[row["id"]]["visual"]
    _require_same(image["size"], [224, 224], selector)
    return {
        "encoder": "ViT-B-32", "model_sha256": _sha(manifest["model"]["sha256"]),
        "framing": "letterbox-224-mean", "input_view_sha256": _sha(image["sha256"]),
        "input_manifest": research.locator(features_name, selector={"id": row["id"], "field": "visual"}),
        "worker": research.locator(worker_name), "runtime": receipt["runtime"],
    }


def _tfa_vector(research, binding, identity, citations):
    artifact = binding["artifact_member"]
    if binding["family"] == "dinov3":
        from .workbench_dinov3 import legacy_vector
        yield legacy_vector(research, binding, identity, citations)
        return
    raw = json.loads(research.data(artifact, binding["artifact_sha256"]))
    vector = raw["vector"]
    meta = _metadata_except(raw, "vector")
    dimension = len(vector)
    if "dimensions" in meta:
        _require_same(meta["dimensions"], dimension, artifact)
    if binding["evidence_member"] == TFA_CLIP_RETURN:
        meta.update(_tfa_returned_clip(research, binding, citations))
    space = _clip_space(dimension, meta.get("model_sha256"), meta.get("framing"), meta.get("preprocess"))
    payload = {**citations, "method": "openclip", "metadata": meta, "dimensions": dimension,
               "compatibility": "compatible" if space else "unverified",
               "image_role": "photo", "result": citations["artifact"]}
    yield _row("tfa", "embedding", identity, payload, embedding=vector, space=space)


def _tfa_detections(research, binding, identity, citations):
    name, selector = binding["evidence_member"], binding["selector"]
    raw = research.cached_json(name)
    photo = _pointer(raw, selector)
    _require_same(_sha(photo.get("source_sha256") or photo["master_sha256"]),
                  citations["source"]["sha256"], name)
    result_type = "source_result"
    if "views" in photo:
        selected = set(photo["merged_proposal_ids"])
        proposals = []
        use_ids = set()
        for view_index, view in enumerate(photo["views"]):
            use_ids.add(view["id"])
            for index, proposal in enumerate(view["detections"]):
                if proposal["id"] in selected:
                    proposals.append((proposal, f"{selector}/views/{view_index}/detections/{index}", view["sha256"]))
        _require_same({p["id"] for p, _, _ in proposals}, selected, selector)
        raw_count = sum(len(view["detections"]) for view in photo["views"])
    else:
        _require_same(photo["frame"], citations["source"]["frame"], selector)
        use_ids = set(photo["selected_tile_ids"])
        proposals = [(p, f"{selector}/proposals/{i}", None) for i, p in enumerate(photo["proposals"])]
        raw_count = None
        result_type = "local_coverage_receipt"
    model = raw.get("model")
    common = {"object_key": citations["object_key"], "source": citations["source"],
              "method": "grounding-dino", "coordinate_space": "source raster pixels, top-left XYWH",
              "metadata_adopted": False}
    yield _row("tfa", "run", identity, {
        **common, "result": citations["result"], "supporting": citations["supporting"],
        "binding_key": citations["binding_key"], "model": model, "settings": raw.get("settings"),
        "result_type": result_type, "status": binding["status"],
        "source_size": photo["source_size"], "returned_views": len(use_ids),
        "raw_detections": raw_count, "projected_regions": len(proposals),
        "source_result_sha256": _sha(photo.get("result_sha256")),
    })
    for proposal, at, view_sha in proposals:
        yield _row("tfa", "region", (*identity, proposal["id"]), {
            **common, "result": research.locator(name, selector=at),
            "run_key": _key("tfa", "run", *identity), "proposal_id": proposal["id"],
            "label": proposal["phrase"], "score": proposal["score"],
            "box_xywh": proposal["source_xywh"], "input_view_sha256": view_sha,
            "view_id": proposal.get("view_id"), "clipped_to_view": proposal.get("clipped_to_view"),
        }, proposal["phrase"])


def _draft_fields(record):
    return tuple(record.get(field) for field in (
        "draft_text", "status", "input_png_sha256", "access_box_xyxy",
        "xy_scale_access_per_input", "coordinate_origin", "record_key", "inventory",
    ))


def _tfa_ocr(research, binding, identity, citations, line_entries):
    selector, name = binding["selector"], binding["evidence_member"]
    family = binding["family"]
    if family == "tesseract-draft":
        if selector.startswith("/"):
            fields = _draft_fields(_pointer(research.cached_json(name), selector))
        else:
            parts = selector.split()
            if len(parts) != 2 or parts[0] != "line" or not parts[1].isdigit() or int(parts[1]) < 1:
                raise InputIntegrityError(f"Unrecognized draft OCR selector: {selector}")
            if name not in line_entries:
                # Only retain the text and binding fields needed by this projection.
                line_entries[name] = [_draft_fields(row) for row in research.records(name)]
            fields = line_entries[name][int(parts[1]) - 1]
        text, status, image_digest, region, transform, coordinates, record_key, inventory = fields
        _require_same(record_key, binding["record_key"], f"{selector} draft OCR record_key")
        _require_same(inventory, binding["inventory"], f"{selector} draft OCR inventory")
        metadata = {"status": status, "input_view_sha256": image_digest, "box_xyxy": region,
                    "transform": transform, "coordinate_space": coordinates}
    else:
        document = research.cached_json(name)
        if family == "ocr":
            text = _words(document.get("words", []))
            result = document["result"]
            metadata = {"recipe": result["recipe"], "transform": result.get("transform")}
            selector = "/words"
        else:
            result = _pointer(document, selector)
            text = result.get("text") or _words(result.get("words", []))
            metadata = {"input_view_sha256": result.get("png_sha256"),
                        "status": binding["status"], "token_limit_reached": result.get("token_limit_reached")}
    if text and text.strip():
        yield _row("tfa", "passage", identity, {
            **citations, "result": research.locator(name, selector=selector),
            "method": family, "metadata": metadata, "metadata_adopted": False,
        }, text)


def _check_tfa_crop(research, binding, pointer, member, digest):
    support = research.cached_json(binding["supporting_member"])
    parts = pointer.split("/")
    if len(parts) == 3 and parts[:2] == ["", "cases"] and parts[2].isdigit():
        case = master = _pointer(support, pointer)
        master_digest_field = "source_sha256"
    elif (len(parts) == 5 and parts[:2] == ["", "parents"] and parts[3] == "strips"
          and parts[2].isdigit() and parts[4].isdigit()):
        # A retry strip owns only the crop fields. Its enclosing parent owns the
        # archival source identity, which differs from the original crop digest.
        case = _pointer(support, pointer)
        master = _pointer(support, pointer.split("/strips/", 1)[0])
        master_digest_field = "master_sha256"
    else:
        raise InputIntegrityError(f"Unrecognized Paddle crop reference: {pointer}")
    crop_path = PurePosixPath(member)
    if crop_path.suffix != ".png":
        raise InputIntegrityError(f"Expected a Paddle PNG crop member: {member}")
    crop_id = crop_path.stem
    for supplied, expected, field in (
        (case.get("id"), crop_id, "id"),
        (case.get("crop_id"), crop_id, "crop_id"),
        (master.get("inventory"), binding["inventory"], "inventory"),
        (_sha(master.get(master_digest_field)), _sha(binding["source_sha256"]), master_digest_field),
        (_sha(case.get("png_sha256")), digest, "png_sha256"),
    ):
        if supplied is not None and supplied != "":
            _require_same(supplied, expected, f"{binding['supporting_member']}{pointer} {field}")
    result = _pointer(research.cached_json(binding["evidence_member"]), binding["selector"])
    _require_same(result.get("crop_id"), crop_id, f"{member} result crop_id")
    _require_same(_sha(result.get("png_sha256")), digest, f"{member} result png_sha256")


def _tfa_artifact(research, binding, stack, archives):
    name = binding["artifact_member"]
    if not name:
        return None
    locator = research.locator(name)
    claimed = _sha(binding["artifact_sha256"])
    if claimed and binding["family"].startswith("paddle-") and name.endswith(".zip"):
        pointer, separator, member = binding["supporting_selector"].partition(" ")
        if not separator or not member:
            raise InputIntegrityError(f"Missing Paddle crop selector for {name}")
        member = _relative(member)
        if name not in archives:
            archive = stack.enter_context(research.open_verified_zip(name))
            archives[name] = archive, {}
        archive, verified = archives[name]
        if member not in verified:
            with archive.open(member) as crop:
                # ZipExtFile has no raw OS descriptor; hash the decompressed bytes.
                verified[member] = hashlib.file_digest(crop, "sha256").hexdigest()
        _require_same(verified[member], claimed, f"{name}!{member}")
        _check_tfa_crop(research, binding, pointer, member, claimed)
        return {**locator, "member": member, "member_sha256": claimed}
    if claimed:
        if locator["sha256"]:
            _require_same(locator["sha256"], claimed, name)
        locator["sha256"] = claimed
    return locator


def _tfa(holdings, research):
    unit = "tfa"
    for row in research.records("indexes/photo-coverage.jsonl"):
        object_key = _key(unit, "catalogue.objects", row["record_key"])
        result = research.locator("indexes/photo-coverage.jsonl",
                                  selector={"record_key": row["record_key"]})
        yield _row(unit, "coverage", (row["record_key"],), {
            "object_key": object_key, "result": result, "metadata": row,
        })
    for row in research.records("indexes/feature-binding-gaps.tsv"):
        yield _row(unit, "gap", ("feature_binding", row["member"]), {
            "status": "excluded", "metadata": row, "result": research.locator(row["member"]),
        })

    with ExitStack() as stack:
        yield from _tfa_features(holdings, research, stack)


def _tfa_binding(holdings, research, binding, stack, archives):
    family = binding["family"]
    object_key, source = _tfa_master(holdings, binding)
    result = research.locator(binding["evidence_member"], selector=binding["selector"])
    artifact = _tfa_artifact(research, binding, stack, archives)
    supporting = (research.locator(binding["supporting_member"], selector=binding["supporting_selector"])
                  if binding["supporting_member"] else None)
    evidence = tuple(binding[name] for name in (
        "evidence_member", "selector", "artifact_member", "supporting_member", "supporting_selector",
    ))
    identity = (binding["record_key"], family, _digest(_json(evidence).encode("utf-8")))
    return identity, {"source": source, "result": result, "artifact": artifact, "supporting": supporting,
                      "object_key": object_key, "binding_key": _key("tfa", "feature_binding", *identity)}


def _tfa_features(holdings, research, stack):
    unit = "tfa"
    detector_masters = set()
    line_entries = {}
    archives = {}
    for number, binding in enumerate(research.records(FEATURES), 1):
        family = binding["family"]
        identity, citations = _tfa_binding(holdings, research, binding, stack, archives)
        yield _row(unit, "feature_binding", identity, {
            **citations, "metadata": binding, "method": family,
            "binding": research.locator(FEATURES, record=number),
        })
        if family in {"visual", "dinov3"} and citations["artifact"]:
            yield from _tfa_vector(research, binding, identity, citations)
        elif family == "grounding-dino":
            detector_masters.add(binding["record_key"])
            yield from _tfa_detections(research, binding, identity, citations)
        elif family in {"ocr", "tesseract-draft", "tesseract-crop-control", "paddle-ocr-crop"}:
            yield from _tfa_ocr(research, binding, identity, citations, line_entries)
    yield _row(unit, "coverage", ("grounding-dino", "master-count"), {
        "method": "grounding-dino", "master_count": len(detector_masters),
        "result": research.locator(FEATURES),
    })


def _wf_historical(research):
    unit, name = "wf-sender", "indexes/pilot-records.json"
    document = research.read_json(name)
    for index, case in enumerate(document["cases"]):
        yield _row(unit, "historical_case", (case["key"],), {
            "case_key": case["key"], "synthetic": case["synthetic"], "metadata": case,
            "result": research.locator(name, selector=f"/cases/{index}"),
            "projection_only": True, "metadata_adopted": False,
        })
    for index, assertion in enumerate(document["assertions"]):
        parts = (assertion["case_key"], assertion["key"], assertion["revision"])
        yield _row(unit, "historical_assertion", parts, {
            "case_key": parts[0], "assertion_key": parts[1], "revision": parts[2],
            "synthetic": assertion["synthetic"], "metadata": assertion,
            "result": research.locator(name, selector=f"/assertions/{index}"),
            "projection_only": True, "metadata_adopted": False,
        })


def _wf_historical_extractions(research):
    unit = "wf-sender"
    name = "indexes/wf-1967-1968-extractions-20261201.jsonl"
    provenance_name = "indexes/wf-1967-1968-index-provenance.json"
    provenance = research.read_json(provenance_name)
    availability = Counter()
    valid_uid_count = 0
    for index, row in enumerate(research.records(name), 1):
        state = row["availability"]
        availability[state] += 1
        uid = row["object_uid"] if valid_uid(row.get("object_uid")) else None
        valid_uid_count += int(uid is not None)
        vector = row.get("vector")
        yield _row(unit, "historical_extraction", (row["kind"], row["key"]), {
            "uid": uid, "method": row["extractor"], "availability": state,
            "metadata": _metadata_except(row, "vector"),
            "result": research.locator(name, line=index),
            "retained_vector_dimensions": len(vector) if isinstance(vector, list) else None,
            "projection_only": True, "metadata_adopted": False,
        })
    yield _row(unit, "coverage", ("historical-extractions-1967-1968",), {
        "result": research.locator(provenance_name), "entries": research.locator(name),
        "retained_by_availability": dict(availability), "valid_uid_count": valid_uid_count,
        "omitted_original_entry_counts": provenance["omitted_original_entry_counts"],
        "metadata": provenance, "historical_vectors_indexed": False,
    })


def _wf_page(holdings, research, index, mapped, at, coordinate_space, transform):
    unit = "wf-sender"
    page = index["page_key"]
    filename = holdings.archive_path(index["source_path"])
    digest = _sha(index["source_sha256"])
    _require_same(filename, holdings.archive_path(mapped["source_relative_path"]), page)
    _require_same(digest, _sha(mapped["source_sha256"]), page)
    _require_same(index["page"], mapped["pdf_leaf"], page)
    if filename not in holdings.representations:
        raise InputIntegrityError(f"WF-Sender page representation missing in catalogue: {page}")
    object_key, catalogue_digest, role = holdings.representations[filename]
    _require_same(digest, catalogue_digest, page)
    _require_same(object_key, _key(unit, "catalogue.objects", mapped["record_key"]), page)
    source = holdings.source(filename, digest, representation=role, page=index["page"])
    result = research.locator(index["source_map"], selector=at)
    positioned = _metadata_except(mapped.get("positioned_text") or {}, "native_words")
    payload = {
        "object_key": object_key, "page_key": page, "source": source, "result": result,
        "coordinate_space": coordinate_space, "transform": transform,
        "raster_size": [mapped["width"], mapped["height"]], "raster_sha256": mapped["raster_sha256"],
        "pdf_dimensions_pt": mapped["pdf_dimensions_pt"], "text_evidence": positioned,
        "metadata": index,
    }
    return _row(unit, "page", (page,), payload)


def _wf_native(research, page, mapped, older):
    unit, page_key = "wf-sender", page["page_key"]
    positioned = mapped.get("positioned_text") or {}
    text = _words(positioned.get("native_words") or [])
    result = page["result"]
    method = "native-pdf-text"
    if text:
        result = {**result, "selector": result["selector"] + "/positioned_text/native_words"}
    else:
        evidence_sha = positioned.get("evidence_sha256")
        if not evidence_sha or evidence_sha not in older:
            return
        name = older[evidence_sha]
        record = json.loads(research.data(name, evidence_sha))
        text = _words(record.get("words") or [])
        result = research.locator(name, selector="/words")
        method = record["result"]["recipe"]["extractor"]
        earlier_page = record["result"]["page"]
        earlier_source = earlier_page["source"]
        _require_same(_sha(earlier_source["sha256"]), page["source"]["sha256"], page_key)
        _require_same(_relative(earlier_source["path"]), page["source"]["path"],
                      f"{page_key} retained PDF source path")
        # A PDF Page.index is the physical one-based leaf. Page.member instead
        # identifies the source member in the archival object.
        _require_same(earlier_page["kind"], "pdf", page_key)
        _require_same(earlier_page["index"], page["source"]["page"], f"{page_key} physical PDF leaf")
        member = earlier_page.get("member")
        if type(member) is not int or member < 1:
            raise InputIntegrityError(f"Invalid retained PDF source member: {page_key}")
        result.update(source_member=member, physical_page=earlier_page["index"])
    if text:
        yield _row(unit, "passage", ("native", page_key), {
            "object_key": page["object_key"], "page_key": page_key, "source": page["source"],
            "result": result, "method": method, "coordinate_space": page["coordinate_space"],
            "metadata_adopted": False,
        }, text)


def _wf_caption_rows(research, name, pages, caption_document):
    unit = "wf-sender"
    for page_index, caption_page in enumerate(caption_document["pages"]):
        page_key = caption_page["page_key"]
        page = pages[page_key]
        _require_same(_sha(caption_page["source_sha256"]), page["source"]["sha256"], page_key)
        _require_same(caption_page["raster_sha256"], page["raster_sha256"], page_key)
        for candidate_index, candidate in enumerate(caption_page["caption_candidates"]):
            selector = f"/pages/{page_index}/caption_candidates/{candidate_index}"
            payload = {
                "page_key": page_key, "object_key": page["object_key"], "caption_id": candidate["id"],
                "source": page["source"], "result": research.locator(name, selector=selector),
                "method": "caption", "coordinate_space": page["coordinate_space"],
                "box_pdf_pt_xyxy": candidate["box_pdf_pt_xyxy"],
                "metadata": _metadata_except(candidate, "text"), "metadata_adopted": False,
            }
            yield _row(unit, "passage", ("caption", page_key, candidate["id"]), payload, candidate["text"] or "")


def _wf_ocr_rows(research, name, pages, document):
    unit = "wf-sender"
    for target_index, target in enumerate(document["targets"]):
        page_key = target["page_key"]
        page = pages[page_key]
        _require_same(_sha(target["source_sha256"]), page["source"]["sha256"], page_key)
        _require_same(target["page_sha256"], page["raster_sha256"], page_key)
        selector = f"/targets/{target_index}"
        payload = {
            "page_key": page_key, "object_key": page["object_key"], "target_key": target["target_key"],
            "source": page["source"], "result": research.locator(name, selector=selector),
            "method": "ocr", "coordinate_space": page["coordinate_space"],
            "box_pdf_pt_xyxy": target["box_pdf_pt_xyxy"],
            "input_view_sha256": target["crop_png_sha256"],
            "metadata": _metadata_except(target, "words"), "metadata_adopted": False,
        }
        yield _row(unit, "passage", ("ocr", page_key, target["target_key"]),
                   payload, _words(target.get("words") or []))


def _zip_json(result_zip, name):
    return json.loads(result_zip.read(name).decode("utf-8"))


def _wf_crops(research, name, pages, caption_document, result_zip):
    unit = "wf-sender"
    directory = set(result_zip.namelist())
    if len(directory) != len(result_zip.infolist()):
        raise InputIntegrityError(f"Duplicate ZIP members: {name}")
    figures = {}
    for page_index, caption_page in enumerate(caption_document["pages"]):
        for figure_index, figure in enumerate(caption_page["figures"]):
            crop = figure["figure_key"]
            if crop in figures:
                raise InputIntegrityError(f"Duplicate WF figure key: {crop}")
            figures[crop] = (figure, f"/pages/{page_index}/figures/{figure_index}")
    regions = _zip_json(result_zip, "regions.json")
    crops = {}
    for index, crop in enumerate(regions["rows"]):
        key, page_key = crop["key"], crop["page_key"]
        page = pages[page_key]
        _require_same(crop["page_sha256"], page["raster_sha256"], key)
        raster = _relative(crop["raster_path"])
        if raster not in directory:
            raise InputIntegrityError(f"Indexed crop ZIP member missing: {name}!{raster}")
        if key in crops:
            raise InputIntegrityError(f"Duplicate WF crop key: {key}")
        figure, caption_selector = figures.get(key, (None, None))
        if figure is not None:
            _require_same(figure["raster_sha256"], crop["raster_sha256"], key)
            _require_same(figure["raster_path"], raster, key)
            pdf_box = figure["figure_box_pdf_pt_xyxy"]
        else:
            width, height = page["raster_size"]
            pdf_width, pdf_height = page["pdf_dimensions_pt"]
            left, top, right, bottom = crop["page_box_xyxy"]
            pdf_box = [left * pdf_width / width, top * pdf_height / height,
                       right * pdf_width / width, bottom * pdf_height / height]
        crop_locator = research.locator(name, member=raster, member_sha256=crop["raster_sha256"])
        result = research.locator(name, member="regions.json", selector=f"/rows/{index}")
        common = {
            "object_key": page["object_key"], "page_key": page_key, "crop_key": key,
            "source": page["source"], "crop": crop_locator, "result": result,
            "region_key": _key(unit, "region", "wf-figure", key),
        }
        crops[key] = common
        payload = {
            **common, "method": "wf-figure", "coordinate_space": page["coordinate_space"],
            "box_pdf_pt_xyxy": pdf_box, "page_box_xyxy": crop["page_box_xyxy"],
            "score": crop["score"], "proposal_index": crop["proposal_index"],
            "caption_candidates": figure["caption_candidates"] if figure else [],
            "disposition": figure.get("disposition") if figure else None,
            "caption_result": research.locator(page["metadata"]["captions"], selector=caption_selector)
            if figure else None,
        }
        yield _row(unit, "region", ("wf-figure", key), payload)
    _require_same(set(figures) - set(crops), set(), name)
    for member, method in (("clip.json", "openclip"), ("sift.json", "sift"),
                           ("dino.json", "grounding-dino"), ("faces.json", "face-regions")):
        document = _zip_json(result_zip, member)
        for index, feature in enumerate(document["rows"]):
            key = feature["key"]
            crop = crops[key]
            _require_same(feature["raster_sha256"], crop["crop"]["member_sha256"], key)
            result = research.locator(name, member=member, selector=f"/rows/{index}")
            payload = {
                **crop, "method": method, "result": result,
                "metadata": _metadata_except(feature, "embedding"),
                "input_view_sha256": feature["raster_sha256"],
            }
            if method == "sift" and feature.get("member"):
                payload["artifact"] = research.locator(
                    name, member="sift-arrays.zip", nested_member=_relative(feature["member"]),
                    nested_member_sha256=feature.get("sha256"),
                )
            if method == "openclip" and feature.get("embedding") is not None:
                vector = feature["embedding"]
                model = feature["model"]
                space = _clip_space(len(vector), model.get("sha256"), model.get("frame"))
                payload.update(compatibility="compatible" if space else "unverified",
                               dimensions=len(vector), image_role="newspaper-crop")
                yield _row(unit, "embedding", (method, key), payload, embedding=vector, space=space)
            else:
                yield _row(unit, "feature_binding", (method, key), payload)


def _wf(holdings, research):
    unit = "wf-sender"
    yield from _wf_historical(research)
    yield from _wf_historical_extractions(research)
    for index, row in enumerate(research.records("indexes/catalogue-paths.jsonl"), 1):
        key = (row["record_key"], row["role"], row["source_path"])
        yield _row(unit, "catalogue_binding", key, {
            "object_key": _key(unit, "catalogue.objects", row["record_key"]),
            "source": holdings.source(row["source_path"], row["sha256"], representation=row["role"]),
            "result": research.locator("indexes/catalogue-paths.jsonl", line=index),
            "metadata": row,
        })
    older = {}
    for item in research.records("indexes/prior-positioned-text.jsonl"):
        if item["evidence_sha256"] in older:
            raise InputIntegrityError("Duplicate WF positioned evidence digest")
        older[item["evidence_sha256"]] = item["installed_member"]
    packets = defaultdict(dict)
    for row in research.records("indexes/pages.jsonl"):
        packet = tuple(row[name] for name in ("source_map", "captions", "ocr", "result_archive"))
        page_key = row["page_key"]
        if page_key in packets[packet]:
            raise InputIntegrityError(f"Duplicate WF page index key: {page_key}")
        packets[packet][page_key] = row
    if not packets:
        raise InputIntegrityError("WF page index is empty")
    for number, (names, indices) in enumerate(sorted(packets.items()), 1):
        map_name, caption_name, ocr_name, zip_name = names
        mapping = research.read_json(map_name)
        captions = research.read_json(caption_name)
        ocr = research.read_json(ocr_name)
        caption_binding = captions["binding"]
        _require_same(_sha(caption_binding["source_map_sha256"]), research.checksums.get(map_name), map_name)
        _require_same(_sha(caption_binding["result_sha256"]), research.checksums.get(zip_name), zip_name)
        coordinate_space, transform = mapping["coordinate_space"], mapping["raster_transform"]
        pages = {}
        for page_index, mapped in enumerate(mapping["pages"]):
            page_key = mapped["page_key"]
            row = _wf_page(holdings, research, indices[page_key], mapped, f"/pages/{page_index}",
                           coordinate_space, transform)
            if page_key in pages:
                raise InputIntegrityError(f"Duplicate WF source-map page: {page_key}")
            pages[page_key] = row.payload
            yield row
            yield from _wf_native(research, row.payload, mapped, older)
        _require_same(set(pages), set(indices), map_name)
        yield from _wf_caption_rows(research, caption_name, pages, captions)
        yield from _wf_ocr_rows(research, ocr_name, pages, ocr)
        with research.open_verified_zip(zip_name) as result_zip:
            yield from _wf_crops(research, zip_name, pages, captions, result_zip)
        if number % 25 == 0:
            LOGGER.info("WF-Sender packets projected: %d/%d", number, len(packets))
    yield _row(unit, "coverage", ("packets",), {
        "packet_count": len(packets), "pages": sum(len(rows) for rows in packets.values()),
        "result": research.locator("indexes/pages.jsonl"),
    })


def mixed_permitted(row, grant, purpose, field):
    """Recheck a private reader row against an independently verified current decision.

    The caller supplies the current grant for this purpose, never the one saved
    with a queued task. Catalogue metadata cannot supply a decision.
    """
    from .contracts import encoded, text

    spec = UNITS.get(row.unit)
    if not spec or spec.type != "mixed" or row.kind != "catalogue.objects" or not isinstance(grant, dict):
        return False
    data = dict(row.payload)
    revision = data.pop("source_revision", None)
    if (purpose not in ("internal_research", "automated_analysis", "public_export")
            or grant.get("purpose") != purpose or grant.get("decision") != "allowed"
            or (grant.get("unit"), grant.get("key")) != (row.unit, row.key)
            or grant.get("folder") != spec.folder or data.get("media") not in spec.media
            or not isinstance(grant.get("fields"), list) or not text(field) or field not in grant["fields"]
            or not isinstance(grant.get("rule_id"), str) or len(grant["rule_id"]) != 64
            or not set(grant["rule_id"]) <= set("0123456789abcdef")
            or revision != grant.get("revision") or revision != _digest(encoded(data).encode())):
        return False
    allowed = (None, "") if purpose == "public_export" else (None, "", "publication blocked")
    return all(isinstance(part, dict) and not part.get("accession_hold_reason")
               and all(part.get(k) in allowed for k in ("access_restriction", "representation_access_restriction"))
               for part in (data, data.get("metadata"), data.get("source")))


def iter_mixed_rows(unit, items, *, sources):
    """Read supplied mixed items against an independently verified source inventory.

    The private caller binds each ID to a Source, its medium and measured limits.
    No path is opened here. Feed these private rows only to the staff-grant
    projection, which retains only approved fields. Invalid bindings are withheld.
    """
    from .contracts import require, text

    spec = UNITS.get(unit)
    require(spec and spec.type == "mixed", "Expected a registered mixed collection")
    seen = set()
    for item in items:
        key = item.get("id") if isinstance(item, dict) else None
        require(text(key) and key.isprintable() and key.strip() == key and key not in seen,
                "Invalid or duplicate mixed item")
        seen.add(key)
        try:
            row = _mixed_item(spec, item, sources.get(key))
        except ValueError as error:
            # Omit an attributable invalid item from this complete snapshot so
            # refresh withdraws its old grant. A broken input stream still aborts.
            LOGGER.warning("Withholding mixed item in %s (%s)", unit, error)
            continue
        yield row


def _mixed_item(spec, item, verified):
    from .contracts import Source, encoded, integer, require, text

    unit = spec.slug
    require(set(item) == {"id", "media", "metadata", "source", "evidence"}, "Invalid mixed inventory fields")
    key, medium, meta = item["id"], item["media"], item["metadata"]
    require(medium in spec.media and isinstance(verified, tuple) and len(verified) == 3,
            "Missing or undeclared mixed source")
    source, expected, limits = verified
    require(isinstance(source, Source) and source.unit == unit and source.object_id == key
            and source.sha256 and source.size_bytes > 0 and expected == medium
            and isinstance(limits, dict), "Invalid mixed source")
    binding = _locator(source.root, source.path, source.sha256, representation=source.representation)
    require(item["source"] == binding, "Mismatched mixed source")
    require(isinstance(meta, dict) and text(meta.get("title")) and text(meta.get("inventory")),
            "Missing catalogue metadata")
    evidence = item["evidence"]
    require(isinstance(evidence, list), "Expected supplied evidence")
    for part in evidence:
        require(isinstance(part, dict) and part.get("source") == binding and text(part.get("text")),
                "Unbound or empty evidence")
        fields = set(part) - {"source", "text"}
        if medium == "photo":
            require(not fields and len(evidence) == 1, "Expected one caption")
        elif medium == "document":
            require(fields == {"page"} and integer(limits.get("pages"), 1)
                    and integer(part["page"], 1) and part["page"] <= limits["pages"],
                    "Invalid document page")
        else:
            require(medium in ("audio", "video") and fields == {"stream", "start_ms", "end_ms"}
                    and integer(limits.get("audio_stream")) and integer(limits.get("duration_ms"), 1)
                    and integer(part["stream"]) and part["stream"] == limits["audio_stream"]
                    and integer(part["start_ms"]) and integer(part["end_ms"])
                    and part["start_ms"] < part["end_ms"] <= limits["duration_ms"],
                    "Invalid recording stream or time range")
    # Snapshot mutable inputs so later caller changes cannot invalidate the revision.
    payload = dict(source=binding, metadata=meta, media=medium, evidence=evidence)
    data = encoded(payload)
    payload = json.loads(data)
    payload["source_revision"] = _digest(data.encode())
    return _row(unit, "catalogue.objects", (key,), payload)


def iter_unit_rows(unit: str, *, holdings_root: Path, research_root: Path) -> Iterator[ProjectionRow]:
    """Yield one unit's projection with stable namespaced keys and portable citations.

    The caller must consume the iterator fully within its atomic refresh. A late
    checksum or duplicate failure invalidates all rows emitted by that refresh.
    Missing mandatory inputs indicate offline state. Excluded bindings are explicit
    gap rows. A null vector space excludes an unverified vector from comparison.
    """
    if unit not in PHYSICAL_UNIT:
        raise ValueError(f"Unsupported M0 unit: {unit}")
    seen = set()
    counts = Counter()

    def checked(rows):
        for row in rows:
            if row.key in seen:
                raise InputIntegrityError(f"Duplicate projected key: {row.key}")
            seen.add(row.key)
            counts[row.kind] += 1
            if len(seen) % 100000 == 0:
                LOGGER.info("%s: %d projected rows", unit, len(seen))
            yield row

    try:
        holdings = _Holdings(Path(holdings_root), unit)
        research = _Research(Path(research_root), unit)
        yield from checked(_catalogue(unit, holdings))
        yield from checked(_inventory(unit, research))
        yield from checked(_tfa(holdings, research) if unit == "tfa" else _wf(holdings, research))
        research.verify_indexes()
        _require_same(_stamp(holdings.path), holdings.stamp, holdings.catalogue)
    except OSError as error:
        if isinstance(error, FileNotFoundError) or error.errno in OFFLINE_ERRNOS:
            raise InputOfflineError(f"{unit} input unavailable: {error.filename or error}") from error
        raise
    except sqlite3.Error as error:
        sqlite_code = getattr(error, "sqlite_errorcode", 0) & 0xFF
        if sqlite_code == sqlite3.SQLITE_CANTOPEN:
            try:
                # Check the race between the initial catalogue stat and SQLite's open.
                _stamp(holdings.path)
            except OSError as missing:
                if missing.errno in OFFLINE_ERRNOS:
                    raise InputOfflineError(f"{unit} catalogue unavailable: {missing}") from error
                raise
        if sqlite_code == sqlite3.SQLITE_IOERR:
            raise InputOfflineError(f"{unit} catalogue storage unavailable: {error}") from error
        raise InputIntegrityError(f"{unit} catalogue could not be read: {error}") from error
    except (BadZipFile, json.JSONDecodeError, UnicodeDecodeError, csv.Error) as error:
        raise InputIntegrityError(f"{unit} retained input is malformed: {error}") from error
    LOGGER.info("%s completed projection: %s", unit, dict(counts))
