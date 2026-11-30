"""Plan builder: catalogue-bound pages, explicit exclusions, sharded flat plans."""
from contextlib import redirect_stdout
import csv
import io
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from archive_research import Root, Roots
from archive_research.cli import main
from archive_research.plan_builder import FORMAT, file_kind, write_plans
from archive_research.runner import load_plan
from archive_research.storage import write_json

HAVE_PDF_TOOLS = shutil.which('pdfinfo') is not None


class PlanBuilderTests(unittest.TestCase):
    def setUp(self):
        from PIL import Image
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.archive, self.work = base / 'archive', base / 'work'
        self.unit = self.archive / 'units/bibliothek'
        (self.unit / '00_MANIFESTS').mkdir(parents=True); self.work.mkdir()
        catalogue, manifest = [], []

        def add(key, name, sequence, role='preservation_master'):
            catalogue.append({'record_key': key, 'file_role': role, 'final_relative_path': name,
                              'sequence': sequence, 'master_representation_id': 'rep-' + name})
            manifest.append({'relative_path': name, 'sequence': sequence})
        Image.new('L', (40, 30), 200).save(self.unit / 'photo.dat', format='JPEG')  # suffix is not proof
        add('REC-IMG', 'photo.dat', '1')
        frames = [Image.new('L', (20, 10), v) for v in (0, 128, 255)]
        frames[0].save(self.unit / 'scan.tif', save_all=True, append_images=frames[1:])
        add('REC-TIFF', 'scan.tif', '1')
        if HAVE_PDF_TOOLS:
            pages = [Image.new('RGB', (100, 140), 'white') for _ in range(2)]
            pages[0].save(self.unit / 'book.pdf', save_all=True, append_images=pages[1:])
            add('REC-PDF', 'book.pdf', '1')
            shutil.copyfile(self.unit / 'book.pdf', self.unit / 'partial.pdf')
            add('REC-PARTIAL', 'partial.pdf', '1')
        else:
            shutil.copyfile(self.unit / 'photo.dat', self.unit / 'partial.dat')
            add('REC-PARTIAL', 'partial.dat', '1')
        (self.unit / 'unsupported.dat').write_bytes(b'unsupported synthetic member')
        add('REC-PARTIAL', 'unsupported.dat', '2')
        Image.new('L', (8, 8)).save(self.unit / 'orphan.png')
        add('REC-ORDER', 'orphan.png', '')  # unresolved order must be excluded, not guessed
        Image.new('L', (8, 8)).save(self.unit / 'surrogate.png')
        add('REC-SURR', 'surrogate.png', '1', role='preservation_surrogate')
        for path, rows in [(self.unit / 'CATALOG.csv', catalogue),
                           (self.unit / '00_MANIFESTS/master-files.csv', manifest)]:
            with path.open('w', newline='') as handle:
                writer = csv.DictWriter(handle, fieldnames=rows[0].keys())
                writer.writeheader(); writer.writerows(rows)
        self.roots = Roots({'archive': Root(self.archive, 'read'), 'artifacts': Root(self.work, 'work')})
        self.roots_file = base / 'roots.toml'
        self.roots_file.write_text(f'[roots.archive]\npath = "{self.archive}"\naccess = "read"\n'
                                   f'[roots.artifacts]\npath = "{self.work}"\naccess = "work"\n',
                                   encoding='utf-8')
        self.spec_file = base / 'spec.json'

    def spec(self, **extra):
        return {'format': FORMAT, 'metadata_adopted': False, 'root': 'archive', 'unit': 'units/bibliothek',
                'identity_namespace': 'existing-book-namespace', 'material': 'clean_print',
                'output_prefix': 'bib-pass1', **extra}

    def run_cli(self, spec):
        self.spec_file.write_text(json.dumps(spec), encoding='utf-8')
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            main(['plan', '--roots', str(self.roots_file), '--spec', str(self.spec_file), '--no-validate'])
        summary = json.loads(stdout.getvalue())
        manifest_path = self.work / (spec['output_prefix'] + '-manifest.json')
        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
        for key in ('records_considered', 'records_planned', 'pages', 'tasks', 'shards'):
            self.assertEqual(summary[key], manifest[key], key)
        self.assertEqual(summary['excluded'], len(manifest['excluded']))
        return manifest

    def test_signature_not_suffix(self):
        self.assertEqual(file_kind(self.unit / 'photo.dat'), 'image')
        self.assertEqual(file_kind(self.unit / 'scan.tif'), 'tiff')

    def test_photo_detector_uses_explicit_local_bundle(self):
        from archive_research.extractors.object_regions import REQUIRED_MODEL_FILES

        args = {'material': 'photo', 'record_keys': ['REC-IMG'], 'extractors': ['object-regions']}
        with self.assertRaisesRegex(ValueError, 'models.object-regions'):
            self.run_cli(self.spec(**args))
        bundle = {name: {'root': 'archive', 'path': name, 'size_bytes': 0, 'mtime_ns': 0,
                         'unit': 'models', 'object_id': 'detector', 'representation': name,
                         'sha256': 'a' * 64} for name in REQUIRED_MODEL_FILES}
        manifest = self.run_cli(self.spec(**args, models={'object-regions': bundle}))
        plan = load_plan(self.work / manifest['shards'][0]['name'])
        self.assertEqual(len(plan['tasks']), 1)
        self.assertEqual(plan['tasks'][0]['extractor'], 'object-regions')
        self.assertEqual(plan['tasks'][0]['settings']['model'], bundle)

    def test_multiscale_photo_plan_covers_edges_and_keeps_whole_view(self):
        model = {'root': 'archive', 'path': 'weights', 'size_bytes': 0, 'mtime_ns': 0,
                 'unit': 'models', 'object_id': 'clip', 'representation': 'weights', 'sha256': 'a' * 64}
        manifest = self.run_cli(self.spec(material='photo', record_keys=['REC-IMG'], extractors=['visual'],
                                          models={'visual': model}, visual_multiscale=True))
        tasks = load_plan(self.work / manifest['shards'][0]['name'])['tasks']
        self.assertEqual(len(tasks), 10)
        self.assertNotIn('region', tasks[0])
        self.assertTrue(all(task['settings']['view_geometry'] for task in tasks))
        self.assertEqual([(t['region']['x'], t['region']['y']) for t in tasks[1:]],
                         [(x, y) for y in (0, .25, .5) for x in (0, .25, .5)])
        self.assertTrue(all((t['region']['width'], t['region']['height']) == (.5, .5) for t in tasks[1:]))

    def test_dinov3_and_openclip_plan_the_same_tiles_with_separate_weights(self):
        model = {'root': 'archive', 'path': 'weights', 'size_bytes': 0, 'mtime_ns': 0,
                 'unit': 'models', 'object_id': 'clip', 'representation': 'weights', 'sha256': 'a' * 64}
        dino = {**model, 'object_id': 'dino', 'path': 'dino-weights', 'sha256': 'b' * 64}
        args = dict(material='photo', record_keys=['REC-IMG'], extractors=['visual', 'dinov3'],
                    visual_multiscale=True)
        with self.assertRaisesRegex(ValueError, 'models.dinov3'):
            self.run_cli(self.spec(**args, models={'visual': model}))
        manifest = self.run_cli(self.spec(**args, models={'visual': model, 'dinov3': dino}))
        tasks = load_plan(self.work / manifest['shards'][0]['name'])['tasks']
        clip_tasks = [t for t in tasks if t['extractor'] == 'visual']
        dino_tasks = [t for t in tasks if t['extractor'] == 'dinov3']
        self.assertEqual(len(dino_tasks), 10)
        self.assertEqual([t.get('region') for t in dino_tasks], [t.get('region') for t in clip_tasks])
        self.assertTrue(all(t['settings']['model'] == dino for t in dino_tasks))

    def test_tiny_visual_tiles_omit_duplicate_rounded_extents(self):
        from types import SimpleNamespace
        from archive_research.plan_builder import visual_tiles
        self.assertEqual(list(visual_tiles(SimpleNamespace(width=1, height=1, units='pixels'))), [])

    def test_visual_frame_maps_padded_rotated_odd_crop_to_source(self):
        from types import SimpleNamespace
        from PIL import Image, ImageOps
        from archive_research.contracts import Transform
        from archive_research.extractors.visual_features import view_geometry
        page = SimpleNamespace(width=113, height=149, units='pixels')
        frame = view_geometry(page, Transform(51, 77, (0, 1, 3, -1, 0, 131)), 224)
        with Image.new('RGB', (51, 77), 'white') as photo:
            rendered = ImageOps.pad(photo, (224, 224), color='black')
            self.assertEqual(frame['encoder_content_xyxy'], list(rendered.getbbox()))
        a, b, c, d, e, f = frame['encoder_to_source']
        left, top, right, bottom = frame['encoder_content_xyxy']
        for (x, y), (sx, sy) in [((left, top), (3, 131)), ((right, bottom), (80, 80))]:
            self.assertAlmostEqual(a*x + b*y + c, sx)
            self.assertAlmostEqual(d*x + e*y + f, sy)
        for value, expected in zip(frame['source_box_xyxy'], [3, 80, 80, 131]):
            self.assertAlmostEqual(value, expected)

    def test_pages_exclusions_and_shards(self):
        manifest = self.run_cli(self.spec(shard_size=2))
        reasons = {e['record_key']: e['reason'] for e in manifest['excluded']}
        self.assertEqual(set(reasons), {'REC-ORDER', 'REC-PARTIAL'})
        self.assertEqual(manifest['records_considered'], 5 + int(HAVE_PDF_TOOLS))
        self.assertEqual(manifest['records_planned'], 3 + int(HAVE_PDF_TOOLS))
        expected_pages = 1 + 3 + 1 + (2 if HAVE_PDF_TOOLS else 0)
        self.assertEqual(manifest['pages'], expected_pages)
        tasks = []
        for shard in manifest['shards']:
            plan = load_plan(self.work / shard['name'])
            self.assertLessEqual(len(plan['tasks']), 2)
            tasks.extend(plan['tasks'])
        self.assertEqual(len(tasks), manifest['tasks'])
        self.assertEqual(len({t['id'] for t in tasks}), len(tasks))
        tiff = [t for t in tasks if t['page']['kind'] == 'tiff']
        self.assertEqual(sorted(t['page']['index'] for t in tiff), [0, 1, 2])
        self.assertTrue(all(t['extractor'] == 'ocr' for t in tiff))  # no pdf-text on images
        self.assertTrue(all(t['ocr_profile'] == {'name': 'clean_print', 'version': 1} for t in tasks))
        self.assertEqual({t['page']['source']['object_id'] for t in tiff}, {'existing-book-namespace#REC-TIFF'})
        if HAVE_PDF_TOOLS:
            pdf = [t for t in tasks if t['page']['kind'] == 'pdf']
            self.assertEqual(len(pdf), 4)  # two pages x pdf-text + ocr
            self.assertTrue(all(t['page']['units'] == 'pdf-points' for t in pdf))

    def test_explicit_empty_selection_writes_zero_manifest(self):
        manifest = self.run_cli(self.spec(record_keys=[]))
        for key in ('records_considered', 'records_planned', 'pages', 'tasks'):
            self.assertEqual(manifest[key], 0, key)
        self.assertEqual(manifest['shards'], [])
        self.assertEqual(manifest['excluded'], [])
        self.assertEqual({p.name for p in self.work.glob('bib-pass1*.json')}, {'bib-pass1-manifest.json'})

    def test_duplicate_keys_refused_before_writing_output(self):
        with self.assertRaises(ValueError):
            self.run_cli(self.spec(record_keys=['REC-IMG', 'REC-IMG']))
        self.assertEqual(list(self.work.glob('*.json')), [])

    @unittest.skipUnless(HAVE_PDF_TOOLS, 'pdfinfo required for PDF page planning')
    def test_pdf_only_coverage_counts_only_tasks_in_emitted_shards(self):
        manifest = self.run_cli(self.spec(record_keys=['REC-PDF', 'REC-IMG', 'REC-PARTIAL'],
                                          extractors=['pdf-text'], shard_size=1))
        self.assertEqual(manifest['records_considered'], 3)
        self.assertEqual(manifest['records_planned'], 1)
        self.assertEqual(manifest['pages'], 2)
        self.assertEqual(manifest['tasks'], 2)
        self.assertEqual({e['record_key'] for e in manifest['excluded']}, {'REC-IMG', 'REC-PARTIAL'})
        self.assertTrue(all(e['reason'] for e in manifest['excluded']))
        tasks = [task for shard in manifest['shards'] for task in load_plan(self.work / shard['name'])['tasks']]
        self.assertEqual({t['page']['source']['object_id'] for t in tasks}, {'existing-book-namespace#REC-PDF'})
        self.assertEqual([t['page']['index'] for t in tasks], [1, 2])
        self.assertEqual({t['extractor'] for t in tasks}, {'pdf-text'})

    def test_all_excluded_persists_reasons_without_shards(self):
        manifest = self.run_cli(self.spec(record_keys=['REC-ORDER', 'REC-MISSING']))
        self.assertEqual(manifest['records_considered'], 2)
        for key in ('records_planned', 'pages', 'tasks'):
            self.assertEqual(manifest[key], 0, key)
        self.assertEqual(manifest['shards'], [])
        self.assertEqual({e['record_key'] for e in manifest['excluded']}, {'REC-ORDER', 'REC-MISSING'})
        self.assertTrue(all(e['reason'] for e in manifest['excluded']))
        self.assertEqual({p.name for p in self.work.glob('bib-pass1*.json')}, {'bib-pass1-manifest.json'})

    def interrupt_second_shard(self):
        spec = self.spec(record_keys=['REC-IMG', 'REC-SURR'], shard_size=1)
        first = self.work / 'bib-pass1-0001.json'

        def fail_on_second(root, name, value):
            if name == 'bib-pass1-0002.json':
                raise OSError('synthetic write failure')
            return write_json(root, name, value)

        with patch('archive_research.plan_builder.write_json', side_effect=fail_on_second):
            with self.assertRaisesRegex(OSError, 'synthetic write failure'):
                write_plans(self.roots, spec, validate=False)
        self.assertEqual(list(self.work.glob('bib-pass1*.json')), [first])
        load_plan(first)
        return spec, first

    def test_retry_reuses_identical_written_shard(self):
        spec, first = self.interrupt_second_shard()
        before = first.read_bytes(), first.stat()
        with patch('archive_research.plan_builder.write_json', wraps=write_json) as writer:
            manifest = write_plans(self.roots, spec, validate=False)
        self.assertNotIn(first.name, [call.args[1] for call in writer.call_args_list])
        self.assertEqual(first.read_bytes(), before[0])
        self.assertEqual(first.stat().st_ino, before[1].st_ino)
        tasks = [task for shard in manifest['shards'] for task in load_plan(self.work / shard['name'])['tasks']]
        self.assertEqual([t['page']['source']['object_id'] for t in tasks],
                         ['existing-book-namespace#REC-IMG', 'existing-book-namespace#REC-SURR'])
        self.assertTrue((self.work / 'bib-pass1-manifest.json').is_file())

    def test_retry_refuses_differing_existing_shard(self):
        spec, first = self.interrupt_second_shard()
        changed = load_plan(first)
        changed['tasks'][0]['id'] += '-different'
        write_json(self.work, first.name, changed)
        before = first.read_bytes()
        with self.assertRaises(ValueError):
            write_plans(self.roots, spec, validate=False)
        self.assertEqual(list(self.work.glob('bib-pass1*.json')), [first])
        self.assertEqual(first.read_bytes(), before)

    def test_retry_refuses_stale_extra_shard_before_writing(self):
        spec, first = self.interrupt_second_shard()
        stale = self.work / 'bib-pass1-0003.json'
        shutil.copyfile(first, stale)
        before = {p.name: p.read_bytes() for p in (first, stale)}
        with self.assertRaises(ValueError):
            write_plans(self.roots, spec, validate=False)
        self.assertEqual({p.name: p.read_bytes() for p in self.work.glob('bib-pass1*.json')}, before)

    def test_retry_checks_later_shards_before_filling_gaps(self):
        spec = self.spec(record_keys=['REC-IMG', 'REC-SURR'], shard_size=1)
        later = self.work / 'bib-pass1-0002.json'
        later.write_bytes(b'different plan')
        with self.assertRaises(ValueError):
            write_plans(self.roots, spec, validate=False)
        self.assertEqual(list(self.work.glob('bib-pass1*.json')), [later])
        self.assertEqual(later.read_bytes(), b'different plan')

    def test_retry_checks_native_spelling_of_unexpected_shard(self):
        stale = self.work / 'BIB-PASS1-0003.JSON'
        stale.write_bytes(b'previous partial plan')
        canonical = self.work / 'bib-pass1-0003.json'
        native_lstat = Path.lstat

        def case_insensitive_lookup(path):
            return native_lstat(stale if path == canonical else path)

        # Directory enumeration preserves spelling on a case-insensitive volume.
        with patch.object(Path, 'lstat', case_insensitive_lookup):
            with self.assertRaises(ValueError):
                write_plans(self.roots, self.spec(record_keys=[]), validate=False)
        self.assertFalse((self.work / 'bib-pass1-manifest.json').exists())
        self.assertEqual(stale.read_bytes(), b'previous partial plan')

    def test_existing_output_refused(self):
        write_plans(self.roots, self.spec(), validate=False)
        before = {p.name: p.read_bytes() for p in self.work.glob('bib-pass1*.json')}
        with self.assertRaises(ValueError):
            write_plans(self.roots, self.spec(), validate=False)
        self.assertEqual({p.name: p.read_bytes() for p in self.work.glob('bib-pass1*.json')}, before)

    def test_missing_model_skips_extractor_and_visual_requires_model(self):
        manifest = write_plans(self.roots, self.spec(material='historical_newspaper'), validate=False)
        self.assertEqual(manifest['extractors_skipped_without_model'], ['document-layout'])
        with self.assertRaisesRegex(ValueError, 'models.visual'):
            write_plans(self.roots, self.spec(material='photo', output_prefix='p'), validate=False)

    def test_spec_fields_checked(self):
        with self.assertRaisesRegex(ValueError, 'Unknown or missing'):
            write_plans(self.roots, self.spec(surprise=True), validate=False)
        with self.assertRaisesRegex(ValueError, 'distinct subset'):
            write_plans(self.roots, self.spec(extractors=['visual']), validate=False)

    def test_page_bound_excludes_large_member(self):
        manifest = write_plans(self.roots, self.spec(max_pages_per_member=2), validate=False)
        self.assertIn('REC-TIFF', {e['record_key'] for e in manifest['excluded']})


if __name__ == '__main__':
    unittest.main()
