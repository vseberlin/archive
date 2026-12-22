"""Open exact projected evidence under declared holdings and research roots."""
from contextlib import ExitStack
from hashlib import sha256
from math import ceil, floor, isfinite
import os
from pathlib import PurePosixPath
import struct
import subprocess
from zipfile import BadZipFile, ZipFile

from django.conf import settings
from django.http import FileResponse, Http404, HttpResponse

from archive_research.contracts import relative_path, require
from archive_research.evidence_files import expected_sha256, open_evidence, verify_evidence
from archive_research.unit_config import UNIT_FOLDERS
from archive_research.workbench_inputs import _stat_stamp

from ..search import workbench_records as search
from ..search import historical


MAX_CROP_BYTES = 16 * 1024 * 1024
PAGE_RENDER_EDGE = 1600
PNG_HEADER = b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR'


def _holdings_name(path, unit):
    prefix = f'units/{unit}'
    relative_path(path)
    return path if path.startswith('units/') else f'{prefix}/{path}'


def _stream_file(stack, root, name, prefix, expected, *, content_type, magic, attachment=False):
    handle = stack.enter_context(open_evidence(root, name, prefix))
    stamp = verify_evidence(handle, expected)
    require(handle.read(max(map(len, magic))).startswith(magic), 'Wrong evidence format')
    require(_stat_stamp(os.fstat(handle.fileno())) == stamp, 'Evidence changed while opening')
    handle.seek(0)
    response = FileResponse(handle, content_type=content_type, as_attachment=attachment,
                            filename=PurePosixPath(name).name)
    stack.pop_all()  # FileResponse owns the open handle from here.
    return response


def _photo(key, kind, root, alias):
    photo = search.get_photo(key, alias=alias)
    require(photo, 'Unknown photograph')
    metadata = photo['payload']['metadata']
    with ExitStack() as stack:
        if kind == 'photo-original':
            name = _holdings_name(metadata['master_relative_path'], 'tfa')
            formats = {
                '.tif': ('image/tiff', (b'II*\x00', b'MM\x00*', b'II+\x00', b'MM\x00+')),
                '.jpg': ('image/jpeg', (b'\xff\xd8\xff',)),
            }
            suffix = PurePosixPath(name).suffix.lower()
            mime, magic = formats[{'.jpeg': '.jpg', '.tiff': '.tif'}.get(suffix, suffix)]
            return _stream_file(stack, root, name, 'units/tfa', metadata['master_sha256'],
                                content_type=mime, magic=magic, attachment=True)
        if kind == 'photo-thumb':
            name = _holdings_name(metadata['access_relative_path'], 'tfa')
            return _thumbnail(root, name, 'units/tfa', metadata['access_sha256'])
        return _stream_file(stack, root, _holdings_name(metadata['access_relative_path'], 'tfa'),
                            'units/tfa', metadata['access_sha256'], content_type='image/jpeg',
                            magic=(b'\xff\xd8\xff',))


def _thumbnail(root, name, prefix, expected):
    with open_evidence(root, name, prefix) as handle:
        stamp = verify_evidence(handle, expected)
        require(handle.read(3) == b'\xff\xd8\xff', 'Expected a JPEG access image')
        handle.seek(0)
        fd = handle.fileno()
        result = subprocess.run(
            ['/usr/bin/convert', '-limit', 'memory', '48MiB', '-limit', 'disk', '0',
             '-define', 'jpeg:size=320x320', f'jpeg:/proc/self/fd/{fd}',
             '-thumbnail', '320x240>', '-strip', '-quality', '83', 'jpeg:-'],
            capture_output=True, timeout=12, check=True, pass_fds=(fd,))
        require(_stat_stamp(os.fstat(fd)) == stamp and result.stdout.startswith(b'\xff\xd8\xff'),
                'Unverified thumbnail')
        return HttpResponse(result.stdout, content_type='image/jpeg')


def _png_dimensions(data):
    require(data.startswith(PNG_HEADER) and len(data) >= 33, 'Expected a PNG evidence image')
    width, height = struct.unpack_from('>II', data, len(PNG_HEADER))
    require(width > 0 and height > 0, 'Invalid PNG image geometry')
    return width, height


def _crop(key, root, alias):
    crop = search._crop_record(key, alias)
    require(crop, 'Unknown WF crop')
    locator = crop['payload']['crop']
    return _zip_image(locator, root, 'wf-sender')


def _zip_image(locator, root, prefix):
    require(locator['root'] == 'research', 'Invalid crop root')
    member = locator['member']
    relative_path(member)
    with open_evidence(root, locator['path'], prefix) as handle:
        before = verify_evidence(handle, locator['sha256'])
        with ZipFile(handle) as archive:
            entries = [item for item in archive.infolist() if item.filename == member]
            require(len(entries) == 1, 'Expected one exact retained crop member')
            entry = entries[0]
            require(not entry.is_dir() and entry.file_size <= MAX_CROP_BYTES, 'Invalid crop member size')
            with archive.open(entry) as image:
                content = image.read(MAX_CROP_BYTES + 1)
        require(_stat_stamp(os.fstat(handle.fileno())) == before, 'Crop archive changed while opening')
    require(len(content) == entry.file_size and sha256(content).hexdigest() == expected_sha256(locator['member_sha256']),
            'Crop member digest mismatch')
    _png_dimensions(content)
    return HttpResponse(content, content_type='image/png')


