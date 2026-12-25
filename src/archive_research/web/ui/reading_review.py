"""Authenticated review of existing page readings and their exact source images."""
from pathlib import Path
import subprocess

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import DatabaseError
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from archive_research.common import ReviewError, require
from archive_research.unit_config import UNIT_FOLDERS, catalogue, label
from ..history import authored, caption_review
from . import baseline
from ..research import page_readings as pages
from ..search.archive_search import coverage
from ..research.baseline_evidence import _render
from ..access import operator
from ..links import _media_url, _url
from .workbench import draft_problem, shell_context
from archive_research.evidence_files import open_evidence, verify_evidence
from ..history.workbench_reviews import ReviewConflict


class ReadingForm(forms.Form):
    binding = forms.CharField(widget=forms.HiddenInput, max_length=64)
    revision = forms.IntegerField(widget=forms.HiddenInput, min_value=0)
    confirm_scan = forms.BooleanField(required=False, label='Frühere Lesung mit diesem Scan abgeglichen')
    text = forms.CharField(label='Lesung der Seite', max_length=pages.READING_LIMIT, strip=False,
                           widget=forms.Textarea(attrs={'rows': 16, 'spellcheck': 'true'}))


def _scan(row, region=''):
    src = pages.source(row)
    path = src['path']
    prefix = 'units/' + UNIT_FOLDERS[row['unit']]
    with open_evidence(settings.MACHINE['source_roots']['archive'], path, prefix) as handle:
        verify_evidence(handle, src['sha256'])
        suffix = Path(path).suffix.lower()
        if region:
            require(row['kind'] == 'extract.paddle' and suffix in ('.jpg', '.jpeg')
                    and region.isascii() and region.isdecimal() and len(region) <= 4, 'Invalid crop')
            record = row['payload']['content']['record']
            part = record['candidates'][int(region)]
            x, y, right, bottom = part['box_xyxy']
            require(0 <= x < right <= record['width'] and 0 <= y < bottom <= record['height']
                    and [right - x, bottom - y] == part['size'], 'Invalid crop bounds')
            return _render(handle, suffix, {'box': [x, y, right - x, bottom - y]})
        if suffix == '.pdf':
            page, fd = str(src['page']), handle.fileno()
            image = subprocess.run(
                ['pdftoppm', '-singlefile', '-cropbox', '-f', page, '-l', page, '-scale-to', '2400',
                 '-jpeg', '-jpegopt', 'quality=92', f'/proc/self/fd/{fd}'],
                capture_output=True, timeout=35, check=True, pass_fds=(fd,)).stdout
            require(image.startswith(b'\xff\xd8\xff'), 'Unavailable physical page')
            return HttpResponse(image, content_type='image/jpeg')
        # A full-size TIFF can exceed the conversion limit before it is
        # downsampled. Stream a bounded first-frame preview from the verified
        # descriptor. Keep the same raw orientation as the reading coordinates.
        if suffix in ('.tif', '.tiff') and Path('/usr/bin/vips').is_file():
            require(handle.read(4) in (b'II*\0', b'MM\0*', b'II+\0', b'MM\0+'), 'Invalid TIFF')
            handle.seek(0)
            fd = handle.fileno()
            image = subprocess.run(
                ['/usr/bin/vips', 'thumbnail', f'/proc/self/fd/{fd}', '.jpg[Q=92,strip]',
                 '1800', '--height', '1800', '--size', 'down', '--no-rotate',
                 '--vips-concurrency=1', '--vips-cache-max-memory=134217728'],
                capture_output=True, timeout=35, check=True, pass_fds=(fd,)).stdout
            require(image.startswith(b'\xff\xd8\xff'), 'Unavailable TIFF preview')
            return HttpResponse(image, content_type='image/jpeg')
        return _render(handle, suffix, {})


def scan(key, region=''):
    try:
        return _scan(pages.record(key), region)
    except (OSError, KeyError, IndexError, TypeError, ValueError, subprocess.SubprocessError) as error:
        raise Http404() from error


def _excerpts(request, store, src, *, warnings=None):
    """Cite prior exercises separately. Their quotations can refer to a different source."""
    if not store:
        return []
    matches = []
    for case in baseline._assignments(request, warnings=warnings):
        ex = case.get('example')
        if not ex or ex['source'] != src['path'] or ex['sha256'].removeprefix('sha256:') != src['sha256']:
            continue
        if not any(v['kind'] == 'source' and v.get('page') == src.get('page') for v in ex['views']):
            continue
        current = caption_review.current(store.baseline(baseline._evidence(case)))
        if current and not baseline.stale_example(case, current):
            matches.append({'url': reverse('workbench_test_decision', args=[case['id']]),
                            'number': case['id'], **current['comparison']})
    return matches


