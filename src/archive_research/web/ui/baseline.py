"""Staff decisions on research assignments, with workbook observations as the starting point."""
from copy import deepcopy
from math import isfinite
from pathlib import Path
import re
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import DatabaseError
from django.http import FileResponse, Http404
from django.shortcuts import redirect, render
from django.utils.translation import override
from django.views.decorators.http import require_GET, require_http_methods

from archive_research.common import content_revision
from archive_research.contracts import encoded

from ..history import authored
from ..search import workbench_records as search
from ..research.baseline_evidence import (
    comparison_version,
    comparison_views,
    detail_image,
    source_path,
    stale_example,
)
from ..history.caption_review import configured_store, current as reviewed
from ..access import operator
from ..links import _media_url, _url
from .workbench import draft_problem
from ..history.workbench_reviews import ReviewConflict, ReviewError, _line_endings


def _xml(book, name):
    if book.getinfo(name).file_size > 4_000_000:
        raise ValueError('Worksheet exceeds the size of the manual baseline')
    return ET.fromstring(book.read(name))


def _rows(sheet, strings):
    rows = {}
    for row in sheet.findall('./{*}sheetData/{*}row'):
        values = {}
        for cell in row.findall('{*}c'):
            value = cell.findtext('{*}v', '')
            kind = cell.get('t')
            if kind == 'inlineStr':
                value = ''.join(t.text or '' for t in cell.iterfind('.//{*}t'))
            elif kind == 's':
                value = strings[int(value)]
            values[cell.attrib['r'].rstrip('0123456789')] = value.strip()
        number = values.get('A', '')
        if not (number.isascii() and number.isdecimal()):
            continue
        key = int(number)
        if key in rows:
            raise ValueError('Duplicate baseline case number')
        rows[key] = values
    return rows


def _recorded(row):
    try:
        minutes = float(row.get('D', ''))
    except ValueError:
        return False
    return (isfinite(minutes) and minutes >= 0 and row.get('C') in ('ja', 'nein')
            and all(row.get(col, '').isdecimal() for col in ('E', 'F', 'G'))
            and row.get('H') in ('bearbeitet', 'offen', 'zurückgestellt') and bool(row.get('I'))
            and (row['H'] != 'bearbeitet' or bool(row.get('J'))))


def workbook_cases(path):
    with ZipFile(path) as book:
        rels = {r.attrib['Id']: r.attrib['Target'] for r in _xml(book, 'xl/_rels/workbook.xml.rels')}
        sheets = {}
        for sheet in _xml(book, 'xl/workbook.xml').findall('./{*}sheets/{*}sheet'):
            key = sheet.attrib['{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id']
            target = rels[key]
            sheets[sheet.attrib['name']] = target.lstrip('/') if target.startswith('/') else 'xl/' + target
        strings = []
        if 'xl/sharedStrings.xml' in book.namelist():
            strings = [''.join(t.text or '' for t in si.iterfind('.//{*}t'))
                       for si in _xml(book, 'xl/sharedStrings.xml').findall('{*}si')]
        tasks = _rows(_xml(book, sheets['Aufgaben']), strings)
        results = _rows(_xml(book, sheets['Erfassung']), strings)
    if tasks.keys() != results.keys() or not tasks:
        raise ValueError('Task and observation sheets disagree')
    cases = []
    for key, task in tasks.items():
        page = re.search(r'PDF-Bl(?:att|ätter) (\d+)', task['D'])
        cases.append({'id': key, 'title': task['B'], 'question': task['C'], 'locator': task['D'],
                      'source': task['E'], 'page': page[1] if page else '', 'row': results[key]})
    return cases


class DecisionForm(forms.Form):
    binding = forms.CharField(widget=forms.HiddenInput)
    revision = forms.IntegerField(min_value=0, widget=forms.HiddenInput)
    workbook_version = forms.CharField(widget=forms.HiddenInput, required=False)
    status = forms.ChoiceField(label='Ergebnis', choices=[
        ('', 'Bitte wählen'), ('bearbeitet', 'Bearbeitet'), ('offen', 'Offen'),
        ('zurückgestellt', 'Zurückgestellt')])
    finding = forms.CharField(label='Befund oder offener Punkt', max_length=20_000,
                              widget=forms.Textarea(attrs={'rows': 4}))
    citation = forms.CharField(label='Beleg mit genauer Fundstelle', required=False, max_length=4000,
                               widget=forms.Textarea(attrs={'rows': 2}))
    known = forms.ChoiceField(label='Fall vorbekannt?', required=False,
                              choices=[('', 'Keine Angabe'), ('ja', 'Ja'), ('nein', 'Nein')])
    minutes = forms.DecimalField(label='Aktive Minuten', required=False, min_value=0,
                                 max_digits=12, decimal_places=4, localize=True)
    decisions = forms.IntegerField(label='Entscheidungen', required=False, min_value=0)
    corrections = forms.IntegerField(label='Korrekturen', required=False, min_value=0)
    reopens = forms.IntegerField(label='Wiederaufnahmen', required=False, min_value=0)

    def clean(self):
        data = super().clean()
        if data.get('status') == 'bearbeitet' and not data.get('citation'):
            self.add_error('citation', 'Bitte geben Sie die Fundstelle für den Befund an.')
        return data


