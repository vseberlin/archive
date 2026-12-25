from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase
from archive_research.web.research import handwriting_reading as reading
from .test_case_caption import install_bindings


UNIT = 'test-notebooks'
CASE = 'test-notebook-case'
PAGE = 'synthetic-notebook-page'
SOURCE = 'units/test-notebooks/masters/example.tif'
STEM = f'{UNIT}/outputs/{PAGE}'
ITEM = 'notebook-example'
MEMBER = 2
LIMIT_PREFIX = 'Earlier test draft unavailable. '


class HandwritingReadingTests(SimpleTestCase):
    def setUp(self):
        config = patch.object(reading, 'settings', SimpleNamespace(DATABASES={}))
        config.start()
        self.addCleanup(config.stop)
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        stem = self.root / STEM
        stem.parent.mkdir(parents=True)
        self.source = {'path': SOURCE, 'root': 'archive', 'size_bytes': 123, 'mtime_ns': 456}
        self.prepared = {'source': self.source, 'member': MEMBER, 'index': 0, 'kind': 'tiff',
                         'transport': {'request_sha256': 'request', 'model': 'model'}}
        self.response = {'request_sha256': 'request', 'model': 'model', 'assessment': {
            'page_id': PAGE, 'lines': [{'line_number': n, 'text': f'line {n}',
                                       'uncertainty': 'word unclear' if n == 3 else ''}
                                      for n in range(1, 7)]}}
        self.binding = {
            'case': CASE, 'superseded_limit_prefix': LIMIT_PREFIX,
            'unit': UNIT, 'page': PAGE, 'path': SOURCE, 'stem': STEM, 'item': ITEM,
            'member': MEMBER, 'page_sequence': 1, 'index': 0, 'line_count': 6,
            'selections': {
                'example-detail': {'box': [.4, .1, .5, .6], 'cropped': True, 'start': 2, 'end': 5},
                'example-full-page': {'box': [0, 0, 1, 1], 'cropped': False, 'start': 1, 'end': 6},
            },
        }
        for suffix, obj in [('prepared', self.prepared), ('response', self.response)]:
            data = json.dumps(obj).encode()
            Path(f'{stem}-{suffix}.json').write_bytes(data)
            self.binding[f'{suffix}_sha256'] = sha256(data).hexdigest()
        self.bindings_file = install_bindings(self, handwriting=self.binding)

    def view(self, key):
        selection = self.binding['selections'][key]
        return dict(key=key, source=self.source.copy(), available=True, region_xywh=selection['box'],
                    preview_crop=selection['cropped'], rotation=0, item_key=ITEM, page_sequence=1)

    def test_only_the_cited_lines_and_uncertainty_follow_the_crop(self):
        crop, spread = self.view('example-detail'), self.view('example-full-page')
        photo = {**crop, 'key': 'example-unrelated'}
        self.assertEqual(reading.add_handwriting(CASE, [crop, spread, photo], self.root), LIMIT_PREFIX)
        for view, first, last in [(crop, 2, 5), (spread, 1, 6)]:
            result = view['handwriting_reading']
            self.assertEqual(result['text'].splitlines(), [f'line {i}' for i in range(first, last+1)])
            self.assertEqual([x['line_number'] for x in result['uncertain']], [3])
            self.assertEqual(result['source_name'], 'example.tif')
        self.assertNotIn('handwriting_reading', photo)

    def test_changed_source_region_and_sidecar_do_not_show_transcript(self):
        for changes in ({'source': {**self.source, 'size_bytes': 12}}, {'region_xywh': [0, 0, 1, 1]},
                        {'available': False}, {'page_sequence': 2}):
            view = {**self.view('example-detail'), **changes}
            self.assertIsNone(reading.add_handwriting(CASE, [view], self.root))
            self.assertNotIn('handwriting_reading', view)
        Path(str(self.root / STEM) + '-response.json').write_text('{}')
        view = self.view('example-detail')
        self.assertIsNone(reading.add_handwriting(CASE, [view], self.root))
        self.assertTrue(view['expects_handwriting'])
        self.assertNotIn('handwriting_reading', view)

    def test_imported_transcript_shows_the_same_excerpt_with_sidecars_unavailable(self):
        cursor = MagicMock()
        cursor.__enter__.return_value = cursor
        cursor.fetchone.return_value = (json.dumps({
            'record_key': ITEM,
            'source': {'path': SOURCE, 'member': MEMBER},
            'result': {'sha256': self.binding['response_sha256']},
            'content': {'preparation': {'sha256': self.binding['prepared_sha256']}, 'prepared_view': self.prepared,
                        'model': self.response['model'], 'assessment': self.response['assessment']},
        }),)
        db = MagicMock()
        db.cursor.return_value = cursor
        view = self.view('example-detail')
        reading.settings.DATABASES['workbench'] = {}
        with patch.object(reading, 'connections', {'workbench': db}), patch.object(reading, '_document') as fallback:
            self.assertEqual(reading.add_handwriting(CASE, [view], self.root), LIMIT_PREFIX)
            fallback.assert_not_called()
        self.assertIn(PAGE, cursor.execute.call_args.args[1][-1])
        self.assertEqual(view['handwriting_reading']['text'].splitlines()[0], 'line 2')
        self.assertEqual(view['handwriting_reading']['text'].splitlines()[-1], 'line 5')

    def test_missing_private_binding_skips_the_transcript(self):
        view = self.view('example-detail')
        self.assertIsNone(reading.add_handwriting('unrelated-case', [view], self.root))
        self.bindings_file.unlink()
        self.assertIsNone(reading.add_handwriting(CASE, [view], self.root))
        self.assertNotIn('handwriting_reading', view)
        self.assertNotIn('expects_handwriting', view)
