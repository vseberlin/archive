"""Rebuild workbench embeddings from installed DINOv3 research packages."""
import csv
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
from zipfile import BadZipFile, ZipFile

from .extract_import import UNIT_FOLDERS
from .extractors.dinov3 import MODEL
from .identity import valid_uid
from .result_records import checked_digest
from .workbench_inputs import (
    OFFLINE_ERRNOS, InputIntegrityError, InputOfflineError, _Holdings, _catalogue,
    _digest, _key, _locator, _relative, _require_same, _row, _sha, _stamp, _stat_stamp,
)


BATCH = "dinov3-runpod-20261210"
BATCH_PACKAGE = f"evidence/{BATCH}.zip"
BATCH_CHECKSUM = f"{BATCH_PACKAGE}.sha256"
BATCH_PROJECTION = "dinov3-batch"
BATCH_SPACE = "8564782a790cec99613f5f15b7333ce5578d1901ebf05a229fc31ac3f99d8c6a"
BATCH_UNITS = (
    "aeb", "archiv-wf", "baeckerhandwerk", "bibliothek", "brigadebuecher", "feb",
    "kurt-schwarz", "objektsammlung", "paragon", "pressebildarchiv-wf", "tfa",
    "trafo", "wf-alben", "wf-sender",
)
_DIMENSIONS = 384
_WEIGHTS = "2a1ec16ae28ffa07bc0ead0241ee7df9fc26451fe6f9f839b7b3afa0a906b040"
_DATASET_SHA = "4bdea0ecfc9302c703eae20af95ec6a2c9b7cb46fc7e6a4cb1766acc85aabf54"
_MEMBERS = {"README.md", "inventory.csv", "provenance.json", "source-unit-inventory.json"}
_ARRAYS = {"keys.npy", "image_sha256.npy", "vectors.npy", "receipt.npy"}
_VECTOR_CONTRACT = {
    "schema": "dinov3-runpod-shard-1",
    "encoder": MODEL,
    "weights_sha256": _WEIGHTS,
    "reference_space": BATCH_SPACE,
    "letterbox": [256, 256],
    "normalization": {"mean": [.485, .456, .406], "std": [.229, .224, .225]},
    "tf32": False,
    "framing": "prepared-letterbox-256-ImageNet-mean",
    "pooling": "cls-token",
    "dtype": "float32",
    "dimensions": _DIMENSIONS,
}


def _require(condition, context):
    if not condition:
        raise InputIntegrityError(f"Invalid DINOv3 batch binding: {context}")


def _path(name):
    _require(_relative(name) == name and "\0" not in name, name)
    return name


def _positive(value, context):
    _require(type(value) is int and value > 0, context)
    return value


def _checksums(archive):
    checksums = {}
    for line in archive.read("SHA256SUMS").decode("utf-8").splitlines():
        digest, member = line.split("  ", 1)
        _require(member not in checksums, f"duplicate checksum for {member}")
        checksums[_path(member)] = checked_digest(digest)
    names = archive.namelist()
    _require(len(names) == len(set(names)) and set(names) == checksums.keys() | {"SHA256SUMS"}
             and "SHA256SUMS" not in checksums, "package members")
    return checksums


def _read(archive, checksums, member):
    raw = archive.read(member)
    _require_same(_digest(raw), checksums[member], member)
    return raw


def _verify_member(archive, checksums, member):
    with archive.open(member) as stream:
        _require_same(hashlib.file_digest(stream, "sha256").hexdigest(), checksums[member], member)


