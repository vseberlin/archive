"""Portable packet values and source bindings survive relocation."""

from collections import Counter
import csv
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from archive_research.packet_extracts import AEB_NATIVE, _aeb_secondary, iter_packet_extracts
from archive_research.workbench_inputs import CLIP_WEIGHTS, PHYSICAL_UNIT, InputIntegrityError, _Research


def json_bytes(value):
    return json.dumps(value, ensure_ascii=False).encode()


def digest(value):
    return hashlib.sha256(value).hexdigest()


class Pack:
    def __init__(self, base, unit):
        self.base = Path(base)
        self.unit = unit
        self.root = self.base / unit
        self.checksums = {}

    def add(self, name, value):
        target = self.root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(value)
        self.checksums[name] = digest(value)
        return self.checksums[name]

    def document(self, name, value):
        return self.add(name, json_bytes(value))

    def jsonl(self, name, rows):
        return self.add(name, b"".join(json_bytes(row) + b"\n" for row in rows))

    def csv(self, name, rows):
        out = io.StringIO(newline="")
        writer = csv.DictWriter(out, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)
        return self.add(name, out.getvalue().encode())

    def archive(self, name, members, *, include_digests=False):
        data = {member: json_bytes(value) for member, value in members.items()}
        if include_digests:
            data["result-digests.json"] = json_bytes({k: digest(v) for k, v in data.items()})
        out = io.BytesIO()
        with ZipFile(out, "w") as archive:
            for member, content in data.items():
                archive.writestr(member, content)
        return self.add(name, out.getvalue())

    def reader(self):
        manifest = "".join(f"{sha}  {name}\n" for name, sha in self.checksums.items())
        (self.root / "SHA256SUMS").write_text(manifest, encoding="utf-8")
        with patch.dict(PHYSICAL_UNIT, {self.unit: self.unit}):
            return _Research(self.base, self.unit)


class PortablePacketTest(unittest.TestCase):
    def test_aeb_native_text_preserves_document_identity_and_rejects_wrong_page(self):
        with tempfile.TemporaryDirectory() as work:
            package = Pack(work, "aeb")
            result = f"{AEB_NATIVE}/pages.jsonl"
            text = "Eine Replik aus dem Applikationslabor"
            result_sha = package.jsonl(result, [{
                "source_path": "Mediathek/document.pdf", "physical_page": 2, "text": text,
            }])
            package.document(f"{AEB_NATIVE}/provenance.json", {"research_result_sha256": result_sha})
            binding = {
                "unit": "aeb", "kind": "native_text", "object_key": "DOC-12",
                "representation": "", "source_path": "documents/document.pdf",
                "source_sha256": "a" * 64, "source_root": "units/aeb", "result_root": "research/aeb",
                "original_processing_path": "Mediathek/document.pdf", "pdf_leaf": 2,
                "result": result, "result_sha256": result_sha, "row_index": "0", "access": "private",
            }
            inventory = f"{AEB_NATIVE}/inventory.csv"
            package.csv(inventory, [binding])
            rows = list(_aeb_secondary(package.reader(), AEB_NATIVE, "native_text", "pages.jsonl"))
            self.assertEqual(len(rows), 1)
            row = rows[0]
            self.assertEqual(row.search_text, text)
            self.assertEqual(row.payload["source"]["path"], "units/aeb/documents/document.pdf")
            self.assertEqual(row.payload["source"]["page"], 2)
            self.assertEqual(row.payload["result"]["line"], 1)
            package.csv(inventory, [{**binding, "pdf_leaf": 3}])
            with self.assertRaises(InputIntegrityError):
                list(_aeb_secondary(package.reader(), AEB_NATIVE, "native_text", "pages.jsonl"))

    def test_trafo_page_layout_native_holds_and_features_are_portable(self):
        with tempfile.TemporaryDirectory() as work:
            package = Pack(work, "trafo")
            names = seed_trafo(package)
            rows = list(iter_packet_extracts("trafo", package.reader()))
            by_kind = {row.kind: row for row in rows}
            self.assertEqual(Counter(row.kind for row in rows), {
                "extract.native_text": 2, "extract.hold": 1, "extract.ocr": 1,
                "extract.doclayout": 1, "extract.caption": 1, "extract.region": 1,
                "extract.embedding": 1, "extract.grounding-dino": 1,
                "extract.face-regions": 1, "extract.sift": 1,
            })
            ocr = by_kind["extract.ocr"]
            self.assertEqual(ocr.search_text, "Positionierter Satz")
            self.assertEqual(ocr.payload["result"]["member"], "ocr.json")
            self.assertEqual(ocr.payload["result"]["selector"], "/rows/0")
            self.assertEqual(ocr.payload["source"]["path"], names["page"])
            native = [row for row in rows if row.kind == "extract.native_text"]
            self.assertEqual(native[0].search_text, "Nativer Text")
            self.assertEqual(native[0].payload["related_source"]["path"], names["page"])
            self.assertEqual(native[1].payload["source"]["page"], 2)
            self.assertNotIn("related_source", native[1].payload)
            self.assertEqual(by_kind["extract.hold"].payload["value"]["reason"], "Uncertain order")
            self.assertEqual(by_kind["extract.caption"].search_text, "Gelesene Bildunterschrift")
            self.assertEqual(by_kind["extract.embedding"].embedding[:2], [1, 0])
            self.assertIn(CLIP_WEIGHTS, by_kind["extract.embedding"].vector_space)
            self.assertEqual(by_kind["extract.sift"].payload["artifact"]["nested_member"], "figure.npz")
            relocated = Path(work) / "relocated"
            relocated.mkdir()
            package.root.rename(relocated / "trafo")
            with patch.dict(PHYSICAL_UNIT, {"trafo": "trafo"}):
                reopened = _Research(relocated, "trafo")
            self.assertEqual(list(iter_packet_extracts("trafo", reopened)), rows)

    def test_trafo_rejects_mismatched_page_after_archive_digest_matches(self):
        with tempfile.TemporaryDirectory() as work:
            package = Pack(work, "trafo")
            seed_trafo(package, returned_raster="e" * 64)
            with self.assertRaisesRegex(InputIntegrityError, "Conflicting source binding: p01"):
                list(iter_packet_extracts("trafo", package.reader()))