def _render_page(handle, page, dimensions):
    require(type(page) is int and page >= 1, 'Invalid physical PDF leaf')
    require(isinstance(dimensions, list) and len(dimensions) == 2 and
            all(type(value) in (float, int) and isfinite(value) and value > 0 for value in dimensions),
            'Invalid bound page geometry')
    # The retained coordinates describe the displayed (rotated) CropBox.
    fd = handle.fileno()
    result = subprocess.run(
        ['pdftoppm', '-f', str(page), '-l', str(page), '-singlefile', '-cropbox', '-scale-to',
         str(PAGE_RENDER_EDGE), '-png', f'/proc/self/fd/{fd}'],
        capture_output=True, timeout=30, check=True, pass_fds=(fd,),
    )
    width, height = _png_dimensions(result.stdout)
    pdf_width, pdf_height = dimensions
    scale = max(width, height) / max(dimensions)
    require(abs(width - pdf_width * scale) <= 2 and abs(height - pdf_height * scale) <= 2,
            'Rendered geometry differs from the bound PDF leaf')
    return result.stdout


def _printed_line(passage, root):
    """Render a legible strip at the stored position on the cited physical PDF leaf."""
    require(passage and passage['payload']['method'] == 'caption' and passage['page']
            and passage['box_percent'], 'No positioned newspaper line')
    page = passage['page']['payload']
    source = page['source']
    require(source['root'] == 'holdings' and source['path'].lower().endswith('.pdf')
            and type(source['page']) is int and source['page'] > 0, 'Invalid page source')
    width, height = page['pdf_dimensions_pt']
    left, top, right, bottom = passage['payload']['box_pdf_pt_xyxy']
    # Coordinates are displayed CropBox points, after page rotation. Poppler's
    # -scale-to uses the long edge and -x/-y address the resulting pixel grid.
    edge = 3600
    scale = edge / max(width, height)
    pad = min(4, (bottom - top) / 4)
    x = max(0, floor((left - pad) * scale))
    y = max(0, floor((top - pad) * scale))
    w = min(ceil(width * scale), ceil((right + pad) * scale)) - x
    h = min(ceil(height * scale), ceil((bottom + pad) * scale)) - y
    require(0 < w <= edge and 0 < h <= edge, 'Invalid line rectangle')
    with open_evidence(root, source['path'], 'units/wf-sender') as handle:
        stamp = verify_evidence(handle, source['sha256'])
        fd = handle.fileno()
        leaf = str(source['page'])
        image = subprocess.run(
            ['pdftoppm', '-f', leaf, '-l', leaf, '-singlefile', '-cropbox', '-scale-to', str(edge),
             '-x', str(x), '-y', str(y), '-W', str(w), '-H', str(h), '-png', f'/proc/self/fd/{fd}'],
            capture_output=True, timeout=30, check=True, pass_fds=(fd,)).stdout
        actual_w, actual_h = _png_dimensions(image)
        require(abs(actual_w - w) <= 1 and abs(actual_h - h) <= 1
                and _stat_stamp(os.fstat(fd)) == stamp, 'Line crop could not be verified')
    return HttpResponse(image, content_type='image/png')


def _page(page, original, root):
    require(page, 'Unavailable bound WF page')
    payload = page['payload']
    source = payload['source']
    require(source['root'] == 'holdings' and source['path'].lower().endswith('.pdf'), 'Invalid PDF locator')
    if original:
        with ExitStack() as stack:
            return _stream_file(stack, root, source['path'], 'units/wf-sender', source['sha256'],
                                content_type='application/pdf', magic=(b'%PDF-',))
    with open_evidence(root, source['path'], 'units/wf-sender') as handle:
        stamp = verify_evidence(handle, source['sha256'])
        content = _render_page(handle, source['page'], payload['pdf_dimensions_pt'])
        require(_stat_stamp(os.fstat(handle.fileno())) == stamp, 'PDF changed while rendering')
    return HttpResponse(content, content_type='image/png')


