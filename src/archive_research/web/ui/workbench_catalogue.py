"""Staff entry points for imported catalogues and finding aids."""

from pathlib import PurePosixPath
from urllib.parse import urlencode

from django.contrib.auth.decorators import login_required
from django.db import DatabaseError, connections, transaction
from django.http import Http404
from django.shortcuts import render
from django.views.decorators.http import require_GET

from archive_research.identity import valid_uid
from archive_research.unit_config import catalogue, label
from archive_research.workbench_inputs import _key

from ..search import archive_search, historical
from . import workbench_media
from ..access import operator
from .workbench import archive_query, shell_context
from ..links import _media_url, _url, search_origin, with_origin


PAGE_SIZE = 24
MAX_PAGE = 1000


def _units(*, overview=False):
    rows = archive_search.coverage(details=False)
    finding_units = [r['unit'] for r in rows if r['catalogue'] or r['paths'] or r.get('catalogue_records')]
    totals = archive_search.finding_counts(finding_units) if overview else {}
    entries = []
    for row in rows:
        unit = row['unit']
        entry = dict(key=unit,label=label(unit))
        if overview:
            count = totals.get(unit)
            if count:
                noun = {'issue':'Ausgaben','photo':'Fotoeinträge'}.get(catalogue(unit),'Einträge')
                info = [f'{count} {noun}']
                if row['payload'].get('page'):
                    info.append(f"{row['payload']['page']} Seiten")
                entry['url'] = _url('workbench_catalogue',unit=unit)
            else:
                info = ['Bild- und Textsuche' if row['views'] else 'Textsuche']
                entry['url'] = _url('archive_research',unit=unit)
            entry['summary'] = ' · '.join(info)
        entries.append(entry)
    return entries


@login_required
@require_GET
def workbench_home(request):
    operator(request)
    # Bookmarked start URLs open the same archive workspace.
    from .intake import intake
    return intake(request)


def _references(row):
    previews, documents, access_pdfs, filenames = [], [], [], []
    for file in row['files']:
        meta = file['payload']
        if not historical.file_allowed(row['unit'], meta):
            continue
        filename = PurePosixPath(meta.get('source_path') or '').name
        if filename:
            filenames.append(filename)
        fmt = workbench_media.finding_format(row['unit'],meta)
        if not fmt:
            continue
        key, revision = file['key'], file['revision']
        link = dict(url=_media_url('finding-file',key,revision),name=filename)
        if fmt == 'image':
            previews.append(dict(link,thumb=_media_url('finding-thumb',key,revision)))
        elif meta['role'] == 'access_derivative':
            access_pdfs.append(link)
        else:
            documents.append(link)
    return dict(previews=previews, documents=access_pdfs or documents, filenames=filenames)


def _objects(unit, query, offset):
    results = []
    rows = archive_search.result_page(query, unit, offset, catalogue_only=True, size=PAGE_SIZE)
    archive_search.finding_files(rows)
    for row in rows:
        slug, key = row['unit'], row['key']
        obj = row['kind'] == 'catalogue.objects'
        meta = row['payload']['metadata' if obj else 'content']
        photo = obj and archive_search.photo_eligible(row)
        uid = row['payload'].get('uid')
        hit = archive_search.describe(row,query)
        references = _references(row) if not obj else {}
        if photo and meta.get('access_relative_path') and row.get('revision_hash'):
            references['thumb'] = _media_url('photo-thumb',key,row['revision_hash'])
        results.append(dict(unit_name=label(slug), key=key, inventory=meta.get('inventory') or meta.get('record_key') or '',
                            finding=not obj, **references,
                            title=meta.get('title') or hit.get('filename'), physical_inventory=obj and catalogue(slug)=='photo',
                            uid=uid if valid_uid(uid) else None, photo=photo,
                            snippet=hit['snippet'] if query and hit['snippet']!=meta.get('title') else '',
                            object_url=hit['original'] if obj and catalogue(slug) else hit['url'],
                            open_label='Foto prüfen' if photo else 'Blätter öffnen' if obj and catalogue(slug)=='issue'
                                       else 'Katalogeintrag öffnen' if obj else 'Findmittel öffnen'))
    return results