def seed_trafo(package, returned_raster=None):
    names = {
        "page": "units/trafo/masters/newspaper/page.tif",
        "pdf": "units/trafo/export/access/newspaper.pdf",
        "map": "evidence/issue-source-map.json",
        "transport": "indexes/transport-manifests/issue-transport-manifest.json",
        "pages_zip": "evidence/issue-pages.zip",
        "vision": "evidence/issue-vision.zip",
    }
    source_sha, pdf_sha, raster_sha, crop_sha = (letter * 64 for letter in "abcd")
    raster = {
        "page_key": "p01", "raster_path": "transport/p01.png", "raster_sha256": raster_sha,
        "width": 100, "height": 200,
    }
    manifest_sha = package.document(names["transport"], {"pages": [raster]})
    page_result = {
        "key": "p01", "raster_sha256": returned_raster or raster_sha, "width": 100, "height": 200,
    }
    header = {"manifest_sha256": manifest_sha, "metadata_adopted": False}
    word = {"text": "Positionierter Satz", "box": [2, 2, 5, 5]}
    proposals = [
        {"label": "table_caption", "box": [0, 0, 20, 20], "score": .9},
        {"label": "figure", "box": [20, 20, 50, 50], "score": .8},
    ]
    ocr = {**header, "mode": "ocr", "rows": [{**page_result, "words": [word]}]}
    layout = {**header, "mode": "doclayout", "rows": [{**page_result, "proposals": proposals}]}
    layout_sha, ocr_sha = digest(json_bytes(layout)), digest(json_bytes(ocr))
    caption = {
        **header, "layout_sha256": layout_sha, "ocr_sha256": ocr_sha,
        "rows": [{
            "page_key": "p01", "page_sha256": raster_sha, "proposal_index": 0,
            "layout_box_xywh": [0, 0, 20, 20], "positioned_word_count": 1,
            "strips": [{"text": "Gelesene Bildunterschrift"}],
        }],
    }
    pages_sha = package.archive(names["pages_zip"], {
        "ocr.json": ocr, "doclayout.json": layout, "caption-ocr.json": caption,
    })
    crop = {"key": "figure", "raster_sha256": crop_sha, "width": 50, "height": 50}
    regions = {
        "manifest_sha256": manifest_sha, "layout_sha256": layout_sha,
        "rows": [{
            **crop, "page_key": "p01", "page_sha256": raster_sha, "score": .8,
            "proposal_index": 1, "page_box_xyxy": [20, 20, 70, 70],
        }],
    }
    vision = {"regions.json": regions}
    features = {
        "clip": {"embedding": [1] + [0] * 511, "model": {"sha256": CLIP_WEIGHTS, "frame": "letterbox-224-mean"}},
        "dino": {"proposals": [{"label": "person", "box": [0, 0, 20, 20]}]},
        "faces": {"identity_inferred": False, "views": []},
        "sift": {"member": "figure.npz", "sha256": "f" * 64, "keypoints": 77},
    }
    for method, value in features.items():
        vision[method + ".json"] = {
            **header, "mode": method, "region_map_sha256": digest(json_bytes(regions)), "rows": [{**crop, **value}],
        }
    vision_sha = package.archive(names["vision"], vision, include_digests=True)
    package.document(names["map"], {
        "transport_manifest_sha256": manifest_sha,
        "pages": [{
            **raster, "inventory": "issue", "unit": "trafo", "leaf_sequence": 1, "source_root": "holdings",
            "source_relative_path": names["page"], "source_sha256": source_sha, "source_role": "preservation_master",
        }],
        "issue_pdfs": [{
            "inventory": "issue", "source_root": "holdings", "source_relative_path": names["pdf"],
            "source_sha256": pdf_sha, "page_coordinate_space": "PDF page points, Poppler bbox",
            "pages": [{
                "pdf_leaf": 1, "positioned_words": [{"text": "Nativer Text"}],
                "tiff_comparison": {"status": "correspondence supported", "candidate_key": "p01"},
            }, {
                "pdf_leaf": 2, "positioned_words": [{"text": "Weiterer Text"}],
                "tiff_comparison": {"status": "held", "reason": "Uncertain order"},
            }],
        }],
        "returned_artifacts": [
            {"relative_path": Path(names["pages_zip"]).name, "sha256": pages_sha},
            {"relative_path": Path(names["vision"]).name, "sha256": vision_sha},
        ],
    })
    package.jsonl("indexes/pages.jsonl", [{
        "inventory": "issue", "source_path": names["page"], "source_sha256": source_sha,
        "page": 1, "page_key": "p01", "source_map": names["map"], "result_archive": names["pages_zip"],
        "result_member": "ocr.json", "transport_manifest": names["transport"], "vision": names["vision"],
    }])
    package.jsonl("indexes/catalogue-paths.jsonl", [
        {"source_path": names["page"], "sha256": source_sha, "inventory": "issue", "role": "preservation_master"},
        {"source_path": names["pdf"], "sha256": pdf_sha, "inventory": "issue", "role": "access_derivative"},
    ])
    return names


if __name__ == "__main__":
    unittest.main()
