"""Read official Berlin geometry for configured monument sites and emit geomatching inputs.

Usage: python berlin_building_geometry.py OBSERVATION.json AREAS.json
AREAS.json lists {id, monument_id} or {id, crs: "EPSG:25833", bbox: [west,
south, east, north]} records. Cadastral footprints provide context and LoD2 roof
edges are the geometric evidence for an oblique view. Requires system GDAL.
"""
import argparse
import hashlib
import io
import json
import math
from pathlib import Path
import re
import sys
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from osgeo import ogr

GDI = 'https://gdi.berlin.de/'
ATOM = GDI + 'data/a_lod2/atom/0.atom'
GID = '{http://www.opengis.net/gml}id'
MODEL_CRS = 'urn:adv:crs:ETRS89_UTM33*DE_DHHN2016_NH'


def fetch(url, max_bytes=24_000_000):
    with urlopen(Request(url, headers={'User-Agent': 'Industriesalon-geometry-pilot/1.0'}), timeout=30) as reply:
        data = reply.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError(f'provider response exceeds the pilot limit: {url}')
    return data, {'url': url, 'sha256': hashlib.sha256(data).hexdigest()}


def features(service, layer, **filters):
    params = dict(service='WFS', version='2.0.0', request='GetFeature', typeNames=layer,
                  srsName='EPSG:25833', outputFormat='application/json', count=2000, **filters)
    data, ref = fetch(GDI + 'services/wfs/' + service + '?' + urlencode(params))
    page = json.loads(data)
    if not re.search(r'(?:EPSG[:/]+|EPSG::)25833\b', page.get('crs', {}).get('properties', {}).get('name', '')):
        raise ValueError('WFS returned an unexpected coordinate system')
    if int(page['numberMatched']) != len(page['features']):
        raise ValueError('incomplete WFS feature set')
    return page['features'], ref


def site_perimeter(monument_id):
    rid = 'denkmale.FLD_' + monument_id
    rows, ref = features('denkmale', 'denkmale:denkmale', resourceID=rid)
    if len(rows) != 1 or rows[0]['id'] != rid or rows[0]['properties']['id'] != monument_id:
        raise ValueError(f'missing monument area {rid}')
    return ogr.CreateGeometryFromJson(json.dumps(rows[0]['geometry'])), ref


def area_of_interest(config):
    monument_id = config.get('monument_id')
    if monument_id is not None:
        if 'bbox' in config or not isinstance(monument_id, str) or not re.fullmatch(r'[0-9]{8}', monument_id):
            raise ValueError('expected one eight-digit monument identifier or one bounding box')
        return site_perimeter(monument_id)
    if config.get('crs') != 'EPSG:25833':
        raise ValueError('configured bounding boxes must use EPSG:25833')
    bbox = config.get('bbox')
    if not isinstance(bbox, list) or len(bbox) != 4 or not all(type(v) in (float, int) and math.isfinite(v) for v in bbox):
        raise ValueError('expected four finite bounding-box coordinates')
    west, south, east, north = bbox
    if west >= east or south >= north:
        raise ValueError('expected increasing bounding-box coordinates')
    ring = [[west, south], [east, south], [east, north], [west, north], [west, south]]
    polygon = ogr.CreateGeometryFromJson(json.dumps({'type': 'Polygon', 'coordinates': [ring]}))
    return polygon, {'type': 'configured_bbox'}


def polygon_points(ring):
    values = ring.find('{*}posList')
    if values is None or values.get('srsDimension', '3') != '3':
        raise ValueError('unexpected CityGML roof coordinates')
    coords = list(map(float, values.text.split()))
    if len(coords) < 12 or len(coords) % 3 or not all(map(math.isfinite, coords)):
        raise ValueError('invalid CityGML roof ring')
    points = [tuple(coords[i:i + 3]) for i in range(0, len(coords), 3)]
    if points[0] != points[-1]:
        raise ValueError('open CityGML roof ring')
    return points


def bounded_edges(building, perimeter):
    bid = building.attrib[GID]
    for roof in building.findall('.//{*}RoofSurface'):
        for ring in roof.findall('.//{*}exterior/{*}LinearRing'):
            points = polygon_points(ring)
            polygon = {'type': 'Polygon', 'coordinates': [[point[:2] for point in points]]}
            if not ogr.CreateGeometryFromJson(json.dumps(polygon)).Intersects(perimeter):
                continue
            for index, (start, end) in enumerate(zip(points, points[1:])):
                if math.dist(start[:2], end[:2]) < 8:
                    continue
                line = ogr.Geometry(ogr.wkbLineString)
                line.AddPoint_2D(*start[:2])
                line.AddPoint_2D(*end[:2])
                if perimeter.Contains(line):
                    roof_id = roof.attrib[GID]
                    edge_id = f'{bid}/{roof_id}/{ring.attrib[GID]}/{index}'
                    yield edge_id, {
                        'id': edge_id,
                        'source_id': roof_id, 'feature_id': bid, 'points': [start, end],
                    }