def _tfa_details(cursor, key):
    cursor.execute(f"""
        SELECT payload->'metadata'->>'inventory', payload->'metadata'->>'title',
               payload->'metadata'->>'object_type', payload->'metadata'->>'date_text', payload->>'uid',
               COALESCE(payload->'metadata'->>'master_relative_path', '') <> ''
        FROM workbench.record
        WHERE unit = 'tfa' AND kind = 'catalogue.objects' AND record_key = %s
          AND ({historical.OBJECT_SQL})
    """, [key])
    row = cursor.fetchone()
    if row:
        record = dict(zip(('inventory', 'title', 'object_type', 'date', 'uid', 'photo'), row))
        if not valid_uid(record['uid']):
            record['uid'] = None
        return record
    return None


def _issue_pages(cursor, issue_key, offset):
    cursor.execute(f"""
        SELECT payload->'metadata'->>'inventory', payload->'metadata'->>'title'
        FROM workbench.record
        WHERE unit = 'wf-sender' AND kind = 'catalogue.objects' AND record_key = %s
          AND ({historical.OBJECT_SQL})
    """, [issue_key])
    issue = cursor.fetchone()
    if issue is None:
        return None, []
    cursor.execute(f"""
        SELECT record_key, (payload->'source'->>'page')::int, payload->>'page_key'
        FROM workbench.record
        WHERE unit = 'wf-sender' AND kind = 'page' AND payload->>'object_key' = %s
          AND {historical.visual_sql('record')}
        ORDER BY (payload->'source'->>'page')::int, record_key
        LIMIT %s OFFSET %s
    """, [issue_key, PAGE_SIZE + 1, offset])
    pages = [
        {'key': key, 'leaf': leaf, 'passage': _key('wf-sender', 'passage', 'native', page_key)}
        for key, leaf, page_key in cursor.fetchall()
    ]
    cursor.execute(f"""
        SELECT record_key FROM workbench.record
        WHERE unit = 'wf-sender' AND kind = 'passage' AND record_key = ANY(%s) AND {historical.TEXT_SQL}
    """, [[page['passage'] for page in pages]])
    passages = {key for key, in cursor.fetchall()}
    for page in pages:
        if page['passage'] not in passages:
            page['passage'] = None
    return {'inventory': issue[0], 'title': issue[1]}, pages


@login_required
@require_GET
def workbench_catalogue(request, *, catalogue_scope=False):
    operator(request)
    if not shell_context(request)['workbench_enabled']:
        raise Http404()
    unit = request.GET.get('unit', '').strip()
    query = request.GET.get('q', '')[:160].replace('\x00', '').strip()
    issue_key = request.GET.get('issue', '')[:512].replace('\x00', '')
    record_key = request.GET.get('record', '')[:512].replace('\x00', '') if not issue_key else ''
    if not (issue_key or record_key or catalogue_scope) and (query or request.GET.get('scope')):
        return archive_query(request)
    if issue_key:
        unit = 'wf-sender'
    elif record_key:
        unit = 'tfa'
    try:
        page = min(MAX_PAGE, max(1, int(request.GET.get('page', '1')[:10])))
    except ValueError:
        page = 1
    offset = (page - 1) * PAGE_SIZE
    context = {'unit': unit, 'unit_label': label(unit), 'query': query, 'catalogue_scope': catalogue_scope, 'issue_key': issue_key, 'record_key': record_key, 'page': page}
    try:
        with transaction.atomic(using='workbench'), connections['workbench'].cursor() as cursor:
            cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
            if record_key:
                context['record'] = _tfa_details(cursor, record_key)
                rows = []
            elif issue_key:
                issue, rows = _issue_pages(cursor, issue_key, offset)
                context['issue'] = issue
            else:
                context['units'] = _units()
                if unit and not any(u['key']==unit for u in context['units']):
                    raise Http404()
                rows = _objects(unit, query, offset)
    except DatabaseError:
        context['offline'] = True
    else:
        arguments = {'unit': unit, 'q': query}
        if origin := search_origin(request.GET):
            context['return_url'] = _url('archive_research', **origin)
        if catalogue_scope:
            arguments['scope'] = 'catalogue'
            for row in rows:
                row['object_url'] = with_origin(row['object_url'], dict(arguments, page=page))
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
