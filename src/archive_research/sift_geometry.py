"""Bounded live geometry from the saved SIFT arrays, using NumPy alone.

The offline OpenCV matcher uses approximate neighbours and forward reprojection
RANSAC. Here the neighbours are exact; acceptance uses the same ratio, consensus,
coverage and symmetric median error thresholds as the offline matcher.
"""
from itertools import combinations
import math

import numpy as np

from .sift import DEFAULTS

# SIFT can retain slightly more features than its requested nfeatures when
# responses tie. Bound exact matching without truncating retained descriptors.
MAX_FEATURES = 4096
MAX_ITERATIONS = 3000
CONFIDENCE = 0.995


def _matched_points(left, right):
    sp, sd, _ = left
    tp, td, _ = right
    distance = sd @ td.T
    distance *= -2
    distance += np.einsum('ij,ij->i', sd, sd)[:, None]
    distance += np.einsum('ij,ij->i', td, td)[None, :]
    np.maximum(distance, 0, out=distance)
    ratio = DEFAULTS['ratio'] ** 2
    forward = distance.argmin(axis=1)
    reverse = distance.argmin(axis=0)
    a = np.arange(len(sd))
    b = np.arange(len(td))
    f_ok = distance[a, forward] < ratio * np.partition(distance, 1, axis=1)[:, 1]
    r_ok = distance[reverse, b] < ratio * np.partition(distance, 1, axis=0)[1]
    pairs = a[f_ok & r_ok[forward] & (reverse[forward] == a)]
    # Several scale/orientation descriptors may represent the same pixel.
    source_used, target_used, distinct = set(), set(), []
    for i in pairs:
        j = forward[i]
        sa, tb = tuple(np.round(sp[i]).astype(int)), tuple(np.round(tp[j]).astype(int))
        if sa not in source_used and tb not in target_used:
            distinct.append(i)
            source_used.add(sa)
            target_used.add(tb)
    ids = np.asarray(distinct, dtype=int)
    return sp[ids].astype(float), tp[forward[ids]].astype(float)


def _cross(a, b, c):
    ab, ac = b - a, c - a
    return ab[0] * ac[1] - ab[1] * ac[0]


def _coverage(points, shape):
    """Convex hull area in the actual proxy image, including its blank margins."""
    coords = np.unique(points, axis=0)
    if len(coords) < 3:
        return 0.0

    def half(sequence):
        hull = []
        for point in sequence:
            while len(hull) >= 2 and _cross(hull[-2], hull[-1], point) <= 0:
                hull.pop()
            hull.append(point)
        return hull[:-1]

    hull = np.asarray(half(coords) + half(coords[::-1]))
    area = abs(np.dot(hull[:, 0], np.roll(hull[:, 1], 1)) -
               np.dot(hull[:, 1], np.roll(hull[:, 0], 1))) / 2
    return float(area / (int(shape[0]) * int(shape[1])))


def _normalize(points):
    center = points.mean(axis=0)
    centered = points - center
    radius = np.sqrt(np.mean(np.sum(centered ** 2, axis=1)))
    if radius <= 1e-8:
        return None, None
    scale = np.sqrt(2) / radius
    transform = np.array([[scale, 0, -scale * center[0]],
                          [0, scale, -scale * center[1]], [0, 0, 1]])
    return centered * scale, transform


def _homography(a, b):
    """Normalized direct linear transformation, rejecting degenerate samples."""
    src, ta = _normalize(a)
    dst, tb = _normalize(b)
    if src is None or dst is None:
        return None
    if len(a) == 4 and any(abs(_cross(*p[list(triple)])) < 1e-4
                           for p in (src, dst) for triple in combinations(range(4), 3)):
        return None
    x, y = src.T
    u, v = dst.T
    one, zero = np.ones(len(a)), np.zeros(len(a))
    system = np.empty((2 * len(a), 9))
    system[::2] = np.column_stack((x, y, one, zero, zero, zero, -u*x, -u*y, -u))
    system[1::2] = np.column_stack((zero, zero, zero, x, y, one, -v*x, -v*y, -v))
    try:
        _, singular, vectors = np.linalg.svd(system, full_matrices=len(a) == 4)
        if singular[7] <= singular[0] * 1e-9:
            return None
        normalized = vectors[-1].reshape(3, 3)
        if np.linalg.cond(normalized) > 1e8:
            return None
        matrix = np.linalg.solve(tb, normalized @ ta)
        return matrix if np.isfinite(matrix).all() else None
    except np.linalg.LinAlgError:
        return None


