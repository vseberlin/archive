"""Compare source-image linework with projected survey geometry.

The input JSON contains an observation with image_size, source_id, period and
edges in original image pixels, and an areas list. Each area contains id, crs
(metric EPSG), bbox, coverage, source_id, edition, survey_period and edges in
metres, with east, north and height coordinates. An edge has an id and two
points. Provider provenance such as feature_id, source_id and coverage_note is
retained in the report. Search settings apply to the entire comparison.
"""

from __future__ import annotations

import argparse
import base64
from dataclasses import asdict, dataclass
import hashlib
from io import BytesIO
from itertools import product
import json
from math import cos, isfinite, radians, sin
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from xml.etree import ElementTree as ET

import numpy as np

from archive_research.common import elements_guard, plain_file, work_root


@dataclass(frozen=True)
class Search:
    bearings: tuple = tuple(range(0, 360, 30))
    elevations: tuple = (15, 30, 45, 60)
    scales: tuple = (0.65, 0.8, 1, 1.25, 1.55)
    offsets: tuple = (-0.15, 0, 0.15)
    distance_tolerance: float = 0.035
    angle_tolerance: float = 20
    minimum_edge_score: float = 0.45
    minimum_score: float = 0.6
    minimum_margin: float = 0.1
    minimum_edges: int = 3

    @classmethod
    def parse(cls, raw):
        if not isinstance(raw, dict) or raw.keys() - cls.__dataclass_fields__.keys():
            raise ValueError('search must contain only declared settings')
        defaults = asdict(cls()) | raw
        for key, limits in {'bearings': (0, 359.999999), 'elevations': (0, 90),
                            'scales': (0.1, 10), 'offsets': (-1, 1)}.items():
            values = defaults[key]
            if not isinstance(values, (list, tuple)) or not values:
                raise ValueError(f'{key} must be a nonempty sequence')
            defaults[key] = tuple(number(value, key, *limits) for value in values)
            if len(set(defaults[key])) != len(values):
                raise ValueError(f'{key} must contain unique values')
        for key, limits in {'distance_tolerance': (0.001, 0.25), 'angle_tolerance': (1, 45),
                            'minimum_edge_score': (0.01, 1), 'minimum_score': (0.01, 1),
                            'minimum_margin': (0.001, 1)}.items():
            defaults[key] = number(defaults[key], key, *limits)
        minimum_edges = defaults['minimum_edges']
        if type(minimum_edges) is not int or not 3 <= minimum_edges <= 80:
            raise ValueError('minimum_edges must be an integer from 3 to 80')
        result = cls(**defaults)
        if result.hypotheses > 5000:
            raise ValueError('search exceeds the 5000 transforms per area limit')
        return result

    @property
    def hypotheses(self):
        return len(self.bearings) * len(self.elevations) * len(self.scales) * len(self.offsets) ** 2


def number(value, label, low, high):
    if type(value) not in (int, float) or not low <= value <= high or not isfinite(value):
        raise ValueError(f'{label} must be a number in [{low}, {high}]')
    return float(value)


def required_text(record, key):
    value = record.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'{key} must be a nonempty string')
    return value


def period(value, *, optional=False):
    if optional and value is None:
        return None
    if (not isinstance(value, list) or len(value) != 2 or
            any(type(year) is not int for year in value) or not 1 <= value[0] <= value[1] <= 9999):
        raise ValueError('period must contain two ordered calendar years')
    return value


def numeric_vector(value, count, label):
    if not isinstance(value, list) or len(value) != count:
        raise ValueError(f'{label} must contain {count} numbers')
    return tuple(number(item, label, -1e9, 1e9) for item in value)


