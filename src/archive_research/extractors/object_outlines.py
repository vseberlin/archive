"""Visible outline proposals from an explicit box on an unrotated source image."""
import base64
import importlib.metadata
import math

from ..contracts import Recipe, encoded, require
from ..imaging import RENDER_POLICY


MAX_SOURCE_PIXELS = 80_000_000
MAX_CONTOURS = 2048
MAX_CONTOUR_POINTS = 65_536
BOX_KEYS = ('x', 'y', 'width', 'height')


def _box(value):
    require(isinstance(value, dict) and set(value) == set(BOX_KEYS) and
            all(type(value[key]) is int for key in BOX_KEYS),
            'Supply an integer source-pixel box with x, y, width and height')
    x, y, width, height = (value[key] for key in BOX_KEYS)
    require(x >= 0 and y >= 0 and width > 0 and height > 0, 'Invalid source-pixel box')
    return x, y, x + width, y + height


def _provenance(value):
    require(isinstance(value, dict) and value and len(encoded(value)) <= 4096,
            'Supply bounded provenance for each box or uncertainty region')


def _unknown_shape(region):
    require(isinstance(region, dict) and set(region) in (
        {'box', 'provenance'}, {'polygon', 'provenance'}),
        'Each unknown region requires provenance and one source box or polygon')
    _provenance(region['provenance'])
    if 'box' in region:
        _box(region['box'])
        return
    polygon = region['polygon']
    require(isinstance(polygon, list) and 3 <= len(polygon) <= 256 and
            all(isinstance(point, list) and len(point) == 2 and
                all(type(value) is int and 0 <= value <= MAX_SOURCE_PIXELS for value in point)
                for point in polygon), 'Supply an unknown polygon of 3 to 256 source-pixel vertices')
    twice_area = sum(x * v - y * u for (x, y), (u, v) in zip(polygon, polygon[1:] + polygon[:1]))
    require(twice_area != 0, 'Unknown polygon must enclose an area')


def recipe_for(task):
    defaults = {'dpi': 150, 'clockwise': 0, 'max_edge': 1024, 'padding': .15, 'iterations': 3,
                'unknown_regions': []}
    settings = {**defaults, **task.get('settings', {})}
    require(task.get('region') is None, 'Object outlines require a single explicit source box in settings')
    require(set(settings) == defaults.keys() | {'box', 'box_provenance'},
            'Supply an explicit box and box provenance with supported outline settings')
    _box(settings['box'])
    _provenance(settings['box_provenance'])
    require(type(settings['dpi']) is int and settings['dpi'] == 150 and
            type(settings['clockwise']) is int and settings['clockwise'] == 0,
            'Object outlines use an unrotated native image frame')
    require(type(settings['max_edge']) is int and 64 <= settings['max_edge'] <= 1280 and
            type(settings['iterations']) is int and 1 <= settings['iterations'] <= 6 and
            type(settings['padding']) in (int, float) and 0 <= settings['padding'] <= .5,
            'Invalid outline processing bounds')
    unknown = settings['unknown_regions']
    require(isinstance(unknown, list) and len(unknown) <= 16, 'Supply up to 16 unknown regions')
    for region in unknown:
        _unknown_shape(region)
    return Recipe.create('object-outlines', '1', settings=settings, preparation=RENDER_POLICY,
                         algorithm='opencv-grabcut; fixed seed; exterior context as hard background; '
                                   'supplied unknown pixels excluded after segmentation',
                         mask='binary PNG on bounded contextual crop; source scale and origin supplied',
                         contours='pixel-center chain with parent links on the bounded mask',
                         limits={'source_pixels': MAX_SOURCE_PIXELS, 'contours': MAX_CONTOURS,
                                 'contour_points': MAX_CONTOUR_POINTS},
                         dependencies={name: importlib.metadata.version(name) for name in
                                       ('Pillow', 'numpy', 'opencv-python-headless')})


