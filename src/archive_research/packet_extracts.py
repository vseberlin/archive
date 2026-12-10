"""Project actual values from the portable AEB and TRAFO research packets."""

from collections import defaultdict
import json
from pathlib import PurePosixPath
import re

from .workbench_inputs import (
    InputIntegrityError,
    _clip_space,
    _digest,
    _key,
    _locator,
    _relative,
    _require_same,
    _row,
    _words,
)

AEB_NATIVE = "evidence/mediathek-20261208-native-text"
AEB_TECHNICAL = "evidence/collection-591"
AEB_LEAVES = "evidence/aeb-pdf-leaf-inventory-20261206.csv"
AEB_LANES = {"ocr", "visual"}
TRAFO_PAGES = "indexes/pages.jsonl"
TRAFO_CATALOGUE = "indexes/catalogue-paths.jsonl"
VISION_MEMBERS = {
    "clip.json": "openclip",
    "dino.json": "grounding-dino",
    "faces.json": "face-regions",
    "sift.json": "sift",
}
CAPTION_LABELS = {"caption", "figure_caption", "table_caption", "image_caption", "photo_caption"}


def _checksum(research, name):
    digest = research.checksums.get(name)
    if not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise InputIntegrityError(f"Missing research digest: {research.unit}/{name}")
    return digest


def _index(rows, key, context):
    result = {}
    for number, row in enumerate(rows):
        value = key(row)
        if value in result:
            raise InputIntegrityError(f"Duplicate record in {context}: {value}")
        result[value] = (number, row)
    return result


def _bound_source(unit, path, digest, **selectors):
    path = _relative(path)
    if (not path.startswith(f"units/{unit}/") or not isinstance(digest, str)
            or not re.fullmatch(r"[a-f0-9]{64}", digest)):
        raise InputIntegrityError(f"Invalid {unit} source binding: {path}")
    return _locator("holdings", path, digest, **selectors)


def _result(research, name, member=None, index=None, **selectors):
    _checksum(research, name)
    if member is not None:
        selectors["member"] = member
    if index is not None:
        selectors["selector"] = f"/rows/{index}"
    return research.locator(name, **selectors)


def _zip_document(archive, member, digests=None):
    if archive.namelist().count(member) != 1:
        raise InputIntegrityError(f"Missing or ambiguous ZIP member {archive.filename}!{member}")
    data = archive.read(member)
    digest = _digest(data)
    if digests is not None:
        _require_same(digest, digests.get(member), member)
    return json.loads(data), digest


def _raster_binding(returned, mapped, key, *, sha_field="raster_sha256"):
    _require_same(
        (returned["raster_sha256"], returned["width"], returned["height"]),
        (mapped[sha_field], mapped["width"], mapped["height"]),
        key,
    )


def _feature(research, method, identity, common, value, result_name):
    payload = {
        **common,
        "method": method,
        "input_view_sha256": value["raster_sha256"],
        "value": {key: item for key, item in value.items() if key != "embedding"},
    }
    if method == "sift" and value.get("member"):
        payload["artifact"] = _result(
            research, result_name, "sift-arrays.zip",
            nested_member=_relative(value["member"]), nested_member_sha256=value["sha256"],
        )
    vector = value.get("embedding") if method == "openclip" else None
    if vector is not None:
        model = value["model"]
        space = _clip_space(len(vector), model.get("sha256"), model.get("frame"))
        payload.update(dimensions=len(vector), compatibility="compatible" if space else "unverified")
        return _row(research.unit, "extract.embedding", identity, payload, embedding=vector, space=space)
    return _row(research.unit, "extract." + method, identity, payload)


def _aeb_source(row):
    _require_same((row["unit"], row["source_root"], row["result_root"]),
                  ("aeb", "units/aeb", "research/aeb"), row["source_path"])
    return _bound_source(
        "aeb", f"units/aeb/{_relative(row['source_path'])}", row["source_sha256"],
        page=int(row["pdf_leaf"]) if row.get("pdf_leaf") else None,
        representation=row.get("representation") or None,
        object_key=row["object_key"],
    )


