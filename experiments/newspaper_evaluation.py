"""Serve the explicitly selected, self-contained blind annotation packet."""
from hashlib import sha256

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpResponse
from django.views.decorators.http import require_GET

from archive_research.config import extraction_roots
from archive_research.storage import target
from archive_research.web.access import operator


@login_required
@require_GET
def packet(request):
    operator(request)
    binding = settings.PROJECT.get('newspaper_evaluation_packet')
    if not binding:
        raise Http404
    try:
        roots = extraction_roots(settings.PROJECT['extraction_roots'])
        name = binding['name']
        if not isinstance(name, str) or not name.endswith('.html'):
            raise ValueError('Expected an HTML packet')
        data = target(roots.root('artifacts', 'work'), name).read_bytes()
        if sha256(data).hexdigest() != binding['sha256']:
            raise ValueError('Packet changed')
    except (KeyError, ValueError, OSError, TypeError):
        return HttpResponse('The selected evaluation packet is unavailable.', status=503)
    response = HttpResponse(data, content_type='text/html; charset=utf-8')
    response['Content-Security-Policy'] = (
        "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
        "img-src data: blob:; connect-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    )
    return response
