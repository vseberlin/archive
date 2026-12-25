"""Protect the deployed package from test and experimental dependencies."""
import ast
from pathlib import Path
import unittest

import archive_research


class PackageBoundaryTests(unittest.TestCase):
    def test_package_has_no_development_modules_or_imports(self):
        package = Path(archive_research.__file__).parent
        for path in package.rglob('*'):
            if not path.is_file():
                continue
            self.assertNotIn(path.name, {'tests.py', 'legacy_studies_4803990.json', 'baseline_checks.py',
                                         'roof_trace.html', 'roof_trace.py', 'newspaper_evaluation.py',
                                         'geomatching.py', 'reference_diagnostics.py'})
            if path.suffix != '.py':
                continue
            self.assertFalse(path.name.startswith('test_'), str(path))
            for node in ast.walk(ast.parse(path.read_bytes())):
                if isinstance(node, ast.ImportFrom):
                    modules = [node.module or '']
                elif isinstance(node, ast.Import):
                    modules = [alias.name for alias in node.names]
                else:
                    continue
                for module in modules:
                    self.assertNotIn(module.split('.')[0], {'tests', 'benchmarks', 'experiments'}, str(path))
