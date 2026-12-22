"""Opening a comparison keeps crop, caption and page bindings together."""
import unittest
from unittest.mock import patch

try:
    import django  # noqa: F401
except ModuleNotFoundError:
    raise unittest.SkipTest('requires the workbench web extra')

from archive_research.web.search import workbench_records as search
from archive_research.workbench_inputs import _key


class WorkbenchBindingTest(unittest.TestCase):
    def test_crop_reopens_its_page_and_only_bound_captions_in_source_order(self):
        page_key = 'issue-p002'
        source = {'root': 'holdings', 'path': 'units/wf-sender/issue.pdf', 'page': 2}
        region = {'payload': {'page_key': page_key, 'source': source, 'method': 'wf-figure',
                              'box_pdf_pt_xyxy': [10, 4, 50, 16],
                              'caption_candidates': ['second', 'foreign', 'first']}}
        page = {'payload': {'source': source, 'pdf_dimensions_pt': [100, 20]}}
        first = {'key': _key('wf-sender', 'passage', 'caption', page_key, 'first'),
                 'payload': {'source': source}, 'text': 'First caption'}
        second = {'key': _key('wf-sender', 'passage', 'caption', page_key, 'second'),
                  'payload': {'source': source}, 'text': 'Second caption'}
        foreign = {'key': _key('wf-sender', 'passage', 'caption', page_key, 'foreign'),
                   'payload': {'source': {**source, 'page': 3}}, 'text': 'Different source'}
        with (patch.object(search, '_wf_record', side_effect=[region, page]) as record,
              patch.object(search, '_rows', return_value=[first, foreign, second])):
            opened = search.get_crop('crop-key')
        record.assert_called_with('page', _key('wf-sender', 'page', page_key), 'workbench')
        self.assertEqual(opened['captions'], [second, first])
        self.assertEqual(opened['page'], page)
        self.assertEqual(opened['box_percent'], {'left': 10, 'top': 20, 'width': 40, 'height': 60})

    def test_bad_geometry_cannot_show_a_false_highlight(self):
        for geometry in ([10, 4, 50, 26], [50, 4, 10, 16], [10, 4, float('nan'), 16], None):
            with self.subTest(geometry=geometry):
                self.assertIsNone(search._box_percent(geometry, [100, 20]))
