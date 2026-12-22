import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from archive_research.extract_import import iter_extract_rows
from archive_research.research_supplement import NAME, iter_supplement_rows
from archive_research.workbench_inputs import InputIntegrityError, _digest


class SupplementTests(unittest.TestCase):
    def setUp(self):
        state = tempfile.TemporaryDirectory()
        self.addCleanup(state.cleanup)
        self.root = Path(state.name)
        self.cat = self.root / 'units/tfa/CATALOG.csv'
        self.cat.parent.mkdir(parents=True)
        self.cat.write_text('final_relative_path,final_sha256,file_role\nmasters/A.tif,'
                            + 'a' * 64 + ',preservation_master\n')
        self.path = self.root / 'tfa/evidence' / NAME
        self.path.parent.mkdir(parents=True)
        self.roots = dict(holdings_root=self.root, research_root=self.root)

    def pack(self, *, status='complete', path='units/tfa/masters/A.tif', invalid=False):
        source = dict(path=path, sha256='a'*64, root='archive')
        page = dict(source=source, kind='tiff', index=0)
        data = json.dumps(dict(result=dict(page=page, status=status, artifacts=[]),
                               words=[dict(text='Werk')])).encode()
        receipt = 'evidence-' + _digest(data) + '.json'
        index = dict(unit='tfa', catalogue_sha256=_digest(self.cat.read_bytes()),
                     trials=[dict(method='ocr', receipt=receipt, primary=[], role='preservation_master')],
                     members={receipt: _digest(data)})
        with ZipFile(self.path, 'w') as archive:
            archive.writestr('index.json', json.dumps(index))
            archive.writestr(receipt, b'{}' if invalid else data)
        self.path.with_suffix('.zip.sha256').write_text(_digest(self.path.read_bytes()) + '  ' + NAME + '\n')

    def read(self):
        return list(iter_supplement_rows('tfa', **self.roots))

    def test_retained_tiff_alternatives_use_original_frame(self):
        self.assertEqual(self.read(), [])
        self.pack()
        marker, receipt, reading = self.read()
        self.assertEqual(marker.kind, 'extract.supplement')
        self.assertEqual(receipt.payload['result']['path'], 'tfa/evidence/' + NAME)
        self.assertEqual(reading.search_text, 'Werk')
        self.assertEqual(reading.payload['source']['frame'], 0)
        self.assertNotIn('page', reading.payload['source'])
        self.assertEqual(reading.payload['variants'][0]['receipts'], [receipt.payload['result']['member']])

    def test_rejects_mismatched_unit_source_and_corruption(self):
        for options in (dict(path='units/other/masters/A.tif'), dict(invalid=True)):
            self.pack(**options)
            with self.assertRaises(InputIntegrityError):
                self.read()
        self.pack()
        self.cat.write_text('changed')
        with self.assertRaises(InputIntegrityError):
            self.read()

    def test_changed_source_is_never_searchable(self):
        self.pack(status='changed_source')
        marker, receipt = self.read()
        self.assertEqual(receipt.payload['status'], 'changed_source')
        self.assertEqual(receipt.search_text, '')

    def test_missing_primary_cannot_be_masked_by_supplement(self):
        self.pack()
        data = b'key\n1\n'
        (self.root / 'tfa/inventory.csv').write_bytes(data)
        (self.root / 'tfa/SHA256SUMS').write_text(_digest(data) + '  inventory.csv\n')
        with patch('archive_research.extract_import._primary_results', return_value=()):
            with self.assertRaisesRegex(InputIntegrityError, 'primary extract results'):
                list(iter_extract_rows('tfa', **self.roots))
