"""Private, source-bound roof traces for one explicitly prepared evaluation packet."""
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import re

from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import render
from django.utils.timezone import now
from django.views.decorators.http import require_GET, require_POST

from archive_research.common import work_root
from archive_research.contracts import require
from archive_research.storage import lock, target, UncertainDurability, write_json
from .roof_trace_profile import MAX_POINTS, line_points, validate_profile_lines
from archive_research.web.access import operator


PACKET_ENV = 'ARCHIVE_ROOF_TRACE_PACKET'
WORK_ROOT = Path.home() / 'archive-local' / 'sandbox'
MAX_TRACE_BYTES = 128 * 1024
SLUG = re.compile(r'[a-z0-9][a-z0-9_-]{0,63}')
SHA256 = re.compile(r'[0-9a-f]{64}')


def unique_fields(pairs):
    result = {}
    for name, value in pairs:
        require(name not in result, 'Repeated JSON field.')
        result[name] = value
    return result


def decode(data):
    return json.loads(data, object_pairs_hook=unique_fields)


def bounded_bytes(path, limit):
    with path.open('rb') as handle:
        data = handle.read(limit + 1)
    require(len(data) <= limit, 'File exceeds the packet size limit.')
    return data


def label(value):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= 160


def flat_input(root, name, suffix):
    require(isinstance(name, str) and name.lower().endswith(suffix), 'Unexpected packet filename.')
    return target(root, name)


@dataclass(frozen=True)
class Packet:
    inputs: Path
    outputs: Path
    digest: str
    cases: dict

    def binding(self, case):
        return sha256(f"{self.digest}:{case['id']}".encode()).hexdigest()

    def receipt_name(self, case):
        return f"roof-trace-{case['id']}.json"

    def receipt(self, case):
        return target(self.outputs, self.receipt_name(case))


def load_packet():
    selected = os.environ.get(PACKET_ENV)
    if not selected:
        raise Http404
    path = Path(selected)
    require(path.is_absolute() and path.resolve() == path and path.is_relative_to(WORK_ROOT) and path.parent.name == 'inputs',
          'Select a packet in the private experiment sandbox.')
    inputs = work_root(path.parent)
    outputs = work_root(inputs.parent / 'outputs')
    data = bounded_bytes(flat_input(inputs, path.name, '.json'), 32 * 1024)
    manifest = decode(data)
    require(isinstance(manifest, dict) and isinstance(manifest.get('cases'), list), 'Invalid packet cases.')
    require(len(manifest['cases']) == 2, 'Select exactly one practice and one fresh case.')
    cases = {}
    for case in manifest['cases']:
        require(isinstance(case, dict), 'Invalid packet case.')
        key = case.get('id')
        require(isinstance(key, str) and SLUG.fullmatch(key) and key not in cases, 'Invalid or repeated case ID.')
        require(label(case.get('title')) and case.get('role') in ('practice', 'fresh'), 'Invalid case display fields.')
        for field in ('source_sha256', 'master_sha256', 'predictions_sha256'):
            require(isinstance(case.get(field), str) and SHA256.fullmatch(case[field]), 'Invalid case digest.')
        for dim in ('width', 'height'):
            require(type(case.get(dim)) is int and 1 < case[dim] <= 60_000, 'Invalid image dimensions.')
        tolerance = case.get('tolerance_px')
        require(type(tolerance) in (int, float) and 0 < tolerance <= max(case['width'], case['height']),
              'Invalid comparison tolerance.')
        flat_input(inputs, case.get('source'), '.jpg')
        flat_input(inputs, case.get('predictions'), '.json')
        cases[key] = case
    require({case['role'] for case in cases.values()} == {'practice', 'fresh'}, 'Missing practice or fresh case.')
    for field in ('master_sha256', 'source_sha256'):
        require(len({case[field] for case in cases.values()}) == 2, 'Practice and fresh cases need different sources.')
    # Supplemental labels on a reviewed image have their own receipt. Keep the
    # frozen manifest digest (and both original case bindings) unchanged.
    parent_key = os.environ.get('ARCHIVE_ROOF_TRACE_OCCLUSION')
    if parent_key:
        require(parent_key in cases and cases[parent_key]['role'] == 'practice',
                'Select the practice case for the occlusion follow-up.')
        parent = cases[parent_key]
        key = f'{parent_key}-hidden'
        require(key not in cases and SLUG.fullmatch(key), 'Invalid occlusion case ID.')
        cases[key] = dict(parent, id=key, role='occlusion',
                          title=parent['title'].split(' · ')[0] + ' · hidden roof spans')
    return Packet(inputs, outputs, sha256(data).hexdigest(), cases)


