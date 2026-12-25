from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.middleware.csrf import CsrfViewMiddleware
from django.test import RequestFactory, SimpleTestCase
from django.urls import resolve, reverse

from experiments import roof_trace


class RoofTraceTests(SimpleTestCase):
    def setUp(self):
        from django.conf import settings
        templates = [dict(settings.TEMPLATES[0], DIRS=[Path(roof_trace.__file__).parent / 'templates'])]
        self.enterContext(self.settings(ROOT_URLCONF='experiments.urls', TEMPLATES=templates))
        self.factory = RequestFactory()
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.inputs = self.root / 'trial' / 'inputs'
        self.outputs = self.root / 'trial' / 'outputs'
        self.inputs.mkdir(parents=True)
        self.outputs.mkdir()
        self.manifest = self.inputs / 'roof-trace-packet.json'
        self.enterContext(patch.object(roof_trace, 'WORK_ROOT', self.root))
        self.enterContext(patch.dict(os.environ, {roof_trace.PACKET_ENV: str(self.manifest)}))
        self.cases = [self.make_case('practice', b'a'), self.make_case('fresh', b'b')]
        self.write_packet()
        self.geometry = {'segments': [
            {'kind': 'hidden', 'points': [[0, 5], [1, 5]]},
            {'kind': 'visible', 'points': [[1, 5], [8, 5], [8, 2], [7, 2], [7, 5], [15, 5]]},
            {'kind': 'hidden', 'points': [[16, 5], [18, 6]]},
        ]}

    def make_case(self, key, identity):
        # A SOF0 header suffices for transport and dimensions checks without an imaging dependency.
        jpeg = bytes.fromhex('ffd8ffc0000b080014001401011100ffd9') + identity
        source = self.inputs / f'{key}.jpg'
        source.write_bytes(jpeg)
        frozen = self.inputs / f'{key}-profiles.json'
        frozen.write_text(json.dumps({'profiles': [{
            'id': 'frozen', 'label': f'Frozen overlay for {key}', 'roof': [[[1, 5], [15, 5]]],
        }]}))
        return {
            'id': key, 'title': key.title(), 'role': key, 'source': source.name,
            'source_sha256': sha256(jpeg).hexdigest(), 'master_sha256': sha256(identity).hexdigest(),
            'width': 20, 'height': 20, 'predictions': frozen.name,
            'predictions_sha256': sha256(frozen.read_bytes()).hexdigest(), 'tolerance_px': 2,
        }

    def write_packet(self):
        self.manifest.write_text(json.dumps({'cases': self.cases}))

    def binding(self, key):
        packet = roof_trace.load_packet()
        return packet.binding(packet.cases[key])

    def request(self, action, key=None, *, binding=None, body=None):
        path = reverse(action, kwargs={'key': key} if key else {})
        if body is not None:
            request = self.factory.post(path, body, content_type='application/json')
        else:
            request = self.factory.get(path, {'binding': binding} if binding else {})
        request.user = SimpleNamespace(is_authenticated=True, is_staff=True)
        return request

    def invoke(self, request):
        match = resolve(request.path)
        return match.func(request, **match.kwargs)

    def submit(self, key='practice', *, geometry=None, binding=None):
        return self.invoke(self.request('roof_trace_save', key, body={
            'binding': binding or self.binding(key), 'geometry': self.geometry if geometry is None else geometry,
        }))

    def reveal(self, key='practice', binding=None):
        return self.invoke(self.request('roof_trace_compare', key, binding=binding or self.binding(key)))

    def test_blind_pages_and_staff_authentication(self):
        index = self.request('roof_trace')
        index.user = AnonymousUser()
        self.assertEqual(self.invoke(index).status_code, 302)
        index.user = SimpleNamespace(is_authenticated=True, is_staff=False)
        with self.assertRaises(PermissionDenied):
            self.invoke(index)
        index.user.is_staff = True
        self.assertContains(self.invoke(index), 'Practice')
        page = self.invoke(self.request('roof_trace_case', 'fresh'))
        self.assertContains(page, 'Fresh')
        self.assertNotContains(page, 'Frozen overlay for fresh')
        self.assertNotContains(page, self.cases[1]['predictions'])
        self.assertEqual(self.reveal('fresh').status_code, 409)
        with self.assertRaises(Http404):
            self.invoke(self.request('roof_trace_case', 'unknown'))
        with patch.dict(os.environ, {roof_trace.PACKET_ENV: ''}), self.assertRaises(Http404):
            self.invoke(index)

    def test_bound_image_and_immutable_case_local_reveal(self):
        binding = self.binding('practice')
        image = self.invoke(self.request('roof_trace_image', 'practice', binding=binding))
        self.assertEqual(image['Content-Type'], 'image/jpeg')
        self.assertEqual(sha256(image.content).hexdigest(), self.cases[0]['source_sha256'])
        self.assertEqual(self.invoke(self.request('roof_trace_image', 'practice')).status_code, 409)
        self.assertEqual(self.reveal().status_code, 409)
        self.assertEqual(self.submit().status_code, 201)
        receipt = self.outputs / 'roof-trace-practice.json'
        original = receipt.read_bytes()
        record = json.loads(original)
        self.assertEqual(record['geometry'], self.geometry)
        for field in ('master_sha256', 'source_sha256', 'predictions_sha256'):
            self.assertEqual(record[field], self.cases[0][field])
        shape = {'segments': [{'kind': 'visible', 'points': [[1, 4], [8, 4]]}]}
        self.assertEqual(self.submit(geometry=shape).status_code, 409)
        self.assertEqual(receipt.read_bytes(), original)
        results = self.reveal()
        self.assertEqual(results.status_code, 200)
        payload = json.loads(results.content)
        self.assertEqual(payload['trace'], self.geometry)
        self.assertEqual(payload['profiles'][0]['id'], 'frozen')
        self.assertEqual(len(payload['scores']), 1)
        self.assertEqual(self.reveal('fresh').status_code, 409)
        self.assertEqual(self.submit('fresh', geometry=shape).status_code, 201)
        self.assertEqual(self.reveal('fresh').status_code, 200)

    def test_invalid_geometry_and_csrf_create_no_receipt(self):
        invalid = [
            {'kind': 'visible', 'points': [[0, 0], [20, 1]]},
            {'kind': 'visible', 'points': [[False, 0], [1, 1]]},
            {'kind': 'visible', 'points': [[0, float('nan')], [1, 1]]},
            {'kind': 'visible', 'points': [[0, 0], [0, 0]]},
            {'kind': 'visible', 'points': [[0, 0], [1, 1]] * 2049},
            {'kind': 'hidden', 'points': [[0, 0], [1, 1]]},
        ]
        for segment in invalid:
            with self.subTest(kind=segment['kind'], point_count=len(segment['points'])):
                self.assertEqual(self.submit(geometry={'segments': [segment]}).status_code, 400)
        ambiguous_hidden = {'segments': [self.geometry['segments'][1], {
            'kind': 'hidden', 'points': [[3, 5], [4, 5], [5, 5]],
        }]}
        self.assertEqual(self.submit(geometry=ambiguous_hidden).status_code, 400)
        request = self.request('roof_trace_save', 'practice', body=b' ' * (roof_trace.MAX_TRACE_BYTES + 1))
        self.assertEqual(self.invoke(request).status_code, 413)
        request = self.request('roof_trace_save', 'practice', body={
            'binding': self.binding('practice'), 'geometry': self.geometry,
        })
        match = resolve(request.path)
        self.assertEqual(CsrfViewMiddleware(lambda request: None).process_view(
            request, match.func, match.args, match.kwargs).status_code, 403)
        self.assertFalse(list(self.outputs.glob('roof-trace-*.json')))

    def test_changed_packet_and_inputs_stop_save_and_reveal(self):
        binding = self.binding('practice')
        self.cases[0]['tolerance_px'] = 3
        self.write_packet()
        self.assertEqual(self.submit(binding=binding).status_code, 409)
        bad_image = self.invoke(self.request('roof_trace_image', 'practice', binding=binding))
        self.assertEqual(bad_image.status_code, 409)
        source = self.inputs / self.cases[0]['source']
        original = source.read_bytes()
        source.write_bytes(original + b'change')
        self.assertEqual(self.submit().status_code, 503)
        source.write_bytes(original)
        self.assertEqual(self.submit().status_code, 201)
        frozen = self.inputs / self.cases[0]['predictions']
        frozen.write_text('changed')
        self.assertEqual(self.reveal().status_code, 503)
        self.cases[0]['title'] = 'Rebound'
        self.write_packet()
        self.assertEqual(self.reveal().status_code, 503)
        self.assertEqual(self.submit().status_code, 409)

    def test_followup_preserves_original_refs_and_scores_only_marked_gap(self):
        for key in ('practice', 'fresh'):
            self.assertEqual(self.submit(key).status_code, 201)
        originals = {path: path.read_bytes() for path in self.outputs.glob('roof-trace-*.json')}
        bindings = [self.binding(key) for key in ('practice', 'fresh')]
        with patch.dict(os.environ, {'ARCHIVE_ROOF_TRACE_OCCLUSION': 'practice'}):
            followup = 'practice-hidden'
            self.assertEqual(self.reveal(followup).status_code, 409)
            self.assertEqual(self.submit(followup).status_code, 400)
            gap = {'segments': [{'kind': 'hidden', 'points': [[5, 6], [5, 9]]}]}
            self.assertEqual(self.submit(followup, geometry=gap).status_code, 400)
            gap['segments'][0]['points'][1] = [10, 8]
            self.assertEqual(self.submit(followup, geometry=gap).status_code, 201)
            score = json.loads(self.reveal(followup).content)['scores'][0]
            self.assertEqual((score['hidden_claimed_px'], score['hidden_span_px']), (5, 5))
            self.assertIsNone(score['within_tolerance_pct'])
            self.assertEqual(self.submit(followup, geometry=gap).status_code, 409)
            for key, binding in zip(('practice', 'fresh'), bindings):
                self.assertEqual(self.binding(key), binding)
                self.assertEqual(self.reveal(key).status_code, 200)
        for path, data in originals.items():
            self.assertEqual(data, path.read_bytes())

    def test_disjoint_hidden_spans_leave_visible_island_out_of_score(self):
        spans = {'segments': [
            {'kind': 'hidden', 'points': [[13, 5], [9, 5]]},
            {'kind': 'hidden', 'points': [[2, 6], [4, 5]]},
        ]}
        with patch.dict(os.environ, {'ARCHIVE_ROOF_TRACE_OCCLUSION': 'practice'}):
            self.assertEqual(self.submit('practice-hidden', geometry=spans).status_code, 201)
            result = json.loads(self.reveal('practice-hidden').content)
            self.assertEqual(result['trace'], spans)
            score = result['scores'][0]
            self.assertEqual((score['hidden_span_px'], score['hidden_claimed_px']), (6, 6))
            self.assertEqual(len(score['issues']), 2)

    def test_two_saves_can_lock_only_one_trace(self):
        barrier = Barrier(2)
        binding = self.binding('practice')

        def submit(y):
            geometry = {'segments': [{'kind': 'visible', 'points': [[1, y], [8, y]]}]}
            barrier.wait(timeout=5)
            return self.submit(geometry=geometry, binding=binding).status_code, geometry

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = dict(pool.map(submit, (4, 6)))
        self.assertEqual(set(outcomes), {201, 409})
        record = json.loads((self.outputs / 'roof-trace-practice.json').read_bytes())
        self.assertEqual(record['geometry'], outcomes[201])

    def test_symlink_and_traversal_cannot_escape_packet(self):
        binding = self.binding('practice')
        original = self.cases[0]['source']
        self.cases[0]['source'] = f'../inputs/{original}'
        self.write_packet()
        self.assertEqual(self.submit(binding=binding).status_code, 503)
        self.cases[0]['source'] = original
        self.write_packet()
        external = self.root / 'unrelated.json'
        external.write_text('leave intact')
        (self.outputs / 'roof-trace-practice.json').symlink_to(external)
        self.assertEqual(self.submit(binding=binding).status_code, 503)
        self.assertEqual(external.read_text(), 'leave intact')


class StaffRouteIsolationTests(SimpleTestCase):
    def test_staff_routes_do_not_expose_experiments(self):
        from django.urls import Resolver404
        for path in ('/evaluations/newspaper/', '/evaluations/roof-trace/',
                     '/evaluations/roof-trace/practice/save/'):
            with self.assertRaises(Resolver404):
                resolve(path, urlconf='archive_research.web.urls')
