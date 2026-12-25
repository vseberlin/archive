from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from tempfile import TemporaryDirectory

from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.test import RequestFactory, SimpleTestCase

from experiments.newspaper_evaluation import packet


class NewspaperPacketTests(SimpleTestCase):
    def setUp(self):
        self.request = RequestFactory().get('/evaluations/newspaper/')
        self.request.user = SimpleNamespace(is_staff=True, is_authenticated=True)

    def test_operator_and_explicit_project_required(self):
        with self.settings(PROJECT={}), self.assertRaises(Http404):
            packet(self.request)
        self.request.user.is_staff = False
        with self.assertRaises(PermissionDenied):
            packet(self.request)
        self.request.user = AnonymousUser()
        self.assertEqual(packet(self.request).status_code, 302)

    def test_only_pinned_flat_packet_is_served(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            path = root/'packet.html'
            path.write_bytes(b'<title>Blind annotation</title>')
            config = root/'roots.toml'
            config.write_text(f'[roots.artifacts]\npath="{root}"\naccess="work"\n')
            digest = sha256(path.read_bytes()).hexdigest()
            binding = {'name': path.name, 'sha256': digest}
            with self.settings(PROJECT={'extraction_roots': str(config), 'newspaper_evaluation_packet': binding}):
                response = packet(self.request)
                self.assertEqual(response.content, path.read_bytes())
                self.assertIn("connect-src 'none'", response['Content-Security-Policy'])
                path.write_bytes(b'changed')
                self.assertEqual(packet(self.request).status_code, 503)
                binding.update(name='../packet.html')
                self.assertEqual(packet(self.request).status_code, 503)
