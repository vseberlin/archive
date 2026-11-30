"""Source-positioned SIFT features and explicit saved-receipt comparisons."""
import hashlib
import importlib.metadata
from types import SimpleNamespace

from .. import sift
from ..contracts import Recipe, require
from ..imaging import RENDER_POLICY
from ..receipts import read_current


EXTRACTOR = 'sift-features'
ARTIFACT_KIND = 'sift-feature-arrays'
SUFFIX = '.sift.npz'
COORDINATE_CONVENTION = ('OpenCV proxy pixel centers; (0, 0) is the center of the top-left pixel. '
                         'Source coordinates use the top-left pixel edge or PDF page edge as origin.')


def recipe_for(task):
    from ..runner import tool_version

    defaults = {'dpi': 150, 'clockwise': 0, 'threads': 2, 'proxy_edge': sift.DEFAULTS['proxy_edge'],
                'max_features': sift.DEFAULTS['max_features']}
    settings = {**defaults, **task.get('settings', {})}
    require(settings.keys() == defaults.keys(), 'Unknown SIFT setting')
    require(type(settings['dpi']) is int and 72 <= settings['dpi'] <= 600 and
            type(settings['clockwise']) is int and settings['clockwise'] in (0, 90, 180, 270),
            'Invalid SIFT preparation settings')
    require(type(settings['threads']) is int and 1 <= settings['threads'] <= 8 and
            type(settings['proxy_edge']) is int and 256 <= settings['proxy_edge'] <= 4096 and
            type(settings['max_features']) is int and settings['max_features'] == defaults['max_features'],
            'Invalid SIFT processing bounds')
    dependencies = {name: importlib.metadata.version(name) for name in
                    ('Pillow', 'numpy', 'opencv-python-headless')}
    if task['page']['kind'] == 'pdf':
        dependencies['pdftoppm'] = tool_version(['pdftoppm', '-v'])
    return Recipe.create(EXTRACTOR, '1', settings=settings, preparation=RENDER_POLICY,
                         algorithm='opencv-sift', variant='direct', descriptor_dimensions=128,
                         preprocessing='L grayscale of the prepared view; Pillow bicubic thumbnail without enlargement',
                         output='compressed numpy arrays', dependencies=dependencies)


def validate_inputs(roots, work, task, recipe):
    from ..runner import page_from_record

    page = page_from_record(task['page'])
    require(page.units == ('pdf-points' if page.kind == 'pdf' else 'pixels'),
            'SIFT requires original page or frame coordinate units')


def feature_geometry(page, transform, processed_size):
    require(transform is not None and transform.units == 'pixels' and transform.to_source is not None,
            'SIFT requires the prepared pixel-to-source transform')
    width, height = processed_size
    require(0 < width <= transform.width and 0 < height <= transform.height,
            'SIFT proxy dimensions differ from the prepared view')
    sx, sy = transform.width / width, transform.height / height
    a, b, c, d, e, f = transform.to_source
    # Pillow resampling preserves the image edges. Place the center of proxy
    # pixel (x, y) at prepared edge coordinates ((x+.5)*sx, (y+.5)*sy).
    return {'prepared_size': [transform.width, transform.height], 'processed_size': [width, height],
            'source_units': page.units, 'coordinate_convention': COORDINATE_CONVENTION,
            'processed_to_source': [a*sx, b*sy, c + (a*sx + b*sy)/2,
                                    d*sx, e*sy, f + (d*sx + e*sy)/2]}


def extract(image_path, page, transform, recipe):
    from PIL import Image

    settings = recipe.record()['parameters']['settings']
    cv, np = sift.runtime()
    cv.setNumThreads(settings['threads'])
    try:
        with Image.open(image_path) as image:
            require(image.size == (transform.width, transform.height), 'Prepared SIFT image geometry differs')
            detector = cv.SIFT_create(nfeatures=settings['max_features'])
            features = sift.prepared_features(np, detector, image, settings['proxy_edge'])
    except cv.error as error:
        raise ValueError('SIFT feature extraction failed: ' + str(error)) from error
    points, _, shape = features
    geometry = feature_geometry(page, transform, [int(shape[1]), int(shape[0])])
    metadata = {**geometry, 'keypoint_count': len(points), 'descriptor_dimensions': 128,
                'variant': 'direct', 'identity_confirmed': False}
    return sift.encode_arrays(np, features), metadata


def _saved_features(np, roots, work, key):
    row, result, digest = read_current(roots, work, key, verify_source=False, artifact_kinds={ARTIFACT_KIND})
    require(result.recipe.extractor == EXTRACTOR and result.recipe.version == '1' and result.status == 'complete',
            'Select a complete SIFT feature receipt')
    require(len(result.artifacts) == 2 and {a.kind for a in result.artifacts} == {ARTIFACT_KIND, 'processed-page'},
            'Incomplete SIFT feature artifacts')
    artifact = next(a for a in result.artifacts if a.kind == ARTIFACT_KIND)
    data = roots.artifact(artifact).read_bytes()
    require(hashlib.sha256(data).hexdigest() == artifact.sha256, 'SIFT feature artifact changed')
    parameters = result.recipe.record()['parameters']
    features = sift.decode_arrays(np, data, max_edge=parameters['settings']['proxy_edge'])
    points, _, shape = features
    geometry = feature_geometry(result.page, result.transform, [int(shape[1]), int(shape[0])])
    metadata = row['feature']
    require(all(metadata.get(name) == value for name, value in geometry.items()) and
            metadata.get('keypoint_count') == len(points) and metadata.get('descriptor_dimensions') == 128 and
            metadata.get('variant') == parameters['variant'] == 'direct', 'SIFT array receipt metadata differs')
    return features, {'key': key, 'receipt_sha256': digest, 'artifact_sha256': artifact.sha256,
                      'geometry': geometry}


def compare_receipts(roots, work, source_key, target_key):
    """Compare two explicitly selected saved arrays using existing SIFT geometry thresholds."""
    cv, np = sift.matching_runtime()
    source, source_binding = _saved_features(np, roots, work, source_key)
    target, target_binding = _saved_features(np, roots, work, target_key)
    profile = {key: value for key, value in sift.DEFAULTS.items()
               if key not in ('proxy_edge', 'max_features', 'variants')}
    profile['variants'] = ['direct']
    cv.setNumThreads(2)
    try:
        result = sift.compare_features(SimpleNamespace(cv=cv, np=np, profile=profile), source, target)
    except cv.error as error:
        raise ValueError('SIFT feature comparison failed: ' + str(error)) from error
    bindings = {f'{side}_{name}': value for side, binding in
                (('source', source_binding), ('target', target_binding)) for name, value in binding.items()}
    return {**result, **bindings, 'profile': profile, 'opencv': cv.__version__, 'numpy': np.__version__,
            'homography_space': 'source proxy pixel centers to target proxy pixel centers',
            'identity_confirmed': False,
            'limitation': 'Direct-orientation geometry only; drawings, alterations and viewpoints can defeat matching.'}