def _load_shard(np, raw, expected, unit, packet, rows):
    name = expected["path"]
    _require(type(expected["bytes"]) is int and len(raw) == expected["bytes"], name)
    with ZipFile(io.BytesIO(raw)) as archive:
        names = archive.namelist()
        _require(set(names) == _ARRAYS and len(names) == len(_ARRAYS)
                 and sum(member.file_size for member in archive.infolist()) < 50_000_000, name)
    with np.load(io.BytesIO(raw), allow_pickle=False) as arrays:
        keys, hashes = arrays["keys"], arrays["image_sha256"]
        vectors, encoded_receipt = arrays["vectors"], arrays["receipt"]
        _require(keys.dtype.kind == hashes.dtype.kind == "U"
                 and keys.tolist() == [row["key"] for row in rows]
                 and hashes.tolist() == [checked_digest(row["sha256"]) for row in rows], name)
        _require(vectors.dtype == np.dtype("float32") and vectors.shape == (len(rows), _DIMENSIONS)
                 and np.isfinite(vectors).all()
                 and np.allclose(np.linalg.norm(vectors, axis=1), 1, atol=1e-5, rtol=0), name)
        _require(encoded_receipt.shape == () and encoded_receipt.dtype.kind == "U", name)
        receipt = json.loads(encoded_receipt.item())
    _require_same(receipt, expected["embedded_receipt"], name)
    contract = {**_VECTOR_CONTRACT, "unit": unit, "input": packet["file"], "input_sha256": packet["sha256"]}
    _require(all(type(receipt[key]) is type(value) and receipt[key] == value
                 for key, value in contract.items()), f"vector space or sealed input for {name}")
    controls = receipt["control_result"]
    _require(type(controls["controls"]) is int and controls["controls"] == 3
             and type(controls["minimum_cosine"]) in (int, float)
             and type(controls["maximum_component_error"]) in (int, float)
             and .9999 <= controls["minimum_cosine"] <= 1.00001
             and 0 <= controls["maximum_component_error"] <= .002, f"reference controls for {name}")
    checked_digest(receipt["worker_sha256"])
    checked_digest(receipt["control_reference_sha256"])
    return vectors


def _checked_locator(locator, physical, roots):
    root, path = locator["root"], _path(locator["path"])
    _require(root in roots, path)
    if root == "holdings":
        _require(path.startswith(f"units/{physical}/"), path)
    elif root == "research":
        _require(path.startswith(f"{physical}/"), path)
    checked_digest(locator["sha256"])
    if root == "work" or "member_sha256" in locator:
        _path(locator["member"])
        checked_digest(locator["member_sha256"])
    elif "member" in locator:
        _positive(locator["member"], path)
    return locator


def _uid(*values):
    return next((value for value in values if valid_uid(value)), None)


def _identity(unit, view, physical, holdings, objects):
    key = view["key"]
    _require(isinstance(key, str) and key.startswith(f"{unit}:"), f"{unit} view key")
    origin = _checked_locator(view["source"], physical, {"holdings", "research"})
    if unit == "tfa":
        master = _checked_locator(view["master"], physical, {"holdings"})
        meta = objects[key]
        _require_same(view["inventory"], meta["inventory"], key)
        _require_same((master["path"], master["sha256"], origin["path"], origin["sha256"]),
                      (holdings.archive_path(meta["master_relative_path"]), _sha(meta["master_sha256"]),
                       holdings.archive_path(meta["access_relative_path"]), _sha(meta["access_sha256"])), key)
        uid = _uid(*(meta.get(k) for k in ("uid", "object_uid", "archival_object_identifier")))
        return {"source": master, "input": origin, "object_key": key, "uid": uid,
                "image_role": "photo", "selector": {"role": "whole-photo", "frame": origin["frame"]}}
    if unit == "wf-sender":
        page = _checked_locator(view["page_source"], physical, {"holdings"})
        crop = PurePosixPath(origin["member"]).stem
        page_key = view["page_key"]
        _require_same(key, _key(unit, "region", "wf-figure", crop), key)
        _require(crop.startswith(f"g-{page_key}-"), key)
        object_key, digest, representation = holdings.representations[page["path"]]
        _require_same((page["sha256"], page["representation"]), (digest, representation), key)
        meta = objects[object_key]
        uid = _uid(*(meta.get(k) for k in ("uid", "object_uid", "archival_object_identifier")))
        selector = {k: view[k] for k in ("page_key", "page_box_xyxy", "page_box_coordinate_space",
                                        "box_pdf_pt_xyxy", "pdf_coordinate_space",
                                        "page_raster_size", "page_raster_sha256")}
        checked_digest(selector["page_raster_sha256"])
        return {"source": page, "input": origin, "crop": origin, "uid": uid,
                "object_key": object_key, "region_key": key, "crop_key": crop,
                "page_key": page_key, "image_role": "newspaper-crop", "selector": selector}
    local_key = view.get("object_key", origin.get("object_key"))
    selector = view["selector"]
    return {"source": origin, "object_key": local_key, "uid": _uid(view.get("uid"), local_key),
            "image_role": selector["role"], "selector": selector}