def tile_roofs(data, perimeter, footprint_ids, edges, members):
    with ZipFile(io.BytesIO(data)) as archive:
        xmls = [f for f in archive.infolist() if f.filename.lower().endswith(('.xml', '.gml'))]
        if len(xmls) != 1 or xmls[0].file_size > 160_000_000:
            raise ValueError('unexpected CityGML tile')
        with archive.open(xmls[0]) as member:
            seen_crs = False
            for _, element in ET.iterparse(member, events=('end',)):
                if element.tag.endswith('}Envelope'):
                    if element.get('srsName') != MODEL_CRS:
                        raise ValueError('unexpected CityGML coordinate reference system')
                    seen_crs = True
                if not element.tag.endswith('}cityObjectMember'):
                    continue
                building = element.find('{*}Building')
                if building is not None:
                    bid = building.attrib[GID]
                    for key, edge in bounded_edges(building, perimeter):
                        if edges.setdefault(key, edge) != edge:
                            raise ValueError(f'conflicting CityGML geometry for {key}')
                        if bid not in members:
                            members[bid] = {
                                'cadastral_id_match': bid in footprint_ids,
                                'model_creation': building.findtext('{*}creationDate'),
                                'footprint_currency': building.findtext(
                                    "{*}stringAttribute[@name='Grundrissaktualitaet']/{*}value"),
                            }
                element.clear()
            if not seen_crs:
                raise ValueError('missing CityGML coordinate reference system')


def read_area(config, feed, links, source, requested_period):
    perimeter, aoi_ref = area_of_interest(config)
    x1, x2, y1, y2 = perimeter.GetEnvelope()
    bbox = [x1, y1, x2, y2]
    eastings = range(int(x1 // 1000), int(x2 // 1000) + 1)
    northings = range(int(y1 // 1000), int(y2 // 1000) + 1)
    if len(eastings) * len(northings) > 9:
        raise ValueError('site exceeds the nine-tile pilot limit')
    mappable, cad_ref = features('alkis_gebaeude', 'alkis_gebaeude:gebaeude', bbox=','.join(map(str, bbox)) + ',EPSG:25833')
    footprints = {}
    for f in mappable:
        geom = ogr.CreateGeometryFromJson(json.dumps(f['geometry']))
        if geom.Intersects(perimeter):
            footprints[f['properties']['uuid']] = f['geometry']
    tiles = [(x, y) for x in eastings for y in northings]
    refs, edges, members = [], {}, {}
    for x, y in tiles:
        name = f'LoD2_{x}_{y}.zip'
        if links.get(name) != GDI + 'data/a_lod2/atom/' + name:
            raise ValueError(f'missing official tile {name}')
        data, ref = fetch(links[name])
        refs.append(ref)
        tile_roofs(data, perimeter, footprints, edges, members)
    return {
        'id': config['id'], 'bbox': bbox, 'crs': 'EPSG:25833',
        'coverage': 'present' if edges else 'missing',
        'source_id': ATOM, 'edition': feed.findtext('{*}updated'), 'survey_period': None,
        'coverage_note': ('Modern generalized roofs inside the selected area of interest. '
                          'Building dates describe the model or footprint. The roof survey period is unknown.'),
        'edges': list(edges.values()), 'features': members, 'cadastral_footprints': footprints,
        'provider_evidence': {
            'area_source': aoi_ref, 'monument_id': config.get('monument_id'),
            'area_of_interest': json.loads(perimeter.ExportToJson()), 'requested_period': requested_period,
            'footprints': cad_ref, 'feed': source,
            'tiles': refs, 'minimum_projected_edge_metres': 8, 'vertical_reference': 'DE_DHHN2016_NH',
            'attribution': 'Geoportal Berlin, dl-de/zero-2-0',
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('observation', type=Path)
    parser.add_argument('config', type=Path)
    args = parser.parse_args()
    observation = json.loads(args.observation.read_text())
    config = json.loads(args.config.read_text())
    if not isinstance(config, list) or not 1 <= len(config) <= 8 or len({area['id'] for area in config}) != len(config):
        raise ValueError('expected one to eight distinct areas')
    raw, source = fetch(ATOM)
    feed = ET.fromstring(raw)
    links = {link.get('title'): link.get('href') for link in feed.findall('.//{*}link') if link.get('rel') == 'section'}
    result = {'observation': observation,
              'areas': [read_area(area, feed, links, source, observation.get('period')) for area in config]}
    json.dump(result, sys.stdout, ensure_ascii=False, allow_nan=False)
    print()


if __name__ == '__main__':
    main()
