"""Prepare the sky-facing edge of a registered binary preview mask for roof review."""
import argparse
from itertools import groupby
import json
from pathlib import Path

from archive_research.common import work_root
from archive_research.contracts import require
from archive_research.storage import target


MAX_POINTS = 4096


def line_points(points, source_size):
    require(isinstance(points, list) and 2 <= len(points) <= MAX_POINTS,
            'Each trace segment needs two or more points.')
    for index, point in enumerate(points):
        require(isinstance(point, list) and len(point) == 2 and all(
            type(value) in (int, float) and 0 <= value < limit
            for value, limit in zip(point, source_size)
        ), 'Each point must be inside the source image.')
        require(index == 0 or point != points[index - 1], 'A segment has consecutive identical points.')


def validate_profile_lines(lines, source_size):
    require(isinstance(lines, list) and len(lines) <= 128, 'Invalid frozen polylines.')
    count = 0
    for points in lines:
        line_points(points, source_size)
        count += len(points)
        require(count <= MAX_POINTS, 'Frozen profile has too many points.')


def roof_profile(mask, source_size):
    import numpy as np
    if mask.ndim != 2 or not np.isin(mask, (0, 255)).all():
        raise ValueError('Expected a full-frame binary grayscale mask (0/255)')
    h, w = mask.shape
    sx, sy = source_size[0] / w, source_size[1] / h
    rows = np.argmax(mask, axis=0)
    columns = np.flatnonzero(mask.any(axis=0))
    lines = []

    def mapped(x, y):
        return [round((x + .5) * sx - .5, 5), round((y + .5) * sy - .5, 5)]

    def append(points, p):
        if points and points[-1] == p:
            return
        if len(points) >= 2:
            a, b = points[-2:]
            if (a[0] == b[0] == p[0]) or (a[1] == b[1] == p[1]):
                points[-1] = p
                return
        points.append(p)

    def finish(points):
        if len(points) == 1:
            # A one-column silhouette still covers a finite strip in the source.
            x, y = points[0]
            points = [[max(0, x-sx/2), y], [min(source_size[0]-1, x+sx/2), y]]
        if points:
            lines.append(points)

    for _, group in groupby(enumerate(columns.tolist()), lambda ix: ix[1]-ix[0]):
        points = []
        previous = None
        for _, x in group:
            y = int(rows[x])
            if previous is not None and y != previous:
                lo, hi = sorted((y, previous))
                # Represent the actual vertical face of a step where foreground
                # connects. Leave a break between disconnected silhouette pieces.
                high_column = x if y < previous else x-1
                if mask[lo:hi, high_column].all():
                    append(points, mapped(x-.5, previous))
                    append(points, mapped(x-.5, y))
                else:
                    finish(points)
                    points = []
            append(points, mapped(x, y))
            previous = y
        finish(points)
    validate_profile_lines(lines, source_size)
    return lines


def main():
    from PIL import Image
    import numpy as np
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('mask', type=Path)
    p.add_argument('source_width', type=int)
    p.add_argument('source_height', type=int)
    p.add_argument('output', type=Path)
    args = p.parse_args()
    source_size = args.source_width, args.source_height
    if not all(1 < dimension <= 60_000 for dimension in source_size):
        p.error('Source dimensions must be between 2 and 60000 pixels')
    try:
        output = target(work_root(args.output.parent), args.output.name)
        with Image.open(args.mask) as image:
            lines = roof_profile(np.array(image), source_size)
        payload = json.dumps({'profiles': [{'id': 'frozen', 'label': 'Extractor', 'roof': lines}]},
                             allow_nan=False) + '\n'
        with output.open('x', encoding='utf-8') as handle:
            handle.write(payload)
    except (ValueError, OSError) as exc:
        p.error(str(exc))


if __name__ == '__main__':
    main()