METRIC_COLUMNS = {'known': 'C', 'minutes': 'D', 'decisions': 'E', 'corrections': 'F', 'reopens': 'G'}


class ReadingForm(DecisionForm):
    reading = forms.CharField(label='Welche Wörter oder Namen wurden falsch gelesen?', max_length=8000, strip=False,
                               widget=forms.Textarea(attrs={'rows': 6, 'spellcheck': 'false'}))
    finding = forms.CharField(label='Anmerkung (optional)', required=False, max_length=19_000,
                              widget=forms.Textarea(attrs={'rows': 2}))

    def clean_reading(self):
        value = _line_endings(self.cleaned_data['reading'])
        if not value.strip():
            raise forms.ValidationError('Bitte lassen Sie den Text stehen oder korrigieren Sie ihn.')
        return value


class ExampleForm(ReadingForm):
    example_version = forms.CharField(widget=forms.HiddenInput)
    verdict = forms.ChoiceField(label='Ihre Einschätzung', choices=[
        ('', 'Bitte wählen'), ('yes', 'Ja'), ('partial', 'Teilweise'), ('no', 'Nein'),
        ('unsure', 'Nicht sicher beurteilbar')])

    def review(self, case):
        data = self.cleaned_data
        if data['example_version'] != comparison_version(case):
            raise ReviewConflict('The displayed proposal changed')
        example = case['example']
        summary = dict(self.fields['verdict'].choices)[data['verdict']]
        return (summary + '\n' + data['finding']).strip(), {
            'binding': data['example_version'], 'origin': example['origin'],
            'verdict': data['verdict'], 'original': example['proposal'], 'reading': data['reading']}


class CaptionForm(ReadingForm):
    line_binding = forms.CharField(widget=forms.HiddenInput)
    relationship_revision = forms.IntegerField(min_value=0, widget=forms.HiddenInput)
    transcription_revision = forms.IntegerField(min_value=0, widget=forms.HiddenInput)
    role = forms.ChoiceField(label='Gehört diese Bildunterschrift zu diesem Foto?', choices=[
        ('', 'Bitte wählen'), ('caption', 'Ja, das ist die Bildunterschrift'),
        ('unrelated', 'Nein, kein Bezug zum Foto'), ('heading', 'Nein, das ist eine Überschrift'),
        ('context', 'Nein, das ist Begleittext'), ('unsure', 'Unklar')])

    def review(self, comparison):
        data = self.cleaned_data
        summary = dict(self.fields['role'].choices)[data['role']]
        changed = data['reading'] != _line_endings(comparison['line']['text'])
        summary += ' · OCR ' + ('korrigiert' if changed else 'unverändert')
        return (summary + '\n' + data['finding']).strip(), {
            'crop': comparison['crop'], 'passage': comparison['line'], 'binding': data['line_binding'],
            'role': data['role'], 'text': data['reading'],
            'relationship_revision': data['relationship_revision'],
            'transcription_revision': data['transcription_revision']}


def _comparison(case, evidence, store, initial):
    target = case['caption']
    crop = search.get_crop(target['crop_key'])
    if not crop or not crop.get('page') or crop['payload']['source']['path'] != evidence['source']:
        raise ReviewError('Missing assignment photo')
    line = next((row for row in crop['captions'] if row['key'] == target['passage_key']), None)
    if not line or not line['text'].strip():
        raise ReviewError('Missing linked caption')
    page = crop['page']
    state = store.line(crop, line)
    relationship, transcription = state['relationship'], state['transcription']
    reading = _line_endings(reviewed(transcription).get('text') or line['text'])
    role = reviewed(relationship).get('role', '')
    previous = initial.get('caption')
    if previous:
        # The first line is the summary generated by CaptionForm.review.
        initial['finding'] = initial['finding'].partition('\n')[2]
    case['page'] = page['payload']['source']['page']
    initial.update(line_binding=state['binding'], relationship_revision=relationship['revision'],
                   transcription_revision=transcription['revision'], reading=reading, role=role)
    if not initial.get('citation'):
        locator = case['locator']
        if 'PDF-Blatt' not in locator:
            locator += f", PDF-Blatt {case['page']}"
        initial['citation'] = f"{locator}, {target['location']}"
    if not initial.get('status'):
        initial['status'] = 'bearbeitet'
    return {
        'crop': crop, 'line': line, 'page_image': _media_url('leaf', page['key'], page.get('digest')),
        'photo': _media_url('crop', crop['key'], crop.get('digest')), 'print': _media_url('line', line['key'], line.get('digest')),
        'box': search._box_percent(line['payload']['box_pdf_pt_xyxy'], page['payload']['pdf_dimensions_pt']),
        'link': _url('workbench_compare', crop=crop['key'], line=line['key']) + '#line-review',
        'saved': reviewed(transcription),
        'stale': relationship['stale'] or transcription['stale'] or
                 (previous and previous['binding'] != state['binding']),
        'updated': previous and (previous['role'] != role or
                                  previous['reading_revision'] != content_revision(reading.encode('utf-8')))}


