"""Staff entry points for the imported TFA and WF-Sender holdings."""

import json
from urllib.parse import urlencode

from django.contrib.auth.decorators import login_required
from django.db import DatabaseError, connections
from django.http import Http404
from django.shortcuts import render
from django.views.decorators.http import require_GET

from archive_research.workbench_inputs import _key

from .views import operator
from .workbench import shell_context


UNITS = {'tfa': 'TFA', 'wf-sender': 'WF-Sender'}
PAGE_SIZE = 24
MAX_PAGE = 1000
EXAMPLE_CASE = 'R01'


def _imported_counts(cursor):
    cursor.execute("""
        SELECT unit, (source_counts->>'catalogue.objects')::int, (source_counts->>'page')::int
        FROM workbench.unit_import WHERE unit = ANY(%s)
    """, [list(UNITS)])
    return {unit: (objects, pages) for unit, objects, pages in cursor.fetchall()}


def _resume_photo(cursor, key):
    if not isinstance(key, str) or not key.startswith('tfa:catalogue.objects:') or len(key) > 512 or '\x00' in key:
        return None
    cursor.execute("""
        SELECT record_key, payload->'metadata'->>'inventory', payload->'metadata'->>'title'
        FROM workbench.record
        WHERE unit = 'tfa' AND kind = 'catalogue.objects' AND record_key = %s
          AND payload->'metadata'->>'master_relative_path' <> ''
    """, [key])
    row = cursor.fetchone()
    return {'key': row[0], 'inventory': row[1], 'title': row[2]} if row else None


def _example(cursor):
    cursor.execute("""
        SELECT payload->'metadata'->>'title', (payload->'metadata'->'views')::text
        FROM workbench.record WHERE unit = 'wf-sender' AND kind = 'historical_case' AND record_key = %s
          AND payload->'synthetic' = 'false'::jsonb
    """, [_key('wf-sender', 'historical_case', EXAMPLE_CASE)])
    selected = cursor.fetchone()
    if not selected:
        return None
    title, serialized_views = selected
    views = json.loads(serialized_views or '[]')
    items = list(dict.fromkeys(view['item_key'] for view in views if view.get('item_key')))
    cursor.execute("""
        SELECT unit, record_key, payload->'metadata'->>'inventory', payload->'metadata'->>'title'
        FROM workbench.record
        WHERE kind = 'catalogue.objects' AND unit = ANY(%s)
          AND payload->'metadata'->>'inventory' = ANY(%s)
          AND (unit <> 'tfa' OR payload->'metadata'->>'master_relative_path' <> '')
        ORDER BY record_key
    """, [list(UNITS), items])
    photos = {}
    issues = {}
    for unit, key, inventory, caption in cursor.fetchall():
        if unit == 'tfa':
            photos.setdefault(inventory, []).append({'key': key, 'inventory': inventory, 'title': caption})
        else:
            issues[inventory] = key
    issue = next((issues[item] for item in items if item in issues), None)
    return {
        'case': EXAMPLE_CASE, 'title': title,
        'photos': [photos[item][0] for item in items if len(photos.get(item, [])) == 1][:3],
        'issue_url': '?' + urlencode({'unit': 'wf-sender', 'issue': issue}) if issue else None,
    }


@login_required
@require_GET
def workbench_home(request):
    operator(request)
    context = {}
    if not shell_context(request)['workbench_enabled']:
        raise Http404()
    try:
        with connections['workbench'].cursor() as cursor:
            counts = _imported_counts(cursor)
            context.update(
                units=[{'key': key, 'label': label, 'counts': counts.get(key)}
                       for key, label in UNITS.items()],
                example=_example(cursor),
                resume=_resume_photo(cursor, request.session.get('workbench_last_photo')),
            )
    except DatabaseError:
        context = {'offline': True}
    return render(request, 'research_web/workbench_home.html', context,
                  status=503 if context.get('offline') else 200)


def _objects(cursor, unit, query, offset):
    pattern = query.replace('!', '!!').replace('%', '!%').replace('_', '!_')
    pattern = f'%{pattern}%'
    cursor.execute("""
        SELECT unit, record_key, payload->'metadata'->>'inventory', payload->'metadata'->>'title',
               COALESCE(payload->'metadata'->>'master_relative_path', '') <> ''
        FROM workbench.record
        WHERE kind = 'catalogue.objects' AND unit = ANY(%s)
          AND (%s = '' OR payload->'metadata'->>'inventory' ILIKE %s ESCAPE '!'
                       OR payload->'metadata'->>'title' ILIKE %s ESCAPE '!')
        ORDER BY unit, payload->'metadata'->>'inventory', record_key
        LIMIT %s OFFSET %s
    """, [[unit] if unit else list(UNITS), query, pattern, pattern, PAGE_SIZE + 1, offset])
    return [
        {'unit_name': UNITS[key], 'key': record_key, 'inventory': inventory, 'title': title,
         'photo': key == 'tfa' and has_master,
         'object_url': '?' + urlencode({'unit': key, 'issue' if key == 'wf-sender' else 'record': record_key}),
         'open_label': 'Blätter öffnen' if key == 'wf-sender'
         else ('Foto prüfen' if has_master else 'Katalogeintrag öffnen')}
        for key, record_key, inventory, title, has_master in cursor.fetchall()
    ]