def _aeb_occurrence(row, mapped):
    fields = (
        row["object_key"], row["representation"], row["source_path"], row["source_sha256"],
        int(row["member_sequence"]), int(row["pdf_leaf"]) if row["pdf_leaf"] else None,
    )
    candidates = [mapped] if row["occurrence"] == "primary" else mapped.get("aliases", [])
    matches = [
        candidate for candidate in candidates
        if fields == (candidate["record_key"], candidate["master_representation_id"],
                      candidate["source_relative_path"], candidate["source_sha256"],
                      candidate["member_sequence"], candidate.get("pdf_leaf_number"))
    ]
    _require_same(len(matches), 1, row["source_path"])
    return matches[0]


def _aeb_returns(research):
    groups = defaultdict(list)
    _checksum(research, "inventory.csv")
    for number, row in enumerate(research.records("inventory.csv"), 1):
        groups[row["result"], row["source_map"]].append((number, row))
    lanes = set()
    for (name, map_name), inventory in groups.items():
        map_sha = _checksum(research, map_name)
        mapping = research.read_json(map_name)
        images = _index(mapping["images"], lambda row: row["key"], map_name)
        receipt_name = map_name.removesuffix("-source-map.json") + "-verified.json"
        _checksum(research, receipt_name)
        receipt = research.read_json(receipt_name)
        result_sha = _checksum(research, name)
        lane = mapping["lane"]
        if lane not in AEB_LANES or lane in lanes:
            raise InputIntegrityError(f"Unknown or duplicate AEB lane: {lane}")
        lanes.add(lane)
        _require_same(
            (receipt["source_map_sha256"], receipt["result_sha256"], receipt["input_sha256"],
             receipt["complete"], receipt["metadata_adopted"], receipt["lane"], receipt["inputs"]),
            (map_sha, result_sha, mapping["package_sha256"], True, False, lane, len(images)), name,
        )
        with research.open_verified_zip(name) as archive:
            digests, _ = _zip_document(archive, "result-digests.json")
            methods = {}
            covered = defaultdict(set)
            aliases = set()
            for number, row in inventory:
                if row["occurrence"] not in {"primary", "alias"}:
                    raise InputIntegrityError(f"Unknown AEB occurrence: {row['occurrence']}")
                member, key = row["result_member"], row["result_key"]
                _require_same(member, row["kind"] + ".json", name)
                _require_same(row["result_sha256"], result_sha, name)
                if member not in methods:
                    document, digest = _zip_document(archive, member, digests)
                    _require_same(
                        (document["mode"], document["input_sha256"], document["manifest_sha256"],
                         document["metadata_adopted"], len(document["rows"])),
                        (row["kind"], receipt["input_sha256"], receipt["manifest_sha256"],
                         False, len(images)), member,
                    )
                    methods[member] = document, digest
                document, member_sha = methods[member]
                index = int(row["row_index"])
                map_index, mapped = images[key]
                _require_same(index, map_index, key)
                value = document["rows"][index]
                _require_same((value["key"], value["status"], mapped["path"]),
                              (key, row["status"], row["input_member"]), key)
                _raster_binding(value, mapped, key, sha_field="sha256")
                occurrence = _aeb_occurrence(row, mapped)
                if row["occurrence"] == "primary":
                    covered[row["kind"]].add(key)
                else:
                    aliases.add((key, occurrence["source_relative_path"], occurrence["pdf_leaf_number"]))
                source = _aeb_source(row)
                payload = {
                    "source": source, "object_key": row["object_key"], "occurrence": row["occurrence"],
                    "result": _result(research, name, member, index, member_sha256=member_sha),
                    "inventory": _result(research, "inventory.csv", record=number),
                    "source_map": _result(research, map_name, selector=f"/images/{map_index}"),
                    "verification": _result(research, receipt_name), "source_metadata": occurrence,
                    "input_view_sha256": mapped["sha256"], "access": row["access"],
                    "metadata_adopted": False, "raster_contract": mapping["raster_contract"],
                }
                identity = (row["object_key"], source["path"], source["page"], key)
                if row["kind"] == "ocr":
                    yield _row("aeb", "extract.ocr", identity,
                               {**payload, "value": value, "recipe": document["recipe"]},
                               _words(value.get("words", [])))
                else:
                    yield _feature(research, VISION_MEMBERS[member], identity, payload, value, name)
            _require_same(set(covered), set(receipt["methods"]), name)
            for kind, keys in covered.items():
                _require_same(keys, set(images), f"{name}!{kind}")
            _require_same(aliases, {
                (key, alias["source_relative_path"], alias["pdf_leaf_number"])
                for key, (_, image) in images.items() for alias in image.get("aliases", [])
            }, name)
    _require_same(lanes, AEB_LANES, "AEB packet inventory")


