from contextlib import redirect_stderr
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

from archive_research.web.research.roof_trace_profile import main, roof_profile, validate_profile_lines


class RoofProfile(unittest.TestCase):
    def test_steps_and_detached_single_column(self):
        mask = np.zeros((10, 12), dtype=np.uint8)
        mask[4:, 1:3] = 255
        mask[2:, 3:5] = 255
        mask[1, 8] = 255
        lines = roof_profile(mask, (24, 20))
        self.assertEqual(lines, [[[2.5, 8.5], [5.5, 8.5], [5.5, 4.5], [8.5, 4.5]],
                                 [[15.5, 2.5], [17.5, 2.5]]])

    def test_vertical_disconnect_yields_distinct_paths(self):
        mask = np.zeros((10, 6), dtype=np.uint8)
        mask[1:3, 1:3] = 255
        mask[6:, 3:5] = 255
        lines = roof_profile(mask, (6, 10))
        self.assertEqual(lines, [[[1, 1], [2, 1]], [[3, 6], [4, 6]]])


class RoofProfileCLI(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.mask = self.root / 'mask.png'
        self.output = self.root / 'profile.json'

    def run_cli(self, size, output):
        with patch('sys.argv', ['roof_trace_profile', str(self.mask), *map(str, size), str(output)]):
            main()

    def assert_cli_error(self, size, output, message):
        stderr = StringIO()
        with redirect_stderr(stderr), self.assertRaises(SystemExit) as failure:
            self.run_cli(size, output)
        self.assertEqual(failure.exception.code, 2)
        self.assertIn(message, stderr.getvalue())

    def test_writes_valid_json_and_preserves_both_existing_files(self):
        Image.fromarray(np.full((2, 2), 255, dtype=np.uint8)).save(self.mask)
        source_bytes = self.mask.read_bytes()
        self.run_cli((4, 4), self.output)
        frozen_bytes = self.output.read_bytes()
        lines = json.loads(frozen_bytes)['profiles'][0]['roof']
        self.assertEqual(lines, [[[0.5, 0.5], [2.5, 0.5]]])
        validate_profile_lines(lines, (4, 4))

        for path, original in ((self.mask, source_bytes), (self.output, frozen_bytes)):
            with self.subTest(path=path):
                self.assert_cli_error((4, 4), path, 'File exists')
                self.assertEqual(path.read_bytes(), original)

    def test_rejects_too_many_runs_before_creating_output(self):
        mask = np.zeros((2, 257), dtype=np.uint8)
        mask[1, ::2] = 255
        Image.fromarray(mask).save(self.mask)
        self.assert_cli_error((257, 2), self.output, 'Invalid frozen polylines')
        self.assertFalse(self.output.exists())

    def test_rejects_too_many_total_vertices_before_creating_output(self):
        mask = np.zeros((2, 2201), dtype=np.uint8)
        mask[1, :] = 255
        mask[1, 1100] = 0
        mask[0, 1::2] = 255
        Image.fromarray(mask).save(self.mask)
        self.assert_cli_error((2201, 2), self.output, 'Frozen profile has too many points')
        self.assertFalse(self.output.exists())

    def test_rejects_geometry_outside_source_before_creating_output(self):
        Image.fromarray(np.full((2, 4), 255, dtype=np.uint8)).save(self.mask)
        self.assert_cli_error((2, 2), self.output, 'Each point must be inside the source image')
        self.assertFalse(self.output.exists())
