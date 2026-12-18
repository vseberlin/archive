"""Verify and project the retained DINOv3 comparison pilot and TFA bindings."""
import json
import math
from pathlib import Path, PurePosixPath

from .contracts import Result
from .unit_config import UNITS
from .extractors.dinov3 import MODEL
from .extractors.visual_features import space_id
from .result_records import checked_digest, identity as result_identity
from .workbench_inputs import (
    FEATURES, OFFLINE_ERRNOS, InputIntegrityError, InputOfflineError, _Holdings, _Research,
    _catalogue, _key, _locator, _metadata_except, _pointer, _relative, _require_same,
    _row, _sha, _stamp, _tfa_binding,
)


PILOT_UNITS = tuple(k for k,u in UNITS.items() if 'pilot' in u.dino)
PILOT_INDEX = "indexes/dinov3-pilot-20261130.json"
PILOT_CHECKSUM = "indexes/dinov3-pilot-20261130.sha256"
PILOT_PROJECTION = "dinov3-pilot"
VIEW_ROLES = {
    'whole-photo': 'photo', 'full-page': 'page',
    'tile': 'tile', 'source-selected-crop': 'source-crop',
}


def _read(research, path, digest=None):
    if path in research.checksums and digest is not None:
        _require_same(digest, research.checksums[path], path)
    expected = checked_digest(digest if digest is not None else research.checksums[path])
    member = research.path(path)
    research.index_stamps.setdefault(member, _stamp(member))
    return research.data(path, expected)


def _pilot_index(research):
    sidecar = research.path(PILOT_CHECKSUM)
    research.index_stamps[sidecar] = _stamp(sidecar)
    digest, filename = sidecar.read_text(encoding="ascii").strip().split("  ", 1)
    _require_same(filename, PILOT_INDEX, PILOT_CHECKSUM)
    return json.loads(_read(research, PILOT_INDEX, digest)), digest


def _native(research, receipt_path, artifact_path, *, receipt_sha=None, artifact_sha=None):
    try:
        data = _read(research, receipt_path, receipt_sha)
        receipt = json.loads(data)
        result = Result.from_record(receipt["result"])
        if result.recipe.extractor != "dinov3" or result.status != "complete":
            raise InputIntegrityError(f"Expected a complete DINOv3 receipt: {receipt_path}")
        artifact, = [a for a in result.artifacts if a.kind == "normalized-visual-embedding"]
        if receipt_sha is None:
            _require_same(PurePosixPath(artifact.path).name, PurePosixPath(artifact_path).name, artifact_path)
        if artifact_sha is not None:
            _require_same(artifact.sha256, artifact_sha, artifact_path)
        feature = json.loads(_read(research, artifact_path, artifact.sha256))
        _require_same(receipt["feature"], feature, artifact_path)
        params = result.recipe.record()["parameters"]
        weights = checked_digest(params["settings"]["model"]["sha256"])
        _require_same((feature["encoder"], params["encoder"], feature["model_sha256"]),
                      (MODEL, MODEL, weights), receipt_path)
        vector = feature["vector"]
        if (not isinstance(vector, list) or len(vector) != 384
                or params["dimensions"] != 384 or feature["dimensions"] != 384
                or not all(type(v) in (int, float) and math.isfinite(v) for v in vector)
                or abs(math.fsum(v * v for v in vector) - 1) >= 1e-4):
            raise InputIntegrityError(f"Invalid normalized DINOv3 vector: {artifact_path}")
        return receipt, result, result_identity(receipt, data), feature, space_id(result.recipe)
    except (ValueError, KeyError, TypeError) as error:
        raise InputIntegrityError(f"Invalid DINOv3 binding: {receipt_path}: {error}") from error


