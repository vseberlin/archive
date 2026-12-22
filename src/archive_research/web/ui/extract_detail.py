"""Staff evidence detail. All queries go through the archive search."""
import json

from django.contrib.auth.decorators import login_required
from django.db import DatabaseError, connections
from django.http import Http404
from django.shortcuts import render
from django.views.decorators.http import require_GET

from archive_research.unit_config import UNIT_FOLDERS
from ..access import operator
from ..links import _url, search_origin, with_origin
from ..research.page_readings import KINDS, excerpt_scan, reading_url
from ..search import historical
from .workbench import archive_query, shell_context


@login_required
@require_GET
def workbench_extracts(request):
    operator(request)
    if not shell_context(request)['workbench_enabled']:
        raise Http404()
    unit = request.GET.get('unit', '')
    query = request.GET.get('q', '').strip()
    key = request.GET.get('key', '')
    if (unit and unit not in UNIT_FOLDERS) or len(query) > 160 or len(key) > 4096 or '\x00' in query + key:
        raise Http404()
    if not key:
        return archive_query(request)
    origin = search_origin(request.GET) or dict(q=query, unit=unit)
    context = {'unit': unit, 'query': query, 'return_url': _url('archive_research', **origin)}
    try:
        with connections['workbench'].cursor() as cursor:
            if not unit or not key.startswith(unit + ':'):
                raise Http404()
            kind = key.split(':', 2)[1]
            if not (kind.startswith('extract.') or kind == 'passage'):
                raise Http404()
            cursor.execute(f"""
                SELECT search_text, COALESCE(payload->'result'->>'path', payload->'source'->>'path'),
                       payload->'source'->>'path', payload->'result'->>'sha256',
                       payload->'content'->'assessment'->'lines',
                       CASE WHEN kind='extract.ocr_excerpt' THEN payload::text END
                FROM workbench.record WHERE (unit,kind,record_key)=(%s,%s,%s)
                  AND ({historical.TEXT_SQL})
            """, [unit, kind, key])
            row = cursor.fetchone()
            if not row:
                raise Http404()
            lines = json.loads(row[4]) if isinstance(row[4], str) else row[4]
            if kind in KINDS:
                context['reading'] = reading_url(key)
            if kind == 'extract.ocr_excerpt':
                context['excerpt'] = json.loads(row[5])
                context['scan'] = excerpt_scan(unit, context['excerpt'])
                prior = _url('workbench_extracts', unit=unit, key=context['excerpt']['prior_record'])
                context['prior_url'] = with_origin(prior, origin)
            context.update(detail=True, kind=kind, text=row[0], result_path=row[1],
                           source_path=row[2], sha256=row[3], lines=lines)
    except DatabaseError:
        context['offline'] = True
    return render(request, 'research_web/extract_detail.html', context,
                  status=503 if context.get('offline') else 200)