def validate_page(page, settings):
    require(page.kind in ('image', 'tiff') and page.units == 'pixels',
            'Object outlines require a bound image or TIFF frame')
    require(page.width * page.height <= MAX_SOURCE_PIXELS, 'Image exceeds outline source pixel limit')
    _, _, right, bottom = _box(settings['box'])
    require(right <= page.width and bottom <= page.height, 'Outline box extends outside source frame')
    for region in settings['unknown_regions']:
        if 'box' in region:
            _, _, right, bottom = _box(region['box'])
            require(right <= page.width and bottom <= page.height, 'Unknown box extends outside source frame')
        else:
            require(all(x <= page.width and y <= page.height for x, y in region['polygon']),
                    'Unknown polygon extends outside source frame')


def _prepared_box(box, crop, size):
    """Select analysis pixels by their centers in the half-open source box."""
    x0, y0, x1, y1 = crop
    width, height = size
    left, top, right, bottom = box

    def index(point, start, extent, count):
        return max(0, min(count, math.ceil((point - start) * count / extent - .5)))

    return (index(left, x0, x1 - x0, width), index(top, y0, y1 - y0, height),
            index(right, x0, x1 - x0, width), index(bottom, y0, y1 - y0, height))


def _unknown_mask(unknown, crop, size, cv2, np):
    width, height = size
    mask = np.zeros((height, width), dtype=np.uint8)
    x0, y0, x1, y1 = crop
    for region in unknown:
        if 'box' in region:
            left, top, right, bottom = _prepared_box(_box(region['box']), crop, size)
            mask[top:bottom, left:right] = 1
        else:
            vertices = [((x - x0) * width / (x1 - x0) - .5,
                         (y - y0) * height / (y1 - y0) - .5) for x, y in region['polygon']]
            # Four subpixel bits keep even a distant vertex within int32.
            fixed = np.rint(np.asarray(vertices) * 16).astype(np.int32)
            cv2.fillPoly(mask, [fixed], 1, shift=4)
    return mask.astype(bool)


def _segment(image, candidate, unknown, iterations, cv2, np):
    eligible = candidate & ~unknown
    if np.count_nonzero(candidate) < 5 or not eligible.any():
        return np.zeros_like(candidate), 'unresolved', 'Too few eligible box pixels at the analysis resolution.'
    if np.count_nonzero(~candidate) < 5:
        return np.zeros_like(candidate), 'unresolved', 'Too few exterior context pixels to initialize GrabCut.'
    if not np.any(image != image[0, 0]):
        return np.zeros_like(candidate), 'unresolved', 'The contextual crop has no pixel contrast.'
    labels = np.full(candidate.shape, cv2.GC_BGD, dtype=np.uint8)
    labels[candidate] = cv2.GC_PR_FGD
    background, foreground = (np.zeros((1, 65), dtype=np.float64) for _ in range(2))
    cv2.setRNGSeed(0)
    cv2.grabCut(image, labels, None, background, foreground, iterations, cv2.GC_INIT_WITH_MASK)
    segmented = (labels == cv2.GC_FGD) | (labels == cv2.GC_PR_FGD)
    # Treating an occluded strip as training background can teach GrabCut
    # the object's own colour as background. Mask it out after inference.
    visible = eligible & segmented
    if np.array_equal(segmented, candidate):
        return visible, 'unresolved', 'GrabCut retained the entire supplied box before excluding unknown areas.'
    if not visible.any():
        return visible, 'empty', 'GrabCut returned no foreground pixels.'
    return visible, 'proposed', None


def _contours(mask, crop, cv2):
    rings, hierarchy = cv2.findContours(mask, cv2.RETR_TREE, cv2.CHAIN_APPROX_SIMPLE)
    if not rings:
        return [], False
    if len(rings) > MAX_CONTOURS or sum(len(ring) for ring in rings) > MAX_CONTOUR_POINTS:
        return [], True
    height, width = mask.shape
    left, top, right, bottom = crop
    depths, records = [], []
    for index, ring in enumerate(rings):
        parent = int(hierarchy[0, index, 3])
        depth = 0 if parent == -1 else depths[parent] + 1
        depths.append(depth)
        records.append({'id': index, 'parent': None if parent == -1 else parent,
                        'kind': 'hole' if depth % 2 else 'outer',
                        'points': [[round(left + (int(x) + .5) * (right - left) / width - .5, 5),
                                    round(top + (int(y) + .5) * (bottom - top) / height - .5, 5)]
                                   for x, y in ring.reshape(-1, 2)]})
    return records, False