def _inputs(view, physical, package, packet_name, index, bindings, checksums):
    locators = {}
    for field, locator in view.items():
        if not isinstance(locator, dict) or "root" not in locator:
            continue
        _checked_locator(locator, physical, {"holdings", "research", "work"})
        if locator["root"] == "work":
            name = PurePosixPath(locator["member"]).name
            digest = locator["member_sha256"]
            member = f"dependencies/{digest}-{name}"
            expected = {"input_shard": packet_name, "row_index": index, "field": field,
                        "original": locator, "evidence_member": member, "sha256": digest}
            _require_same(bindings.pop((packet_name, index, field)), expected, member)
            _require_same(checksums[member], digest, member)
            locators[field] = {**package, "member": member, "member_sha256": digest,
                               "original": locator}
        elif field == "input":
            locators[field] = locator
    return locators


def _catalogue_bindings(unit, holdings_root):
    if unit not in ("tfa", "wf-sender"):
        return None, {}
    holdings = _Holdings(holdings_root, unit)
    for _ in _catalogue(unit, holdings, objects_only=unit == "tfa"):
        pass
    return holdings, dict(holdings.objects.values())


def _iter_package(np, archive, unit, physical, package, holdings_root):
    checksums = _checksums(archive)
    provenance = json.loads(_read(archive, checksums, "provenance.json"))
    _require_same((provenance["batch"], provenance["unit"], provenance["physical_unit"],
                   provenance["reference_vector_space"], provenance["sealed_dataset_checksum_manifest_sha256"],
                   provenance["source_roots"]),
                  (BATCH, unit, physical, BATCH_SPACE, _DATASET_SHA, {"holdings": ".", "research": "research"}), unit)
    _require(provenance["metadata_adopted"] is False, unit)
    checked_digest(provenance["full_batch_verified_receipt_sha256"])
    manifest = json.loads(_read(archive, checksums, "source-unit-inventory.json"))
    inventory = list(csv.DictReader(io.StringIO(_read(archive, checksums, "inventory.csv").decode("utf-8"))))
    _require_same(manifest["unit"], unit, unit)
    shards = _positive(provenance["shards"], unit)
    _require(shards == len(inventory) == len(manifest["shards"]) == len(provenance["files"]), unit)
    bindings = {}
    for item in provenance["relocated_work_bindings"]:
        key = item["input_shard"], item["row_index"], item["field"]
        _require(key not in bindings, f"duplicate relocated input {key}")
        bindings[key] = item
    dependencies = {_path(item["evidence_member"]) for item in bindings.values()}
    for member in dependencies | {"README.md"}:
        _verify_member(archive, checksums, member)
    holdings, objects = _catalogue_bindings(unit, holdings_root)
    seen, members = set(), set()
    provenance_locator = {**package, "member": "provenance.json", "member_sha256": checksums["provenance.json"]}
    for ordinal, (item, packet, expected) in enumerate(zip(inventory, manifest["shards"], provenance["files"], strict=True)):
        filename = _path(packet["file"])
        _require("/" not in filename and filename.endswith(".zip"), filename)
        map_name = f"source-rows/{filename[:-4]}.json"
        result_name = f"embeddings/{filename[:-4]}.npz"
        count = _positive(packet["rows"], filename)
        required = {
            "unit": unit, "kind": "normalized-visual-embedding", "method": "DINOv3",
            "source_root": f"units/{physical}", "result_root": f"research/{physical}",
            "result": BATCH_PACKAGE, "source_map": BATCH_PACKAGE, "source_map_member": map_name,
            "result_member": result_name, "source_map_sha256": checksums[map_name],
            "result_sha256": checksums[result_name], "sealed_input_shard": filename,
            "sealed_input_sha256": checked_digest(packet["sha256"]), "rows": str(count),
        }
        _require(all(item[key] == value for key, value in required.items()), filename)
        _require_same((expected["path"], expected["sha256"], expected["rows"]),
                      (f"{unit}/{filename[:-4]}.npz", checksums[result_name], count), filename)
        _require(not (members & {map_name, result_name}), f"duplicate shard {filename}")
        members.update((map_name, result_name))
        source_map = json.loads(_read(archive, checksums, map_name))
        rows = source_map["rows"]
        _require_same((source_map["unit"], len(rows)), (unit, count), map_name)
        vectors = _load_shard(np, _read(archive, checksums, result_name), expected, unit, packet, rows)
        for index, (view, vector) in enumerate(zip(rows, vectors, strict=True)):
            key = view["key"]
            _require(key not in seen, f"duplicate view {key}")
            seen.add(key)
            identity = _identity(unit, view, physical, holdings, objects)
            inputs = _inputs(view, physical, package, filename, index, bindings, checksums)
            artifact = {**package, "member": result_name, "member_sha256": checksums[result_name],
                        "array": "vectors", "row_index": index}
            payload = {
                **identity, **inputs, "projection": BATCH_PROJECTION, "method": "dinov3",
                "view_key": key, "view_role": identity["selector"].get("role", "figure-crop"),
                "dimensions": _DIMENSIONS, "compatibility": "compatible",
                "metadata_adopted": False, "result": artifact, "artifact": artifact,
                "result_sha256": checksums[result_name], "receipt": {
                    **provenance_locator, "selector": f"/files/{ordinal}/embedded_receipt",
                },
                "source_index": {**package, "member": map_name, "member_sha256": checksums[map_name],
                                 "selector": f"/rows/{index}"},
                "prepared_input": {"image": _path(view["image"]), "sha256": view["sha256"],
                                   "shard": filename, "shard_sha256": packet["sha256"]},
                "metadata": {"encoder": MODEL, "model_sha256": _WEIGHTS,
                             "dimensions": _DIMENSIONS, "framing": _VECTOR_CONTRACT["framing"]},
                **{field: view[field] for field in ("rights", "rights_holder", "access_restriction")
                   if field in view},
            }
            yield _row(unit, "embedding", (BATCH_PROJECTION, key), payload, embedding=vector.tolist(), space=BATCH_SPACE)
    _require(set(checksums) == _MEMBERS | members | dependencies and not bindings, unit)
    count = _positive(provenance["rows"], unit)
    _require_same((len(seen), manifest["prepared_rows" if unit == "tfa" else "rows"]), (count, count), unit)
    if holdings is not None:
        _require_same(_stamp(holdings.path), holdings.stamp, holdings.catalogue)


