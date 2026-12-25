"""Study configuration checks with disposable case data and no live evidence."""
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.conf import settings
from django.test import SimpleTestCase, override_settings
from django.urls import reverse

from archive_research.web.history import study_findings as study
from archive_research.web.ui import workbench


class StudyConfigTests(SimpleTestCase):
    def setUp(self):
        self.case = dict(label='Synthetic study', photos=[dict(key='tfa:catalogue.objects:fixture')])
        self.payload = json.dumps(self.case).encode()
        self.config = dict(entity='equipment:fixture', label='Testfall', slug='fixture',
                           case='demo/case.json', photo_key_sha256=sha256(self.case['photos'][0]['key'].encode()).hexdigest(),
                           plan_sha256=sha256(self.payload).hexdigest())

    def test_validate_alternate_study_and_compatibility(self):
        self.assertEqual(study.load_config(self.config), self.config)
        self.assertEqual(study.ENTITY, study.STUDY['entity'])
        self.assertEqual(study.PLAN, study.STUDY['plan_sha256'])
        self.assertEqual(reverse('study'), f"/recherche/{study.STUDY['slug']}/")
        with patch.object(study, 'STUDY', self.config):
            routes = workbench.workbench_routes(None)
            route, = (route for route in routes if route.name == 'study')
            self.assertEqual(str(route.pattern), 'recherche/fixture/')
            with override_settings(PROJECT={'mode': 'local_review'}), \
                    patch.object(settings, 'DATABASES', {'default': {}, 'workbench': {}}):
                self.assertEqual(workbench.shell_context(None)['active_study'], self.config)
            with override_settings(PROJECT={'mode': 'synthetic'}):
                self.assertEqual(workbench.shell_context(None)['active_study'], {})

    def test_study_does_not_shadow_an_existing_route(self):
        with patch.object(study, 'STUDY', dict(self.config,slug='bild')), self.assertRaises(ValueError):
            workbench.workbench_routes(None)

    def test_reject_invalid_configuration(self):
        invalid = {'case': ('/tmp/case.json', '../case.json', 'demo/../case.json',
                            './case.json', 'demo//case.json', 'demo\\case.json', 'case.txt'),
                   'entity': ('', 'fixture', 'equipment:a/b'),
                   'slug': ('../fixture', 'fixture/sub', 'fixture?2'),
                   'label': ('', 'fixture\nother'),
                   'photo_key_sha256': ('fixture', 'G' * 64, 123),
                   'plan_sha256': ('abc', 'G' * 64, 123)}
        for field, values in invalid.items():
            for value in values:
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    study.load_config({**self.config, field: value})
        with self.assertRaises(ValueError):
            study.load_config({**self.config, 'unexpected': True})
        with self.assertRaises(ValueError):
            study.load_config({k: v for k, v in self.config.items() if k != 'label'})

    def test_pinned_case_and_symlink_escape(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            case = root / 'iss-archive-work' / self.config['case']
            case.parent.mkdir(parents=True)
            case.write_bytes(self.payload)
            with override_settings(MACHINE={'source_roots': {'archive': str(root / 'iss-archive')}}), \
                    patch.object(study, 'STUDY', study.load_config(self.config)), \
                    patch.object(study, 'PLAN', self.config['plan_sha256']):
                self.assertEqual(study.plan(), self.case)
                with patch.dict(study.STUDY, photo_key_sha256='0' * 64):
                    with self.assertRaisesRegex(ValueError, 'Changed study photograph'):
                        study.plan()
                case.write_bytes(b'{}')
                with self.assertRaisesRegex(ValueError, 'Changed study'):
                    study.plan()
                outside = root / 'outside.json'
                outside.write_bytes(self.payload)
                case.unlink()
                case.symlink_to(outside)
                with self.assertRaisesRegex(ValueError, 'Redirected study'):
                    study.plan()