def legacy_vector(research, binding, identity, citations):
    receipt, result, result_sha, feature, space = _native(
        research, binding["evidence_member"], binding["artifact_member"],
        artifact_sha=citations["artifact"]["sha256"],
    )
    page, source = result.page, citations["source"]
    _require_same((page.source.path, page.source.sha256, page.index, page.source.object_id),
                  (source["path"], source["sha256"], source["frame"], binding["record_key"]),
                  binding["evidence_member"])
    declared = _pointer(receipt, binding["selector"])
    _require_same((declared["kind"], declared["sha256"]),
                  ("normalized-visual-embedding", citations["artifact"]["sha256"]),
                  binding["evidence_member"])
    result_record = receipt["result"]
    payload = {**citations, "method": "dinov3", "metadata": _metadata_except(feature, "vector"),
               "dimensions": len(feature["vector"]), "compatibility": "compatible",
               "image_role": "photo" if result.region is None else "photo-crop",
               "selector": {"page": result_record["page"], "region": result_record["region"]},
               "transform": result_record["transform"], "recipe": result_record["recipe"],
               "result_sha256": result_sha, "receipt": citations["result"],
               "result": citations["artifact"], "metadata_adopted": False}
    return _row("tfa", "embedding", identity, payload, embedding=feature["vector"], space=space)


def _overlap(payload, space):
    return (payload["result_sha256"], payload["artifact"]["sha256"], payload["source"]["path"], space)


def _pilot_vector(research, holdings_root, row, manifest_locator, source_index, holdings):
    unit = research.unit
    key = checked_digest(row["key"])
    path = f"units/{UNITS[unit].folder}/{_relative(row['source_relative'])}"
    digest = checked_digest(row["source_sha256"])
    receipt, result, result_sha, feature, space = _native(
        research, row["receipt_path"], row["artifact_path"],
        receipt_sha=row["receipt_sha256"], artifact_sha=row["artifact_sha256"],
    )
    if not result.recipe.key_matches(result.page, result.region, key):
        raise InputIntegrityError(f"DINOv3 receipt does not match pilot view: {key}")
    original_data = _read(research, row["original_receipt_path"], row["original_receipt_sha256"])
    original = row["original_entry"]
    original_result_sha = result_identity(json.loads(original_data), original_data)
    _require_same((original["extractor"], original["key"], original["vector"], original["space"],
                   original["evidence"]["receipt_key"], original["evidence"]["receipt_sha256"]),
                  ("dinov3", key, feature["vector"], space, key, original_result_sha), key)
    _require_same((row["space"], result_sha), (space, original_result_sha), key)
    native = receipt["result"]
    page, region = native["page"], native["region"]
    _require_same(row["selector"], {"page": page, "region": region}, key)
    _require_same((original["evidence"]["page"], original["evidence"]["region"]), (page, region), key)
    _require_same((row["source_identity"], original["source_identity"]), (page["source"], page["source"]), key)
    _require_same((result.page.source.path, result.page.source.sha256), (path, digest), key)
    role = row["view_role"]
    _require_same(role in ("tile", "source-selected-crop"), region is not None, key)
    unit_root = (holdings_root / "units" / UNITS[unit].folder).resolve(strict=True)
    source_path = (holdings_root / path).resolve(strict=True)
    if not unit_root.is_relative_to(holdings_root) or not source_path.is_relative_to(unit_root):
        raise InputIntegrityError(f"DINOv3 source escapes holdings unit: {path}")
    _require_same((source_path.is_file(), source_path.stat().st_size), (True, result.page.source.size_bytes), path)
    object_key = None
    if holdings is not None:
        object_id = result.page.source.object_id
        candidate, catalogue = holdings.objects[object_id]
        for representation in ("master", "access"):
            relative = catalogue.get(f"{representation}_relative_path")
            expected = _sha(catalogue.get(f"{representation}_sha256"))
            if relative and (path, digest) == (holdings.archive_path(relative), expected):
                object_key = candidate
                break
    artifact = {**research.locator(row["artifact_path"]), "sha256": row["artifact_sha256"]}
    prepared = row["prepared_page"]
    prepared_sha = checked_digest(prepared["sha256"])
    prepared_artifact, = [a for a in result.artifacts if a.kind == "processed-page"]
    _require_same(prepared_sha, prepared_artifact.sha256, prepared["path"])
    if not research.path(prepared["path"]).is_file():
        raise InputIntegrityError(f"Missing DINOv3 prepared page: {prepared['path']}")
    payload = {"projection": PILOT_PROJECTION, "method": "dinov3", "compatibility": "compatible",
               "dimensions": len(feature["vector"]), "metadata": _metadata_except(feature, "vector"),
               "source": _locator("holdings", path, digest, frame=result.page.index),
               "object_key": object_key, "image_role": VIEW_ROLES[role], "view_role": role,
               "selector": row["selector"], "transform": native["transform"], "recipe": native["recipe"],
               "result": artifact, "artifact": artifact, "result_sha256": result_sha,
               "receipt": {**research.locator(row["receipt_path"]), "sha256": row["receipt_sha256"]},
               "original_receipt": {**research.locator(row["original_receipt_path"]),
                                    "sha256": row["original_receipt_sha256"]},
               "prepared_page": {**research.locator(prepared["path"]), "sha256": prepared_sha},
               "pilot": manifest_locator,
               "source_index": source_index, "metadata_adopted": False}
    return _row(unit, "embedding", (PILOT_PROJECTION, key), payload, embedding=feature["vector"], space=space)