def extract(path, page, recipe, scratch=None):
    """Return one bounded mask, visible contours and separately supplied uncertainty."""
    import cv2
    import numpy as np
    from PIL import Image

    settings = recipe.record()['parameters']['settings']
    validate_page(page, settings)
    left, top, right, bottom = box = _box(settings['box'])
    pad_x = math.ceil((right - left) * settings['padding'])
    pad_y = math.ceil((bottom - top) * settings['padding'])
    x0, y0 = max(0, left - pad_x), max(0, top - pad_y)
    x1, y1 = min(page.width, right + pad_x), min(page.height, bottom + pad_y)
    crop = (x0, y0, x1, y1)
    source_width, source_height = x1 - x0, y1 - y0
    factor = min(1, settings['max_edge'] / max(source_width, source_height))
    size = tuple(max(1, round(value * factor)) for value in (source_width, source_height))
    width, height = size
    with Image.open(path) as image:
        require(image.size == (page.width, page.height) and image.mode in ('L', 'RGB'),
                'Object outlines require a native 8-bit grayscale or RGB prepared image')
        with image.resize(size, Image.Resampling.LANCZOS, box=crop) as analysis:
            with analysis.convert('RGB') as rgb:
                pixels = np.asarray(rgb)

    x, y, right_index, bottom_index = _prepared_box(box, crop, size)
    candidate = np.zeros((height, width), dtype=bool)
    candidate[y:bottom_index, x:right_index] = True
    unknown = _unknown_mask(settings['unknown_regions'], crop, size, cv2, np)
    try:
        visible, status, reason = _segment(pixels, candidate, unknown, settings['iterations'], cv2, np)
    except cv2.error as error:
        raise ValueError('OpenCV GrabCut failed: ' + str(error)) from error
    binary = visible.astype(np.uint8) * 255
    ok, png = cv2.imencode('.png', binary)
    require(ok, 'Could not encode the visible mask')
    contours, capped = _contours(binary, crop, cv2)
    touched = []
    if visible.any():
        touched = [edge for edge, pixels_at_edge in (
            ('left', visible[:, x]), ('top', visible[y, :]),
            ('right', visible[:, right_index - 1]), ('bottom', visible[bottom_index - 1, :]))
                   if pixels_at_edge.any()]
    limitations = ['Unreviewed visible-pixel proposal within the supplied box.',
                   'Zero-valued mask pixels show absence of a visible proposal. Supplied unknown geometry takes precedence.']
    if reason:
        limitations.append(reason)
    if capped:
        status = 'unresolved'
        limitations.append('Contour complexity exceeds the bound. Inspect the retained mask.')
    if touched:
        limitations.append('Visible pixels reach the supplied box edge. The object may extend beyond it.')
    feature = {'kind': 'object-outlines', 'status': status, 'source_frame': {
                   'width': page.width, 'height': page.height, 'index': page.index,
                   'units': 'pixels', 'origin': 'top-left'},
               'box': settings['box'], 'box_provenance': settings['box_provenance'],
               'unknown_regions': settings['unknown_regions'],
               'mask': {'encoding': 'base64', 'format': 'png', 'png': base64.b64encode(png).decode('ascii'),
                        'origin': [x0, y0], 'width': width, 'height': height,
                        'source_width': source_width, 'source_height': source_height, 'foreground': 255},
               'contours': contours, 'coverage': {'visible_pixels': int(np.count_nonzero(visible)),
                            'unknown_box_pixels': int(np.count_nonzero(unknown & candidate)),
                            'box_pixels': int(np.count_nonzero(candidate)), 'touched_box_edges': touched},
               'limitations': limitations}
    return (encoded(feature) + '\n').encode(), feature