def _assignments(request, *, warnings=None):
    operator(request)
    if 'workbench' not in settings.DATABASES or settings.PROJECT.get('mode') != 'local_review':
        raise Http404
    # The archive results and an equipment review can both need the workbook.
    # Cache the parse, including failure, for this request only. Return fresh
    # cases because comparison preparation may annotate them.
    if not hasattr(request, '_baseline_assignments'):
        config = settings.PROJECT.get('manual_baseline', {})
        try:
            request._baseline_assignments = (_configured_assignments(config), None)
        except (OSError, ValueError, KeyError, IndexError, BadZipFile, ET.ParseError,
                TypeError, RuntimeError, Http404) as exc:
            request._baseline_assignments = ([], exc)
    cases, error = request._baseline_assignments
    if error is not None:
        if warnings is None:
            raise error
        # A failed assignment workbook cannot invalidate independent readings.
        warnings.append('workbook_error')
        return []
    return deepcopy(cases)


def _configured_assignments(config):
    cases = workbook_cases(config['workbook']) if config.get('workbook') else []
    # The frozen workbook cites the original absolute path. Only the exact
    # configured intake reference may follow a runtime relocation.
    previous = config.get('workbook_intake_source')
    if previous:
        target = config['intake_source']
        if Path(previous).name != Path(target).name:
            raise ValueError('Changed intake filename')
        cases = [dict(case, source=target) if case['source'] == previous else case for case in cases]
    target = config.get('caption')
    for target in ([target] if target else []) + config.get('captions', []):
        case = _case(cases, target['case_id'])
        if case.get('caption'):
            raise ValueError('Duplicate caption assignment')
        case.update(caption=target, title=target.get('title', 'Foto und Bildunterschrift prüfen'),
                    assignment=(case['title'], case['question']),
                    question=target.get('question', 'Prüfen Sie die vorgeschlagene Zuordnung und vergleichen Sie die OCR mit dem Zeitungsdruck.'))
    for example in config.get('comparisons', []):
        case = _case(cases, example['case_id'])
        if case.get('caption') or case.get('example'):
            raise ValueError('Duplicate comparison assignment')
        case.update(example=example, title=example['title'], question=example['question'],
                    assignment=(case['title'], case['question']))
    return cases


def _evidence(case):
    path = Path(case['source'])
    units = Path(settings.MACHINE['source_roots']['archive']) / 'units'
    if path.is_relative_to(units):
        source = (Path('units') / path.relative_to(units)).as_posix()
    elif str(path) == settings.PROJECT['manual_baseline'].get('intake_source'):
        source = 'intake/' + path.name
    else:
        raise ValueError('Unknown baseline source')
    return {key: case[key] for key in ('id', 'title', 'question', 'locator')} | {'source': source}


def _case(cases, number):
    for case in cases:
        if case['id'] == number:
            return case
    raise Http404


READ_ERRORS = (OSError, ValueError, KeyError, IndexError, BadZipFile, ET.ParseError, ReviewError, DatabaseError)


def _unavailable(request):
    return render(request, 'research_web/current_tests.html', {'unavailable': True}, status=503)


@login_required
@require_GET
def current_tests(request, number=None):
    try:
        cases = _assignments(request)
        if number is not None:
            case = _case(cases, number)
            if 'view' in request.GET:
                return detail_image(case, _evidence(case), request.GET['view'], request.GET.get('v'))
            return _source(case)
        store = configured_store() if cases else None
        if cases and store is None:
            return _unavailable(request)
        pending, recorded = [], []
        for case in cases:
            state = store.baseline(_evidence(case))
            current = state['current']
            case['status'] = current['status'] if current else case['row'].get('H', '')
            case['stale'] = state['stale'] or stale_example(case, current)
            completed = not case['stale'] and (current or _recorded(case['row']))
            (recorded if completed else pending).append(case)
    except READ_ERRORS:
        return _unavailable(request)
    return render(request, 'research_web/current_tests.html', {'pending': pending, 'recorded': recorded})