def linework(raw, dimensions, bounds, limit):
    if not isinstance(raw, list) or len(raw) > limit:
        raise ValueError(f'edges must be a list of at most {limit} lines')
    edges_by_points = {}
    ids = set()
    for edge in raw:
        if not isinstance(edge, dict):
            raise ValueError('each edge must be an object')
        edge_id = required_text(edge, 'id')
        if edge_id in ids:
            raise ValueError(f'duplicate edge id: {edge_id}')
        ids.add(edge_id)
        points = edge.get('points')
        if not isinstance(points, list) or len(points) != 2:
            raise ValueError('each edge must have two endpoints')
        a, b = [numeric_vector(point, dimensions, 'endpoint') for point in points]
        if a == b or any(not bounds[0] <= x <= bounds[2] or not bounds[1] <= y <= bounds[3]
                         for x, y, *_ in (a, b)):
            raise ValueError(f'{edge_id}: degenerate edge or endpoint outside its declared bounds')
        key = tuple(sorted((a, b)))
        provenance = {name: edge[name] for name in ('id', 'feature_id', 'source_id', 'geometry_type') if name in edge}
        provenance.setdefault('geometry_type', 'LineString')
        edges_by_points.setdefault(key, []).append(provenance)
    coordinates = np.asarray(list(edges_by_points), dtype=float).reshape(-1, 2, dimensions)
    return coordinates, list(edges_by_points.values())


def project(points, bearing, elevation):
    """Orthographic oblique view, bearing clockwise from north towards camera."""
    azimuth = radians(bearing)
    tilt = radians(elevation)
    axes = np.array([[-cos(azimuth), sin(azimuth), 0],
                     [sin(azimuth) * sin(tilt), cos(azimuth) * sin(tilt), -cos(tilt)]])
    return points @ axes.T


def extent(points):
    flat = points.reshape(-1, 2)
    lower = flat.min(axis=0)
    upper = flat.max(axis=0)
    return (lower + upper) / 2, float(max(upper - lower))


def axes_of(segments):
    axes = segments[:, 1] - segments[:, 0]
    lengths = np.linalg.norm(axes, axis=1)
    return axes / np.maximum(lengths[:, None], 1e-12), lengths


def pair_scores(along, across, lengths, angular_weight, tolerance):
    """Fraction of each observed line covered, discounted for offset and angle."""
    lower = np.maximum(0, along[:, :, 0])
    upper = np.minimum(lengths[:, None], along[:, :, 1])
    overlap = np.maximum(0, upper - lower) / lengths[:, None]
    distance = np.sqrt(np.mean(np.square(across), axis=2))
    return overlap * np.exp(-0.5 * (distance / tolerance) ** 2) * angular_weight


def assign(scores, minimum):
    """Allocate strongest agreements first, with one vote per geometry segment."""
    left, right = np.nonzero(scores >= minimum)
    ordering = np.argsort(-scores[left, right], kind='stable')
    matches = {}
    occupied = set()
    for index in ordering:
        obs = int(left[index])
        model = int(right[index])
        if obs not in matches and model not in occupied:
            matches[obs] = model, float(scores[obs, model])
            occupied.add(model)
    return sum(value for _, value in matches.values()) / len(scores), matches


def best_fit(observed, world, settings):
    center, span = extent(observed)
    starts = observed[:, 0] - center
    obs_axes, obs_lengths = axes_of(observed)
    normals = obs_axes[:, ::-1] * [-1, 1]
    obs_along = np.einsum('ij,ij->i', obs_axes, starts)[:, None, None]
    obs_across = np.einsum('ij,ij->i', normals, starts)[:, None, None]
    tolerance = settings.distance_tolerance * span
    angle_limit = cos(radians(settings.angle_tolerance))
    best = None
    tested = 0
    centered = world - world.reshape(-1, 3).mean(axis=0)
    for bearing, elevation in product(settings.bearings, settings.elevations):
        projected = project(centered, bearing, elevation)
        model_center, model_span = extent(projected)
        if model_span <= 1e-9:
            continue
        projected -= model_center
        model_axes, model_lengths = axes_of(projected)
        cosine = np.abs(obs_axes @ model_axes.T)
        angular_weight = np.where((cosine >= angle_limit) & (model_lengths > 1e-9), cosine, 0)
        model_along = np.sort(np.einsum('ij,abj->iab', obs_axes, projected), axis=2)
        model_across = np.einsum('ij,abj->iab', normals, projected)
        for relative_scale, dx, dy in product(settings.scales, settings.offsets, settings.offsets):
            scale = relative_scale * span / model_span
            shift = np.array([dx, dy]) * span
            along = model_along * scale + (obs_axes @ shift)[:, None, None] - obs_along
            across = model_across * scale + (normals @ shift)[:, None, None] - obs_across
            scores = pair_scores(along, across, obs_lengths, angular_weight, tolerance)
            tested += 1
            if best is not None and float(scores.max(axis=1).mean()) <= best[0]:
                continue
            score, matches = assign(scores, settings.minimum_edge_score)
            if best is None or score > best[0]:
                view = {'bearing': bearing, 'elevation': elevation, 'pixels_per_metre': scale,
                        'relative_scale': relative_scale, 'image_shift_pixels': shift.tolist()}
                best = score, matches, view, projected * scale + shift + center
    return best, tested


