"""Portable work-area recovery must fail closed on missing source or package data."""
import json
from pathlib import Path
import tempfile
import unittest
from zipfile import ZipFile

from archive_research.unit_config import UNIT_FOLDERS
from archive_research.work_recovery import HELD, NAME, iter_recovered_rows
from archive_research.workbench_inputs import InputIntegrityError, _digest


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        state = tempfile.TemporaryDirectory()
        self.addCleanup(state.cleanup)
        self.root = Path(state.name)
        folder = UNIT_FOLDERS['feb']
        self.path = self.root / folder / 'evidence' / NAME
        self.path.parent.mkdir(parents=True)
        self.cat = self.root / 'units' / folder / 'CATALOG.csv'
        self.cat.parent.mkdir(parents=True)
        self.cat.write_text('final_relative_path,final_sha256,file_role\nmasters/A.pdf,'
                            + 'a' * 64 + ',preservation_master\n')
        self.source = dict(root='holdings', path=f'units/{folder}/masters/A.pdf', page=1, sha256='a'*64)
        self.row = dict(kind='regional_comparison', source=self.source, content=dict(box=[0, 0, 5, 5]),
                        role='preservation_master', artifacts=['crop.png'], status='unreviewed',
                        text='Test', key='one')

    def pack(self, *, count=1, damage=False):
        rows = (json.dumps(self.row)+'\n').encode() * count
        index = dict(unit='feb', count=count, catalogue_sha256=_digest(self.cat.read_bytes()),
                     selected_feb_pages=[[self.source['path'], 'a'*64, 1]],
                     members={'rows.jsonl': _digest(rows), 'crop.png': _digest(b'bytes')})
        with ZipFile(self.path, 'w') as archive:
            archive.writestr('index.json', json.dumps(index))
            archive.writestr('rows.jsonl', rows)
            archive.writestr('crop.png', b'other' if damage else b'bytes')
        self.path.with_suffix('.zip.sha256').write_text(_digest(self.path.read_bytes())+'  '+NAME+'\n')

    def read(self):
        return list(iter_recovered_rows('feb', holdings_root=self.root, research_root=self.root))

    def test_portable_and_separate_from_primary(self):
        self.assertEqual(self.read(), [])
        self.pack()
        marker, item = self.read()
        self.assertEqual(marker.kind, 'extract.work_recovery')
        self.assertEqual(item.kind, 'extract.regional_comparison')
        self.assertEqual(item.search_text, 'Test')
        self.assertEqual(item.payload['source'], self.source)
        self.assertFalse(item.payload['metadata_adopted'])
        self.assertIsNone(item.embedding)
        self.assertEqual(self.read(), [marker, item])

    def test_held_trials_only_contribute_inventory(self):
        self.pack()
        held = self.path.with_name(HELD)
        members = {f'{i}.json': _digest(b'private trial') for i in range(138)}
        items = [dict(receipt=n, artifacts=[], source=dict(self.source, page=3),
                      hold='held_bibliographic_only') for n in members]
        for status in ('held', 'released'):
            index = dict(unit='feb', catalogue_sha256=_digest(self.cat.read_bytes()),
                         status=status, metadata_adopted=False, members=members, items=items)
            with ZipFile(held, 'w') as archive:
                archive.writestr('index.json', json.dumps(index))
                for name in members:
                    archive.writestr(name, b'private trial')
            held.with_suffix('.zip.sha256').write_text(_digest(held.read_bytes())+'  '+HELD+'\n')
            if status == 'held':
                _, _, marker = self.read()
                self.assertEqual(marker.kind, 'extract.held_inventory')
                self.assertEqual(marker.search_text, '')
                self.assertNotIn('private trial', str(marker.payload))
                self.assertNotIn('source', marker.payload)
            else:
                with self.assertRaises(InputIntegrityError):
                    self.read()

    def test_rejects_bad_artifact_and_duplicate_keys(self):
        for options in (dict(damage=True), dict(count=2)):
            self.pack(**options)
            with self.assertRaises(InputIntegrityError):
                self.read()

    def test_rejects_nonselected_page_and_foreign_digest(self):
        for changes in (dict(page=3), dict(sha256='b'*64)):
            self.row['source'] = dict(self.source, **changes)
            self.pack()
            with self.assertRaises(InputIntegrityError):
                self.read()

    def test_feb_document_cannot_reference_report_master(self):
        self.row['kind'] = 'document_excerpt'
        self.pack()
        with self.assertRaises(InputIntegrityError):
            self.read()

    def test_changed_catalogue_or_missing_checksum(self):
        self.pack()
        self.cat.write_text(self.cat.read_text()+'\n')
        with self.assertRaises(InputIntegrityError):
            self.read()
        self.path.with_suffix('.zip.sha256').unlink()
        with self.assertRaises(FileNotFoundError):
            self.read()
