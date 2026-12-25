"""Extraction marks use only the retained geometry of the displayed source."""
from copy import deepcopy
from unittest.mock import patch
from xml.etree import ElementTree

from django.test import SimpleTestCase

from archive_research.web.search import text_evidence as evidence


class ExtractMarksTests(SimpleTestCase):
    def setUp(self):
        source = dict(root='holdings', path='units/example/masters/page.tif', sha256='a'*64, page=4)
        raster = dict(source_root=source['root'], source_relative_path=source['path'],
                      source_sha256=source['sha256'], leaf_sequence=4,
                      page_key='page4', raster_sha256='b'*64, width=100, height=200,
                      source_size_xy=[300, 600], oriented_pixel_edge_scale_xy=[3, 3],
                      presentation_rotation_cw=0)
        words = [dict(text=text, box=box, block=1, paragraph=1, line=line)
                 for text, box, line in [('TAM', [0, 20, 10, 10], 1),
                                         ('2', [12, 20, 8, 10], 1),
                                         ('TAM2', [50, 50, 20, 10], 2)]]
        self.ocr = dict(unit='example', kind='extract.ocr', text='TAM 2 TAM2',
                        payload=dict(source=source, raster=raster, coordinate_space='page transport pixels (xywh)',
                                     value=dict(key='page4', raster_sha256='b'*64, width=100,
                                                height=200, words=words)))
        self.pdf = dict(unit='example', kind='extract.native_text', text='TAM 2 TAM2',
                        payload=dict(source=dict(source, path='units/example/export/issue.pdf'),
                                     coordinate_space='PDF page points, Poppler bbox',
                                     related_source=source,
                                     value=dict(pdf_leaf=4, size_points=[100, 200], word_count=3,
                                                positioned_words=[
                                                    dict(text='TAM', box_xyxy=[0, 20, 10, 30]),
                                                    dict(text='2', box_xyxy=[12, 20, 20, 30]),
                                                    dict(text='TAM2', box_xyxy=[50, 50, 70, 60])])))

    def assert_no_marks(self, row, query='TAM2'):
        marks, note = evidence.extract_marks(row, query)
        self.assertEqual(marks, [])
        self.assertIn('Keine gesicherte', note)

    def test_suffix_marks_cover_the_complete_variant(self):
        text = 'Z 573 C mit Anschluss S, Z573S, Z 573 S, Z573C, Z573S2'
        self.assertEqual([text[a:b] for a, b in evidence.spans(text, 'Z 573 S')],
                         ['Z573S', 'Z 573 S'])
        self.assertEqual(evidence.spans('Z 573 C mit Anschluss S', 'Z 573 S'), [])

    def test_transport_words_with_source_binding(self):
        marks, note = evidence.extract_marks(self.ocr, 'TAM2')
        self.assertEqual(marks, [[0, .1, .2, .05], [.5, .25, .2, .05]])
        self.assertEqual(note, '')

    def test_reject_unsupported_transport_geometry(self):
        for change in (dict(source_sha256='c'*64), dict(source_relative_path='foreign.tif'),
                       dict(leaf_sequence=1), dict(raster_sha256='c'*64),
                       dict(width=120), dict(presentation_rotation_cw=90),
                       dict(oriented_pixel_edge_scale_xy=[2, 3])):
            with self.subTest(change=change):
                row = deepcopy(self.ocr)
                row['payload']['raster'].update(change)
                self.assert_no_marks(row)

    def test_word_position_requires_literal_index_stream_and_valid_boxes(self):
        row = dict(self.ocr, text='TAM 3 TAM2')
        self.assert_no_marks(row)
        row = deepcopy(self.ocr)
        row['payload']['value']['words'][1]['box'][0] = 100
        self.assert_no_marks(row)
        self.assert_no_marks(self.ocr, 'anderer Text')

    def test_pdf_coordinates_stay_on_pdf_leaf_with_verified_geometry(self):
        with patch.object(evidence, '_pdf_space_matches', return_value=True) as matches:
            marks, note = evidence.extract_marks(self.pdf, 'TAM2')
        self.assertEqual(marks, [[0, .1, .1, .05], [.12, .1, .08, .05], [.5, .25, .2, .05]])
        self.assertEqual(note, '')
        matches.assert_called_once_with(self.pdf, [100, 200])
        with patch.object(evidence, '_pdf_space_matches', return_value=False):
            self.assert_no_marks(self.pdf)
        row = deepcopy(self.pdf)
        row['payload']['value']['pdf_leaf'] = 1
        with patch.object(evidence, '_pdf_space_matches') as matches:
            self.assert_no_marks(row)
            matches.assert_not_called()

    def test_pdf_media_and_cropbox_agree_on_requested_unrotated_page(self):
        info = ('Page    4 rot:   0\nPage    4 MediaBox: 0.00 0.00 100.00 200.00\n'
                'Page    4 CropBox:  0.00 0.00 100.00 200.00\n')
        self.assertTrue(evidence._pdf_geometry_matches(info, 4, [100, 200]))
        self.assertFalse(evidence._pdf_geometry_matches(info, 1, [100, 200]))
        self.assertFalse(evidence._pdf_geometry_matches(info, 4, [90, 200]))
        self.assertFalse(evidence._pdf_geometry_matches(info.replace('rot:   0', 'rot:   90'), 4, [100, 200]))
        self.assertFalse(evidence._pdf_geometry_matches(info.replace('CropBox:  0.00', 'CropBox:  5.00'), 4, [100, 200]))

    def test_missing_coordinates_have_explicit_fallback(self):
        self.assert_no_marks(dict(self.ocr, payload={}))
        row = deepcopy(self.ocr)
        row['payload']['coordinate_space'] = 'unknown format'
        self.assert_no_marks(row)

    def test_flagged_poppler_page_checks_live_rotation_and_clips_at_display_edges(self):
        data = self.pdf['payload']
        data.update(raw_coordinate_space=data['coordinate_space'], coordinate_space=None,
                    geometry_issues=['rotation'], recipe={'engine':'pdftotext'})
        data['value']['pdf_geometry'] = dict(rotation=90, MediaBox=[0,0,100,200], CropBox=[0,0,100,200])
        data['value']['positioned_words'][0]['box_xyxy'] = [150, 90, 160, 102]
        info = 'Page 4 rot: 90\nPage 4 MediaBox: 0 0 100 200\nPage 4 CropBox: 0 0 100 200\n'
        with patch.object(evidence, '_pdf_info', return_value=(info, None)):
            marks, note = evidence.extract_marks(self.pdf, 'TAM')
            self.assertEqual(marks[0], [.75, .9, .05, .1])
            self.assertFalse(note)
        with patch.object(evidence, '_pdf_info', return_value=(info.replace('rot: 90','rot: 0'), None)):
            self.assert_no_marks(self.pdf)

    def test_shifted_crop_requires_matching_text_and_position_without_reindexing(self):
        value = self.pdf['payload']['value']
        value['pdf_geometry'] = dict(rotation=0, MediaBox=[0,0,100,200], CropBox=[3,2,99,195])
        crop = ElementTree.fromstring('<page width="96" height="193">'
            '<word xMin="9" yMin="15" xMax="17" yMax="25">X</word>'
            '<word xMin="47" yMin="45" xMax="67" yMax="55">TAM2</word></page>')
        words, size = evidence._display_words(value, crop)
        self.assertEqual(size, (96,193))
        self.assertEqual([word['box_xyxy'] for word in words], [None, None, [47,45,67,55]])
        self.assertEqual(value['positioned_words'][2]['box_xyxy'], [50,50,70,60])
