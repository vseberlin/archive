"""Verify the native-text supplement against invented PDFs and malformed boxes."""

import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from archive_research.pdf_supplement import COORDINATE_SPACE, iter_pdf_pages


def fixture_pdf(pages):
    """Make pages with independent text and geometry using standard PDF syntax."""
    objects = [b'', b'', b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>']
    kids = []
    for text, extra in pages:
        page_id = len(objects) + 1
        kids.append(f'{page_id} 0 R')
        stream = (f'BT /F1 14 Tf 50 140 Td ({text}) Tj ET' if text else '').encode()
        objects.extend([
            (f'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 200] {extra} '
             f'/Resources << /Font << /F1 3 0 R >> >> /Contents {page_id + 1} 0 R >>').encode(),
            f'<< /Length {len(stream)} >>\nstream\n'.encode() + stream + b'\nendstream',
        ])
    objects[0] = b'<< /Type /Catalog /Pages 2 0 R >>'
    objects[1] = f'<< /Type /Pages /Count {len(kids)} /Kids [{" ".join(kids)}] >>'.encode()
    data = bytearray(b'%PDF-1.4\n')
    offsets = []
    for number, obj in enumerate(objects, 1):
        offsets.append(len(data))
        data.extend(f'{number} 0 obj\n'.encode() + obj + b'\nendobj\n')
    xref = len(data)
    data.extend(f'xref\n0 {len(objects)+1}\n0000000000 65535 f \n'.encode())
    for offset in offsets:
        data.extend(f'{offset:010d} 00000 n \n'.encode())
    data.extend(f'trailer\n<< /Size {len(objects)+1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n'.encode())
    return bytes(data)


class PDFSupplementTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.pdf = Path(temporary.name) / 'invented.pdf'
        self.source = 'units/archiv-wf/masters/invented.pdf'
        self.pdf.write_bytes(fixture_pdf([
            ('FIRST ALPHA', ''),
            ('', ''),
            ('THIRD GAMMA', ''),
        ]))
        self.digest = hashlib.sha256(self.pdf.read_bytes()).hexdigest()

    def gather(self, leaves):
        return list(iter_pdf_pages('archiv-wf', self.pdf, self.source, self.digest, leaves))

    def test_exact_leaf_selection_and_empty_leaf(self):
        rows = self.gather([3, 2, 3])
        self.assertEqual([row['source']['page'] for row in rows], [2, 3])
        self.assertEqual(rows[0]['status'], 'no_words')
        self.assertEqual(rows[0]['text'], '')
        self.assertEqual(rows[0]['words'], [])
        row = rows[1]
        self.assertEqual(row['source'], dict(root='holdings', path=self.source, sha256=self.digest, page=3))
        self.assertEqual(row['text'], 'THIRD GAMMA')
        self.assertEqual(row['size_points'], [300., 200.])
        self.assertEqual(row['coordinate_space'], COORDINATE_SPACE)
        self.assertEqual(row['producer'], 'pdftotext')
        self.assertTrue(row['version'])
        self.assertTrue(row['geometry_valid'], row['geometry_issues'])
        self.assertAlmostEqual(row['words'][0]['box_xyxy'][0], 50.)
        self.assertEqual([w['text'] for w in row['words']], ['THIRD', 'GAMMA'])
        self.assertEqual(json.loads(json.dumps(rows, allow_nan=False)), rows)

    def test_source_mismatch_and_invalid_leaves(self):
        self.assertEqual(self.gather([]), [])
        for leaves in ([0], [True], [4]):
            with self.subTest(leaves=leaves), self.assertRaises((ValueError, subprocess.CalledProcessError)):
                self.gather(leaves)
        self.digest = '0' * 64
        with self.assertRaisesRegex(ValueError, 'digest mismatch'):
            self.gather([1])

    def test_crop_and_rotation_are_retained_but_unqualified(self):
        self.pdf.write_bytes(fixture_pdf([
            ('ALPHA', ''),
            ('ALPHA', '/CropBox [20 10 280 190]'),
            ('ALPHA', '/Rotate 90'),
        ]))
        self.digest = hashlib.sha256(self.pdf.read_bytes()).hexdigest()
        normal, cropped, rotated = self.gather([1, 2, 3])
        self.assertTrue(normal['geometry_valid'])
        # Default -bbox reports the MediaBox and leaves its origin unchanged.
        self.assertEqual(cropped['size_points'], normal['size_points'])
        self.assertEqual(cropped['words'], normal['words'])
        self.assertEqual(cropped['pdf_geometry']['CropBox'], [20., 10., 280., 190.])
        self.assertFalse(cropped['geometry_valid'])
        # Poppler reports the same unrotated dimensions with rotated word bounds.
        self.assertEqual(rotated['text'], 'ALPHA')
        self.assertEqual(rotated['size_points'], normal['size_points'])
        self.assertNotEqual(rotated['words'], normal['words'])
        self.assertEqual(rotated['pdf_geometry']['rotation'], 90)
        self.assertFalse(rotated['geometry_valid'])

    def test_invalid_word_boxes_keep_text_and_flag_geometry(self):
        raw = b'''<html><page width="300" height="200">
        <word xMin="10" yMin="20" xMax="30" yMax="40">VALID</word>
        <word xMin="-5" yMin="20" xMax="30" yMax="40">OUTSIDE</word>
        <word xMin="NaN" yMin="30" xMax="30" yMax="40">NONFINITE</word>
        <word xMin="10">MISSING</word></page></html>'''
        real_run = subprocess.run

        def replay(args, **kwargs):
            if '-bbox' in args:
                return subprocess.CompletedProcess(args, 0, stdout=raw)
            return real_run(args, **kwargs)

        with patch('archive_research.pdf_supplement.subprocess.run', side_effect=replay):
            row, = self.gather([1])
        self.assertEqual(row['text'], 'VALID OUTSIDE NONFINITE MISSING')
        self.assertEqual(row['words'][1]['box_xyxy'], [-5., 20., 30., 40.])
        self.assertIsNone(row['words'][2]['box_xyxy'])
        self.assertIsNone(row['words'][3]['box_xyxy'])
        self.assertFalse(row['geometry_valid'])
        self.assertIn('3 words', ' '.join(row['geometry_issues']))
        json.dumps(row, allow_nan=False)


if __name__ == '__main__':
    unittest.main()