def _aeb_secondary(research, directory, kind, filename):
    inventory_name = f"{directory}/inventory.csv"
    result_name = f"{directory}/{filename}"
    _checksum(research, inventory_name)
    result_sha = _checksum(research, result_name)
    rows = list(research.records(result_name))
    seen = set()
    if kind == "native_text":
        provenance_name = f"{directory}/provenance.json"
        _checksum(research, provenance_name)
        provenance = research.read_json(provenance_name)
        _require_same(provenance["research_result_sha256"], result_sha, result_name)
    else:
        resources_name = f"{directory}/md-resources.csv"
        _checksum(research, resources_name)
        resources = _index(research.records(resources_name),
                           lambda row: (row["md_object_id"], row["resource_id"]), resources_name)
    for number, row in enumerate(research.records(inventory_name), 1):
        _require_same((row["kind"], row["result"], row["result_sha256"]),
                      (kind, result_name, result_sha), inventory_name)
        index = int(row["row_index"])
        if index < 0 or index >= len(rows) or index in seen:
            raise InputIntegrityError(f"Invalid or duplicate JSONL row {index} in {inventory_name}")
        seen.add(index)
        value = rows[index]
        source = _aeb_source(row)
        payload = {
            "source": source, "object_key": row["object_key"], "metadata_adopted": False,
            "result": _result(research, result_name, line=index + 1),
            "inventory": _result(research, inventory_name, record=number),
            "value": value, "source_metadata": row, "access": row["access"],
        }
        if kind == "native_text":
            _require_same((value["source_path"], value["physical_page"]),
                          (row["original_processing_path"], source["page"]), source["path"])
            payload["provenance"] = _result(research, provenance_name)
            key = row["object_key"], source["path"], source["page"]
            text = value["text"]
        else:
            identity = row["object_key"], row["resource_id"]
            _require_same((value["md_object_id"], value["resource_id"]), identity, result_name)
            resource_index, resource = resources[identity]
            _require_same(resource["sha256"], source["sha256"], source["path"])
            payload["resource"] = resource
            payload["source_map"] = _result(research, resources_name, record=resource_index + 1)
            key = row["object_key"], source["path"], row["resource_id"]
            text = value["technical"]["text_sample"]
        yield _row("aeb", "extract." + kind, key, payload, text)
    _require_same(len(seen), len(rows), result_name)


def _aeb_leaves(research):
    _checksum(research, AEB_LEAVES)
    for number, row in enumerate(research.records(AEB_LEAVES), 1):
        source = _bound_source("aeb", row["holdings_relative_path"], row["recorded_final_sha256"],
                               representation=row["native_role"])
        identity = row["record_key"], source["path"]
        yield _row("aeb", "extract.pdf_routing", identity, {
            "object_key": row["record_key"], "source": source, "value": row,
            "result": _result(research, AEB_LEAVES, record=number),
        })
    provenance_name = f"{AEB_NATIVE}/provenance.json"
    provenance = research.read_json(provenance_name)
    inventory_name = f"{AEB_NATIVE}/inventory.csv"
    missing = dict(provenance["pages_without_native_text"])
    for number, row in enumerate(research.records(inventory_name), 1):
        if row["source_path"] not in missing:
            continue
        pages = missing.pop(row["source_path"])
        for page in pages:
            source = {**_aeb_source(row), "page": page}
            yield _row("aeb", "extract.hold", ("native_text", source["path"], page), {
                "object_key": row["object_key"], "source": source,
                "result": _result(research, provenance_name),
                "inventory": _result(research, inventory_name, record=number),
                "value": {"reason": "No native text recorded for this PDF leaf"},
            })
    _require_same(missing, {}, provenance_name)


def _trafo_source(catalogue, path, sha, inventory, role, **selectors):
    source = _bound_source("trafo", path, sha, representation=role, object_key=inventory, **selectors)
    _require_same(catalogue.get(path), (sha, inventory, role), path)
    return source


