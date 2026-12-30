"""The optional row cache never replaces authoritative SIFT binding validation."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

import numpy as np
from django.test import SimpleTestCase, override_settings

from archive_research import sift_retrieval as sift
from archive_research.common import atomic_write
from archive_research.contracts import encoded
from archive_research.web.search import sift_bindings as bindings
from archive_research.web.search import reproduction_search, visual_search


class SiftBindingsTests(SimpleTestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        (root / 'cache').mkdir()
        settings = override_settings(RUNTIME_ROOT=root)
        settings.enable()
        self.addCleanup(settings.disable)
        self.addCleanup(bindings._document.cache_clear)
        now = datetime.now(timezone.utc)
        self.imports = (('feb', now), ('tfa', now), ('wf-sender', now))
        self.rows = {group: [dict(key=group, revision='current', count=1)]
                     for group in bindings.GROUPS}
        self.document = dict(version=bindings.VERSION, imports=bindings._imports(self.imports),
                             galleries=self.rows)
        for group, rows in self.rows.items():
            np.savez(bindings._index_path(group), binding=sift.fingerprint(rows),
                     mean=np.zeros(128), axes=np.zeros((128, 128)), offsets=np.array([0, 1]),
                     codes=np.zeros((1, sift.BANDS), dtype='<u2'))

    def _publish(self):
        atomic_write(bindings.cache_path(), encoded(self.document).encode())

    def test_search_loads_cached_galleries_in_order_and_filters_before_loading(self):
        self._publish()
        self.addCleanup(reproduction_search._index.cache_clear)
        self.addCleanup(visual_search._extra.cache_clear)
        warnings = []
        with patch.object(visual_search, 'connections') as connections:
            cursor = connections['workbench'].cursor.return_value.__enter__.return_value
            cursor.fetchall.return_value = self.imports
            galleries = visual_search._galleries(set(), warnings)
            self.assertEqual([rows[0]['key'] for rows, _ in galleries], ['tfa', 'wf-sender', 'archive'])
            with patch.object(bindings, '_index_path', side_effect=OSError) as path:
                self.assertEqual(visual_search._galleries({'archive', 'tfa'}, warnings), [])
                self.assertEqual([call.args[0] for call in path.call_args_list], ['tfa', 'archive'])
        self.assertEqual(warnings, ['SIFT-Index fehlt oder ist veraltet · tfa',
                                    'SIFT-Index fehlt oder ist veraltet · weitere Sammlungen'])

    def test_valid_cache_preserves_gallery_order_and_checks_index(self):
        self._publish()
        with patch.object(sift, 'photo_gallery') as photos, \
                patch.object(sift, 'gallery') as crops, \
                patch.object(sift, 'archive_gallery') as archive:
            for group in bindings.GROUPS:
                imports = self.imports if group == 'archive' else self.imports[1:]
                rows, index = bindings.load_gallery(group, bindings._index_path(group), imports)
                self.assertEqual(rows, self.rows[group])
                np.testing.assert_array_equal(index[2], [0, 1])
        photos.assert_not_called()
        crops.assert_not_called()
        archive.assert_not_called()

    def test_stale_relevant_import_falls_back(self):
        self._publish()
        stale = list(self.imports)
        stale[-1] = ('wf-sender', stale[-1][1] + timedelta(seconds=1))
        with patch.object(sift, 'gallery', return_value=self.rows['wf-sender']) as crops:
            bindings.load_gallery('wf-sender', bindings._index_path('wf-sender'), stale[1:])
            crops.assert_called_once_with()
        # An unrelated import changes the archive key, while core callers retain theirs.
        stale = [('feb', stale[0][1] + timedelta(seconds=1)), *self.imports[1:]]
        with patch.object(sift, 'archive_gallery', return_value=self.rows['archive']) as archive:
            bindings.load_gallery('archive', bindings._index_path('archive'), stale)
            archive.assert_called_once_with()
        with patch.object(sift, 'photo_gallery') as photos:
            bindings.load_gallery('tfa', bindings._index_path('tfa'), stale[1:])
            photos.assert_not_called()

    def test_fingerprint_mismatch_uses_authoritative_rows(self):
        rows = [dict(self.rows['tfa'][0], revision='corrupt')]
        self.document['galleries'] = dict(self.rows, tfa=rows)
        self._publish()
        with patch.object(sift, 'photo_gallery', return_value=self.rows['tfa']) as photos:
            found, _ = bindings.load_gallery('tfa', bindings._index_path('tfa'), self.imports[1:])
            self.assertEqual(found, self.rows['tfa'])
            photos.assert_called_once_with()
        with patch.object(sift, 'photo_gallery', return_value=rows), self.assertRaisesRegex(ValueError, 'Stale SIFT index'):
            bindings.load_gallery('tfa', bindings._index_path('tfa'), self.imports[1:])

    def test_missing_corrupt_oversize_or_insecure_cache_falls_back_without_writes(self):
        path = bindings.cache_path()
        with patch.object(sift, 'archive_gallery', return_value=self.rows['archive']) as archive:
            args = ('archive', bindings._index_path('archive'), self.imports)
            bindings.load_gallery(*args)
            self.assertFalse(path.exists())
            atomic_write(path, b'{corrupt')
            bindings.load_gallery(*args)
            self.assertEqual(path.read_bytes(), b'{corrupt')
            self._publish()
            with patch.object(bindings, 'MAX_BYTES', 8):
                bindings.load_gallery(*args)
            path.chmod(0o644)
            bindings.load_gallery(*args)
            self.assertEqual(archive.call_count, 4)

    def test_build_uses_one_read_only_snapshot_and_checks_all_fingerprints(self):
        with patch.object(bindings, 'transaction') as tx, \
                patch.object(bindings, 'connections') as connections, \
                patch.object(sift, 'photo_gallery', return_value=self.rows['tfa']), \
                patch.object(sift, 'gallery', return_value=self.rows['wf-sender']), \
                patch.object(sift, 'archive_gallery', return_value=self.rows['archive']) as archive:
            cursor = MagicMock()
            connections['workbench'].cursor.return_value.__enter__.return_value = cursor
            cursor.fetchall.return_value = self.imports
            path, counts = bindings.build_cache()
            tx.atomic.assert_called_with(using='workbench')
            cursor.execute.assert_any_call('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
            self.assertEqual(counts, {group: 1 for group in bindings.GROUPS})
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            before = path.read_bytes()
            archive.return_value = [dict(key='changed', count=1)]
            with self.assertRaisesRegex(ValueError, 'Stale SIFT index: archive'):
                bindings.build_cache()
            self.assertEqual(path.read_bytes(), before)