def iter_dinov3_rows(unit, *, holdings_root, research_root):
    """Rebuild only DINOv3 embeddings, with existing TFA bindings taking precedence."""
    if unit not in PILOT_UNITS:
        raise ValueError(f"Unsupported DINOv3 pilot unit: {unit}")
    try:
        holdings_root = Path(holdings_root).resolve(strict=True)
        research = _Research(Path(research_root), unit, physical_name=UNITS[unit].folder)
        manifest, digest = _pilot_index(research)
        _require_same((manifest["format"], manifest["unit"], manifest["metadata_adopted"],
                       manifest["whole_archive"]),
                      ("archive-dinov3-pilot-v1", unit, False, False), PILOT_INDEX)
        checked_digest(manifest["source_index"]["sha256"])
        holdings = None
        legacy = set()
        if unit == "tfa":
            holdings = _Holdings(holdings_root, unit)
            for _ in _catalogue(unit, holdings, objects_only=True):
                pass
            for binding in research.records(FEATURES):
                if binding["family"] == "dinov3" and binding["artifact_member"]:
                    identity, citations = _tfa_binding(holdings, research, binding, None, {})
                    row = legacy_vector(research, binding, identity, citations)
                    legacy.add(_overlap(row.payload, row.vector_space))
                    yield row
        seen = set()
        for at, item in enumerate(manifest["entries"]):
            locator = {**research.locator(PILOT_INDEX, selector=f"/entries/{at}"), "sha256": digest}
            row = _pilot_vector(research, holdings_root, item, locator, manifest["source_index"], holdings)
            if row.key in seen:
                raise InputIntegrityError(f"Duplicate DINOv3 view: {row.key}")
            seen.add(row.key)
            overlapping = _overlap(row.payload, row.vector_space) in legacy
            _require_same(item["reused"], overlapping, row.key)
            if not overlapping:
                yield row
        if not seen:
            raise InputIntegrityError(f"{unit} DINOv3 pilot index has no views")
        research.verify_indexes()
        if holdings is not None:
            _require_same(_stamp(holdings.path), holdings.stamp, holdings.catalogue)
    except OSError as error:
        if error.errno in OFFLINE_ERRNOS:
            raise InputOfflineError(f"{unit} DINOv3 input unavailable: {error.filename or error}") from error
        raise
    except (ValueError, KeyError, TypeError) as error:
        raise InputIntegrityError(f"{unit} DINOv3 input is malformed: {error}") from error
