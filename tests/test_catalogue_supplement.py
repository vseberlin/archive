"""Synthetic catalogue rows exercise the projection without archive file writes."""

import csv
import io
import unittest
from unittest.mock import patch

from archive_research.catalogue_supplement import iter_catalogue_supplement
from archive_research.workbench_inputs import InputIntegrityError, _digest, _json


class CatalogueSupplementTests(unittest.TestCase):
    def projection(self, unit, rows):
        output = io.StringIO(newline="")
        writer = csv.DictWriter(output, fieldnames=list(dict.fromkeys(k for row in rows for k in row)))
        writer.writeheader()
        writer.writerows(rows)
        data = output.getvalue().encode("utf-8-sig")
        with patch("archive_research.catalogue_supplement._read_catalogue", return_value=data) as read:
            projected = list(iter_catalogue_supplement(unit, "/example"))
        return projected, data, read

    def fixture(self, **changes):
        return dict({
            "record_key": "MD-1",
            "inventory": "EX-001",
            "title": "Pumpenprüfstand",
            "description": "Ludwig Müller in der Werkhalle",
            "creator": "Fritz Schmidt",
            "date_text": "Mai 1963",
            "places": "Schöneweide",
            "file_role": "preservation_master",
            "final_relative_path": "masters/EX-001.tif",
            "final_sha256": "a" * 64,
            "original_source_path": "/media/source/private/default.tif",
            "notes": "private administration",
            "size_bytes": "123456789",
            "rights": "CC BY-SA",
        }, **changes)

    def test_selected_file_and_descriptive_text(self):
        fixture = self.fixture()
        rows, data, read = self.projection("feb", [
            fixture,
            self.fixture(file_role="access_preview", final_relative_path="export/preview.jpg"),
        ])
        row, = rows
        physical = "units/FEB_ Forschungs-und-Entwicklungsberichte_aus_dem_WF/"
        read.assert_called_once_with("/example", physical + "CATALOG.csv")
        self.assertEqual(row.kind, "extract.catalogue_record")
        self.assertEqual(row.payload["source"]["path"], physical + fixture["final_relative_path"])
        self.assertEqual(row.payload["source"]["sha256"], fixture["final_sha256"])
        self.assertEqual(row.payload["result"], {
            "root": "holdings", "path": physical + "CATALOG.csv", "sha256": _digest(data), "row": 1,
        })
        self.assertEqual(row.payload["row_sha256"], _digest(_json(fixture).encode("utf-8")))
        self.assertEqual(row.payload["metadata"]["inventory"], "EX-001")
        for value in ("Pumpenprüfstand", "Ludwig Müller", "Fritz Schmidt", "Mai 1963", "Schöneweide"):
            self.assertIn(value, row.search_text)
        for value in ("private", "/media/", "123456789", "CC BY-SA"):
            self.assertNotIn(value, row.search_text)
        self.assertNotIn("original_source_path", row.payload["metadata"])

    def test_surrogates_and_multiple_selected_members(self):
        fixture = self.fixture(file_role="preservation_surrogate", access_restriction="publication blocked")
        rows, _, _ = self.projection("paragon", [
            fixture, dict(fixture, final_relative_path="masters/EX-001-part2.tif"),
            dict(fixture, file_role="redundant_candidate"),
        ])
        self.assertEqual(len(rows), 2)
        self.assertNotEqual(rows[0].key, rows[1].key)
        self.assertEqual(rows[0].payload["file_role"], "preservation_surrogate")
        self.assertEqual(rows[0].payload["access_restriction"], "publication blocked")
        self.assertIn("Pumpenprüfstand", rows[0].search_text)

    def test_legacy_object_retains_path_without_invented_digest(self):
        row, = self.projection("objektsammlung", [{
            "archival_object_id": "Obj_10001",
            "selected_master_path": "masters/Obj_10001.jpg",
            "access_derivative_path": "export/Obj_10001.jpg",
            "inventory": "10001",
            "title": "Elektronenröhre",
            "object_type": "Bauteil",
        }])[0]
        self.assertEqual(row.payload["record_key"], "Obj_10001")
        self.assertEqual(row.payload["metadata"]["archival_object_id"], "Obj_10001")
        self.assertEqual(row.payload["source"]["path"], "units/objektsammlung/masters/Obj_10001.jpg")
        self.assertIsNone(row.payload["source"]["sha256"])
        self.assertIn("Elektronenröhre", row.search_text)

    def test_kurt_schwarz_alternative_metadata_and_empty_inventory(self):
        row, = self.projection("kurt-schwarz", [self.fixture(
            inventory="", object_historical_title="Altes Werk", object_historical_inventory="KS-OLD",
            object_current_places="Berlin", object_selected_source_path="/home/source.jpg",
        )])[0]
        self.assertEqual(row.payload["inventory"], "")
        self.assertIn("Altes Werk", row.search_text)
        self.assertIn("KS-OLD", row.search_text)
        self.assertIn("Berlin", row.search_text)
        self.assertNotIn("source.jpg", row.search_text)

    def test_other_master_roles_are_bounded(self):
        fixture = self.fixture(file_role="editorial_manuscript_master")
        self.assertEqual(len(self.projection("baeckerhandwerk", [fixture])[0]), 1)
        self.assertEqual(len(self.projection("paragon", [fixture])[0]), 0)

    def test_restricted_and_private_fields_do_not_enter_search(self):
        row, = self.projection("paragon", [self.fixture(access_restriction="restricted")])[0]
        self.assertNotIn("Müller", row.search_text)
        self.assertNotIn("Pumpenprüfstand", row.search_text)
        row, = self.projection("paragon", [self.fixture(description="Legacy /home/secret.pdf")])[0]
        self.assertNotIn("secret.pdf", row.search_text)
        self.assertIn("Pumpenprüfstand", row.search_text)

    def test_invalid_source_and_duplicate_path_fail_closed(self):
        for inputs in (
            [self.fixture(final_relative_path="../escape.tif")],
            [self.fixture(final_sha256="bad")],
            [self.fixture(), self.fixture(record_key="other")],
        ):
            with self.subTest(inputs=inputs), self.assertRaises(InputIntegrityError):
                self.projection("aeb", inputs)

    def test_core_catalogues_untouched(self):
        with patch("archive_research.catalogue_supplement._read_catalogue") as read:
            for unit in ("tfa", "wf-sender"):
                self.assertEqual(list(iter_catalogue_supplement(unit, "/example")), [])
            read.assert_not_called()


if __name__ == "__main__":
    unittest.main()