def _tfa_details(cursor, key):
    cursor.execute("""
        SELECT payload->'metadata'->>'inventory', payload->'metadata'->>'title',
               payload->'metadata'->>'object_type', payload->'metadata'->>'date_text',
               COALESCE(payload->'metadata'->>'master_relative_path', '') <> ''
        FROM workbench.record
        WHERE unit = 'tfa' AND kind = 'catalogue.objects' AND record_key = %s
    """, [key])
    row = cursor.fetchone()
    if row:
        return dict(zip(('inventory', 'title', 'object_type', 'date', 'photo'), row))
    return None


def _issue_pages(cursor, issue_key, offset):
    cursor.execute("""
        SELECT payload->'metadata'->>'inventory', payload->'metadata'->>'title'
        FROM workbench.record
        WHERE unit = 'wf-sender' AND kind = 'catalogue.objects' AND record_key = %s
    """, [issue_key])
    issue = cursor.fetchone()
    if issue is None:
        return None, []
    cursor.execute("""
        SELECT record_key, (payload->'source'->>'page')::int, payload->>'page_key'
        FROM workbench.record
        WHERE unit = 'wf-sender' AND kind = 'page' AND payload->>'object_key' = %s
        ORDER BY (payload->'source'->>'page')::int, record_key
        LIMIT %s OFFSET %s
    """, [issue_key, PAGE_SIZE + 1, offset])
    pages = [
        {'key': key, 'leaf': leaf, 'passage': _key('wf-sender', 'passage', 'native', page_key)}
        for key, leaf, page_key in cursor.fetchall()
    ]
    cursor.execute("""
        SELECT record_key FROM workbench.record
        WHERE unit = 'wf-sender' AND kind = 'passage' AND record_key = ANY(%s)
    """, [[page['passage'] for page in pages]])
    passages = {key for key, in cursor.fetchall()}
    for page in pages:
        if page['passage'] not in passages:
            page['passage'] = None
    return {'inventory': issue[0], 'title': issue[1]}, pages


@login_required
@require_GET
def workbench_catalogue(request):
    operator(request)
    if not shell_context(request)['workbench_enabled']:
        raise Http404()
    unit = request.GET.get('unit', '')
    unit = unit if unit in UNITS else ''
    query = request.GET.get('q', '')[:160].replace('\x00', '').strip()
    issue_key = request.GET.get('issue', '')[:512].replace('\x00', '')
    record_key = request.GET.get('record', '')[:512].replace('\x00', '') if not issue_key else ''
    if issue_key:
        unit = 'wf-sender'
    elif record_key:
        unit = 'tfa'
    try:
        page = min(MAX_PAGE, max(1, int(request.GET.get('page', '1')[:10])))
    except ValueError:
        page = 1
    offset = (page - 1) * PAGE_SIZE
    context = {'unit': unit, 'query': query, 'issue_key': issue_key, 'record_key': record_key, 'page': page}
    try:
        with connections['workbench'].cursor() as cursor:
            if record_key:
                context['record'] = _tfa_details(cursor, record_key)
                rows = []
            elif issue_key:
                issue, rows = _issue_pages(cursor, issue_key, offset)
                context['issue'] = issue
            else:
                rows = _objects(cursor, unit, query, offset)
    except DatabaseError:
        context['offline'] = True
    else:
        arguments = {'unit': unit, 'q': query}
        if issue_key:
            arguments['issue'] = issue_key
        if page > 1 and not record_key:
            context['prev_url'] = '?' + urlencode({**arguments, 'page': page - 1})
        if len(rows) > PAGE_SIZE and page < MAX_PAGE:
            context['next_url'] = '?' + urlencode({**arguments, 'page': page + 1})
        context['rows'] = rows[:PAGE_SIZE]
    status = 200
    if context.get('offline'):
        status = 503
    elif (issue_key and not context.get('issue')) or (record_key and not context.get('record')):
        status = 404
    return render(request, 'research_web/workbench_catalogue.html', context, status=status)
