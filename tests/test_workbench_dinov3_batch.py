import csv
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from zipfile import ZipFile

from archive_research import workbench_dinov3_batch as batch
from archive_research.workbench_inputs import InputIntegrityError, InputOfflineError, _key


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def encode(record):
    return json.dumps(record).encode()


@unittest.skipUnless(importlib.util.find_spec("numpy"), "DINOv3 reader requires the NumPy extra")
class DINOv3BatchTests(unittest.TestCase):
    def setUp(self):
        state = tempfile.TemporaryDirectory()
        self.addCleanup(state.cleanup)
        self.root = Path(state.name)
        self.package = self.root / "trafo" / batch.BATCH_PACKAGE
        self.checksum = self.root / "trafo" / batch.BATCH_CHECKSUM
        self.package.parent.mkdir(parents=True)

    def write_package(self, *, mismatch=None, view_id="g-p01-24", write_checksum=True):
        import numpy as np

        prepared = digest(b"prepared figure")
        source = {"root": "holdings", "path": "units/trafo/masters/source.tif",
                  "sha256": digest(b"original"), "page": 1, "object_key": "TRO-01"}
        transport = b"transport raster"
        transport_sha = digest(transport)
        input_view = {"root": "work", "path": "trafo/source.zip", "sha256": digest(b"working ZIP"),
                      "member": "transport/p22.png", "member_sha256": transport_sha}
        dependency = f"dependencies/{transport_sha}-p22.png"
        filename, result, map_name = "trafo-01.zip", "embeddings/trafo-01.npz", "source-rows/trafo-01.json"
        key = _key("trafo", "extract.region", view_id)
        views = [{"key": key, "image": "images/0001.png", "sha256": prepared,
                  "source": source, "input": input_view, "selector": {"role": "figure-crop"},
                  "rights": "CC BY-SA"}]
        packet = {"file": filename, "rows": 1, "sha256": digest(b"sealed inputs")}
        receipt = {
            **batch._VECTOR_CONTRACT, "unit": "trafo", "input": filename, "input_sha256": packet["sha256"],
            "worker_sha256": digest(b"worker"), "control_reference_sha256": digest(b"controls"),
            "control_result": {"controls": 3, "minimum_cosine": .99999, "maximum_component_error": .001},
        }
        if mismatch == "space":
            receipt["reference_space"] = digest(b"another space")
        vectors = np.zeros((1, 384), dtype=np.float32)
        vectors[0, 0] = 2 if mismatch == "norm" else 1
        values = io.BytesIO()
        np.savez(values, vectors=vectors, keys=[key if mismatch != "row" else key + "-wrong"],
                 image_sha256=[prepared], receipt=json.dumps(receipt))
        raw = values.getvalue()
        source_map = encode({"unit": "trafo", "rows": views})
        inventory_record = {
            "unit": "trafo", "kind": "normalized-visual-embedding", "method": "DINOv3",
            "source_root": "units/trafo", "result_root": "research/trafo", "result": batch.BATCH_PACKAGE,
            "source_map": batch.BATCH_PACKAGE, "source_map_member": map_name, "source_map_sha256": digest(source_map),
            "result_member": result, "result_sha256": digest(raw), "sealed_input_shard": filename,
            "sealed_input_sha256": packet["sha256"], "rows": 1,
        }
        inventory = io.StringIO(newline="")
        writer = csv.DictWriter(inventory, fieldnames=inventory_record)
        writer.writeheader()
        writer.writerow(inventory_record)
        provenance = {
            "batch": batch.BATCH, "unit": "trafo", "physical_unit": "trafo", "rows": 1, "shards": 1,
            "reference_vector_space": batch.BATCH_SPACE, "sealed_dataset_checksum_manifest_sha256": batch._DATASET_SHA,
            "source_roots": {"holdings": ".", "research": "research"}, "metadata_adopted": False,
            "full_batch_verified_receipt_sha256": digest(b"verified results"),
            "relocated_work_bindings": [
                {"input_shard": filename, "row_index": 0, "field": "input",
                 "original": input_view, "evidence_member": dependency, "sha256": transport_sha},
            ],
            "files": [{"path": "trafo/trafo-01.npz", "sha256": digest(raw),
                       "rows": 1, "bytes": len(raw), "embedded_receipt": receipt}],
        }
        files = {"README.md": b"Fixture", "provenance.json": encode(provenance), result: raw, map_name: source_map,
                 "source-unit-inventory.json": encode({"rows": 1, "unit": "trafo", "shards": [packet]}),
                 "inventory.csv": inventory.getvalue().encode(), dependency: transport}
        checksums = "".join(f"{digest(blob)}  {name}\n" for name, blob in files.items())
        if mismatch == "member":
            files[dependency] = b"different contents"
        with ZipFile(self.package, "w") as archive:
            for name, blob in files.items():
                archive.writestr(name, blob)
            archive.writestr("SHA256SUMS", checksums)
        if write_checksum:
            self.checksum.write_text(f"{digest(self.package.read_bytes())}  {self.package.name}\n")
        return key, digest(source_map), dependency, transport_sha

    def reader(self):
        return batch.iter_dinov3_batch_rows("trafo", research_root=self.root, holdings_root=self.root)

    def rows(self):
        return list(self.reader())

    def test_retains_vector_and_portable_occurrence(self):
        key, map_sha, dependency, transport_sha = self.write_package()
        row, = self.rows()
        self.assertEqual(row.key, _key("trafo", "embedding", batch.BATCH_PROJECTION, key))
        self.assertEqual(row.vector_space, batch.BATCH_SPACE)
        self.assertEqual(row.embedding, [1.] + [0.] * 383)
        self.assertEqual(row.payload["source"]["page"], 1)
        self.assertEqual(row.payload["object_key"], "TRO-01")
        self.assertEqual(row.payload["source_index"]["member_sha256"], map_sha)
        self.assertEqual(row.payload["source_index"]["selector"], "/rows/0")
        self.assertEqual(row.payload["input"]["member"], dependency)
        self.assertEqual(row.payload["input"]["member_sha256"], transport_sha)
        self.assertEqual(row.payload["input"]["path"], f"trafo/{batch.BATCH_PACKAGE}")
        self.assertEqual(row.payload["result"]["sha256"], digest(self.package.read_bytes()))
        self.assertFalse(row.payload["metadata_adopted"])

    def test_rejects_integrity_failures(self):
        for mismatch in ("member", "norm", "row", "space"):
            with self.subTest(mismatch=mismatch):
                self.write_package(mismatch=mismatch)
                with self.assertRaises(InputIntegrityError):
                    self.rows()

    def test_missing_package_is_offline(self):
        with self.assertRaises(InputOfflineError):
            self.rows()

    def test_missing_detached_checksum_is_offline_before_yield(self):
        self.write_package(write_checksum=False)
        with self.assertRaises(InputOfflineError):
            next(self.reader())

    def test_internally_consistent_replacement_fails_before_yield(self):
        original_key, _, _, _ = self.write_package()
        original, = self.rows()
        self.assertEqual(original.payload["view_key"], original_key)
        replacement_key, _, _, _ = self.write_package(view_id="g-p09-99", write_checksum=False)
        with self.assertRaises(InputIntegrityError):
            next(self.reader())
        self.checksum.write_text(f"{digest(self.package.read_bytes())}  {self.package.name}\n")
        replacement, = self.rows()
        self.assertEqual(replacement.payload["view_key"], replacement_key)

    def test_detached_checksum_requires_exact_package_filename(self):
        self.write_package()
        self.checksum.write_text(f"{digest(self.package.read_bytes())}  different.zip\n")
        with self.assertRaises(InputIntegrityError):
            next(self.reader())

    def test_rejects_replaced_package_or_checksum_during_read(self):
        for path in (self.package, self.checksum):
            with self.subTest(path=path.name):
                self.write_package()
                reader = self.reader()
                next(reader)
                replacement = path.with_suffix(".pending")
                replacement.write_bytes(path.read_bytes())
                replacement.replace(path)
                with self.assertRaises(InputIntegrityError):
                    next(reader)