def _detail(request, key):
    comparison = pages.comparison(key)
    evidence = comparison['evidence']
    store = caption_review.configured_store()
    state = store.page_reading(evidence) if store else {}
    saved = caption_review.current(state)
    initial = {'binding': state.get('binding'), 'revision': state.get('revision'),
               'text': saved.get('text', evidence['prepared'])}
    if state.get('can_reuse'):
        initial['text'] = state['history'][-1]['text']
    form = ReadingForm(request.POST if request.method == 'POST' else None, initial=initial)
    if state.get('can_reuse'):
        form.fields['confirm_scan'].required = True
    form.fields['text'].widget.attrs['lang'] = comparison['language']
    code = 200
    if request.method == 'POST':
        if not store:
            return draft_problem(request, request.get_full_path(), status=503)
        if (state['stale'] and not state['can_reuse']) or request.POST.get('binding') != state['binding']:
            return draft_problem(request, request.get_full_path())
        code = 400
        if form.is_valid():
            try:
                require(form.cleaned_data['text'].strip(), 'Empty text')
                # Verify both the bytes and the selected physical leaf before writing.
                page = pages.record(evidence['key'])
                if pages.source(page) != evidence['source'] or page['digest'] != evidence['inputs'][0]['digest']:
                    raise ReviewConflict('Page changed')
                _scan(page)
                with authored.stable_projection(store):
                    pages.verify_inputs(evidence)
                    store.save_page_reading(evidence, author=request.user.get_username(), **form.cleaned_data)
            except DatabaseError:
                form.add_error(None, 'Speicherstand unklar. Bitte prüfen Sie die Lesung vor einem erneuten Versuch.')
                code = 503
            except ReviewConflict:
                form.add_error(None, 'Die Lesung oder die Quelle hat sich geändert. Bitte neu öffnen und vergleichen.')
                code = 409
            except (OSError, ReviewError, ValueError, subprocess.SubprocessError):
                form.add_error(None, 'Quelle oder Eingabe konnte nicht geprüft werden. Keine Änderung übernommen.')
            else:
                messages.success(request, 'Lesung gespeichert. Der Ausgangstext bleibt erhalten.')
                return redirect(pages.reading_url(evidence['key']))
    warnings = []
    excerpts = [] if code == 503 else _excerpts(request, store, evidence['source'], warnings=warnings)
    return render(request, 'research_web/reading_review.html', {
        **comparison, 'state': state, 'saved': saved, 'form': form,
        'scan': _media_url('reading-page', evidence['key'], evidence['inputs'][0]['digest']),
        'excerpts': excerpts, 'workbook_error': 'workbook_error' in warnings,
        'research': _url('archive_research', item=evidence['key']),
    }, status=code)


@login_required
@require_http_methods(['GET', 'POST'])
def reading_review(request):
    operator(request)
    if not shell_context(request)['workbench_enabled']:
        raise Http404()
    key = request.GET.get('key', '')
    try:
        if key:
            return _detail(request, key)
        if request.method != 'GET':
            raise Http404()
        unit, kind, after = (request.GET.get(k, '') for k in ('unit', 'kind', 'after'))
        choices, issues = [], []
        for row in coverage(details=False):
            if catalogue(row['unit']) == 'issue':
                issues.append(row)
            for method, name in pages.KINDS.items():
                count = row['payload'].get(method)
                if count:
                    choices.append(dict(unit=label(row['unit']), name=name, count=count,
                                        url=_url('workbench_reading', unit=row['unit'], kind=method)))
        rows, next_key = pages.browse(unit, kind, after) if unit or kind else ([], '')
        return render(request, 'research_web/reading_review.html', {
            'choices': choices, 'issues': issues, 'rows': rows, 'unit': label(unit), 'kind_name': pages.KINDS.get(kind),
            'next': _url('workbench_reading', unit=unit, kind=kind, after=next_key) if next_key else '',
        })
    except DatabaseError:
        if request.method == 'POST':
            return draft_problem(request, request.get_full_path(), status=503)
        return HttpResponse('Der Suchindex ist nicht erreichbar.', status=503)
    except (OSError, KeyError, TypeError, ValueError) as error:
        if request.method == 'POST':
            return draft_problem(request, request.get_full_path(), status=503 if isinstance(error, OSError) else 409)
        raise Http404('Die Lesung kann nicht sicher zugeordnet werden.') from error
