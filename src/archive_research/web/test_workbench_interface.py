"""Navigation boundaries of the shared catalogue, comparison and case application."""
from types import SimpleNamespace
from unittest.mock import patch

from django.http import Http404
from django.test import RequestFactory, SimpleTestCase, override_settings
from django.urls import reverse

from . import workbench, workbench_catalogue


class WorkbenchNavigationTests(SimpleTestCase):
    def request(self, params=None):
        request = RequestFactory().get('/pruefen/', params or {})
        request.user = SimpleNamespace(is_authenticated=True, is_staff=True)
        request.session = {}
        return request

    @override_settings(PROJECT={'mode': 'synthetic'})
    def test_real_entry_points_are_closed_on_direct_synthetic_access(self):
        for view in (workbench.compare, workbench_catalogue.workbench_catalogue,
                     workbench_catalogue.workbench_home):
            with self.subTest(view=view.__name__), self.assertRaises(Http404):
                view(self.request())

    def test_stale_session_opens_selector_and_explicit_missing_record_is_404(self):
        with patch.object(workbench.search, 'get_photo', return_value=None):
            request = self.request()
            request.session['workbench_last_photo'] = 'missing'
            self.assertTrue(workbench._comparison(request)['empty'])
            self.assertNotIn('workbench_last_photo', request.session)
            with self.assertRaises(Http404):
                workbench._comparison(self.request({'photo': 'missing'}))

    def test_caption_origin_must_be_an_explicitly_linked_crop(self):
        passage = {'key': 'cap', 'payload': {'method': 'caption'}, 'page': None}
        crop = {'key': 'figure', 'captions': [{'key': 'cap'}]}
        with patch.object(workbench.search, 'get_passage', return_value=passage), \
                patch.object(workbench.search, 'get_crop', return_value=crop):
            context = workbench._comparison(self.request({'passage': 'cap', 'from_crop': 'figure'}))
            self.assertEqual(context['origin_url'], reverse('workbench_compare') + '?crop=figure')
            crop['captions'].clear()
            with self.assertRaises(Http404):
                workbench._comparison(self.request({'passage': 'cap', 'from_crop': 'figure'}))


class BulkVisualReviewTests(SimpleTestCase):
    def setUp(self):
        from unittest.mock import Mock
        self.store = Mock()
        self.photo = {'key': 'photo'}
        self.hits = [{'key': key, 'page': {'key': 'page'}} for key in
                     ('anchor', 'second', 'unsure', 'dismiss', 'keep', 'changed')]
        def match(photo, hit):
            status = {'anchor': 'accepted', 'second': 'accepted', 'unsure': 'unsure'}.get(hit['key'])
            return {'binding': hit['key'] + '-binding', 'revision': int(bool(status)),
                    'stale': hit['key'] == 'changed', 'current': {'status': status} if status else None}
        self.store.match.side_effect = match
        search = patch.object(workbench.search, 'visual_neighbors', side_effect=lambda key: [dict(h) for h in self.hits])
        search.start()
        self.addCleanup(search.stop)

    def form(self, targets):
        return RequestFactory().post('/pruefen/speichern/', {
            'crop': 'anchor', 'binding': 'anchor-binding', 'revision': '1', 'target': targets,
        }).POST

    def test_only_checked_open_hits_are_dismissed(self):
        from . import visual_review
        hits = visual_review.shortlist(self.photo, self.store)
        self.assertEqual([h['key'] for h in hits if h.get('dismissible')], ['dismiss', 'keep'])
        count = visual_review.dismiss_selected(self.photo, self.store, self.form(['dismiss-binding']), 'staff')
        self.assertEqual(count, 1)
        args, kwargs = self.store.dismiss_matches.call_args
        self.assertEqual([h['key'] for h in args[1]], ['dismiss'])
        self.assertEqual(kwargs['expected_bindings'], {'dismiss': 'dismiss-binding'})
        self.assertEqual(kwargs['confirmed'][0]['key'], 'anchor')

    def test_bulk_rejects_protected_or_obsolete_selections_before_writing(self):
        from . import visual_review
        from .workbench_reviews import ReviewConflict
        for binding in ('second-binding', 'unsure-binding', 'changed-binding', 'missing-binding'):
            with self.subTest(binding=binding), self.assertRaises(ReviewConflict):
                visual_review.dismiss_selected(self.photo, self.store, self.form(['dismiss-binding', binding]), 'staff')
        self.store.dismiss_matches.assert_not_called()

    def test_retained_confirmation_is_rechecked_and_locked_until_save(self):
        from contextlib import contextmanager
        from . import visual_review
        from .workbench_reviews import ReviewConflict
        held = []
        @contextmanager
        def case_lock():
            held.append(True)
            try:
                yield ['locked case']
            finally:
                held.pop()
        hits = [{'key': 'anchor', 'binding': 'anchor-binding', 'revision': 0, 'status': 'accepted'},
                {'key': 'dismiss', 'binding': 'dismiss-binding', 'dismissible': True}]
        data = self.form(['dismiss-binding']).copy()
        data.update({'revision': '0', 'case_revision': '2'})
        def save(*args, **kwargs):
            self.assertTrue(held)
        self.store.dismiss_matches.side_effect = save
        with patch.object(visual_review, 'shortlist', return_value=hits), \
                patch.object(visual_review, 'locked_cases', case_lock), \
                patch.object(visual_review.search, 'get_crop', return_value=hits[0]), \
                patch.object(visual_review, 'prior_review') as prior:
            for status, revision in [('rejected', 3), ('accepted', 4)]:
                prior.return_value = {'reproduction': {'review': status, 'revision': revision}}
                with self.assertRaises(ReviewConflict):
                    visual_review.dismiss_selected(self.photo, self.store, data, 'staff')
            self.store.dismiss_matches.assert_not_called()
            prior.return_value = {'reproduction': {'review': 'accepted', 'revision': 2}}
            visual_review.dismiss_selected(self.photo, self.store, data, 'staff')
            self.store.dismiss_matches.assert_called_once()
            self.assertFalse(held)