def _errors(matrix, a, b):
    projected = a @ matrix[:, :2].T + matrix[:, 2]
    with np.errstate(divide='ignore', invalid='ignore', over='ignore'):
        error = np.linalg.norm(projected[:, :2] / projected[:, 2, None] - b, axis=1)
    return np.where(np.isfinite(error), error, np.inf)


def _ransac(a, b):
    rng = np.random.default_rng(0)
    maximum = MAX_ITERATIONS
    best = None
    best_score = (0, -math.inf)
    threshold = DEFAULTS['reprojection']
    for step in range(MAX_ITERATIONS):
        if step >= maximum:
            break
        indices = rng.choice(len(a), 4, replace=False)
        matrix = _homography(a[indices], b[indices])
        if matrix is None:
            continue
        error = _errors(matrix, a, b)
        good = error <= threshold
        count = int(good.sum())
        score = (count, -float(error[good].sum()))
        if score > best_score:
            best, best_score = (matrix, good), score
            probability = (count / len(a)) ** 4
            if probability >= 1:
                break
            if probability > 0:
                maximum = min(maximum, math.ceil(math.log1p(-CONFIDENCE) / math.log1p(-probability)))
    if best is None:
        return None
    matrix, good = best
    refined = _homography(a[good], b[good]) if good.sum() >= 4 else None
    if refined is not None:
        error = _errors(refined, a, b)
        refined_good = error <= threshold
        score = (int(refined_good.sum()), -float(error[refined_good].sum()))
        if score >= best_score:
            return refined, refined_good
    return matrix, good


def verify(left, right):
    """Verify one pair of (points, descriptors, shape) triples without persistence."""
    minimum = DEFAULTS['min_inliers']
    result = dict(method='SIFT', attempted=False, matched=0, inliers=0,
                  supported=False, inlier_ratio=0.0, source_coverage=0.0, target_coverage=0.0)
    for points, descriptors, shape in (left, right):
        if len(points) > MAX_FEATURES:
            return dict(result, reason='feature_limit')
        if (points.shape != (len(points), 2) or descriptors.shape != (len(points), 128)
                or shape.shape != (2,) or not (shape > 0).all()
                or not np.isfinite(points).all() or not np.isfinite(descriptors).all()
                or not np.isfinite(shape).all() or (descriptors < 0).any()):
            raise ValueError('Invalid SIFT arrays')
    if min(len(left[0]), len(right[0])) < minimum:
        return dict(result, reason='insufficient_features')
    a, b = _matched_points(left, right)
    result['matched'] = len(a)
    if len(a) < minimum:
        return dict(result, reason='insufficient_matches')
    result['attempted'] = True
    # Collinear correspondences cannot determine a homography.
    if min(_coverage(a, left[2]), _coverage(b, right[2])) <= 0:
        return dict(result, reason='degenerate_geometry')
    pair = _ransac(a, b)
    if pair is None:
        return dict(result, reason='no_homography')
    matrix, good = pair
    count = int(good.sum())
    if not count:
        return dict(result, reason='no_consensus')
    sc, tc = _coverage(a[good], left[2]), _coverage(b[good], right[2])
    result.update(inliers=count, inlier_ratio=count / len(a), source_coverage=sc, target_coverage=tc)
    try:
        inverse = np.linalg.inv(matrix)
    except np.linalg.LinAlgError:
        return dict(result, reason='singular_homography')
    error = float(max(np.median(_errors(matrix, a[good], b[good])),
                      np.median(_errors(inverse, b[good], a[good]))))
    if np.isfinite(error):
        result['median_symmetric_error'] = error
    result['supported'] = (count >= minimum and result['inlier_ratio'] >= DEFAULTS['min_inlier_ratio']
                           and max(sc, tc) >= DEFAULTS['min_coverage'] and min(sc, tc) >= DEFAULTS['min_other_coverage']
                           and error <= DEFAULTS['reprojection'])
    result['reason'] = 'supported' if result['supported'] else 'weak_geometry'
    return result