def _archive_image(key, original, alias, holdings_root, research_root):
    from archive_research.unit_config import UNIT_FOLDERS, catalogue
    from ..search.archive_neighbors import get_vector

    row = get_vector(key, alias=alias)
    require(row, 'Unknown view')
    folder = UNIT_FOLDERS[row['unit']]
    payload = row['payload']
    locator = payload.get('input')
    if not locator:
        if catalogue(row['unit']) == 'photo' and payload['image_role'] in ('photo', 'photo-crop'):
            photo = search.get_photo(payload['object_key'], alias=alias)
            require(photo, 'Missing photograph')
            metadata = photo['payload']['metadata']
            sources = {expected_sha256(metadata['master_sha256'])}
            if payload.get('method') == 'dinov3' and metadata.get('access_sha256'):
                sources.add(expected_sha256(metadata['access_sha256']))
            require(expected_sha256(payload['source']['sha256']) in sources, 'Photograph binding changed')
            return open_media('photo' if original else 'photo-thumb', payload['object_key'],
                              alias=alias, holdings_root=holdings_root)
        if catalogue(row['unit']) == 'issue' and payload['image_role'] == 'newspaper-crop':
            return open_media('crop', payload['region_key'], alias=alias, research_root=research_root)
        if payload.get('projection') == 'dinov3-pilot':
            page = payload['prepared_page']
            require(page['root'] == 'research' and page['path'].endswith('.png'), 'Invalid prepared page')
            root = research_root if research_root is not None else settings.MACHINE['workbench']['research_root']
            with ExitStack() as stack:
                return _stream_file(stack, root, page['path'], folder + '/evidence', page['sha256'],
                                    content_type='image/png', magic=(PNG_HEADER,))
        raise Http404()
    name = locator['path']
    if locator['root'] == 'research' and name.lower().endswith('.zip'):
        root = research_root if research_root is not None else settings.MACHINE['workbench']['research_root']
        return _zip_image(locator, root, folder + '/evidence')
    require(locator['root'] == 'holdings' and name.lower().endswith(('.jpg', '.jpeg')),
            'Expected an access JPEG')
    prefix = f'units/{folder}/export'
    root = holdings_root if holdings_root is not None else settings.MACHINE['source_roots']['archive']
    if not original:
        return _thumbnail(root, name, prefix, locator['sha256'])
    with ExitStack() as stack:
        return _stream_file(stack, root, name, prefix, locator['sha256'],
                            content_type='image/jpeg', magic=(b'\xff\xd8\xff',))


def finding_format(unit, meta):
    """Only indexed access images, access PDFs and preservation PDFs are readable here."""
    if not historical.file_allowed(unit, meta):
        return None
    name = meta.get('source_path') or ''
    try:
        relative_path(name)
        expected_sha256(meta.get('sha256'))
    except (ValueError,TypeError):
        return None
    if meta['role'] in historical.ACCESS and name.lower().endswith(('.jpg', '.jpeg')):
        return 'image'
    if name.lower().endswith('.pdf') and meta['role'] in historical.ACCESS + historical.MASTERS + historical.BOOKS:
        return 'pdf'


def _finding(key, thumb, root, alias):
    from ..search.legacy_files import FILE_CANDIDATE_SQL, bind_finding_files

    unit, kind, _ = key.split(':',2)
    require(unit in UNIT_FOLDERS and kind=='extract.catalogue_paths', 'Unknown finding aid')
    rows = search._rows(alias, f"""
        SELECT (payload->'content')::text AS payload FROM workbench.record
        WHERE (unit,kind,record_key)=(%s,%s,%s)
          AND ({FILE_CANDIDATE_SQL})
    """, [unit,kind,key])
    require(len(rows)==1, 'Missing finding aid')
    files = bind_finding_files([dict(rows[0], unit=unit)], holdings_root=root)
    require(len(files)==1, 'Missing finding aid binding')
    meta = files[0]['payload']
    fmt = finding_format(unit,meta)
    require(fmt and (not thumb or fmt=='image'), 'Unsupported finding aid')
    name, expected = meta['source_path'],meta['sha256']
    prefix = 'units/'+UNIT_FOLDERS[unit]
    if thumb:
        return _thumbnail(root,name,prefix,expected)
    mime,magic = ('image/jpeg', (b'\xff\xd8\xff',)) if fmt=='image' else ('application/pdf',(b'%PDF-',))
    with ExitStack() as stack:
        return _stream_file(stack,root,name,prefix,expected,content_type=mime,magic=magic)


def open_media(kind, key, *, alias='workbench', holdings_root=None, research_root=None):
    """Serve evidence selected by a record key. The calling view authenticates the request."""
    try:
        if kind in ('archive-thumb', 'archive-image'):
            return _archive_image(key, kind == 'archive-image', alias, holdings_root, research_root)
        if kind == 'crop':
            root = research_root if research_root is not None else settings.MACHINE['workbench']['research_root']
            return _crop(key, root, alias)
        root = holdings_root if holdings_root is not None else settings.MACHINE['source_roots']['archive']
        if kind in ('finding-file','finding-thumb'):
            return _finding(key,kind=='finding-thumb',root,alias)
        if kind in ('photo', 'photo-original', 'photo-thumb'):
            return _photo(key, kind, root, alias)
        if kind == 'line':
            return _printed_line(search.get_passage(key, alias=alias), root)
        if kind in ('leaf', 'leaf-original'):
            page = search.get_page(key, alias=alias)
        elif kind in ('page', 'page-original'):
            crop = search._crop_record(key, alias)
            page = search._parent_page(crop['payload'], alias) if crop else None
        elif kind in ('passage-page', 'passage-original'):
            passage = search.get_passage(key, alias=alias)
            page = passage['page'] if passage else None
        else:
            raise Http404('Unknown evidence view')
        return _page(page, kind.endswith('-original'), root)
    except (OSError, ValueError, KeyError, TypeError, BadZipFile, subprocess.SubprocessError) as error:
        raise Http404('The bound evidence could not be opened') from error
