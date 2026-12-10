from collections import Counter
import hashlib
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

from archive_research.retained_extracts import _Lookups, _PHYSICAL_FEB, iter_retained_extracts
from archive_research.workbench_inputs import CLIP_WEIGHTS, InputIntegrityError, InputOfflineError


class RetainedExtractTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.archive = Path(directory.name) / "original"
        self.research = self.archive / "research"

    def write_json(self, unit, name, data):
        path = self.research / unit / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False) + "\n", encoding="utf-8")
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def source(self, unit, relative):
        name = f"units/{unit}/{relative}"
        path = self.archive / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"untouched source")
        return {"root": "holdings", "path": name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}

    def read(self, unit):
        return list(iter_retained_extracts(unit, holdings_root=self.archive, research_root=self.research))

    def write_manifest(self, unit):
        root = self.research / unit
        lookup = root / "indexes/research-lookup.jsonl"
        summary = root / "indexes/source-bound-lookup.md"
        if lookup.exists() and not summary.exists():
            methods = Counter(json.loads(line)["method"] for line in lookup.read_text().splitlines())
            summary.write_text("".join(f"- {method} · {count} rows\n" for method, count in methods.items()),
                               encoding="utf-8")
        lookup = root / "indexes/photo-lookup.jsonl"
        summary = root / "indexes/photo-coverage.json"
        if lookup.exists() and not summary.exists():
            photos = [json.loads(line) for line in lookup.read_text().splitlines()]
            methods = Counter(method for row in photos for method in row["methods"])
            summary.write_text(json.dumps({"photos": len(photos), "support": 0, "figure_crops": 0,
                                           "methods": methods}), encoding="utf-8")
        lines = []
        for directory in ("evidence", "indexes"):
            for path in sorted((root / directory).iterdir()):
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
                lines.append(f"{digest}  {path.relative_to(root).as_posix()}\n")
        (root / "SHA256SUMS").write_text("".join(lines), encoding="utf-8")

    def brigadebuch(self):
        unit = "brigadebuecher"
        source = self.source(unit, "masters/BB-01/pages/page.tif")
        archive, preparation = "evidence/response.json", "evidence/prepared.json"
        lines = [
            {"line_number": 1, "text": "Betriebsferien", "uncertainty": ""},
            {"line_number": 2, "text": "[Karl?] Müller", "uncertainty": "Vorname unsicher"},
        ]
        receipt_hash = self.write_json(unit, archive, {
            "request_sha256": "request-digest",
            "model": "retained model",
            "model_basis": "receipt",
            "provider": "retained provider",
            "assessment": {"lines": lines, "observations": ["Randnotiz"], "page_id": "draft-page",
                           "text_status": "text"},
        })
        preparation_hash = self.write_json(unit, preparation, {
            "source": source, "member": 4,
            "transport": {"request_sha256": "request-digest", "model": "retained model"},
        })
        self.write_json(unit, "indexes/research-lookup.jsonl", {
            "source_root": "holdings", "source_path": source["path"], "source_sha256": source["sha256"],
            "source_member": 4, "result_archive": archive, "result_member": None, "result_key": "draft-page",
            "method": "draft_transcript", "status": "text", "text": "Betriebsferien\n[Karl?] Müller",
            "preparation_member": preparation, "receipt_sha256": receipt_hash,
            "preparation_sha256": preparation_hash, "record_key": "BB-01",
        })
        self.write_manifest(unit)
        return unit, archive, lines

    def test_brigadebuch_retains_order_uncertainty_and_relocates(self):
        unit, _, lines = self.brigadebuch()
        row, = self.read(unit)
        self.assertEqual(row.kind, "extract.draft_transcript")
        self.assertIn("Müller", row.search_text)
        self.assertEqual(row.payload["content"]["assessment"]["lines"], lines)
        self.assertEqual(row.payload["content"]["assessment"]["observations"], ["Randnotiz"])
        self.assertEqual(row.payload["source"]["member"], 4)
        self.assertFalse(row.payload["content"]["qualified"])
        self.assertFalse(row.payload["metadata_adopted"])
        self.assertTrue(row.payload["content"]["model_matches_request"])

        renamed = self.archive.with_name("moved")
        shutil.move(self.archive, renamed)
        self.archive, self.research = renamed, renamed / "research"
        self.assertEqual(self.read(unit), [row])

    def test_brigadebuch_tampering_aborts_read(self):
        unit, archive, _ = self.brigadebuch()
        (self.research / unit / archive).write_text("{}\n", encoding="utf-8")
        with self.assertRaisesRegex(InputIntegrityError, "checksum mismatch"):
            self.read(unit)

    def test_brigadebuch_preserves_distinct_requested_and_response_models(self):
        unit, _, _ = self.brigadebuch()
        name = "indexes/research-lookup.jsonl"
        root = self.research / unit
        lookup = json.loads((root / name).read_text(encoding="utf-8"))
        preparation_name = lookup["preparation_member"]
        preparation = json.loads((root / preparation_name).read_text(encoding="utf-8"))
        preparation["transport"]["model"] = "requested model"
        lookup["preparation_sha256"] = self.write_json(unit, preparation_name, preparation)
        self.write_json(unit, name, lookup)
        self.write_manifest(unit)

        row, = self.read(unit)
        content = row.payload["content"]
        self.assertEqual(content["requested_model"], "requested model")
        self.assertEqual(content["model"], "retained model")
        self.assertFalse(content["model_matches_request"])

    def test_caption_candidates_preserve_geometry_without_assigning_unpositioned_text(self):
        unit, _, _ = self.brigadebuch()
        root = self.research / unit
        name = "evidence/captions.json"
        lookup_name = "indexes/research-lookup.jsonl"
        lookup = json.loads((root / lookup_name).read_text(encoding="utf-8"))
        lookup["caption_sidecar"] = name
        self.write_json(unit, lookup_name, lookup)
        candidate = {"id": "candidate-1", "draft_line_numbers": [], "page_box_xyxy": [1, 2, 3, 4],
                     "transcript_binding": "Page reading has no line coordinates"}
        positioned = {"blocks": [{"lines": [{"text": "source-bound caption"}]}],
                      "caption_links": [{"image_block": 1, "text_block": 2, "status": "proposed"}]}
        page = {"draft_reading": {"page_id": lookup["result_key"], "sha256": lookup["receipt_sha256"]},
                "page_key": "page-1", "master_member": lookup["source_member"], "pdf_leaf": None,
                "source": {"path": lookup["source_path"], "sha256": lookup["source_sha256"]},
                "source_display_dimensions": [10, 20], "page_raster_sha256": "raster digest",
                "caption_candidates": [candidate], "retained_positioned_regions": positioned}
        self.write_json(unit, name, {"pages": [page]})
        self.write_manifest(unit)

        draft, caption, regions = self.read(unit)
        self.assertIn("Müller", draft.search_text)
        self.assertEqual(caption.kind, "extract.caption_candidate")
        self.assertEqual(caption.search_text, "")
        self.assertEqual(caption.payload["result"]["selector"], "/pages/0/caption_candidates/0")
        self.assertEqual(caption.payload["content"]["candidate"], candidate)
        self.assertEqual(regions.kind, "extract.positioned_regions")
        self.assertEqual(regions.search_text, "source-bound caption")
        self.assertEqual(regions.payload["content"]["caption_links"], positioned["caption_links"])

        page["source"]["path"] = "wrong source"
        self.write_json(unit, name, {"pages": [page]})
        self.write_manifest(unit)
        with self.assertRaisesRegex(InputIntegrityError, "Conflicting source binding"):
            self.read(unit)

    def test_photo_reopens_method_records_and_checks_transport_binding(self):
        unit = "kurt-schwarz"
        source = self.source(unit, "export/access/photo.jpg")
        archive, member, key = "evidence/returned.zip", "results.json", "photo-1"
        self.write_json(unit, "indexes/photo-lookup.jsonl", {
            "key": key, "record_key": "photo", "source": source,
            "transport_sha256": "retained input", "ocr_text": "Berlin",
            "methods": {"ocr": {"archive": archive, "member": member, "key": key}},
        })
        package = self.research / unit / archive
        package.parent.mkdir(parents=True)

        def result(digest):
            with ZipFile(package, "w") as zipped:
                zipped.writestr(member, json.dumps({"methods": {"ocr": {"rows": [
                    {"id": key, "transport_sha256": digest, "words": [{"text": "Berlin", "box": [1, 2, 3, 4]}]},
                ]}}}))

        result("retained input")
        self.write_manifest(unit)
        row, = self.read(unit)
        self.assertEqual(row.search_text, "Berlin")
        self.assertEqual(row.payload["result"]["archive_member"], member)
        self.assertEqual(row.payload["content"]["record"]["words"][0]["box"], [1, 2, 3, 4])
        result("wrong input")
        with self.assertRaisesRegex(InputIntegrityError, "ZIP checksum mismatch"):
            self.read(unit)
        self.write_manifest(unit)
        with self.assertRaisesRegex(InputIntegrityError, "Conflicting source binding"):
            self.read(unit)

    def test_bibliothek_records_portable_word_artifact_citation(self):
        unit = "bibliothek"
        source = self.source(unit, "masters/book.pdf")
        artifact = self.research / unit / "evidence/leaf.alto.xml"
        artifact.parent.mkdir(parents=True)
        artifact.write_bytes(b"<alto/>")
        digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
        receipt_hash = self.write_json(unit, "evidence/receipt.json", {
            "result": {"page": {"source": source}},
            "words": [{"text": "Buch"}],
        })
        self.write_json(unit, "indexes/research-lookup.jsonl", {
            "source_root": "holdings", "source_path": source["path"], "source_sha256": source["sha256"],
            "page": 2, "record_key": "book", "result_key": "leaf", "method": "ocr", "text": "Buch",
            "result_archive": "evidence/receipt.json", "result_member": None, "receipt_sha256": receipt_hash,
            "artifacts": [{"kind": "machine-ocr-alto", "member": "evidence/leaf.alto.xml", "sha256": digest}],
        })
        self.write_manifest(unit)
        row, = self.read(unit)
        self.assertEqual(row.payload["source"]["page"], 2)
        self.assertEqual(row.payload["content"]["bound_artifacts"], [
            {"kind": "machine-ocr-alto",
             "result": {"root": "research", "path": "bibliothek/evidence/leaf.alto.xml", "sha256": digest}},
        ])

    def test_required_input_failures_keep_the_refresh_from_finishing(self):
        self.archive.mkdir()
        with self.assertRaises(InputOfflineError):
            self.read("archiv-wf")
        self.assertEqual(self.read("tfa"), [])

    def test_evidence_symlink_cannot_escape_research_root(self):
        unit, archive, _ = self.brigadebuch()
        sidecar = self.research / unit / archive
        outside = self.archive / "outside.json"
        sidecar.replace(outside)
        sidecar.symlink_to(outside)
        with self.assertRaisesRegex(InputIntegrityError, "escapes"):
            self.read(unit)

    def test_incomplete_manifest_aborts_read(self):
        unit, _, _ = self.brigadebuch()
        (self.research / unit / "SHA256SUMS").write_text("", encoding="utf-8")
        with self.assertRaisesRegex(InputIntegrityError, "missing from retained research manifest"):
            self.read(unit)

    def test_incomplete_lookup_as_declared_by_coverage_aborts_read(self):
        unit, _, _ = self.brigadebuch()
        summary = self.research / unit / "indexes/source-bound-lookup.md"
        summary.write_text("- draft_transcript · 2 rows\n", encoding="utf-8")
        self.write_manifest(unit)
        with self.assertRaisesRegex(InputIntegrityError, "Conflicting source binding"):
            self.read(unit)

    def test_crop_reports_digest_of_the_member_bytes(self):
        unit, _, _ = self.brigadebuch()
        name, member = "evidence/regions.zip", "figures/crop.png"
        package = self.research / unit / name
        data = b"fixture crop bytes"
        with ZipFile(package, "w") as archive:
            archive.writestr(member, data)
        self.write_manifest(unit)
        reader = _Lookups(unit, self.archive, self.research)
        actual = hashlib.sha256(data).hexdigest()
        self.assertEqual(reader.verify_member(name, member, actual), actual)
        archive_digest = hashlib.sha256(package.read_bytes()).hexdigest()
        with self.assertRaisesRegex(InputIntegrityError, "Conflicting source binding"):
            reader.verify_member(name, member, archive_digest)

    def test_clip_uses_vector_only_in_the_verified_space(self):
        unit, _, _ = self.brigadebuch()
        reader = _Lookups(unit, self.archive, self.research)
        embedding = [1.0] + [0.0] * 511
        model = {"name": "OpenCLIP ViT-B-32", "sha256": CLIP_WEIGHTS, "frame": "letterbox-224-mean"}
        locator = {"path": "result.zip", "archive_member": "clip.json", "key": "one"}
        params = ("clip", "indexes/research-lookup.jsonl", {"record_key": "one"}, {}, locator)
        row = reader.row(*params, {"record": {"embedding": embedding}, "model": model})
        self.assertEqual(row.embedding, embedding)
        self.assertIn(CLIP_WEIGHTS, row.vector_space)
        row = reader.row(*params, {"embedding": embedding, "model": {**model, "frame": "other"}})
        self.assertIsNone(row.embedding)
        self.assertIsNone(row.vector_space)

    def test_feb_figure_reads_clip_and_binds_the_sift_array_in_its_return_zip(self):
        source = self.source(_PHYSICAL_FEB, "masters/report.pdf")
        archive, index = "evidence/visual.zip", "evidence/index.json"
        crop = b"fixture crop"
        array = b"fixture SIFT array"
        sift = {"member": "figure.npz", "sha256": hashlib.sha256(array).hexdigest(), "keypoints": 1}
        clip = [1.0] + [0.0] * 511
        figure = {"id": "p001-001-f01", "crop": "figure.png", "crop_sha256": hashlib.sha256(crop).hexdigest()}
        index_figure = {
            **figure,
            "features": {"sift": sift, "clip_values_key": "clip", "crop_sift_clip_archive": "visual.zip",
                         "model_manifest_member": "manifest.json"},
        }
        returned = {"rows": [{"id": "p001-001", "sha256": "raster digest",
                              "figures": [{**figure, "sift": sift, "clip": clip}]}],
                    "models": {"sift": {"edge": 800}, "clip": {"name": "OpenCLIP ViT-B-32",
                              "sha256": CLIP_WEIGHTS, "frame": "letterbox-224-mean"}}}
        self.write_json(_PHYSICAL_FEB, index, {"pages": [
            {"id": "p001-001", "raster_sha256": "raster digest", "source_path": source["path"],
             "source_sha256": source["sha256"], "figures": [index_figure]},
        ]})
        lookup = {
            "source_root": "holdings", "source_path": source["path"], "source_sha256": source["sha256"],
            "page": 1, "record_key": "report", "method": "figure", "result_archive": archive,
            "result_member": "figure.png", "result_key": figure["id"], "index": index,
        }
        self.write_json(_PHYSICAL_FEB, "indexes/research-lookup.jsonl", lookup)
        package = self.research / _PHYSICAL_FEB / archive

        def write_zip(sift_bytes):
            with ZipFile(package, "w") as zipped:
                zipped.writestr("manifest.json", json.dumps(returned))
                zipped.writestr("figure.png", crop)
                zipped.writestr(sift["member"], sift_bytes)
            self.write_manifest(_PHYSICAL_FEB)

        write_zip(array)
        reader = _Lookups("feb", self.archive, self.research)
        row = reader.research_row(lookup)
        self.assertEqual(row.embedding, clip)
        self.assertIn(CLIP_WEIGHTS, row.vector_space)
        features = row.payload["content"]["features"]
        self.assertEqual(features["clip"]["result"]["archive_member"], "manifest.json")
        self.assertEqual(features["sift"]["result"]["archive_member"], sift["member"])
        self.assertEqual(features["sift"]["result"]["member_sha256"], sift["sha256"])

        write_zip(b"changed SIFT array")
        reader = _Lookups("feb", self.archive, self.research)
        with self.assertRaisesRegex(InputIntegrityError, "Conflicting source binding"):
            reader.research_row(lookup)
