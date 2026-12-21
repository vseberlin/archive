"""Open indexed photographs in the workbench. File preparation stays in memory."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
from threading import Lock
from urllib.parse import unquote

from archive_research.unit_config import record_type
from django.contrib.auth.decorators import login_required
from django.db import DatabaseError, connections, transaction
from django.http import Http404, HttpResponse, StreamingHttpResponse
from django.shortcuts import render
from django.template.loader import render_to_string
from django.utils.deprecation import MiddlewareMixin
from django.views.decorators.http import require_http_methods

from . import archive_search, authored, case_preparation, pilot, pilot_findings, workbench_search
from .views import operator
from .workbench import _media_url, _url, shell_context

_LIMIT = 16 * 1024 * 1024
_BUSY = Lock()


class IntakeBodyMiddleware(MiddlewareMixin):
    """Reject multipart before CSRF accesses request.POST and creates temporary files."""
    def process_view(self, request, view, args, kwargs):
        if view is intake and request.method == 'POST':
            if request.content_type != 'application/octet-stream':
                return HttpResponse(status=400)
            length = request.META.get('CONTENT_LENGTH') or '0'
            if not length.isascii() or not length.isdecimal() or len(length) > 10 or int(length) > _LIMIT:
                return HttpResponse(status=413)


def _tools():
    python = os.environ.get('ARCHIVE_INTAKE_PYTHON', '')
    runner = os.environ.get('ARCHIVE_INTAKE_RUNNER', '')
    if Path(python).is_absolute() and Path(runner).is_absolute():
        return python, runner


def _process(data):
    python, runner = _tools()
    env = dict(PATH='/usr/bin:/bin', LANG='C.UTF-8', PYTHONPATH=str(Path(__file__).resolve().parents[2]),
               OPENBLAS_NUM_THREADS='1', OMP_NUM_THREADS='1', HF_HUB_OFFLINE='1', PYTHONNOUSERSITE='1')
    result = subprocess.run([python, '-B', '-P', '-m', 'archive_research.intake_photo', runner],
                            input=data, capture_output=True, timeout=100, check=True, env=env)
    upload = json.loads(result.stdout)
    if upload['sha256'] != hashlib.sha256(data).hexdigest():
        raise ValueError('Different input')
    return upload


def _event(**values):
    return json.dumps(values, ensure_ascii=False) + '\n'


def _stream(item, data, note, purpose='compare'):
    if not _BUSY.acquire(blocking=False):
        yield _event(error='Eine Recherche wird bereits vorbereitet. Bitte gleich erneut versuchen.')
        return
    try:
        upload = None
        if data:
            yield _event(progress='Foto lokal lesen · OCR und Bildmerkmale')
            try:
                upload = _process(data)
            except (OSError, ValueError, KeyError, subprocess.SubprocessError):
                yield _event(error='Foto nicht lesbar oder Verarbeitung fehlgeschlagen. '
                                   'Bitte ein einzelnes JPEG oder PNG bis 32 Megapixel wählen.')
                return
        yield _event(progress='Quelle und vorhandene Lesungen prüfen')
        case = {}
        with transaction.atomic(using='workbench'), connections['workbench'].cursor() as cur:
            cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            cur.execute("SET LOCAL statement_timeout = '12s'")
            for message in case_preparation.prepare(case, item, upload, note, purpose):
                yield _event(progress=message)
            from . import research_links
            research_links.temporary(case)
        yield _event(html=render_to_string('research_web/temporary_results.html', case))
    except (DatabaseError, OSError, ValueError, KeyError, TypeError):
        yield _event(error='Quelle oder Index nicht verfügbar. Bitte den Ausgangsbeleg erneut öffnen.')
    finally:
        _BUSY.release()


@login_required
@require_http_methods(['GET', 'POST'])
def intake(request):
    operator(request)
    if not shell_context(request)['workbench_enabled']:
        raise Http404()
    item = request.GET.get('item', '')
    query = request.GET.get('q', '').strip()
    if (len(query) > 160 or len(item) > 1024 or '\x00' in query + item or (query and item)
            or (item and not (record_type(item)==('photo','catalogue.objects') or record_type(item)[1]=='embedding'))):
        raise Http404()
    if item and authored.enabled():
        key = item
        if record_type(item)[1] == 'embedding':
            vector = archive_search.lookup(item)
            if not vector:
                raise Http404
            key = vector['payload'].get('object_key')
            if key and record_type(key) == ('photo','catalogue.objects'):
                photo = workbench_search.get_photo(key)
                if not photo or photo['digest'] != vector.get('target_revision'):
                    raise Http404
        if key and record_type(key) == ('photo','catalogue.objects'):
            if request.method == 'POST':
                # Old preparation tabs must reopen in the single study view.
                return HttpResponse(status=409 if not request.read(1) else 400)
            return pilot.study(request, photo_key=key)
    if request.method == 'GET':
        context = dict(item=item, query=query, enabled=bool(_tools()), purposes=case_preparation.PURPOSES)
        if query:
            try:
                photos = workbench_search.search_photos(query)
                for photo in photos:
                    photo['thumb'] = _media_url('photo-thumb', photo['key'], photo['digest'])
                context['photos'] = photos
            except DatabaseError:
                context['offline'] = True
        elif not item:
            from .workbench_catalogue import _units
            try:
                context['units'] = _units(overview=True)
            except DatabaseError:
                context['offline'] = True
            if authored.enabled():
                try:
                    recent = pilot_findings.recent(authored.Journal('entities').read())
                    context.update(recent=recent, show_study=not any(r['url']==_url('study') for r in recent))
                except (DatabaseError, OSError, ValueError, KeyError, TypeError):
                    context['history_unavailable'] = True
        return render(request, 'research_web/intake.html', context)
    # A raw, size-bounded body bypasses multipart handlers and their temporary files.
    if request.content_type != 'application/octet-stream' or query:
        return HttpResponse(status=400)
    purpose = request.headers.get('X-Research-Purpose','compare')
    if purpose not in case_preparation.PURPOSES:
        return HttpResponse(status=400)
    note = unquote(request.headers.get('X-Search-Phrase', '')).strip()
    if len(note) > 150 or '\x00' in note or '"' in note:
        return HttpResponse(status=400)
    data = request.read(_LIMIT + 1)
    if len(data) > _LIMIT:
        return HttpResponse(status=413)
    if bool(item) == bool(data) or (data and not _tools()):
        return HttpResponse(status=400)
    return StreamingHttpResponse(_stream(item, data, note, purpose), content_type='application/x-ndjson')
