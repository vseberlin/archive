"""Staff entry points for the imported TFA and WF-Sender holdings."""

from urllib.parse import urlencode

from django.contrib.auth.decorators import login_required
from django.db import DatabaseError, connections
from django.http import Http404
from django.shortcuts import render
from django.views.decorators.http import require_GET

from archive_research.identity import valid_uid
from archive_research.workbench_inputs import _key

from .inventory import photo_number
from .views import operator
from .workbench import shell_context


UNITS = {'tfa': 'TFA', 'wf-sender': 'WF-Sender'}
PAGE_SIZE = 24
MAX_PAGE = 1000


def _imported_counts(cursor):
    cursor.execute("""
        SELECT unit, (source_counts->>'catalogue.objects')::int, (source_counts->>'page')::int
        FROM workbench.unit_import WHERE unit = ANY(%s)
    """, [list(UNITS)])
    return {unit: (objects, pages) for unit, objects, pages in cursor.fetchall()}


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
            )
    except DatabaseError:
        context = {'offline': True}
    return render(request, 'research_web/workbench_home.html', context,
                  status=503 if context.get('offline') else 200)


def _objects(cursor, unit, query, offset):
    pattern = query.replace('!', '!!').replace('%', '!%').replace('_', '!_')
    pattern = f'%{pattern}%'
    number = photo_number(query)
    cursor.execute("""
        SELECT unit, record_key, payload->'metadata'->>'inventory', payload->'metadata'->>'title',
               payload->>'uid',
               COALESCE(payload->'metadata'->>'master_relative_path', '') <> ''
        FROM workbench.record
        WHERE kind = 'catalogue.objects' AND unit = ANY(%s)
          AND (%s = '' OR (unit = 'tfa' AND upper(payload->'metadata'->>'inventory') = %s)
                       OR payload->'metadata'->>'inventory' ILIKE %s ESCAPE '!'
                       OR payload->'metadata'->>'title' ILIKE %s ESCAPE '!')
        ORDER BY unit, payload->'metadata'->>'inventory', record_key
        LIMIT %s OFFSET %s
    """, [[unit] if unit else list(UNITS), query, 'TFA-' + number if number else None,
          pattern, pattern, PAGE_SIZE + 1, offset])
    return [
        {'unit_name': UNITS[key], 'key': record_key, 'inventory': inventory, 'title': title,
         'physical_inventory': key == 'tfa', 'uid': uid if valid_uid(uid) else None,
         'photo': key == 'tfa' and has_master,
         'object_url': '?' + urlencode({'unit': key, 'issue' if key == 'wf-sender' else 'record': record_key}),
         'open_label': 'Blätter öffnen' if key == 'wf-sender'
         else ('Foto prüfen' if has_master else 'Katalogeintrag öffnen')}
        for key, record_key, inventory, title, uid, has_master in cursor.fetchall()
    ]


def _tfa_details(cursor, key):
    cursor.execute("""
        SELECT payload->'metadata'->>'inventory', payload->'metadata'->>'title',
               payload->'metadata'->>'object_type', payload->'metadata'->>'date_text', payload->>'uid',
               COALESCE(payload->'metadata'->>'master_relative_path', '') <> ''
        FROM workbench.record
        WHERE unit = 'tfa' AND kind = 'catalogue.objects' AND record_key = %s
    """, [key])
    row = cursor.fetchone()
    if row:
        record = dict(zip(('inventory', 'title', 'object_type', 'date', 'uid', 'photo'), row))
        if not valid_uid(record['uid']):
            record['uid'] = None
        return record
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
