"""Small extractor fixtures independent of the installed archive and PostgreSQL."""
from contextlib import ExitStack
import errno
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from archive_research.identity import ALPHABET
from archive_research import workbench_inputs as inputs


class WorkbenchInputsTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def research(self, unit, member, payload):
        encoded = json.dumps(payload).encode()
        digest = hashlib.sha256(encoded).hexdigest()
        unit_root = self.root / "research" / unit
        unit_root.mkdir(parents=True)
        (unit_root / member).write_bytes(encoded)
        (unit_root / "SHA256SUMS").write_text(f"{digest}  {member}\n")
        return inputs._Research(unit_root.parent, unit), digest

    def zip_research(self, unit, documents=None):
        research, _ = self.research(unit, "seed.json", {})
        packet = research.root / "packet.zip"
        with ZipFile(packet, "w") as archive:
            archive.writestr("crop.png", b"archive crop")
        digest = hashlib.sha256(packet.read_bytes()).hexdigest()
        manifest = [f"{digest}  packet.zip\n"]
        for name, value in (documents or {}).items():
            contents = json.dumps(value).encode()
            (research.root / name).write_bytes(contents)
            manifest.append(f"{hashlib.sha256(contents).hexdigest()}  {name}\n")
        (research.root / "SHA256SUMS").write_text("".join(manifest))
        return inputs._Research(research.base, unit), packet, digest

    def test_duplicate_catalogue_identity_rejects_refresh(self):
        restore = self.root / "units/tfa/db-restore"
        restore.mkdir(parents=True)
        with sqlite3.connect(restore / "RESTORE.sqlite") as db:
            db.execute("CREATE TABLE objects (record_key TEXT, title TEXT)")
            db.executemany("INSERT INTO objects VALUES (?, ?)", [("md:1", "Ein"), ("md:1", "Zwei")])
        self.research("tfa", "sample.json", {})
        with self.assertRaisesRegex(inputs.InputIntegrityError, "Duplicate projected key"):
            list(inputs.iter_unit_rows("tfa", holdings_root=self.root, research_root=self.root / "research"))

    def test_dinov3_supplement_verifies_its_own_index_and_reports_missing_sidecar(self):
        from archive_research.workbench_dinov3 import PILOT_CHECKSUM, PILOT_INDEX, iter_dinov3_rows

        research, _ = self.research("wf-sender", "seed.json", {})
        index = research.root / PILOT_INDEX
        index.parent.mkdir()
        index.write_text("{}")

        def read():
            return list(iter_dinov3_rows("wf-sender", holdings_root=self.root, research_root=research.base))

        with self.assertRaises(inputs.InputOfflineError):
            read()
        (research.root / PILOT_CHECKSUM).write_text(f"{'a' * 64}  {PILOT_INDEX}\n")
        with self.assertRaisesRegex(inputs.InputIntegrityError, "checksum mismatch"):
            read()

    def test_local_dino_completion_keeps_citation_and_searchable_label(self):
        source_hash = "a" * 64
        result_hash = "b" * 64
        research, checksum = self.research("tfa", "dino.json", {
            "native_entries": [{
                "master_sha256": source_hash, "frame": 0, "source_size": [400, 200],
                "selected_tile_ids": ["whole"], "result_sha256": result_hash,
                "proposals": [{"id": "whole:0", "phrase": "machine", "score": 0.9,
                               "source_xywh": [5, 6, 40, 50]}],
            }],
        })
        binding = {"evidence_member": "dino.json", "selector": "/native_entries/0",
                   "status": "local completion"}
        citation = {"source": {"sha256": source_hash, "frame": 0}, "object_key": "tfa:object",
                    "result": research.locator("dino.json"), "supporting": None, "binding_key": "example"}
        run, region = inputs._tfa_detections(research, binding, ("md:1", "grounding-dino"), citation)
        self.assertEqual(run.payload["source_result_sha256"], result_hash)
        self.assertEqual(region.search_text, "machine")
        self.assertEqual(region.payload["box_xywh"], [5, 6, 40, 50])
        self.assertEqual(region.payload["result"]["selector"], "/native_entries/0/proposals/0")
        self.assertEqual(region.payload["result"]["sha256"], checksum)
        (research.root / "dino.json").write_text("{}")
        with self.assertRaisesRegex(inputs.InputIntegrityError, "checksum mismatch"):
            research.read_json("dino.json")

    def test_older_wf_native_words_are_read_from_outer_document(self):
        source_hash = "a" * 64
        path = "units/wf-sender/export/access/WFS-1967-01.pdf"
        research, checksum = self.research("wf-sender", "native.json", {
            "words": [{"text": "Betrieb"}, {"text": "Berlin"}],
            "result": {"recipe": {"extractor": "pdf-text"},
                       "page": {"kind": "pdf", "index": 2, "member": 1,
                                "source": {"sha256": source_hash, "path": path}}},
        })
        page = {"page_key": "P-001", "object_key": "wf-sender:object",
                "source": {"sha256": source_hash, "page": 2, "path": path},
                "result": {"selector": "/pages/0"},
                "coordinate_space": "PDF points"}
        mapped = {"positioned_text": {"evidence_sha256": checksum}}
        (row,) = inputs._wf_native(research, page, mapped, {checksum: "native.json"})
        self.assertEqual(row.search_text, "Betrieb Berlin")
        self.assertEqual(row.payload["result"]["selector"], "/words")
        self.assertEqual(row.payload["result"]["sha256"], checksum)
        self.assertEqual(row.payload["result"]["source_member"], 1)
        page["source"]["page"] = 1
        with self.assertRaisesRegex(inputs.InputIntegrityError, "physical PDF leaf"):
            list(inputs._wf_native(research, page, mapped, {checksum: "native.json"}))
        page["source"].update(page=2, path="units/wf-sender/export/access/duplicate.pdf")
        with self.assertRaisesRegex(inputs.InputIntegrityError, "retained PDF source path"):
            list(inputs._wf_native(research, page, mapped, {checksum: "native.json"}))

    def test_substituted_result_zip_is_rejected_before_member_read(self):
        research, packet, _ = self.zip_research("wf-sender")
        with ZipFile(packet, "w") as alternate:
            alternate.writestr("crop.png", b"swapped bytes")
        with self.assertRaisesRegex(inputs.InputIntegrityError, "result ZIP checksum mismatch"):
            with research.open_verified_zip("packet.zip"):
                self.fail("Substituted ZIP was exposed to parser")

    def test_zip_path_replaced_during_read_rejects_projection(self):
        research, packet, _ = self.zip_research("wf-sender")
        replacement = packet.with_name("replacement.zip")
        replacement.write_bytes(packet.read_bytes())
        with self.assertRaisesRegex(inputs.InputIntegrityError, "packet.zip"):
            with research.open_verified_zip("packet.zip") as archive:
                replacement.replace(packet)
                self.assertEqual(archive.read("crop.png"), b"archive crop")

    def test_paddle_crop_locates_member_and_preserves_container_digest(self):
        member_digest = hashlib.sha256(b"archive crop").hexdigest()
        master_digest = "a" * 64
        research, _, digest = self.zip_research("tfa", {
            "reference.json": {"cases": [{"id": "crop", "inventory": "TFA-1",
                                         "source_sha256": master_digest, "png_sha256": member_digest}]},
            "return.json": {"runs": [{"crop_id": "crop", "png_sha256": member_digest}]},
        })
        binding = {"artifact_member": "packet.zip", "artifact_sha256": member_digest,
                   "family": "paddle-ocr-crop", "supporting_selector": "/cases/0 crop.png",
                   "inventory": "TFA-1", "source_sha256": master_digest,
                   "supporting_member": "reference.json", "evidence_member": "return.json",
                   "selector": "/runs/0"}
        with ExitStack() as stack:
            archives = {}
            locator = inputs._tfa_artifact(research, binding, stack, archives)
            self.assertEqual(locator["sha256"], digest)
            self.assertEqual(locator["member"], "crop.png")
            self.assertEqual(locator["member_sha256"], member_digest)
            binding["artifact_sha256"] = digest
            with self.assertRaisesRegex(inputs.InputIntegrityError, "packet.zip!crop.png"):
                inputs._tfa_artifact(research, binding, stack, archives)

    def test_paddle_crop_rejects_case_source_and_return_mismatches(self):
        digest, master = "b" * 64, "a" * 64
        case = {"id": "crop", "inventory": "TFA-1", "source_sha256": master, "png_sha256": digest}
        result = {"crop_id": "crop", "png_sha256": digest}
        binding = {"supporting_member": "reference.json", "evidence_member": "return.json",
                   "selector": "/runs/0", "inventory": "TFA-1", "source_sha256": master}
        for field in case:
            with self.subTest(case=field):
                docs = {"reference.json": {"cases": [{**case, field: "wrong"}]},
                        "return.json": {"runs": [result]}}
                research = SimpleNamespace(cached_json=docs.__getitem__)
                with self.assertRaisesRegex(inputs.InputIntegrityError, field):
                    inputs._check_tfa_crop(research, binding, "/cases/0", "crop.png", digest)
        for field in result:
            with self.subTest(result=field):
                docs = {"reference.json": {"cases": [case]},
                        "return.json": {"runs": [{**result, field: "wrong"}]}}
                research = SimpleNamespace(cached_json=docs.__getitem__)
                with self.assertRaisesRegex(inputs.InputIntegrityError, f"result {field}"):
                    inputs._check_tfa_crop(research, binding, "/cases/0", "crop.png", digest)

    def test_paddle_strip_checks_master_on_parent_and_crop_on_strip(self):
        digest, master = "b" * 64, "a" * 64
        parent = {"inventory": "TFA-1", "master_sha256": master,
                  "previous_png_sha256": "c" * 64,
                  "strips": [{"id": "strip", "png_sha256": digest}]}
        docs = {"reference.json": {"parents": [parent]},
                "return.json": {"runs": [{"crop_id": "strip", "png_sha256": digest}]}}
        binding = {"supporting_member": "reference.json", "evidence_member": "return.json",
                   "selector": "/runs/0", "inventory": "TFA-1", "source_sha256": master}
        research = SimpleNamespace(cached_json=docs.__getitem__)
        inputs._check_tfa_crop(research, binding, "/parents/0/strips/0", "strip.png", digest)
        parent["master_sha256"] = parent["previous_png_sha256"]
        with self.assertRaisesRegex(inputs.InputIntegrityError, "master_sha256"):
            inputs._check_tfa_crop(research, binding, "/parents/0/strips/0", "strip.png", digest)

    def test_tesseract_draft_selectors_support_jsonl_and_keyed_json(self):
        record = {"record_key": "md:1", "inventory": "TFA-1", "draft_text": "Berlin"}
        research = SimpleNamespace(
            cached_json=lambda name: {"TFA-1": record},
            records=lambda name: iter([record]),
            locator=lambda name, **selectors: {"path": name, **selectors},
        )
        binding = {"record_key": "md:1", "inventory": "TFA-1", "family": "tesseract-draft"}
        for name, selector in (("ocr.jsonl", "line 1"), ("ocr.json", "/TFA-1")):
            with self.subTest(selector=selector):
                binding.update(evidence_member=name, selector=selector)
                (row,) = inputs._tfa_ocr(research, binding, ("md:1", selector), {}, {})
                self.assertEqual(row.search_text, "Berlin")
                self.assertEqual(row.payload["result"]["selector"], selector)
        binding["record_key"] = "md:2"
        with self.assertRaisesRegex(inputs.InputIntegrityError, "draft OCR record_key"):
            list(inputs._tfa_ocr(research, binding, ("md:2",), {}, {}))

    def test_narrow_mount_error_reports_offline(self):
        with patch.object(inputs, "_Holdings", side_effect=OSError(errno.ESTALE, "stale input")):
            with self.assertRaisesRegex(inputs.InputOfflineError, "stale input"):
                list(inputs.iter_unit_rows("wf-sender", holdings_root=self.root, research_root=self.root))

    def test_catalogue_removed_before_sqlite_open_reports_offline(self):
        restore = self.root / "units/tfa/db-restore"
        restore.mkdir(parents=True)
        catalogue = restore / "RESTORE.sqlite"
        with sqlite3.connect(catalogue) as db:
            db.execute("CREATE TABLE objects (record_key TEXT)")
        self.research("tfa", "sample.json", {})
        connect = sqlite3.connect

        def removed(*args, **kwargs):
            catalogue.unlink()
            return connect(*args, **kwargs)

        with patch.object(sqlite3, "connect", side_effect=removed):
            with self.assertRaisesRegex(inputs.InputOfflineError, "catalogue unavailable"):
                list(inputs.iter_unit_rows("tfa", holdings_root=self.root, research_root=self.root / "research"))

    def test_historical_uid_and_exclusions_survive_without_indexing_vector(self):
        seed = hashlib.sha256(b"2026ABCD").digest()[0] & 31
        uid = f"ISS-2026-ABCD-{ALPHABET[seed]}"
        row = {"kind": "extraction", "key": "receipt-1", "availability": "available",
               "object_uid": uid, "extractor": "openclip", "space": "old", "vector": [1.0, 0.0]}
        provenance = {"omitted_original_entry_counts": {"extraction": 151}}
        research, _ = self.research("wf-sender", "seed.json", {})
        (research.root / "indexes").mkdir()
        names = {
            "indexes/wf-1967-1968-extractions-20261201.jsonl": row,
            "indexes/wf-1967-1968-index-provenance.json": provenance,
        }
        manifest = []
        for name, value in names.items():
            contents = json.dumps(value).encode() + b"\n"
            (research.root / name).write_bytes(contents)
            manifest.append(f"{hashlib.sha256(contents).hexdigest()}  {name}\n")
        (research.root / "SHA256SUMS").write_text("".join(manifest))
        extraction, coverage = inputs._wf_historical_extractions(inputs._Research(research.base, "wf-sender"))
        self.assertEqual(extraction.payload["uid"], uid)
        self.assertEqual(extraction.payload["retained_vector_dimensions"], 2)
        self.assertIsNone(extraction.embedding)
        self.assertIsNone(extraction.vector_space)
        self.assertEqual(coverage.payload["omitted_original_entry_counts"], {"extraction": 151})

    def test_clip_space_requires_recipe_and_known_weights(self):
        weights = inputs.CLIP_WEIGHTS
        expected = inputs._clip_space(512, weights, "letterbox-224-mean")
        self.assertIsNotNone(expected)
        self.assertIsNone(inputs._clip_space(512, weights, "letterbox"))
        self.assertIsNone(inputs._clip_space(512, None, "letterbox-224-mean"))
        self.assertIsNone(inputs._clip_space(384, weights, "letterbox-224-mean"))


if __name__ == "__main__":
    unittest.main()
