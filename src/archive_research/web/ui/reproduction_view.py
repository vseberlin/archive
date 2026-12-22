"""Staff view for comparisons between an original and its reproduction."""
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db import DatabaseError
from django.http import Http404, HttpResponse
from django.shortcuts import render
from django.views.decorators.http import require_GET

from ..access import operator
from ..search import reproduction_search
from .workbench import shell_context


@login_required
@require_GET
def search(request):
    operator(request)
    if not shell_context(request)['workbench_enabled']:
        raise Http404()
    keys = request.GET.getlist('quelle')
    if len(keys) != 1 or len(keys[0]) > 1024 or '\x00' in keys[0]:
        raise Http404()
    key = keys[0]
    if not key.startswith(('tfa:catalogue.objects:', 'wf-sender:region:')):
        raise Http404()
    if not reproduction_search._LOCK.acquire(blocking=False):
        return HttpResponse('Eine Bildsuche läuft bereits. Bitte gleich erneut versuchen.', status=429)
    try:
        context = reproduction_search._results(key, key.startswith('wf-sender:'))
        panel = settings.PROJECT.get('reproduction_panel') or {}
        context.update(has_panel=bool(panel), has_reverse=bool(panel.get('reverse_report')))
    except (ValueError, DatabaseError):
        return HttpResponse('Der Suchindex oder seine Belege müssen erneut geprüft werden.', status=503)
    finally:
        reproduction_search._LOCK.release()
    return render(request, 'research_web/reproduction_search.html', context)
