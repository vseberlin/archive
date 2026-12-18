"""Staff search across the projected text of installed research extracts."""
import json

from django.contrib.auth.decorators import login_required
from django.db import DatabaseError, connections
from django.http import Http404
from django.shortcuts import render
from django.views.decorators.http import require_GET

from archive_research.unit_config import UNIT_FOLDERS, label
from .views import operator
from .page_readings import KINDS, reading_url
from .workbench import shell_context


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
    context = {'units': [], 'unit': unit, 'query': query}
    try:
        with connections['workbench'].cursor() as cursor:
            cursor.execute('SELECT unit FROM workbench.unit_import ORDER BY unit')
            context['units'] = [(slug, label(slug)) for (slug,) in cursor.fetchall() if slug in UNIT_FOLDERS]
            if key:
                if not unit or not key.startswith(unit + ':'):
                    raise Http404()
                kind = key.split(':', 2)[1]
                if not (kind.startswith('extract.') or kind == 'passage'):
                    raise Http404()
                cursor.execute("""
                    SELECT search_text, COALESCE(payload->'result'->>'path', payload->'source'->>'path'),
                           payload->'source'->>'path', payload->'result'->>'sha256',
                           payload->'content'->'assessment'->'lines'
                    FROM workbench.record WHERE (unit,kind,record_key)=(%s,%s,%s)
                """, [unit, kind, key])
                row = cursor.fetchone()
                if not row:
                    raise Http404()
                lines = json.loads(row[4]) if isinstance(row[4], str) else row[4]
                if kind in KINDS:
                    context['reading'] = reading_url(key)
                context.update(detail=True, kind=kind, text=row[0], result_path=row[1],
                               source_path=row[2], sha256=row[3], lines=lines)
            elif query:
                cursor.execute("""
                    WITH term AS (SELECT websearch_to_tsquery('german', %s) AS q)
                    SELECT unit, kind, record_key, left(search_text, 240),
                           COALESCE(payload->'content'->'assessment'->>'page_id',
                                    payload->'source'->>'path', payload->'result'->>'path', record_key)
                    FROM workbench.record, term
                    WHERE (starts_with(kind, 'extract.') OR kind = 'passage')
                      AND search_text <> '' AND (%s = '' OR unit = %s)
                      AND querytree(q) <> 'T' AND to_tsvector('german',search_text) @@ q
                    ORDER BY ts_rank_cd(to_tsvector('german',search_text),q,32) DESC,
                             unit, kind, record_key LIMIT 51
                """, [query, unit, unit])
                hits = cursor.fetchall()
                context.update(hits=hits[:50], more=len(hits) > 50)
    except DatabaseError:
        context['offline'] = True
    return render(request, 'research_web/extract_search.html', context,
                  status=503 if context.get('offline') else 200)