@login_required
@require_http_methods(['GET', 'POST'])
@override('de')
def decision(request, number):
    try:
        case = _case(_assignments(request), number)
        evidence = _evidence(case)
        store = configured_store()
        if store is None:
            raise ReviewError('Review store unavailable')
        state = store.baseline(evidence)
    except READ_ERRORS:
        if request.method == 'POST':
            return draft_problem(request, request.path, status=503)
        return _unavailable(request)

    current = state['current']
    row = case['row']
    initial = {'status': row.get('H'), 'finding': row.get('I'), 'citation': row.get('J'),
               **{name: row.get(col) for name, col in METRIC_COLUMNS.items()}}
    if current:
        initial = {**current, **current.get('metrics', {})}
    comparison = None
    views = []
    example = case.get('example')
    if example:
        try:
            views = comparison_views(case, evidence, verify_source=request.method == 'POST')
        except READ_ERRORS as error:
            if request.method == 'POST':
                return draft_problem(request, request.path, status=503 if isinstance(error, (DatabaseError, OSError)) else 409)
            return render(request, 'research_web/current_tests.html',
                          {'case': case, 'missing_example': True}, status=503)
        previous = initial.get('comparison', {})
        if previous:
            initial['finding'] = initial['finding'].partition('\n')[2]
        initial.update(example_version=comparison_version(case), verdict=previous.get('verdict'),
                       reading=previous.get('reading', example['proposal']),
                       citation=initial.get('citation') or example['citation'],
                       status=initial.get('status') or 'bearbeitet')
    if case.get('caption'):
        initial['assignment'] = case['assignment']
        try:
            comparison = _comparison(case, evidence, store, initial)
        except READ_ERRORS as error:
            if request.method == 'POST':
                return draft_problem(request, request.path, status=503 if isinstance(error, (DatabaseError, OSError)) else 409)
            return render(request, 'research_web/current_tests.html',
                          {'case': case, 'missing_caption': True}, status=503)
    workbook_version = content_revision(encoded(initial).encode('utf-8')) if not current else ''
    initial.update(binding=state['binding'], revision=state['revision'], workbook_version=workbook_version)
    form_class = ExampleForm if example else CaptionForm if comparison else DecisionForm
    form = form_class(request.POST if request.method == 'POST' else None, initial=initial)
    stale = state['stale'] or stale_example(case, current) or (comparison and comparison['stale'])
    code = 200
    if request.method == 'POST':
        code = 400
        if stale:
            return draft_problem(request, request.path)
        elif form.is_valid():
            data = form.cleaned_data
            metrics = {name: data[name] for name in METRIC_COLUMNS if data[name] not in ('', None)}
            if 'minutes' in metrics:
                metrics['minutes'] = format(metrics['minutes'], 'f')
            try:
                if not state['revision'] and data['workbook_version'] != workbook_version:
                    raise ReviewConflict('Workbook observation changed since the form was opened')
                finding, caption, result = data['finding'], None, None
                with authored.stable_projection(store):
                    try:
                        if example:
                            comparison_views(case, evidence)
                            finding, result = form.review(case)
                        elif comparison:
                            fresh = _comparison(case, evidence, store, {})
                            if fresh['stale']:
                                raise ReviewConflict('Caption changed')
                            finding, caption = form.review(fresh)
                    except (ReviewError, KeyError) as error:
                        raise ReviewConflict('Evidence changed') from error
                    store.save_baseline(evidence, binding=data['binding'], revision=data['revision'],
                                        status=data['status'], finding=finding, citation=data['citation'],
                                        metrics=metrics, author=request.user.get_username(), caption=caption,
                                        comparison=result)
            except ReviewConflict:
                form.add_error(None, 'Der Fall hat sich geändert. Öffnen Sie den aktuellen Stand vor dem Speichern.')
                code = 409
            except (ReviewError, OSError, DatabaseError):
                form.add_error(None, 'Speichern konnte nicht bestätigt werden. Bitte prüfen Sie den aktuellen Stand.')
                code = 503
            else:
                messages.success(request, 'Zuordnung und Lesung gespeichert.' if comparison else 'Entscheidung gespeichert.')
                return redirect('workbench_test_decision', number=number)
    return render(request, 'research_web/current_tests.html',
                  {'case': case, 'form': form, 'current': current, 'stale': stale, 'comparison': comparison,
                   'example': example, 'views': views,
                   'recorded_in_workbook': _recorded(row) and not current,
                   'show_metrics': any(form[name].value() not in ('', None) for name in METRIC_COLUMNS)},
                  status=code)


def _source(case):
    path = source_path(case)
    types = {'.pdf': 'application/pdf', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg',
             '.png': 'image/png', '.tif': 'image/tiff', '.tiff': 'image/tiff'}
    mime = types.get(path.suffix.lower())
    if not mime:
        raise Http404
    return FileResponse(path.open('rb'), content_type=mime, filename=path.name,
                        as_attachment=mime == 'image/tiff')
