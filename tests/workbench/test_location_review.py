"""Private, blinded location comparisons."""
import os
from types import SimpleNamespace
from unittest.mock import patch

from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.test import RequestFactory, SimpleTestCase
from django.urls import reverse

from archive_research.web.ui import workbench


class LocationReviewTests(SimpleTestCase):
    def setUp(self):
        self.request = RequestFactory().get(reverse('location_review'))
        self.request.user = SimpleNamespace(is_authenticated=True, is_staff=True, pk=7)

    def test_staff_and_explicit_configuration_required(self):
        self.request.user.is_staff = False
        with self.assertRaises(PermissionDenied):
            workbench.location_review(self.request)
        self.request.user.is_staff = True
        with patch.dict(os.environ, ARCHIVE_LOCATION_REVIEW=''), self.assertRaises(Http404):
            workbench.location_review(self.request)

    def test_render_blind_pairs_and_reject_key_material(self):
        with (patch.dict(os.environ, ARCHIVE_LOCATION_REVIEW='/private/images.json'),
              patch.object(workbench, 'shell_context', return_value={'location_enabled': True}),
              patch.object(workbench.Path, 'is_file', return_value=True),
              patch.object(workbench.Path, 'read_bytes') as read):
            read.return_value = b'{"G01":{"A":"/9j/AAAA","B":"/9j/BBBB"}}'
            response = workbench.location_review(self.request)
            self.assertContains(response, 'G01')
            self.assertContains(response, 'JSON exportieren')
            self.assertContains(response, 'localStorage.setItem')
            read.return_value = b'{"G01":{"A":"/9j/AAAA","B":"/9j/BBBB","proposal":"private"}}'
            with self.assertRaises(Http404):
                workbench.location_review(self.request)

    def test_configured_sheet(self):
        if not os.environ.get('ARCHIVE_LOCATION_REVIEW'):
            self.skipTest('Private comparison sheet unavailable')
        with patch.object(workbench, 'shell_context', return_value={'location_enabled': True}):
            response = workbench.location_review(self.request)
        self.assertContains(response, '"G21"')
        self.assertNotContains(response, '"proposal"')
        self.assertNotContains(response, '"image_key"')
