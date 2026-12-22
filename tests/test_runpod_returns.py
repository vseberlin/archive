import json
from pathlib import Path
import tempfile
import unittest
from zipfile import ZipFile

from archive_research import runpod_returns as returns
from archive_research.sift_retrieval import _archive_row
from archive_research.workbench_inputs import (
    CLIP_SPACE, CLIP_WEIGHTS, InputIntegrityError, _digest, _key,
)


class RunpodReturnTests(unittest.TestCase):
    def setUp(self):
        src = dict(root='holdings', path='units/paragon/masters/a.tif', sha256='a'*64)
        self.view = _key('paragon', 'catalogue-image', 'object', 'masters/a.tif')
        self.image = dict(key='v0001', view_key=self.view, width=320, height=240,
                          sha256='d'*64, geometry=dict(width=320, height=240, sha256='d'*64),
                          binding=dict(source=src, file_role='preservation_surrogate',
                                       record_key='object', metadata_adopted=False))
        self.record = dict(key='v0001', status='ok', width=320, height=240, raster_sha256='d'*64)
        self.loc = dict(root='research', path='paragon/evidence/' + returns.NAME, sha256='b'*64)

    def test_view_and_index_bindings(self):
        clip = dict(self.record, embedding=[0.1]*512,
                    model=dict(name='OpenCLIP ViT-B-32', sha256=CLIP_WEIGHTS, frame='letterbox-224-mean'))
        row = returns._project('paragon', 'v01', 'visual', self.loc, self.image, 'clip', clip, {}, None)
        self.assertEqual(row.vector_space, CLIP_SPACE)
        self.assertEqual(row.embedding, clip['embedding'])
        self.assertEqual(row.payload['view_key'], self.view)
        class Arrays:
            def read(self, name):
                return b'sample'
        sift = dict(self.record, member='v0001.npz', sha256=_digest(b'sample'), keypoints=10)
        row = returns._project('paragon', 'v01', 'visual', self.loc, self.image, 'sift', sift, {}, Arrays())
        gallery = _archive_row('paragon', row.key, 'rev', row.payload)
        self.assertEqual(gallery['key'], self.view)
        self.assertTrue(gallery['direct'])
        self.assertEqual(gallery['path'], self.loc['path'])
        for bad in (dict(clip, width=1), dict(clip, raster_sha256='e'*64), dict(clip, embedding=[1.0])):
            with self.assertRaises(InputIntegrityError):
                returns._project('paragon', 'v01', 'visual', self.loc, self.image, 'clip', bad, {}, None)

    def test_excerpt_is_bound_to_the_source_raster_and_exact_reading(self):
        image = dict(self.image, review='print', binding=dict(self.image['binding'], access_restriction='held'))
        record = dict(self.record, words=[dict(text='Ty', page_box_xyxy=[4, 8, 320, 240])])
        prior = returns._project('paragon', 'a01', 'ocr', self.loc, image, 'ocr',
                                 record, {'recipe': {}}, None)
        item = dict(source=image['binding']['source'], raster_sha256=image['sha256'],
                    prior_record=prior.key, box_xyxy=[1, 2, 320, 240], text='Titel', reason='excerpt')
        row = returns._excerpt(prior, item, self.loc)
        self.assertEqual(row.search_text, 'Titel')
        self.assertEqual(row.payload['access_restriction'], 'held')
        self.assertFalse(row.payload['metadata_adopted'])
        self.assertEqual(row.payload['original'], prior.search_text)
        for bad in (dict(source={}), dict(prior_record='wrong'), dict(raster_sha256='e'*64),
                    dict(box_xyxy=[0, 0, 321, 240]), dict(text=''), dict(reason='clipped')):
            with self.assertRaises(InputIntegrityError):
                returns._excerpt(prior, dict(item, **bad), self.loc)

    def test_input_binding_does_not_depend_on_any_flagged_words(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / returns.NAME
            with ZipFile(path, 'w') as archive:
                archive.writestr('index.json', '{"packets": {}}')
            digest = returns._file_hash(path)
            inputs = path.with_name(returns.INPUTS)
            with ZipFile(inputs, 'w') as archive:
                archive.writestr('readings.json', json.dumps(dict(unit='aeb', returns_sha256=digest,
                                 metadata_adopted=False, readings=[])))
            inputs.with_suffix('.zip.sha256').write_text(f'{returns._file_hash(inputs)}  {inputs.name}\n')
            marker, = returns._inputs('aeb', path, {}, digest)
            self.assertEqual(marker.payload['readings'], 0)
            with self.assertRaises(InputIntegrityError):
                list(returns._inputs('aeb', path, {}, 'c'*64))

    def test_reject_misbound_ocr(self):
        record = dict(self.record, words=[dict(text='Titel', page_box_xyxy=[4, 8, 320, 240])])
        image = dict(self.image, review='print')
        def read():
            return returns._project('paragon', 'a01', 'ocr', self.loc, image, 'ocr',
                                    record, {'recipe': {}}, None)
        self.assertEqual(read().search_text, 'Titel')
        image['geometry']['width'] = 300
        with self.assertRaises(InputIntegrityError):
            read()
        image['geometry']['width'] = 320
        record['words'][0]['page_box_xyxy'][-1] = 241
        with self.assertRaises(InputIntegrityError):
            read()
