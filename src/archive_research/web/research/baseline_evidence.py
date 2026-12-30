"""Private, fixed comparison examples for the manual tests. No user-supplied media paths."""
from pathlib import Path
import subprocess

from django.conf import settings
from django.http import Http404, HttpResponse
from django.urls import reverse

from archive_research.common import ReviewError, content_revision, require
from archive_research.contracts import encoded
from ..search import workbench_records as search
from ..search.historical import wf_same_source
from ..links import _media_url, _url
from archive_research.evidence_files import open_evidence, verify_evidence


def comparison_version(case):
    return content_revision(encoded([case['assignment'], case['example']]).encode('utf-8'))


def stale_example(case, current):
    if not current:
        return False
    saved = current.get('comparison')
    if not case.get('example'):
        return bool(saved)
    return not saved or saved['binding'] != comparison_version(case)


def _reference(view):
    """Check that the configured second source still names the selected image or PDF."""
    kind, key = view['kind'], view['key']
    if kind == 'photo':
        record = search.get_photo(key)
        digest = record and record['payload']['metadata']['access_sha256']
    elif kind == 'crop':
        record = search.get_crop(key)
        digest = record and record['payload']['crop']['member_sha256']
    elif kind in ('leaf', 'line'):
        record = search.get_page(key) if kind == 'leaf' else search.get_passage(key)
        require(record and record['payload']['source']['page'] == view['page'], 'Changed newspaper leaf')
        source = record['payload']['source']
        digest = source['sha256']
        if kind == 'line':
            require(record.get('page') and wf_same_source(record['page']['payload']['source'], source)
                    and record['payload']['method'] == 'caption'
                    and record['payload']['box_pdf_pt_xyxy'] == view['line_box'], 'Changed caption position')
    else:
        raise ReviewError('Unsupported comparison image')
    require(digest and digest.removeprefix('sha256:') == view['sha256'], 'Changed comparison image')
    return record


def comparison_views(case, evidence, *, verify_source=False):
    example = case['example']
    require(example['source'] == evidence['source'] and example['views'], 'Wrong comparison source')
    if verify_source:
        with source_path(case).open('rb') as handle:
            verify_evidence(handle, example['sha256'])
    url = reverse('workbench_test_source', args=[case['id']])
    views = []
    for index, view in enumerate(example['views']):
        kind = view['kind']
        image = f"{url}?view={index}&v={comparison_version(case)}"
        original = url
        if kind == 'source':
            if view.get('page'):
                original += '#page=' + str(view['page'])
        else:
            record = _reference(view)
            if kind == 'leaf':
                original = _media_url('leaf-original', view['key'], record.get('digest')) + '#page=' + str(record['payload']['source']['page'])
            else:
                image = _media_url(kind, view['key'], record.get('digest'))
                original = image if kind == 'photo' else _url(
                    'workbench_compare', **{'crop' if kind == 'crop' else 'passage': view['key']})
        views.append(dict(label=view['label'], url=image, original=original))
    return views


def source_path(case):
    path = Path(case['source'])
    units = Path(settings.MACHINE['source_roots']['archive']) / 'units'
    relative = path.relative_to(units).parts if path.is_relative_to(units) else ()
    holding = len(relative) >= 3 and relative[1] in ('masters', 'export')
    intake = settings.PROJECT.get('manual_baseline', {}).get('intake_source')
    if not (holding or str(path) == intake) or path != path.resolve() or not path.is_file():
        raise Http404
    return path


def _render(handle, suffix, view):
    # PDF coordinates are pixels at a fixed 3200 px long edge, after page rotation.
    # Raster coordinates address the original scan, before downsampling.
    fd = handle.fileno()
    source = f'/proc/self/fd/{fd}'
    box = view.get('box')
    if box:
        x, y, width, height = box
        require(all(type(i) is int and 0 <= i <= 20000 for i in box) and width and height, 'Invalid detail')
    if suffix == '.pdf':
        page = view['page']
        require(type(page) is int and page > 0 and box, 'Missing PDF detail')
        command = ['pdftoppm', '-singlefile', '-cropbox', '-f', str(page), '-l', str(page),
                   '-scale-to', '3200', '-x', str(x), '-y', str(y), '-W', str(width), '-H', str(height),
                   '-jpeg', '-jpegopt', 'quality=92', source]
    else:
        codec = {'.tiff': 'tiff', '.tif': 'tiff', '.jpg': 'jpeg', '.jpeg': 'jpeg', '.png': 'png'}[suffix]
        command = ['/usr/bin/convert', '-limit', 'memory', '512MiB', '-limit', 'disk', '0',
                   f'{codec}:{source}[0]']
        if box:
            command.extend(['-crop', f'{width}x{height}+{x}+{y}', '+repage'])
        command.extend(['-thumbnail', '1800x1800>', '-strip', '-quality', '92', 'jpeg:-'])
    image = subprocess.run(command, capture_output=True, timeout=35, check=True, pass_fds=(fd,)).stdout
    require(image.startswith(b'\xff\xd8\xff'), 'Unavailable comparison image')
    return HttpResponse(image, content_type='image/jpeg')


def detail_image(case, evidence, index, version):
    example = case.get('example')
    if (not example or example['source'] != evidence['source'] or version != comparison_version(case)
            or not index.isascii() or not index.isdecimal() or len(index) > 3):
        raise Http404
    try:
        view = example['views'][int(index)]
        if view['kind'] == 'source':
            path = source_path(case)
            with path.open('rb') as handle:
                verify_evidence(handle, example['sha256'])
                return _render(handle, path.suffix.lower(), view)
        if view['kind'] == 'leaf':
            source = _reference(view)['payload']['source']
            with open_evidence(settings.MACHINE['source_roots']['archive'], source['path'], 'units/wf-sender') as handle:
                verify_evidence(handle, source['sha256'])
                return _render(handle, '.pdf', dict(view, page=source['page']))
    except (IndexError, KeyError, ValueError, OSError, ReviewError, subprocess.SubprocessError) as error:
        raise Http404('Detail unavailable') from error
    raise Http404
