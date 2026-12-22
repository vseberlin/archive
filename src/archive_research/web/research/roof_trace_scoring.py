"""Compare visible roof traces in native pixels and claims over marked horizontal gaps."""
import heapq
import math
from itertools import count


def _point_edge_squared(x, y, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    length_squared = dx * dx + dy * dy
    along = (((x - a[0]) * dx + (y - a[1]) * dy) / length_squared
             if length_squared else 0)
    along = min(1, max(0, along))
    return (a[0] + along * dx - x) ** 2 + (a[1] + along * dy - y) ** 2


def _index(edges):
    """Bounding boxes allow exact nearest-edge queries without a vision dependency."""
    xs = [p[0] for edge in edges for p in edge]
    ys = [p[1] for edge in edges for p in edge]
    bounds = (min(xs), min(ys), max(xs), max(ys))
    if len(edges) <= 12:
        return bounds, edges, ()
    axis = int(bounds[3] - bounds[1] > bounds[2] - bounds[0])
    edges.sort(key=lambda edge: edge[0][axis] + edge[1][axis])
    middle = len(edges) // 2
    return bounds, (), (_index(edges[:middle]), _index(edges[middle:]))


def _distance(x, y, tree):
    sequence = count()
    todo = [(0, next(sequence), tree)]
    best = math.inf
    while todo:
        bound, _, node = heapq.heappop(todo)
        if bound >= best:
            break
        _, edges, children = node
        for a, b in edges:
            best = min(best, _point_edge_squared(x, y, a, b))
        for child in children:
            x0, y0, x1, y1 = child[0]
            lower = max(x0-x, 0, x-x1)**2 + max(y0-y, 0, y-y1)**2
            if lower < best:
                heapq.heappush(todo, (lower, next(sequence), child))
    return math.sqrt(best)


def _merged(intervals):
    result = []
    for lo, hi in sorted(intervals):
        if hi <= lo:
            continue
        if result and lo <= result[-1][1]:
            result[-1] = (result[-1][0], max(hi, result[-1][1]))
        else:
            result.append((lo, hi))
    return result


def _at(a, b, t):
    return [a[i] + t * (b[i] - a[i]) for i in (0, 1)]


def score_trace(trace, profile, tolerance_px):
    edges = [(a, b) for line in profile['roof'] for a, b in zip(line, line[1:])]
    # A single isolated prediction point can be inspected and measures zero width.
    edges.extend((line[0], line[0]) for line in profile['roof'] if len(line) == 1)
    tree = _index(edges) if edges else None
    visible = [s['points'] for s in trace['segments'] if s['kind'] == 'visible']
    total = sum(math.dist(a, b) for line in visible for a, b in zip(line, line[1:]))
    step = max(1, tolerance_px / 3, total / 20000)
    missed = distance_sum = 0.0
    issues = []
    for line in visible:
        run = []
        for a, b in zip(line, line[1:]):
            length = math.dist(a, b)
            if not length:
                continue
            n = math.ceil(length / step)
            for i in range(n):
                midpoint = _at(a, b, (i + 0.5) / n)
                distance = _distance(*midpoint, tree) if tree else math.inf
                if tree:
                    distance_sum += distance * length / n
                if distance > tolerance_px:
                    missed += length / n
                    if not run:
                        run.append(_at(a, b, i / n))
                    run.append(_at(a, b, (i+1) / n))
                elif run:
                    issues.append(_issue('miss', run))
                    run = []
        if run:
            issues.append(_issue('miss', run))
    gaps = _merged((min(p[0] for p in s['points']), max(p[0] for p in s['points']))
                   for s in trace['segments'] if s['kind'] == 'hidden')
    claimed = []
    for left, right in gaps:
        # Clip each frozen path to the gap. Mark every claimed portion in the
        # overlay, while counting overlapping horizontal extents just once.
        for path in profile['roof']:
            run = []
            for a, b in zip(path, path[1:]):
                dx = b[0] - a[0]
                if dx:
                    start, end = sorted(((left-a[0])/dx, (right-a[0])/dx))
                    start, end = max(0, start), min(1, end)
                else:
                    start, end = (0, 1) if left < a[0] < right else (1, 0)
                if start < end:
                    first, last = _at(a, b, start), _at(a, b, end)
                    if run and run[-1] != first:
                        issues.append(_issue('hidden', run))
                        run = []
                    if not run:
                        run.append(first)
                    run.append(last)
                    claimed.append(tuple(sorted((first[0], last[0]))))
                elif run:
                    issues.append(_issue('hidden', run))
                    run = []
            if run:
                issues.append(_issue('hidden', run))
    return dict(profile_id=profile['id'], tolerance_px=tolerance_px,
                mean_distance_px=round(distance_sum / total, 2) if tree and total else None,
                within_tolerance_pct=round(max(0, 100 * (1-missed/total)), 2) if total else None,
                missed_length_px=round(missed, 2), visible_length_px=round(total, 2),
                hidden_claimed_px=round(sum(hi-lo for lo, hi in _merged(claimed)), 2),
                hidden_span_px=round(sum(hi-lo for lo, hi in gaps), 2), issues=issues)


def _issue(kind, points):
    return dict(kind=kind, line=points, point=points[len(points)//2] if len(points)>2
                else _at(points[0], points[-1], .5),
                message=('Visible trace outside tolerance' if kind == 'miss'
                         else 'Extractor claims a roof edge within a hidden span'))