def read_input(packet, case, field, suffix, limit):
    data = bounded_bytes(flat_input(packet.inputs, case[field], suffix), limit)
    require(sha256(data).hexdigest() == case[f'{field}_sha256'], f'The bound {field} file changed.')
    return data


def jpeg_size(data):
    """Read frame size from a prepared JPEG without adding an imaging dependency."""
    position = 2
    require(data.startswith(b'\xff\xd8'), 'Expected a prepared JPEG.')
    while position + 4 <= len(data) and data[position] == 0xff:
        position += 1
        marker = data[position]
        if marker == 0xff:
            continue
        if marker in (0xd9, 0xda):
            break
        size = int.from_bytes(data[position + 1:position + 3], 'big')
        require(size >= 2 and position + 1 + size <= len(data), 'Invalid JPEG segment.')
        if marker in (0xc0, 0xc1, 0xc2, 0xc3, 0xc5, 0xc6, 0xc7, 0xc9, 0xca, 0xcb, 0xcd, 0xce, 0xcf):
            require(size >= 8, 'Invalid JPEG frame.')
            return (int.from_bytes(data[position + 6:position + 8], 'big'),
                    int.from_bytes(data[position + 4:position + 6], 'big'))
        position += size + 1
    raise ValueError('JPEG frame dimensions are missing.')


def source_image(packet, case):
    data = read_input(packet, case, 'source', '.jpg', 64 * 1024 * 1024)
    require(jpeg_size(data) == (case['width'], case['height']), 'The bound image dimensions differ from the packet.')
    return data


def validate_trace(geometry, case):
    require(isinstance(geometry, dict) and geometry.keys() == {'segments'}, 'Invalid trace geometry.')
    segments = geometry['segments']
    require(isinstance(segments, list) and 1 <= len(segments) <= 128, 'Trace needs one to 128 segments.')
    count = 0
    visible = False
    for segment in segments:
        require(isinstance(segment, dict) and segment.keys() == {'kind', 'points'}, 'Invalid trace segment.')
        kind, points = segment['kind'], segment['points']
        require(kind in ('visible', 'hidden'), 'Unknown trace segment kind.')
        line_points(points, (case['width'], case['height']))
        require(kind == 'visible' or len(points) == 2, 'A hidden span needs exactly two endpoints.')
        visible = visible or kind == 'visible'
        count += len(points)
        require(count <= MAX_POINTS, 'Trace has too many points.')
    if case['role'] == 'occlusion':
        require(not visible, 'Use a pair of endpoints for each hidden interval.')
        require(all(s['points'][0][0] != s['points'][1][0] for s in segments),
                'Each hidden interval needs some horizontal width.')
    else:
        require(visible, 'Trace needs at least one visible roof segment.')
    return geometry


def predictions(packet, case):
    data = read_input(packet, case, 'predictions', '.json', 1024 * 1024)
    frozen = decode(data)
    require(isinstance(frozen, dict) and isinstance(frozen.get('profiles'), list), 'Invalid frozen predictions.')
    profiles = frozen['profiles']
    require(1 <= len(profiles) <= 8, 'Invalid frozen profile count.')
    ids = set()
    for profile in profiles:
        require(isinstance(profile, dict) and profile.keys() == {'id', 'label', 'roof'}, 'Invalid frozen profile.')
        key = profile['id']
        require(isinstance(key, str) and SLUG.fullmatch(key) and key not in ids and label(profile['label']),
              'Invalid or repeated frozen profile ID or label.')
        ids.add(key)
        validate_profile_lines(profile['roof'], (case['width'], case['height']))
    return profiles


def saved_trace(packet, case):
    path = packet.receipt(case)
    if not path.exists():
        return None
    record = decode(bounded_bytes(path, MAX_TRACE_BYTES + 4096))
    require(isinstance(record, dict) and record.get('binding') == packet.binding(case),
          'The immutable trace belongs to an earlier packet binding.')
    return validate_trace(record.get('geometry'), case)


def get_case(packet, key):
    if key not in packet.cases:
        raise Http404
    return packet.cases[key]


def display_case(packet, case):
    public = {field: case[field] for field in ('id', 'title', 'role', 'width', 'height')}
    return dict(public, locked=packet.receipt(case).exists())


