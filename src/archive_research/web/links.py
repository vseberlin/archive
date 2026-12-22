"""Stable workbench links for bound evidence across all views."""
from urllib.parse import urlencode

from django.urls import reverse

from archive_research.unit_config import UNIT_FOLDERS


def _url(name, **params):
    fields = {k: v for k, v in params.items() if v}
    return reverse(name) + ('?' + urlencode(fields) if fields else '')


def _media_url(kind, key, revision=None):
    params = {'key': key}
    if revision:
        params['revision'] = revision
    return reverse('workbench_media', args=(kind,)) + '?' + urlencode(params)


def search_origin(params):
    """Only reconstruct local search URLs. A missing from_unit means all collections."""
    q = params.get('from_q', '')
    unit = params.get('from_unit', '')
    page = params.get('from_page', '1')
    scope = params.get('from_scope', '')
    if (len(q) > 160 or '\x00' in q or (unit and unit not in UNIT_FOLDERS)
            or not page.isascii() or not page.isdigit() or len(page) > 4
            or not 1 <= int(page) <= 1000 or scope not in ('', 'catalogue')
            or not (q or scope)):
        return {}
    return dict(q=q, unit=unit, page=int(page), scope=scope,
                wortteil='1' if not scope and params.get('from_wortteil') == '1' else '')


def with_origin(url, origin):
    if not origin or not url:
        return url
    params = {'from_' + k: v for k, v in origin.items() if v}
    return url + ('&' if '?' in url else '?') + urlencode(params)