def iter_dinov3_batch_rows(unit, *, holdings_root, research_root):
    """Yield verified view occurrences from one unit's relocatable research package."""
    if unit not in BATCH_UNITS:
        raise ValueError(f"Unsupported DINOv3 batch unit: {unit}")
    import numpy as np

    try:
        physical = UNIT_FOLDERS[unit]
        base = Path(research_root).resolve(strict=True)
        path = base / physical / BATCH_PACKAGE
        sidecar = base / physical / BATCH_CHECKSUM
        _require_same(path.resolve(strict=True), path, path)
        _require_same(sidecar.resolve(strict=True), sidecar, sidecar)
        with sidecar.open("rb") as checksum, path.open("rb") as stream:
            checksum_stamp = _stat_stamp(os.fstat(checksum.fileno()))
            stamp = _stat_stamp(os.fstat(stream.fileno()))
            suffix = f"  {path.name}\n"
            line = checksum.read(64 + len(suffix) + 1).decode("ascii")
            _require_same(line[64:], suffix, sidecar)
            digest = checked_digest(line[:64])
            _require_same(hashlib.file_digest(stream, "sha256").hexdigest(), digest, path)
            sources = ((path, stream, stamp), (sidecar, checksum, checksum_stamp))
            for source, handle, before in sources:
                _require_same(_stat_stamp(os.fstat(handle.fileno())), before, source)
                _require_same(_stat_stamp(source.lstat()), before, source)
            stream.seek(0)
            package = _locator("research", f"{physical}/{BATCH_PACKAGE}", digest)
            with ZipFile(stream) as archive:
                yield from _iter_package(np, archive, unit, physical, package, Path(holdings_root))
            for source, handle, before in sources:
                _require_same(_stat_stamp(os.fstat(handle.fileno())), before, source)
                _require_same(_stat_stamp(source.lstat()), before, source)
    except OSError as error:
        if error.errno in OFFLINE_ERRNOS:
            raise InputOfflineError(f"{unit} DINOv3 batch unavailable: {error.filename or error}") from error
        raise
    except (ValueError, KeyError, TypeError, BadZipFile, EOFError) as error:
        raise InputIntegrityError(f"{unit} DINOv3 batch is malformed: {error}") from error