def compare_area(area, observed, observation_period, settings):
    if not isinstance(area, dict):
        raise ValueError('each area must be an object')
    area_id = required_text(area, 'id')
    crs = required_text(area, 'crs')
    if not re.fullmatch(r'EPSG:258(?:28|29|30|31|32|33|34|35|36|37|38)', crs):
        raise ValueError('area CRS must be a metric ETRS89 / UTM zone (EPSG:25828–25838)')
    bbox = numeric_vector(area.get('bbox'), 4, 'bbox')
    if bbox[0] >= bbox[2] or bbox[1] >= bbox[3]:
        raise ValueError('bbox must have increasing axes')
    coverage = area.get('coverage')
    if coverage not in ('present', 'partial', 'missing', 'unknown'):
        raise ValueError('coverage must be present, partial, missing or unknown')
    survey = period(area.get('survey_period'), optional=True)
    world, provenance = linework(area.get('edges'), 3, bbox, 3000)
    reasons = []
    if coverage != 'present':
        reasons.append(f'coverage_{coverage}')
    if observation_period is None:
        reasons.append('observation_period_unknown')
    if survey is None:
        reasons.append('survey_period_unknown')
    elif observation_period is not None and (survey[1] < observation_period[0] or survey[0] > observation_period[1]):
        reasons.append('outside_observation_period')
    if len(world) < settings.minimum_edges:
        reasons.append('insufficient_model_edges')
    result = {'id': area_id, 'crs': crs, 'bbox': bbox, 'coverage': coverage,
              'source_id': required_text(area, 'source_id'), 'edition': required_text(area, 'edition'),
              'survey_period': survey, 'coverage_note': area.get('coverage_note'),
              'period_usable': not reasons, 'evidence_limits': reasons, 'geometry_score': None,
              'tested_transforms': 0, 'matched_edge_count': 0, 'view': None, 'model_edges': [],
              'observed_matches': []}
    if not len(world) or not len(observed):
        return result
    fit, tested = best_fit(observed, world, settings)
    result['tested_transforms'] = tested
    if fit is None:
        reasons.append('no_nondegenerate_projection')
        result['period_usable'] = False
        return result
    score, matches, view, projected = fit
    matched = {model for model, _ in matches.values()}
    result.update(geometry_score=score, matched_edge_count=len(matches), view=view,
                  model_edges=[{'points': points.tolist(), 'source_points': source.tolist(),
                                'provenance': ids, 'matched': index in matched}
                               for index, (points, source, ids) in enumerate(zip(projected, world, provenance))],
                  observed_matches=[{'observation_edge': index, 'model_edge': match[0], 'score': match[1]}
                                    for index, match in sorted(matches.items())])
    return result


