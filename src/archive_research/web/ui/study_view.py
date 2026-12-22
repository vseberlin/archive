"""HTTP entry point for the shared photo study."""
import json

from django.contrib.auth.decorators import login_required
from django.db import DatabaseError, connections, transaction
from django.http import Http404, JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_http_methods

from archive_research.common import require
from ..access import operator
from ..history import authored, study_findings as findings
from ..history.workbench_reviews import ReviewConflict
from ..research import photo_study, photo_leads, research_assistant, research_links
from .workbench import shell_context


def _assistant(data):
    # Release the read-only snapshot before starting the external call.
    with transaction.atomic(using='workbench'), connections['workbench'].cursor() as cur:
        cur.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        cur.execute("SET LOCAL statement_timeout = '10s'")
        findings.plan()
        rows = findings.history(authored.Journal('entities').read())
        if data['revision'] != len(rows):
            raise ReviewConflict('Changed study')
        resolve = photo_study.current_evidence()
        rows = findings.reopen(rows, resolve)
        state = rows[-1]['state'] if rows else findings.initial()
        packet = research_assistant.packet(data, resolve, state)
    result, status = research_assistant.suggest(packet)
    return JsonResponse(result, status=status, headers={'Cache-Control':'no-store'})


@login_required
@require_http_methods(['GET','POST'])
def study(request, *, photo_key=None, photo_only=False):
    operator(request)
    if not shell_context(request)['workbench_enabled'] or not authored.enabled():
        raise Http404
    try:
        root = photo_key if photo_key is not None else request.GET.get('item','')
        if 'item' in request.GET:
            root = findings.clean(root,1024)
        if photo_only:
            require(root, 'Missing photograph')
        if request.method == 'POST':
            require(request.content_type == 'application/json' and len(request.body) < 64000, 'Invalid action')
            command = json.loads(request.body)
            require(isinstance(command,dict), 'Invalid action')
            if command.get('action') == 'assist':
                require(not root, 'Assistant unavailable')
                return _assistant(command)
            case = photo_study._case_for(root) if root else None
            result = findings.commit(command, request.user.get_username(), photo_study.current_evidence(case),
                                     case=case if case and case.get('photo_study') else None)
            return JsonResponse(dict(result, backup_failed=authored.backup_failed.get()))
        with transaction.atomic(using='workbench'), connections['workbench'].cursor() as cur:
            cur.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
            cur.execute("SET LOCAL statement_timeout = '30s'")
            if 'marks' in request.GET:
                return photo_study._positions(request)
            journal = authored.Journal('entities').read()
            case = photo_study._case_for(root, journal)
            if request.GET.get('method') == 'Lokal':
                cur.execute("SET LOCAL statement_timeout = '12s'")
            if 'method' in request.GET or 'candidate' in request.GET:
                resolve = photo_study.current_evidence(case)
                rows = findings.reopen(findings.history(journal, case), resolve)
                state = rows[-1]['state'] if rows else findings.initial()
                if 'candidate' in request.GET:
                    # Reopen one excluded result on demand, even after a reload.
                    key = findings.clean(request.GET['candidate'],1024)
                    index = next((i for i in reversed(range(len(rows)))
                                  if rows[i]['action']=='ignore' and rows[i]['key']==key), None)
                    require(index is not None, 'Unknown exclusion')
                    prior = findings.reopen(rows, resolve, index)[index]['state']['ignored'][key]
                    item = resolve(key)
                    if item['revision'] != prior['revision']:
                        raise ReviewConflict('Changed candidate')
                    if prior.get('query'):
                        photo_study._highlight(item,prior['query'])
                    annotated = photo_leads.annotate([item])
                    research_links.study(annotated)
                    return JsonResponse(annotated[0])
                result = photo_study.discovery(case,request.GET['method'],request.GET.get('q',''),
                                   request.GET.get('unit',''),int(request.GET.get('offset',0)),state=state)
                research_links.study(result.get('items', []))
                return JsonResponse(result)
            data = photo_study.workspace(case, journal)
            research_links.study(data['items'])
            return render(request, 'research_web/photo_study.html', {'study':data})
    except ReviewConflict:
        return JsonResponse(dict(error='Stand oder Quelle geändert. Bitte neu laden und prüfen.'), status=409)
    except (ValueError, KeyError, TypeError, OSError, Http404):
        return JsonResponse(dict(error='Eingabe oder Beleg nicht verfügbar. Bitte Auswahl und Stand prüfen.'), status=400)
    except DatabaseError:
        return JsonResponse(dict(error='Datenbankantwort unklar. Vor einem erneuten Versuch bitte neu laden.'), status=503)
