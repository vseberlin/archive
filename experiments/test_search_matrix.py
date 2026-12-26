"""Source-only checks for the pinned offline experiment. Requires Git and GNU patch."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from . import search_matrix


class SearchMatrixTest(unittest.TestCase):
    def test_builds_match_measured_sources_and_tests(self):
        with TemporaryDirectory() as tmp:
            for build in 'ABVCDEFT':
                with self.subTest(build=build):
                    tree = Path(tmp) / build
                    search_matrix.prepare(build, tree)
                    self.assertTrue((tree / 'tests/test_workbench_postgres.py').is_file())
                    self.assertEqual((tree / 'tests/workbench/test_graph_proofs.py').exists(), build == 'T')

    def test_existing_directory_is_untouched(self):
        with TemporaryDirectory() as tmp:
            with self.assertRaises(FileExistsError):
                search_matrix.prepare('D', Path(tmp))
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_refuses_checkout(self):
        with self.assertRaises(ValueError):
            search_matrix.prepare('B', search_matrix.ROOT / 'src')
