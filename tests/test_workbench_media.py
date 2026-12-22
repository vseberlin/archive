"""M1 evidence reads stay bound to the projected record and exact retained bytes."""
from hashlib import sha256
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

try:
    from django.http import Http404
except ModuleNotFoundError:
    raise unittest.SkipTest('requires the workbench web extra')

from archive_research.evidence_files import open_evidence, verify_evidence
from archive_research.web.ui import workbench_media as media


# A complete one-pixel PNG, with GD colour channels.
PNG = bytes.fromhex('89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489'
                    '0000000d49444154789c63606060f80f00010401005fe5c34b0000000049454e44ae426082')


def tiny_pdf():
    objects = (
        b'<< /Type /Catalog /Pages 2 0 R >>',
        b'<< /Type /Pages /Count 1 /Kids [3 0 R] >>',
        b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 220] /CropBox [10 20 110 220] '
        b'/Rotate 90 /Resources << >> >>',
    )
    content, offsets = b'%PDF-1.4\n', []
    for number, body in enumerate(objects, 1):
        offsets.append(len(content))
        content += f'{number} 0 obj\n'.encode() + body + b'\nendobj\n'
    xref = len(content)
    content += b'xref\n0 4\n0000000000 65535 f \n'
    content += b''.join(f'{offset:010d} 00000 n \n'.encode() for offset in offsets)
    return content + f'trailer\n<< /Size 4 /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n'.encode()


class WorkbenchEvidenceTest(unittest.TestCase):
    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)

    def test_root_relative_reader_refuses_symlink_and_other_unit(self):
        base = self.root / 'units/tfa'
        base.mkdir(parents=True)
        outside = self.root / 'outside'
        outside.write_bytes(b'elsewhere')
        (base / 'linked.jpg').symlink_to(outside)
        (base / 'other').symlink_to(self.root, target_is_directory=True)
        for path in ('units/tfa/linked.jpg', 'units/tfa/other/outside', 'units/tfa/../outside', 'outside'):
            with self.subTest(path=path), self.assertRaises((ValueError, OSError)):
                open_evidence(self.root, path, 'units/tfa')

    def test_verified_inode_does_not_bypass_tamper_detection(self):
        path = self.root / 'item'
        path.write_bytes(b'matching')
        expected = sha256(b'matching').hexdigest()
        with path.open('rb') as handle:
            verify_evidence(handle, expected)
            self.assertEqual(handle.read(), b'matching')
        path.write_bytes(b'modified')
        with path.open('rb') as handle, self.assertRaisesRegex(ValueError, 'digest mismatch'):
            verify_evidence(handle, expected)

    def test_master_format_matches_verified_representation(self):
        directory = self.root / 'units/tfa/masters'
        directory.mkdir(parents=True)
        for extension, signature, mime in [('jpg', b'\xff\xd8\xff', 'image/jpeg'),
                                           ('tif', b'II*\x00', 'image/tiff')]:
            path = directory / ('photo.' + extension)
            data = signature + b'fixture'
            path.write_bytes(data)
            metadata = {'master_relative_path': 'masters/' + path.name,
                        'master_sha256': sha256(data).hexdigest()}
            with patch.object(media.search, 'get_photo', return_value={'payload': {'metadata': metadata}}):
                response = media.open_media('photo-original', 'record-key', holdings_root=self.root)
                try:
                    self.assertEqual(response['Content-Type'], mime)
                    self.assertEqual(b''.join(response.streaming_content), data)
                finally:
                    # Standalone media tests have no Django request or configured database.
                    with patch('django.http.response.signals.request_finished.send'):
                        response.close()
                path.write_bytes(b'wrong format')
                metadata['master_sha256'] = sha256(path.read_bytes()).hexdigest()
                with self.assertRaises(Http404):
                    media.open_media('photo-original', 'record-key', holdings_root=self.root)

    def test_crop_reopens_exact_member_and_rejects_bad_binding(self):
        directory = self.root / 'wf-sender'
        directory.mkdir()
        path = directory / 'result.zip'
        with ZipFile(path, 'w') as archive:
            archive.writestr('views/crop.png', PNG)
            archive.writestr('other/crop.png', PNG[:-1] + b'Z')
        locator = {'root': 'research', 'path': 'wf-sender/result.zip',
                   'sha256': sha256(path.read_bytes()).hexdigest(),
                   'member': 'views/crop.png', 'member_sha256': sha256(PNG).hexdigest()}
        with patch.object(media.search, '_crop_record', return_value={'payload': {'crop': locator}}):
            response = media.open_media('crop', 'record-key', research_root=self.root)
            self.assertEqual((response['Content-Type'], response.content), ('image/png', PNG))
            locator['member'] = 'other/crop.png'
            with self.assertRaises(Http404):
                media.open_media('crop', 'record-key', research_root=self.root)

    @unittest.skipUnless(shutil.which('pdftoppm'), 'requires the installed Poppler renderer')
    def test_render_uses_displayed_cropbox_and_bound_leaf(self):
        path = self.root / 'issue.pdf'
        path.write_bytes(tiny_pdf())
        with path.open('rb') as handle:
            self.assertEqual(media._png_dimensions(media._render_page(handle, 1, [200, 100])), (1600, 800))
            with self.assertRaisesRegex(ValueError, 'geometry differs'):
                media._render_page(handle, 1, [100, 200])