def case_list(packet):
    return [display_case(packet, case) for case in sorted(packet.cases.values(), key=lambda item: item['role'] != 'practice')]


def error(message, status):
    return JsonResponse({'error': message}, status=status)


UNAVAILABLE = 'The bound roof trace packet or receipt is unavailable.'
STALE = 'The roof trace packet changed. Reload the case to check its current binding.'


@login_required
@require_GET
def index(request):
    operator(request)
    try:
        return render(request, 'research_web/roof_trace.html', {'cases': case_list(load_packet())})
    except (ValueError, OSError, RecursionError):
        return HttpResponse(UNAVAILABLE, status=503)


@login_required
@require_GET
def case_detail(request, key):
    operator(request)
    try:
        packet = load_packet()
        case = get_case(packet, key)
        return render(request, 'research_web/roof_trace.html', {
            'cases': case_list(packet), 'case': display_case(packet, case),
            'binding': packet.binding(case), 'trace': saved_trace(packet, case),
        })
    except (ValueError, OSError, RecursionError):
        return HttpResponse(UNAVAILABLE, status=503)


@login_required
@require_GET
def image(request, key):
    operator(request)
    try:
        packet = load_packet()
        case = get_case(packet, key)
        if request.GET.get('binding') != packet.binding(case):
            return error(STALE, 409)
        return HttpResponse(source_image(packet, case), content_type='image/jpeg')
    except (ValueError, OSError, RecursionError):
        return error(UNAVAILABLE, 503)


@login_required
@require_POST
def save(request, key):
    operator(request)
    try:
        packet = load_packet()
        case = get_case(packet, key)
    except (ValueError, OSError, RecursionError):
        return error(UNAVAILABLE, 503)
    if request.content_type != 'application/json':
        return error('Send a JSON trace.', 415)
    try:
        body = request.read(MAX_TRACE_BYTES + 1)
    except OSError:
        return error('Trace submission could not be read.', 400)
    if len(body) > MAX_TRACE_BYTES:
        return error('Trace exceeds the submission size limit.', 413)
    try:
        submission = decode(body)
        require(isinstance(submission, dict) and submission.keys() == {'binding', 'geometry'}, 'Invalid trace submission.')
        if submission['binding'] != packet.binding(case):
            return error(STALE, 409)
        geometry = validate_trace(submission['geometry'], case)
    except (ValueError, RecursionError) as exc:
        return error(str(exc) if isinstance(exc, ValueError) else 'Invalid trace submission.', 400)
    try:
        with lock(packet.outputs):
            current = load_packet()
            if current != packet:
                return error(STALE, 409)
            if packet.receipt(case).exists():
                return error('A trace is already locked for this case. Reload to view its state.', 409)
            source_image(packet, case)
            predictions(packet, case)
            write_json(packet.outputs, packet.receipt_name(case), {
                'binding': packet.binding(case), 'manifest_sha256': packet.digest,
                'case': case['id'], 'role': case['role'], 'saved_at': now().isoformat(),
                'source_sha256': case['source_sha256'], 'master_sha256': case['master_sha256'],
                'predictions_sha256': case['predictions_sha256'], 'tolerance_px': case['tolerance_px'],
                'width': case['width'], 'height': case['height'], 'geometry': geometry,
            })
    except BlockingIOError:
        return error('A save is already in progress. Reload to view the trace state.', 409)
    except UncertainDurability:
        return error('The receipt was written. Reload to check the locked trace state.', 503)
    except (ValueError, OSError, RecursionError):
        return error(UNAVAILABLE, 503)
    return JsonResponse({'trace': geometry}, status=201)


@login_required
@require_GET
def compare(request, key):
    operator(request)
    try:
        packet = load_packet()
        case = get_case(packet, key)
        if request.GET.get('binding') != packet.binding(case):
            return error(STALE, 409)
        trace = saved_trace(packet, case)
        if trace is None:
            return error('Lock a human trace before revealing the frozen overlay.', 409)
        source_image(packet, case)
        profiles = predictions(packet, case)
        from .roof_trace_scoring import score_trace

        scores = [score_trace(trace, profile, case['tolerance_px']) for profile in profiles]
        return JsonResponse({'trace': trace, 'profiles': profiles, 'scores': scores},
                            json_dumps_params={'allow_nan': False})
    except (ValueError, OSError, RecursionError):
        return error(UNAVAILABLE, 503)
