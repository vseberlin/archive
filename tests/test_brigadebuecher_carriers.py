"""Reopen an existing appraisal using synthetic files only."""
import json
from pathlib import Path
import runpy
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch


class AppraisalTests(unittest.TestCase):
    def test_completed_appraisal_is_preserved(self):
        script = Path(__file__).resolve().parents[1] / 'work-area/collection-861/brigadebuecher_carriers.py'
        appraisal = runpy.run_path(str(script))['document_appraisal']
        with TemporaryDirectory() as tmp, patch.dict(appraisal.__globals__, RECON=Path(tmp)):
            path = Path(tmp) / 'brigadebuecher-document-appraisal.jsonl'
            rows = [dict(review_state='classified_content_reviewed', decision='prüfen', item=i)
                    for i in range(297)]
            data = ''.join(json.dumps(row, ensure_ascii=False) + '\n' for row in rows).encode()
            path.write_bytes(data)
            self.assertEqual(appraisal(), rows)
            self.assertEqual(path.read_bytes(), data)
            path.write_bytes(data + b'{')
            with self.assertRaises(json.JSONDecodeError):
                appraisal()
