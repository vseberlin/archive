"""Bounds and provenance checks for the optional Berlin geometry provider."""
import importlib.util
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch
from zipfile import ZipFile

try:
    from osgeo import ogr
except ImportError:
    ogr = None


@unittest.skipUnless(ogr, 'Berlin dataset reader uses system GDAL')
class BerlinGeometryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = Path(__file__).resolve().parents[1] / 'tools/archive-preservation/berlin_building_geometry.py'
        spec = importlib.util.spec_from_file_location('berlin_building_geometry', path)
        cls.provider = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.provider)

    def test_partial_or_wrong_crs_wfs_cannot_supply_a_complete_area(self):
        for count, crs in [(2, 'urn:ogc:def:crs:EPSG::25833'), (1, 'EPSG:4326')]:
            payload = {'numberMatched': count, 'features': [{}], 'crs': {'properties': {'name': crs}}}
            with self.subTest(count=count, crs=crs), patch.object(
                    self.provider, 'fetch', return_value=(json.dumps(payload).encode(), {})):
                with self.assertRaises(ValueError):
                    self.provider.features('test', 'test')

    def test_explicit_bounds_select_a_new_area_without_a_monument_identifier(self):
        config = {'id': 'new-area', 'crs': 'EPSG:25833', 'bbox': [390010, 5820300, 390500, 5820700]}
        shape, source = self.provider.area_of_interest(config)
        self.assertEqual(list(shape.GetEnvelope()), [390010, 390500, 5820300, 5820700])
        self.assertEqual(source['type'], 'configured_bbox')
        for edit in ({'crs': 'EPSG:4326'}, {'monument_id': '09095422'}, {'bbox': [1, 0, 0, 1]}):
            with self.subTest(edit=edit), self.assertRaises(ValueError):
                self.provider.area_of_interest(config | edit)

    def test_roof_filter_deduplication_and_source_identifiers(self):
        model = b'''<CityModel xmlns="http://www.opengis.net/citygml/1.0"
             xmlns:gml="http://www.opengis.net/gml" xmlns:b="http://www.opengis.net/citygml/building/1.0">
            <gml:Envelope srsName="urn:adv:crs:ETRS89_UTM33*DE_DHHN2016_NH"/>
            <cityObjectMember><b:Building gml:id="building">
            <creationDate>2026-03-02</creationDate><b:RoofSurface gml:id="roof">
            <gml:exterior><gml:LinearRing gml:id="ring"><gml:posList srsDimension="3">
            0 0 5 20 0 5 20 15 5 5 15 5 0 15 5 0 0 5
            </gml:posList></gml:LinearRing></gml:exterior></b:RoofSurface></b:Building></cityObjectMember>
            </CityModel>'''
        surface = model[model.index(b'<b:RoofSurface'):model.index(b'</b:RoofSurface>') + len(b'</b:RoofSurface>')]
        alias = surface.replace(b'id="roof"', b'id="adjacent"').replace(b'id="ring"', b'id="other-ring"')
        model = model.replace(b'</b:Building>', alias + b'</b:Building>')

        def tile(xml):
            buf = io.BytesIO()
            with ZipFile(buf, 'w') as archive:
                archive.writestr('tile.xml', xml)
            return buf.getvalue()

        data = tile(model)
        site = ogr.CreateGeometryFromWkt('POLYGON ((-1 -1, 21 -1, 21 16, -1 16, -1 -1))')
        edges, members = {}, {}
        for _ in range(2):
            self.provider.tile_roofs(data, site, {'building'}, edges, members)
        self.assertEqual(len(edges), 8)  # Four physical lines, two roof-surface sources for each.
        self.assertEqual({e['source_id'] for e in edges.values()}, {'roof', 'adjacent'})
        self.assertEqual(members, {'building': {'cadastral_id_match': True,
                                               'model_creation': '2026-03-02',
                                               'footprint_currency': None}})
        away = ogr.CreateGeometryFromWkt('POLYGON ((50 50, 80 50, 80 80, 50 80, 50 50))')
        absent = {}
        self.provider.tile_roofs(data, away, set(), absent, {})
        self.assertEqual(absent, {})
        with self.assertRaisesRegex(ValueError, 'coordinate reference system'):
            self.provider.tile_roofs(tile(model.replace(b'DHHN2016', b'DHHN92')), site, set(), {}, {})


if __name__ == '__main__':
    unittest.main()