def compare(payload):
    """Run the same spatial comparison for every configured area."""
    if not isinstance(payload, dict) or not isinstance(payload.get('observation'), dict):
        raise ValueError('configuration requires an observation object')
    observation = payload['observation']
    source_id = required_text(observation, 'source_id')
    source_provenance = observation.get('provenance', {})
    if not isinstance(source_provenance, dict):
        raise ValueError('observation provenance must be an object')
    image_size = numeric_vector(observation.get('image_size'), 2, 'image_size')
    if any(size < 2 or not size.is_integer() for size in image_size):
        raise ValueError('image dimensions must be integers greater than one')
    width, height = map(int, image_size)
    sought = period(observation.get('period'), optional=True)
    settings = Search.parse(payload.get('search', {}))
    observed, provenance = linework(observation.get('edges'), 2, (0, 0, width - 1, height - 1), 80)
    areas = payload.get('areas')
    if not isinstance(areas, list) or not 1 <= len(areas) <= 16:
        raise ValueError('areas must be a list of one to sixteen area objects')
    results = [compare_area(area, observed, sought, settings) for area in areas]
    if len({area['id'] for area in results}) != len(results):
        raise ValueError('area ids must be unique')
    measured = sorted((area for area in results if area['geometry_score'] is not None),
                      key=lambda area: (-area['geometry_score'], area['id']))
    best = measured[0] if measured else None
    margin = best['geometry_score'] - measured[1]['geometry_score'] if len(measured) >= 2 else None
    leaders = [area['id'] for area in measured
               if best['geometry_score'] - area['geometry_score'] < 1e-12]
    reasons = []
    if len(observed) < settings.minimum_edges:
        reasons.append('insufficient_observed_edges')
    if len(measured) < 2:
        reasons.append('insufficient_measurable_candidates')
    if sought is None:
        reasons.append('observation_period_unknown')
    if any(not area['period_usable'] for area in results):
        reasons.append('incomplete_period_comparison')
    if best and (best['geometry_score'] < settings.minimum_score or
                 best['matched_edge_count'] < settings.minimum_edges):
        reasons.append('insufficient_geometry_agreement')
    if margin is not None and margin < settings.minimum_margin:
        reasons.append('insufficient_geometry_margin')
    return {'version': 1, 'projection': 'orthographic_oblique', 'search': asdict(settings),
            'observation': {'source_id': source_id, 'provenance': source_provenance,
                            'image_size': [width, height], 'period': sought,
                            'edges': [{'points': points.tolist(), 'provenance': ids}
                                      for points, ids in zip(observed, provenance)]},
            'status': 'inconclusive' if reasons else 'geometry_distinguishes_candidates',
            'reasons': reasons, 'highest_geometry_score_area': leaders[0] if len(leaders) == 1 else None,
            'highest_geometry_score_areas': leaders,
            'geometry_margin': margin, 'areas': results}


def source_image(path, image_size, expected_digest, embed):
    """Embed a rendered copy so an overlay has no external image dependency."""
    from PIL import Image

    if not path.is_absolute():
        raise ValueError('image_path must be absolute')
    elements_guard(path)
    if path.resolve(strict=True) != path:
        raise ValueError('image_path must be a canonical path')
    image_bytes = plain_file(path).read_bytes()
    digest = hashlib.sha256(image_bytes).hexdigest()
    if expected_digest is not None and digest != expected_digest.lower():
        raise ValueError('source image SHA-256 differs from observation provenance.crop_sha256')
    png = BytesIO()
    with Image.open(BytesIO(image_bytes)) as image:
        if list(image.size) != image_size:
            raise ValueError('source image dimensions differ from image_size')
        if not embed:
            return None, digest
        image.convert('RGB').save(png, format='PNG')
    return 'data:image/png;base64,' + base64.b64encode(png.getvalue()).decode('ascii'), digest