def _trafo_pages(research, indices, map_name, mapping, manifest_name, catalogue, verification):
    manifest_sha = _checksum(research, manifest_name)
    _require_same(mapping["transport_manifest_sha256"], manifest_sha, map_name)
    manifest = research.read_json(manifest_name)
    transport = _index(manifest["pages"], lambda row: row["page_key"], manifest_name)
    mapped = _index(mapping["pages"], lambda row: row["page_key"], map_name)
    _require_same(set(mapped), set(indices), map_name)
    _require_same(set(transport), set(indices), manifest_name)
    pages = {}
    for key, (index, row) in mapped.items():
        number, entry = indices[key]
        _require_same(
            (row["inventory"], row["source_relative_path"], row["source_sha256"], row["leaf_sequence"],
             row["unit"], row["source_root"]),
            (entry["inventory"], entry["source_path"], entry["source_sha256"], entry["page"],
             "trafo", "holdings"), key,
        )
        manifest_index, raster = transport[key]
        _raster_binding(raster, row, key)
        _require_same(raster["raster_path"], row["raster_path"], key)
        pages[key] = {
            "object_key": row["inventory"],
            "source": _trafo_source(catalogue, entry["source_path"], entry["source_sha256"],
                                    entry["inventory"], row["source_role"], page=entry["page"]),
            "source_map": _result(research, map_name, selector=f"/pages/{index}"),
            "transport": _result(research, manifest_name, selector=f"/pages/{manifest_index}"),
            "inventory": _result(research, TRAFO_PAGES, line=number),
            "raster": row,
            "verification": verification,
            "metadata_adopted": False,
        }
    return pages


def _trafo_native(research, map_name, mapping, pages, catalogue):
    for issue_index, issue in enumerate(mapping["issue_pdfs"]):
        _require_same(issue["source_root"], "holdings", issue["source_relative_path"])
        for page_index, value in enumerate(issue["pages"]):
            leaf = value["pdf_leaf"]
            source = _trafo_source(
                catalogue, issue["source_relative_path"], issue["source_sha256"],
                issue["inventory"], "access_derivative", page=leaf,
            )
            result = _result(research, map_name, selector=f"/issue_pdfs/{issue_index}/pages/{page_index}")
            comparison = value["tiff_comparison"]
            payload = {
                "object_key": issue["inventory"], "source": source, "result": result,
                "coordinate_space": issue["page_coordinate_space"], "metadata_adopted": False,
                "value": value,
            }
            identity = (source["path"], leaf, map_name)
            if comparison["status"] == "correspondence supported":
                # This is the producer's correspondence, with geometric alignment unchecked.
                candidate = pages[comparison["candidate_key"]]
                _require_same(candidate["object_key"], issue["inventory"], source["path"])
                payload["related_source"] = candidate["source"]
                payload["related_source_map"] = candidate["source_map"]
            elif comparison["status"] == "held":
                yield _row("trafo", "extract.hold", ("pdf_tiff", *identity), {
                    "object_key": issue["inventory"], "source": source, "result": result, "value": comparison,
                })
            else:
                raise InputIntegrityError(f"Unknown PDF/TIFF correspondence: {comparison['status']}")
            yield _row("trafo", "extract.native_text", identity, payload, _words(value["positioned_words"]))


def _trafo_captions(research, name, archive, pages, layout, ocr, manifest_sha, layout_sha, ocr_sha):
    member = "caption-ocr.json"
    document, digest = _zip_document(archive, member)
    _require_same(
        (document["manifest_sha256"], document["layout_sha256"], document["ocr_sha256"],
         document["metadata_adopted"]),
        (manifest_sha, layout_sha, ocr_sha, False), name,
    )
    for index, value in enumerate(document["rows"]):
        page_key, proposal_index = value["page_key"], value["proposal_index"]
        page = pages[page_key]
        _require_same(value["page_sha256"], page["raster"]["raster_sha256"], page_key)
        _, layout_row = layout[page_key]
        proposal = layout_row["proposals"][proposal_index]
        _require_same(value["layout_box_xywh"], proposal["box"], f"{name} {page_key} caption box")
        label = proposal["label"].strip().lower().replace(" ", "_").replace("-", "_")
        if label not in CAPTION_LABELS:
            raise InputIntegrityError(f"Unexpected caption layout label: {name} {page_key}: {label}")
        payload = {
            **page, "result": _result(research, name, member, index, member_sha256=digest),
            "value": value, "model": document.get("model"),
        }
        left, top, width, height = value["layout_box_xywh"]
        ocr_index, ocr_row = ocr[page_key]
        positioned = []
        for word in ocr_row.get("words", []):
            x, y, w, h = word["box"]
            if left <= x + w / 2 <= left + width and top <= y + h / 2 <= top + height:
                positioned.append(word)
        _require_same(len(positioned), value["positioned_word_count"], f"{name} {page_key} caption word count")
        payload["positioned_words"] = positioned
        payload["positioned_result"] = _result(research, name, "ocr.json", ocr_index, member_sha256=ocr_sha)
        text = _words(value["strips"]) or _words(positioned)
        yield _row("trafo", "extract.caption", (name, page_key, proposal_index), payload, text)


