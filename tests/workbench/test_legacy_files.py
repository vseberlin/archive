"""Legacy finding-aid files use the exact accessioned manifest pair."""
from contextlib import closing
import csv
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.http import Http404
from django.test import SimpleTestCase

from archive_research.web.search import archive_search, historical, legacy_files
from archive_research.web.ui import workbench_catalogue, workbench_media


class LegacyFileTests(SimpleTestCase):
    unit = 'objektsammlung'
    inventory = 'fixture-1'
    md_id = '123'
    master_path = 'masters/item.pdf'
    access_path = 'export/item__access.jpg'
    master_bytes = b'%PDF-1.6 fixture'
    access_bytes = b'\xff\xd8\xff fixture'

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.folder = self.root / 'units' / self.unit
        (self.folder / '00_MANIFESTS').mkdir(parents=True)
        (self.folder / 'masters').mkdir()
        (self.folder / 'export').mkdir()
        self.catalogues = [dict(archival_object_id=self.inventory, inventory=self.inventory,
                                md_object_id=self.md_id, selected_master_path=self.master_path,
                                access_derivative_path=self.access_path)]
        self.representations = []
        self.checksums = []
        self.files = []
        for index, (role, manifest_role, path, content, parent) in enumerate((
            ('selected_master', 'selected_master', self.master_path, self.master_bytes, ''),
            ('access_derivative', 'generated_access_derivative', self.access_path, self.access_bytes, self.master_path),
        )):
            (self.folder / path).write_bytes(content)
            checksum = dict(relative_path=path, sha256=sha256(content).hexdigest(), size_bytes=str(len(content)))
            self.checksums.append(checksum)
            self.representations.append(dict(checksum, inventory=self.inventory, md_object_id=self.md_id,
                                             role=manifest_role, derivative_of=parent))
            self.files.append(dict(unit=self.unit, key=f'{self.unit}:extract.catalogue_paths:{index}',
                                   identity=f'object:{self.inventory}', revision='b'*64,
                                   payload=dict(unit_key=self.unit, inventory=self.inventory, record_key=self.inventory,
                                                source_path=f'units/{self.unit}/{path}', role=role, sha256='')))
        self._write_manifests()

    def _write_manifests(self):
        for name, rows in (
            ('CATALOG.csv', self.catalogues),
            ('00_MANIFESTS/representations.csv', self.representations),
            ('00_MANIFESTS/payload-checksums.csv', self.checksums),
        ):
            with (self.folder / name).open('w', encoding='utf-8-sig', newline='') as handle:
                writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
                writer.writeheader()
                writer.writerows(rows)

    def test_batch_uses_manifest_digests_without_mutating_projected_rows(self):
        card = dict(unit=self.unit, kind='extract.catalogue_record', key='fixture',
                    payload={'content': {'record_key': self.inventory}})
        with (self.settings(MACHINE={'source_roots': {'archive': str(self.root)}}),
              patch.object(archive_search.search, '_rows', return_value=self.files) as lookup,
              patch.object(legacy_files, 'open_evidence', wraps=legacy_files.open_evidence) as read):
            archive_search.finding_files([card])
        self.assertIn(historical.FILE_SQL, lookup.call_args.args[1])
        self.assertIn(legacy_files.FILE_CANDIDATE_SQL, lookup.call_args.args[1])
        self.assertEqual(read.call_count, 3)
        self.assertEqual([f['payload']['sha256'] for f in card['files']],
                         [r['sha256'] for r in self.checksums])
        self.assertEqual([f['payload']['sha256'] for f in self.files], ['', ''])
        references = workbench_catalogue._references(card)
        self.assertEqual([r['name'] for r in references['documents']], ['item.pdf'])
        self.assertEqual([r['name'] for r in references['previews']], ['item__access.jpg'])

    def test_exact_media_rebinds_and_verifies_current_bytes(self):
        for file, content in zip(self.files, (self.master_bytes, self.access_bytes)):
            with patch.object(workbench_media.search, '_rows', return_value=[file]):
                with closing(workbench_media.open_media('finding-file', file['key'], holdings_root=self.root)) as response:
                    self.assertEqual(b''.join(response.streaming_content), content)
        preview = self.files[1]
        with patch.object(workbench_media.search, '_rows', return_value=[preview]):
            (self.folder / self.access_path).write_bytes(b'\xff\xd8\xff changed')
            with self.assertRaises(Http404):
                workbench_media.open_media('finding-file', preview['key'], holdings_root=self.root)
            (self.folder / self.access_path).write_bytes(self.access_bytes)
            (self.folder / '00_MANIFESTS/payload-checksums.csv').unlink()
            with self.assertRaises(Http404):
                workbench_media.open_media('finding-file', preview['key'], holdings_root=self.root)

    def test_manifest_conflicts_hide_the_pair(self):
        for row, field, invalid in (
            (self.catalogues[0], 'md_object_id', 'other'),
            (self.catalogues[0], 'archival_object_id', 'other'),
            (self.catalogues[0], 'access_derivative_path', 'export/other__access.jpg'),
            (self.representations[0], 'role', 'related_museum_digital_projection_resource'),
            (self.representations[0], 'derivative_of', self.access_path),
            (self.representations[1], 'inventory', 'other'),
            (self.representations[1], 'derivative_of', 'masters/other.pdf'),
            (self.checksums[0], 'size_bytes', '1'),
            (self.checksums[1], 'sha256', 'c'*64),
        ):
            with self.subTest(field=field, invalid=invalid):
                original = row[field]
                row[field] = invalid
                self._write_manifests()
                self.assertEqual(legacy_files.bind_finding_files(self.files, holdings_root=self.root), [])
                row[field] = original
        for table in (self.catalogues, self.representations, self.checksums):
            table.append(dict(table[0]))
            self._write_manifests()
            self.assertEqual(legacy_files.bind_finding_files(self.files, holdings_root=self.root), [])
            table.pop()
        self._write_manifests()
        self.assertEqual(len(legacy_files.bind_finding_files(self.files, holdings_root=self.root)), 2)

    def test_blank_digest_does_not_override_identity_path_role_or_restrictions(self):
        preview = self.files[1]
        for changes in (dict(record_key='other'), dict(inventory='other'), dict(unit_key='trafo'),
                        dict(role='related_museum_digital_projection_resource'),
                        dict(source_path='units/objektsammlung/export/other__access.jpg'),
                        dict(source_path='units/objektsammlung/export/../item__access.jpg'),
                        dict(access_restriction='restricted'),
                        dict(representation_access_restriction='restricted'),
                        dict(md_object_id='other')):
            with self.subTest(changes=changes):
                candidate = dict(preview, payload=dict(preview['payload'], **changes))
                self.assertEqual(legacy_files.bind_finding_files([candidate], holdings_root=self.root), [])
        self.assertFalse(historical.file_allowed(self.unit, preview['payload']))

    def test_unavailable_or_redirected_manifest_leaves_catalogue_card(self):
        path = self.folder / 'CATALOG.csv'
        redirected = self.root / 'elsewhere.csv'
        path.rename(redirected)
        card = dict(unit=self.unit, kind='extract.catalogue_record', key='fixture',
                    payload={'content': {'record_key': self.inventory}})
        with (self.settings(MACHINE={'source_roots': {'archive': str(self.root)}}),
              patch.object(archive_search.search, '_rows', return_value=self.files)):
            archive_search.finding_files([card])
            self.assertEqual(card['files'], [])
            path.symlink_to(redirected)
            archive_search.finding_files([card])
            self.assertEqual(card['files'], [])