def overlay(report, area, image_data=None):
    width, height = report['observation']['image_size']
    svg = ET.Element('svg', xmlns='http://www.w3.org/2000/svg', viewBox=f'0 0 {width} {height}')
    ET.SubElement(svg, 'title').text = area['id']
    ET.SubElement(svg, 'desc').text = ('Blue: observed and matched. Orange: observed and unmatched. '
                                       'Green: projected and matched. Grey: projected and unmatched.')
    ET.SubElement(svg, 'rect', width=str(width), height=str(height), fill='#141414')
    if image_data:
        ET.SubElement(svg, 'image', width=str(width), height=str(height), href=image_data, opacity='0.68')
    matched = {match['observation_edge'] for match in area['observed_matches']}
    styles = [(area['model_edges'], 'model', '#36e188', '#c4c9ce', 3),
              (report['observation']['edges'], 'observed', '#52bdff', '#ff9d47', 2)]
    for edges, label, agreement, conflict, width in styles:
        group = ET.SubElement(svg, 'g', id=label, fill='none')
        for index, edge in enumerate(edges):
            (x1, y1), (x2, y2) = edge['points']
            fits = edge.get('matched', index in matched)
            line = ET.SubElement(group, 'line', x1=f'{x1:.3f}', y1=f'{y1:.3f}',
                                 x2=f'{x2:.3f}', y2=f'{y2:.3f}', stroke=agreement if fits else conflict,
                                 opacity='1' if label == 'observed' or fits else '0.5',
                                 **{'stroke-width': str(width), 'vector-effect': 'non-scaling-stroke'})
            ET.SubElement(line, 'title').text = ', '.join(item['id'] for item in edge['provenance'])
    return ET.tostring(svg, encoding='utf-8', xml_declaration=True)


def already_published(path, content):
    """Verify a prior output from an interrupted or repeated identical run."""
    plain_file(path)
    try:
        if path.read_bytes() != content:
            raise FileExistsError(f'File exists with conflicting contents: {path}')
    except FileNotFoundError:
        return False
    return True


def publish_output(path, content):
    """Publish a complete file exclusively, including concurrent replays."""
    with NamedTemporaryFile(dir=path.parent, prefix=f'.{path.name}.') as temporary:
        temporary.write(content)
        temporary.flush()
        os.fsync(temporary.fileno())
        try:
            os.link(temporary.name, path)
        except FileExistsError:
            if not already_published(path, content):
                raise
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', type=Path)
    parser.add_argument('report', type=Path)
    parser.add_argument('--overlays', action='store_true', help='write one SVG per configured area alongside the report')
    args = parser.parse_args(argv)
    try:
        output = work_root(args.report.parent) / args.report.name
        input_path = args.input.absolute()
        elements_guard(input_path)
        if input_path.resolve(strict=True) != input_path:
            raise ValueError('input must be a canonical path')
        input_bytes = plain_file(input_path).read_bytes()
        payload = json.loads(input_bytes)
        report = compare(payload)
        report['input_sha256'] = hashlib.sha256(input_bytes).hexdigest()
        artifacts = []
        image_data = None
        image_path = payload['observation'].get('image_path')
        expected_digest = report['observation']['provenance'].get('crop_sha256')
        if expected_digest is not None:
            if not isinstance(expected_digest, str) or not re.fullmatch(r'[0-9a-fA-F]{64}', expected_digest):
                raise ValueError('observation provenance.crop_sha256 must contain 64 hexadecimal digits')
            if not image_path:
                raise ValueError('image_path is required to verify observation provenance.crop_sha256')
        if image_path and (args.overlays or expected_digest is not None):
            image_data, digest = source_image(Path(image_path), report['observation']['image_size'],
                                              expected_digest, args.overlays)
            report['observation']['image_sha256'] = digest
        if args.overlays:
            for index, area in enumerate(report['areas'], start=1):
                path = output.with_name(f'{output.stem}-area-{index:02}.svg')
                area['overlay_file'] = path.name
                artifacts.append((path, overlay(report, area, image_data)))
        artifacts.append((output, (json.dumps(report, indent=2, allow_nan=False) + '\n').encode('utf-8')))
        pending = [(path, content) for path, content in artifacts if not already_published(path, content)]
        for path, content in pending:
            publish_output(path, content)
    except (OSError, OverflowError, TypeError, ValueError) as error:
        parser.error(str(error))


if __name__ == '__main__':
    main()
