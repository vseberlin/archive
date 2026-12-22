"""Stable workbench links for bound evidence across all views."""
from urllib.parse import urlencode

from django.urls import reverse


def _url(name, **params):
    fields = {k: v for k, v in params.items() if v}
    return reverse(name) + ('?' + urlencode(fields) if fields else '')


def _media_url(kind, key, revision=None):
    params = {'key': key}
    if revision:
        params['revision'] = revision
    return reverse('workbench_media', args=(kind,)) + '?' + urlencode(params)
