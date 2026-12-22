"""Join offline geometric checks to displayed pairs after retrieval."""
import json

from django.conf import settings
from django.http import Http404


def saved_pairs():
    from ..ui.incoming import _bound
    config = settings.PROJECT.get('reproduction_panel') or {}
    if not config.get('geometry_report'):
        return {}
    try:
        report = json.loads(_bound(config['geometry_report'], config['geometry_report_sha256']))
        if report['panel_sha256'] != [config['report_sha256'], config['reverse_report_sha256']]:
            return {}
        pairs = {(r['photo'], r['crop']): r for r in report['pairs']}
        return pairs if len(pairs) == len(report['pairs']) else {}
    except (Http404, KeyError, TypeError, ValueError, OSError):
        # A missing optional snapshot must not block source review.
        return {}


def evidence(pairs, photo, crop, master, raster, *, reverse=False):
    pair = pairs.get((photo, crop))
    if not pair or not master or not raster:
        return None
    if (pair.get('master'), pair.get('raster')) != (
            master.removeprefix('sha256:'), raster.removeprefix('sha256:')):
        return None
    primary, other = ('reverse', 'forward') if reverse else ('forward', 'reverse')
    check = pair.get('trial') or pair.get(primary) or pair.get(other)
    if not check:
        return None
    return dict(check=check, trial=bool(pair.get('trial')), to_crop=pair.get('to_crop'),
                to_photo=pair.get('to_photo'))