def _trafo_ocr_layout(research, name, member, pages, manifest_sha):
    with research.open_verified_zip(name) as archive:
        methods = {}
        for result_member, mode in ((member, "ocr"), ("doclayout.json", "doclayout")):
            document, digest = _zip_document(archive, result_member)
            _require_same((document["manifest_sha256"], document["metadata_adopted"], document["mode"]),
                          (manifest_sha, False, mode), result_member)
            rows = _index(document["rows"], lambda row: row["key"], result_member)
            _require_same(set(rows), set(pages), result_member)
            methods[mode] = rows, digest
            for key, (index, value) in rows.items():
                page = pages[key]
                _raster_binding(value, page["raster"], key)
                payload = {
                    **page, "result": _result(research, name, result_member, index, member_sha256=digest),
                    "value": value, "coordinate_space": "page transport pixels (xywh)",
                }
                yield _row("trafo", "extract." + mode, (name, key),
                           payload, _words(value.get("words", [])))
        layout, layout_sha = methods["doclayout"]
        ocr, ocr_sha = methods["ocr"]
        if "caption-ocr.json" in archive.namelist():
            yield from _trafo_captions(research, name, archive, pages, layout, ocr,
                                       manifest_sha, layout_sha, ocr_sha)
        return layout, layout_sha


def _trafo_regions(research, name, pages, layout, manifest_sha, layout_sha, printed_captions):
    with research.open_verified_zip(name) as archive:
        digests, _ = _zip_document(archive, "result-digests.json")
        regions, regions_sha = _zip_document(archive, "regions.json", digests)
        _require_same((regions["manifest_sha256"], regions["layout_sha256"]),
                      (manifest_sha, layout_sha), name)
        indexed = _index(regions["rows"], lambda row: row["key"], name)
        common = {}
        crops_name = name.removesuffix("-vision.zip") + "-crops.zip"
        for key, (index, value) in indexed.items():
            parent = pages[value["page_key"]]
            _require_same(value["page_sha256"], parent["raster"]["raster_sha256"], key)
            _, layout_value = layout[value["page_key"]]
            proposal = layout_value["proposals"][value["proposal_index"]]
            _require_same((proposal["label"], proposal["score"]), ("figure", value["score"]), key)
            region = {
                **parent, "region": value, "region_key": _key("trafo", "extract.region", name, key),
                "region_result": _result(research, name, "regions.json", index, member_sha256=regions_sha),
                "coordinate_space": "page transport pixels (xyxy)",
            }
            if crops_name in research.checksums:
                region["crop"] = _result(research, crops_name, _relative(value["raster_path"]),
                                         member_sha256=value["raster_sha256"])
            common[key] = region
            yield _row("trafo", "extract.region", (name, key), {
                **region, "result": region["region_result"],
            })
        for index, value in enumerate(printed_captions):
            key = value["figure_key"]
            region = common[key]
            _require_same(
                (value["unit"], value["record_key"], value["page_key"], value["raster_sha256"],
                 value["figure_raster_sha256"], value["catalogue_adopted"]),
                ("trafo", region["object_key"], region["raster"]["page_key"], region["raster"]["raster_sha256"],
                 region["region"]["raster_sha256"], False), key,
            )
            map_name = region["source_map"]["path"].removeprefix("trafo/")
            yield _row("trafo", "extract.printed_caption", (name, key, index), {
                **region, "result": _result(research, map_name, selector=f"/printed_caption_links/{index}"),
                "value": value,
            }, value["printed_caption"])
        for member, method in VISION_MEMBERS.items():
            document, member_sha = _zip_document(archive, member, digests)
            _require_same(
                (document["manifest_sha256"], document["region_map_sha256"],
                 document["metadata_adopted"], document["mode"]),
                (manifest_sha, regions_sha, False, member.removesuffix(".json")), member,
            )
            rows = _index(document["rows"], lambda row: row["key"], member)
            _require_same(set(rows), set(indexed), member)
            for key, (index, value) in rows.items():
                _raster_binding(value, common[key]["region"], key)
                payload = {**common[key], "result": _result(research, name, member, index, member_sha256=member_sha)}
                yield _feature(research, method, (name, key), payload, value, name)


