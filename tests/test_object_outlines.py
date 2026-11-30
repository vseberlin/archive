"""Visible-mask geometry and provenance on synthetic photographs."""
import base64
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from PIL import Image, ImageDraw

from archive_research.contracts import Page, Source
from archive_research.extractors import object_outlines


def box(x, y, width, height):
    return {'x': x, 'y': y, 'width': width, 'height': height}


class ObjectOutlinesTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.path = Path(directory) / 'synthetic.png'
        self.provenance = {'kind': 'assistant', 'record': 'fixture box observation'}

    def setup_image(self, size, draw=lambda _: None):
        with Image.new('RGB', size, (180, 221, 247)) as image:
            draw(ImageDraw.Draw(image))
            image.save(self.path)
        info = self.path.stat()
        source = Source('test', 'fixture', 'image', 'fixture', self.path.name,
                        info.st_size, info.st_mtime_ns)
        return Page(source, 1, 'image', 0, *size)

    def recipe(self, source_box=None, **settings):
        return object_outlines.recipe_for({'settings': {
            'box': source_box or box(12, 15, 80, 60),
            'box_provenance': self.provenance, **settings}})

    def mask(self, feature):
        record = feature['mask']
        data = base64.b64decode(record['png'], validate=True)
        with Image.open(io.BytesIO(data)) as mask:
            self.assertEqual(mask.size, (record['width'], record['height']))
            self.assertEqual(mask.format, 'PNG')
            self.assertEqual(mask.mode, 'L')
            return mask.copy()

    def test_native_mask_tracks_irregular_boundary_hole_and_unknown(self):
        def draw(image):
            image.polygon([(24, 62), (24, 41), (52, 25), (78, 40), (78, 62)], fill=(118, 35, 16))
            image.rectangle((43, 43, 51, 52), fill=(180, 221, 247))

        page = self.setup_image((110, 100), draw)
        unknown = [{'box': box(68, 30, 3, 40), 'provenance': {'record': 'foreground pole'}},
                   {'polygon': [[29, 51], [34, 52], [30, 57]],
                    'provenance': {'record': 'foreground obstruction'}}]
        recipe = self.recipe(unknown_regions=unknown)
        payload, feature = object_outlines.extract(self.path, page, recipe)
        self.assertEqual(payload, object_outlines.extract(self.path, page, recipe)[0])
        self.assertEqual(json.loads(payload), feature)
        self.assertEqual(feature['status'], 'proposed')
        self.assertEqual(feature['box_provenance'], self.provenance)
        self.assertEqual(feature['unknown_regions'], unknown)
        self.assertEqual(feature['mask']['origin'], [0, 6])
        self.assertEqual(feature['source_frame'], {'width': 110, 'height': 100, 'index': 0,
                                                   'units': 'pixels', 'origin': 'top-left'})
        with self.mask(feature) as mask:
            self.assertEqual([value for value, count in enumerate(mask.histogram()) if count], [0, 255])
            self.assertEqual(mask.getpixel((54, 31 - 6)), 255)
            self.assertEqual(mask.getpixel((29, 23 - 6)), 0)  # sky
            self.assertEqual(mask.getpixel((54, 70 - 6)), 0)  # street
            self.assertEqual(mask.getpixel((46, 48 - 6)), 0)  # background hole
            self.assertEqual(mask.getpixel((69, 48 - 6)), 0)  # unknown box
            self.assertEqual(mask.getpixel((31, 53 - 6)), 0)  # unknown polygon
        contours = feature['contours']
        holes = [contour for contour in contours if contour['kind'] == 'hole']
        self.assertGreaterEqual(len(holes), 1)
        self.assertTrue(all(contours[hole['parent']]['kind'] == 'outer' for hole in holes))
        self.assertTrue(all(24 <= x <= 78 and 25 <= y <= 62
                            for contour in contours for x, y in contour['points']))

    def test_bounded_mask_retains_exact_source_frame_mapping(self):
        page = self.setup_image((1200, 750), lambda image: image.rectangle(
            (425, 325, 720, 490), fill=(120, 40, 20)))
        selected = box(301, 201, 601, 377)
        _, feature = object_outlines.extract(self.path, page, self.recipe(selected, max_edge=128))
        self.assertEqual(feature['status'], 'proposed')
        record = feature['mask']
        self.assertEqual((record['width'], record['height']), (128, 80))
        self.assertEqual(record['origin'], [210, 144])
        self.assertEqual((record['source_width'], record['source_height']), (783, 491))
        with self.mask(feature) as mask:
            self.assertEqual(mask.getpixel((56, 35)), 255)
            self.assertEqual(mask.getpixel((3, 4)), 0)
        points = [point for contour in feature['contours'] for point in contour['points']]
        # At the downsampled resolution the antialiased transition may be
        # segmented a couple of analysis pixels away from the source edge.
        self.assertLess(abs(min(x for x, _ in points) - 425), 15)
        self.assertLess(abs(max(y for _, y in points) - 490), 15)

    def test_missing_context_and_flat_crop_are_explicit_unresolved_results(self):
        page = self.setup_image((110, 100))
        for selected, message in [(box(0, 0, 110, 100), 'exterior context'),
                                  (box(12, 15, 80, 60), 'no pixel contrast')]:
            with self.subTest(selected=selected):
                _, feature = object_outlines.extract(self.path, page, self.recipe(selected))
                self.assertEqual(feature['status'], 'unresolved')
                self.assertEqual(feature['coverage']['visible_pixels'], 0)
                self.assertEqual(feature['contours'], [])
                self.assertIn(message, ' '.join(feature['limitations']))
                with self.mask(feature) as mask:
                    self.assertIsNone(mask.getbbox())

    def test_invalid_geometry_refuses_before_the_file_read(self):
        page = self.setup_image((110, 100))
        with self.assertRaisesRegex(ValueError, 'extends outside source frame'):
            object_outlines.extract('missing', page, self.recipe(box(100, 85, 20, 10)))
        with self.assertRaisesRegex(ValueError, 'Unknown polygon extends outside'):
            object_outlines.extract('missing', page, self.recipe(unknown_regions=[
                {'polygon': [[0, 0], [200, 10], [12, 15]], 'provenance': {'record': 'fixture'}}]))
        with self.assertRaisesRegex(ValueError, 'must enclose an area'):
            self.recipe(unknown_regions=[
                {'polygon': [[0, 0], [1, 1], [2, 2]], 'provenance': {'record': 'fixture'}}])
        with self.assertRaisesRegex(ValueError, 'supported outline settings'):
            object_outlines.recipe_for({'settings': {'box': box(1, 1, 10, 10)}})
        with self.assertRaisesRegex(ValueError, 'processing bounds'):
            self.recipe(max_edge=1281)
        with self.assertRaisesRegex(ValueError, 'require a bound image or TIFF'):
            object_outlines.extract('missing', Page(page.source, 1, 'pdf', 1, 110, 100, units='pdf-points'),
                                    self.recipe())

    def test_recipe_binds_box_and_unknown_evidence(self):
        page = self.setup_image((110, 100))
        normal = self.recipe().cache_key(page)
        self.assertNotEqual(normal, self.recipe(box(12, 15, 79, 60)).cache_key(page))
        self.assertNotEqual(normal, self.recipe(unknown_regions=[
            {'box': box(16, 20, 5, 6), 'provenance': {'record': 'pole'}}]).cache_key(page))


if __name__ == '__main__':
    unittest.main()
