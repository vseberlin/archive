"""Grounding DINO view, coordinate and asset contracts on synthetic inputs."""
from dataclasses import asdict
import hashlib
import json
import mmap
from pathlib import Path
import socket
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from archive_research.contracts import Page, Source, Transform
from archive_research.extractors import object_regions
from archive_research.geometry import inverse_rotation
from archive_research.sources import Root, Roots


class FakeSafetensorError(Exception):
    pass


class ObjectRegionsTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.scratch = self.directory / 'scratch'
        self.scratch.mkdir()
        self.roots = Roots({'fixtures': Root(self.directory, 'read')})
        self.model = {}
        for name in sorted(object_regions.REQUIRED_MODEL_FILES | {'added_tokens.json'}):
            path = self.directory / ('fixture-' + name)
            path.write_text('fixture ' + name)
            self.model[name] = asdict(self.bind(path))

    def bind(self, path):
        info = path.stat()
        return Source('synthetic', 'synthetic#image', 'fixture', 'fixtures', path.name,
                      info.st_size, info.st_mtime_ns, hashlib.sha256(path.read_bytes()).hexdigest())

    def image(self, width, height):
        path = self.directory / 'photograph.png'
        with Image.new('L', (width, height)) as image:
            image.save(path)
        return path, Page(self.bind(path), 1, 'image', 0, width, height)

    def recipe(self, **settings):
        with patch('archive_research.extractors.object_regions.importlib.metadata.version', return_value='test'), \
                patch('archive_research.runner.tool_version', return_value='test'):
            return object_regions.recipe_for({'settings': {'model': self.model, **settings}})

    def test_verifies_all_aliased_assets_and_rejects_unbound_files(self):
        recipe = self.recipe()
        object_regions.validate_inputs(self.roots, None, {}, recipe)
        with self.assertRaisesRegex(ValueError, 'Bind the local Grounding DINO'):
            object_regions.validate_model({**self.model, 'modeling_custom.py': self.model['tokenizer.json']})
        with self.assertRaisesRegex(ValueError, 'Fingerprint every'):
            object_regions.validate_model({**self.model, 'tokenizer.json': {**self.model['tokenizer.json'], 'sha256': ''}})
        wrong_hash = {**self.model, 'tokenizer.json': {**self.model['tokenizer.json'], 'sha256': '1' * 64}}
        with self.assertRaisesRegex(ValueError, 'differs from stored hash'):
            object_regions.validate_inputs(self.roots, None, {}, self.recipe(model=wrong_hash))

    def test_runner_retries_timeout_and_reuses_finished_or_capped_empty_results(self):
        from archive_research.runner import extract_one

        _, page = self.image(600, 400)
        work = Path(self.enterContext(TemporaryDirectory()))
        roots = Roots({'fixtures': Root(self.directory, 'read'), 'out': Root(work, 'work')})
        task = {'id': 'detector', 'extractor': 'object-regions', 'page': asdict(page)}

        def outcome(reason):
            coverage = {'scan_complete': reason is None, 'stopped': reason}
            feature = {'kind': 'object-regions', 'regions': [], 'views': [], 'coverage': coverage}
            return json.dumps(feature).encode(), feature

        for stop_reason, expected_state in [(None, 'complete'), ('budget', 'partial')]:
            recipe = self.recipe(max_tiles=1 if stop_reason else 4)
            with patch('archive_research.runner.recipe_for', return_value=recipe), \
                    patch.object(object_regions, 'extract', side_effect=[
                        outcome('timeout'), outcome(stop_reason)]) as detect:
                first = extract_one(roots, 'out', task)
                second = extract_one(roots, 'out', task)
                third = extract_one(roots, 'out', task)
            self.assertEqual((first['state'], second['state'], third['state']),
                             ('partial', expected_state, expected_state))
            self.assertEqual([r['reused'] for r in (first, second, third)], [False, False, True])
            self.assertEqual(second['result_sha256'], third['result_sha256'])
            self.assertEqual(detect.call_count, 2)

    def test_recipe_records_prompts_model_and_resize_bound(self):
        path, page = self.image(200, 100)
        recipe = self.recipe(short_edge=480, long_edge=800)
        self.assertEqual(recipe.version, '2')
        settings = recipe.record()['parameters']['settings']
        self.assertEqual(tuple(settings['prompts']), object_regions.DEFAULT_PROMPTS)
        self.assertEqual((settings['short_edge'], settings['long_edge']), (480, 800))
        self.assertNotEqual(recipe.cache_key(page), self.recipe(prompts=['gauge']).cache_key(page))
        with self.assertRaisesRegex(ValueError, 'distinct short phrases'):
            self.recipe(prompts=['machine', 'Machine'])
        with self.assertRaisesRegex(ValueError, 'both processor resize edges'):
            self.recipe(short_edge=480)
        with self.assertRaisesRegex(ValueError, 'object detection tile'):
            self.recipe(tile='320')

    def test_overlapping_tiles_preserve_each_view_and_nested_labels(self):
        path, page = self.image(600, 200)
        transform = inverse_rotation(600, 200, 600, 200, 0)
        settings = self.recipe(tile=320, overlap=80).record()['parameters']['settings']
        outputs = iter([
            [([275, 30, 325, 120], .8, 'machine'), ([297, 62, 304, 69], .7, 'nameplate')],
            [([275, 30, 325, 120], .75, 'machine')],
            [([35, 30, 85, 120], .9, 'machine'), ([35, 30, 85, 120], .89, 'machine')],
            [],
        ])
        seen = []

        def detector(image, _):
            seen.append((image.mode, image.size))
            return next(outputs), [480, 320]

        with Image.open(path) as image:
            views, regions, coverage = object_regions.scan(image, page, transform, settings, detector)
        self.assertEqual(seen, [('RGB', (600, 200)), *(('RGB', (320, 200)),) * 3])
        self.assertEqual([v['prepared_box'][0] for v in views], [0, 0, 240, 280])
        self.assertEqual(views[-1]['prepared_box'][0] + views[-1]['prepared_box'][2], 600)
        self.assertEqual(views[0]['detections'][0]['duplicate_of'], 'tile-0-1:0')
        self.assertEqual(views[1]['detections'][0]['duplicate_of'], 'tile-0-1:0')
        self.assertTrue(views[1]['detections'][0]['clipped_to_view'])
        self.assertEqual([r['prompt'] for r in regions], ['machine', 'machine', 'nameplate'])
        self.assertEqual(coverage, {'views_processed': 4, 'views_requested': 4, 'tiles_processed': 3,
                                    'tiles_requested': 3, 'scan_complete': True, 'stopped': None})

    def test_crop_rotation_and_budget_map_to_original_source(self):
        _, page = self.image(1000, 800)
        transform = Transform(480, 400, (0, 1, 100, -1, 0, 700))
        settings = self.recipe(tile=320, overlap=80, max_tiles=1).record()['parameters']['settings']

        def detector(image, _):
            return [([10, 20, 40, 60], .9, 'control panel'), ([0, 0, 2, 2], .2, 'gauge')], [320, 320]

        with Image.new('L', (480, 400)) as image:
            views, regions, coverage = object_regions.scan(image, page, transform, settings, detector)
        self.assertEqual((coverage['views_processed'], coverage['views_requested']), (2, 5))
        self.assertEqual(coverage['stopped'], 'budget')
        self.assertFalse(coverage['scan_complete'])
        self.assertEqual(len(regions), 1)
        self.assertEqual(len(views[0]['detections']), 1)
        for name, value in [('x', .12), ('y', .825), ('width', .04), ('height', .0375)]:
            self.assertAlmostEqual(regions[0]['region'][name], value)

    def test_timeout_retains_overview_and_does_not_look_like_a_budget_stop(self):
        path, page = self.image(600, 450)
        transform = inverse_rotation(600, 450, 600, 450, 0)
        settings = self.recipe(tile=320, overlap=80, max_tiles=1, timeout=1).record()['parameters']['settings']
        with Image.open(path) as image, patch('archive_research.extractors.object_regions.time.monotonic',
                                              side_effect=[0, 0, 2]):
            views, regions, coverage = object_regions.scan(image, page, transform, settings,
                                                           lambda image, settings: ([], [320, 240]))
        self.assertEqual([view['kind'] for view in views], ['whole'])
        self.assertEqual(regions, [])
        self.assertEqual(coverage['stopped'], 'timeout')
        self.assertFalse(coverage['scan_complete'])

    def test_extraction_is_offline_and_reuses_worker_model_for_different_prompts(self):
        path, page = self.image(600, 400)
        transform = inverse_rotation(600, 400, 600, 400, 0)
        recipes = [self.recipe(views='whole', prompts=[prompt]) for prompt in ['gauge', 'sign']]

        def detector(image, settings):
            with self.assertRaisesRegex(OSError, 'Network is disabled'):
                socket.create_connection(('127.0.0.1', 9))
            return [], [480, 320]

        with patch('archive_research.extractors.object_regions.Encoder') as encoder:
            encoder.return_value.detect.side_effect = detector
            encoder.return_value.resize_for.return_value = {'shortest_edge': 800, 'longest_edge': 1333}
            encoder.return_value.unused_checkpoint_keys = []
            cache = {}
            for recipe in recipes:
                raw, feature = object_regions.extract(path, page, transform, self.roots, recipe,
                                                      scratch=self.scratch, encoders=cache)
                self.assertEqual(json.loads(raw), feature)
                self.assertEqual(feature['prompts'], recipe.record()['parameters']['settings']['prompts'])
                self.assertEqual(feature['regions'], [])
                self.assertEqual(feature['processor_resize'], {'short_edge': 800, 'long_edge': 1333})
                self.assertEqual(feature['views'][0]['model_input_size'], [480, 320])
                self.assertTrue(feature['coverage']['scan_complete'])
                self.assertEqual(feature['coverage']['views_requested'], 1)
            encoder.assert_called_once()
            self.assertEqual(encoder.call_args.args[2], self.scratch)

    def test_model_aliases_live_under_caller_scratch_and_are_cleaned(self):
        sources = object_regions.validate_model(self.model)
        files = {name: (self.roots.source(source), source) for name, source in sources.items()}

        def check_staged(directory, **kwargs):
            self.assertEqual(directory.parent, self.scratch)
            self.assertEqual({path.name for path in directory.iterdir()}, set(files))
            self.assertTrue(kwargs['local_files_only'])
            for name, (path, _) in files.items():
                self.assertEqual((directory / name).read_bytes(), path.read_bytes())
            return Mock()

        def load_model(directory, **kwargs):
            self.assertTrue(kwargs['output_loading_info'])
            return check_staged(directory, **kwargs), {'unexpected_keys': ['spare']}

        torch = Mock()
        processor = Mock(side_effect=check_staged)
        model = Mock(side_effect=load_model)
        transformers = SimpleNamespace(AutoProcessor=SimpleNamespace(from_pretrained=processor),
                                       GroundingDinoForObjectDetection=SimpleNamespace(from_pretrained=model))
        safetensors = SimpleNamespace(SafetensorError=FakeSafetensorError)
        with patch.dict(sys.modules, {'torch': torch, 'transformers': transformers, 'safetensors': safetensors}):
            encoder = object_regions.Encoder(files, 2, self.scratch)
            self.assertEqual(encoder.unused_checkpoint_keys, ['spare'])
            self.assertEqual(list(self.scratch.iterdir()), [])
            model.side_effect = RuntimeError('synthetic weight load failure')
            with self.assertRaisesRegex(RuntimeError, 'synthetic weight load failure'):
                object_regions.Encoder(files, 2, self.scratch)
            self.assertEqual(list(self.scratch.iterdir()), [])
            model.side_effect = FakeSafetensorError('invalid header')
            with self.assertRaisesRegex(ValueError, 'Grounding DINO checkpoint could not be read: invalid header'):
                object_regions.Encoder(files, 2, self.scratch)
            self.assertEqual(list(self.scratch.iterdir()), [])
        processor.assert_called()
        self.assertEqual(model.call_count, 3)

    def test_rejects_incomplete_checkpoint_before_inference(self):
        path, page = self.image(320, 320)
        transform = inverse_rotation(320, 320, 320, 320, 0)
        recipe = self.recipe(views='whole')
        torch = Mock()
        model = Mock()
        load_model = Mock()
        transformers = SimpleNamespace(AutoProcessor=Mock(),
                                       GroundingDinoForObjectDetection=SimpleNamespace(from_pretrained=load_model))
        modules = {'torch': torch, 'transformers': transformers,
                   'safetensors': SimpleNamespace(SafetensorError=FakeSafetensorError)}
        for field, details in [('missing_keys', ['encoder.layer.weight']),
                               ('mismatched_keys', [('encoder.layer.weight', (1,), (2,))]),
                               ('error_msgs', ['could not load weight'])]:
            with self.subTest(field=field), patch.dict(sys.modules, modules):
                load_model.return_value = model, {field: details}
                with self.assertRaisesRegex(ValueError, 'Grounding DINO checkpoint ' + field):
                    object_regions.extract(path, page, transform, self.roots, recipe, scratch=self.scratch)
                self.assertEqual(list(self.scratch.iterdir()), [])
        model.to.assert_not_called()

    def test_weights_alias_uses_pinned_bytes_after_source_path_replacement(self):
        sources = object_regions.validate_model(self.model)
        files = {name: (self.roots.source(source), source) for name, source in sources.items()}
        original, _ = files['model.safetensors']
        bound_bytes = original.read_bytes()
        replacement = self.directory / 'replacement.safetensors'
        replacement.write_bytes(b'different checkpoint')
        mapped = []

        def load_model(directory, **kwargs):
            alias = directory / 'model.safetensors'
            self.assertEqual(alias.readlink().parent, Path('/proc/self/fd'))
            self.assertTrue(alias.samefile(original))
            replacement.replace(original)
            self.assertFalse(alias.samefile(original))
            self.assertEqual(alias.read_bytes(), bound_bytes)
            with alias.open('rb') as handle:
                mapping = mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ)
            self.addCleanup(mapping.close)
            mapped.append(mapping)
            return Mock(), {}

        transformers = SimpleNamespace(
            AutoProcessor=Mock(),
            GroundingDinoForObjectDetection=SimpleNamespace(from_pretrained=load_model),
        )
        modules = {'torch': Mock(), 'transformers': transformers,
                   'safetensors': SimpleNamespace(SafetensorError=FakeSafetensorError)}
        with patch.dict(sys.modules, modules):
            object_regions.Encoder(files, 2, self.scratch)
        self.assertEqual(list(self.scratch.iterdir()), [])
        self.assertEqual(mapped[0][:], bound_bytes)
        self.assertEqual(original.read_bytes(), b'different checkpoint')

    def test_runtime_errors_are_runner_errors_and_discard_cached_model(self):
        path, page = self.image(600, 400)
        transform = inverse_rotation(600, 400, 600, 400, 0)
        recipe = self.recipe(views='whole')
        cache = {}
        with patch('archive_research.extractors.object_regions.Encoder', side_effect=RuntimeError('weights')):
            with self.assertRaisesRegex(ValueError, 'Grounding DINO model loading failed: weights'):
                object_regions.extract(path, page, transform, self.roots, recipe, scratch=self.scratch, encoders=cache)
            self.assertEqual(cache, {})
        with patch('archive_research.extractors.object_regions.Encoder') as encoder:
            encoder.return_value.detect.side_effect = RuntimeError('tensor')
            with self.assertRaisesRegex(ValueError, 'Grounding DINO inference failed: tensor'):
                object_regions.extract(path, page, transform, self.roots, recipe, scratch=self.scratch, encoders=cache)
            self.assertEqual(cache, {})


if __name__ == '__main__':
    unittest.main()