def _trafo_returns(research):
    _checksum(research, TRAFO_CATALOGUE)
    catalogue = {}
    for row in research.records(TRAFO_CATALOGUE):
        identity = row["sha256"], row["inventory"], row["role"]
        _require_same(catalogue.setdefault(row["source_path"], identity), identity, TRAFO_CATALOGUE)
    _checksum(research, TRAFO_PAGES)
    groups = defaultdict(dict)
    for index, row in enumerate(research.records(TRAFO_PAGES), 1):
        packet = tuple(row[name] for name in
                       ("source_map", "result_archive", "result_member", "transport_manifest", "vision"))
        key = row["page_key"]
        if key in groups[packet]:
            raise InputIntegrityError(f"Duplicate TRAFO page {key} in {packet[0]}")
        groups[packet][key] = index, row
    if not groups:
        raise InputIntegrityError("TRAFO page index is empty")
    receipts = {}
    for (map_name, name, member, manifest_name, vision), indices in groups.items():
        _checksum(research, map_name)
        mapping = research.read_json(map_name)
        verification = _trafo_verification(research, map_name, mapping, name, vision, len(indices), receipts)
        pages = _trafo_pages(research, indices, map_name, mapping, manifest_name, catalogue, verification)
        manifest_sha = _checksum(research, manifest_name)
        yield from _trafo_native(research, map_name, mapping, pages, catalogue)
        layout, layout_sha = yield from _trafo_ocr_layout(research, name, member, pages, manifest_sha)
        yield from _trafo_regions(research, vision, pages, layout, manifest_sha, layout_sha,
                                  mapping.get("printed_caption_links", []))


def _trafo_verification(research, map_name, mapping, name, vision, page_count, receipts):
    page_sha = _checksum(research, name)
    vision_sha = _checksum(research, vision)
    if "returned_artifacts" in mapping:
        returned = {row["relative_path"]: row["sha256"] for row in mapping["returned_artifacts"]}
        _require_same(returned, {PurePosixPath(name).name: page_sha, PurePosixPath(vision).name: vision_sha}, map_name)
        return _result(research, map_name, selector="/returned_artifacts")
    receipt_name = str(PurePosixPath(map_name).parent / "verified-returns.json")
    if receipt_name not in receipts:
        _checksum(research, receipt_name)
        document = research.read_json(receipt_name)
        _require_same(document["metadata_adopted"], False, receipt_name)
        receipts[receipt_name] = _index(document["packets"], lambda row: row["packet"], receipt_name)
    packet = PurePosixPath(map_name).name.removesuffix("-source-map.json")
    index, verification = receipts[receipt_name][packet]
    _require_same(
        (verification["source_map_sha256"], verification["input_sha256"], verification["page_views"],
         verification["pages_zip_sha256"], verification["vision_zip_sha256"]),
        (_checksum(research, map_name), mapping["package_sha256"], page_count, page_sha, vision_sha),
        receipt_name,
    )
    if "crops_zip_sha256" in verification:
        crops_name = vision.removesuffix("-vision.zip") + "-crops.zip"
        _require_same(_checksum(research, crops_name), verification["crops_zip_sha256"], crops_name)
    return _result(research, receipt_name, selector=f"/packets/{index}")


def iter_packet_extracts(unit, research):
    """Yield source-bound AEB or TRAFO values for an atomic workbench refresh."""
    if unit == "aeb":
        yield from _aeb_returns(research)
        yield from _aeb_secondary(research, AEB_NATIVE, "native_text", "pages.jsonl")
        yield from _aeb_secondary(research, AEB_TECHNICAL, "technical_inspection", "resource-technical.jsonl")
        yield from _aeb_leaves(research)
    elif unit == "trafo":
        yield from _trafo_returns(research)
    else:
        raise ValueError(f"No AEB/TRAFO adapter for {unit}")
