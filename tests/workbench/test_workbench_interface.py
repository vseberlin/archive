"""Navigation boundaries of the shared catalogue, comparison and case application."""
from types import SimpleNamespace
from unittest.mock import patch

from django.http import Http404
from django.test import RequestFactory, SimpleTestCase, override_settings
from django.urls import reverse

from archive_research.web.ui import workbench, workbench_catalogue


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

    def test_bare_compare_opens_photo_picker_and_explicit_missing_record_is_404(self):
        with patch.object(workbench, 'shell_context', return_value={'workbench_enabled': True}), \
                patch.object(workbench.search, 'get_photo', return_value=None) as lookup:
            request = self.request()
            request.session['workbench_last_photo'] = 'missing'
            self.assertEqual(workbench.compare(request).url, reverse('intake'))
            lookup.assert_not_called()
            with self.assertRaises(Http404):
                workbench._comparison(self.request({'photo': 'missing'}))

    def test_test_completion_includes_unresolved_observations(self):
        from archive_research.web.ui.baseline import _recorded
        row = dict(C='nein', D='0.5', E='1', F='0', G='0', H='offen', I='Quelle nicht auffindbar')
        self.assertTrue(_recorded(row))
        self.assertFalse(_recorded({**row, 'D': ''}))
        self.assertFalse(_recorded({**row, 'I': ''}))
        self.assertFalse(_recorded({**row, 'H': 'bearbeitet'}))
        self.assertTrue(_recorded({**row, 'H': 'bearbeitet', 'J': 'Signatur, Blatt 2'}))

    def test_replaced_crop_refuses_old_shortlist_link(self):
        with patch.object(workbench, 'shell_context', return_value={'workbench_enabled': True}), \
                patch.object(workbench.reviews, 'configured_store', return_value=None), \
                patch.object(workbench.search, 'get_crop', return_value={'key': 'crop', 'digest': 'b'*64}):
            response = workbench.compare(self.request(dict(crop='crop', crop_revision='a'*64)))
        self.assertEqual(response.status_code, 409)

    def test_backup_failure_warns_only_the_saving_request(self):
        from django.http import HttpResponseRedirect
        from archive_research.web.history import authored
        from archive_research.web.ui import views
        def respond(request):
            if request.method == 'POST':
                authored.backup_after_save()
            return HttpResponseRedirect('/')
        handle = views.PrivateResponseMiddleware(respond)
        with (patch.object(authored, 'config', return_value={'backup': 'fixture'}),
              patch.object(authored, 'backup', side_effect=OSError('full')),
              patch.object(views.messages, 'warning') as warning, self.assertLogs(authored.__name__)):
            self.assertEqual(handle(RequestFactory().post('/')).status_code, 302)
            handle(self.request())
        warning.assert_called_once()
        self.assertIn('Sicherung ist fehlgeschlagen', warning.call_args.args[1])
        self.assertFalse(authored.backup_failed.get())

    def test_commit_disconnect_requires_exact_confirmation_and_never_retries(self):
        from contextlib import contextmanager
        from django.db import DatabaseError
        from unittest.mock import Mock
        from archive_research.web.history import authored

        @contextmanager
        def disconnected(**kwargs):
            yield
            raise DatabaseError('commit interrupted')

        db = Mock()
        from contextlib import nullcontext
        db.cursor.return_value = nullcontext()
        journal = authored.Journal('reviews')
        store = SimpleNamespace(backend=journal)
        with (patch.object(authored, 'connections', {'workbench': db}),
              patch.object(authored, 'settings', DATABASES={'workbench': {'ENGINE': 'postgresql'}}),
              patch.object(authored, '_lock_projection'),
              patch.object(authored.transaction, 'atomic', disconnected),
              patch.object(authored, 'backup_after_save') as backup,
              patch.object(journal, 'read', side_effect=[b'old', b'old-new-more'])):
            journal.expected = b'old-new'
            with self.assertRaises(DatabaseError), authored.stable_projection(store):
                pass
            backup.assert_not_called()
            with authored.stable_projection(store):
                pass
            backup.assert_called_once()
            self.assertEqual(db.close.call_count, 2)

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


class VisualSuggestionTests(SimpleTestCase):
    def setUp(self):
        from unittest.mock import Mock
        self.store = Mock()
        self.photo = {'key': 'photo', 'payload': {'metadata': {
            'master_relative_path': 'photo.tif', 'inventory': 'TFA-1'}}}
        self.hits = [{'key': key, 'page': {'key': 'page'}, 'distance': 0.1, 'payload': {'page_key': key}}
                     for key in ('anchor', 'second', 'unsure', 'selected', 'alternative', 'changed', 'rejected')]
        self.statuses = {'anchor': 'accepted', 'second': 'accepted', 'unsure': 'unsure', 'rejected': 'rejected'}

        def match(photo, hit):
            status = self.statuses.get(hit['key'])
            stale = hit['key'] == 'changed'
            return {'binding': hit['key'] + '-binding', 'revision': int(bool(status) or stale),
                    'stale': stale, 'current': {'status': status} if status else None}

        self.store.match.side_effect = match

    def comparison(self, selected='selected'):
        from archive_research.web.search import visual_review

        request = RequestFactory().get('/pruefen/', {'photo': 'photo', 'crop': selected})
        crop = {'key': selected, 'payload': {'page_key': selected}}
        with (patch.object(workbench.search, 'get_photo', return_value=self.photo),
              patch.object(workbench.search, 'get_crop', return_value=crop),
              patch.object(workbench.search, 'visual_neighbors', return_value=[dict(hit) for hit in self.hits]),
              patch.object(visual_review, 'captions_for_photo', return_value=[]),
              patch.object(workbench.reviews, 'configured_store', return_value=self.store),
              patch.object(workbench.reviews, 'crop_review', return_value={})):
            return workbench._comparison(request)

    def test_open_alternatives_can_be_hidden_without_changing_review_state_or_rank(self):
        from django.template.loader import render_to_string

        context = self.comparison()
        self.assertEqual([hit['key'] for hit in context['active_hits']],
                         ['anchor', 'second', 'unsure', 'selected', 'changed'])
        self.assertEqual([(hit['key'], hit['rank']) for hit in context['open_hits']], [('alternative', 5)])
        self.assertEqual([hit['key'] for hit in context['rejected_hits']], ['rejected'])
        self.assertEqual(context['selected_hit']['rank'], 4)
        html = render_to_string('research_web/workbench_compare.html', context)
        self.assertIn('<details class="wb-suggestions" open>', html)
        self.assertIn('Weitere Vorschläge ausblenden', html)
        self.assertIn('Weitere Vorschläge einblenden (1)', html)
        self.assertNotIn('name="target"', html)
        self.assertNotIn('value="dismiss"', html)
        self.store.save_match.assert_not_called()

    def test_twenty_one_alternatives_remain_available_for_a_second_reprint(self):
        self.hits = [self.hits[0]] + [dict(self.hits[1], key=f'other-{i}') for i in range(21)]
        context = self.comparison('anchor')
        self.assertEqual(len(context['open_hits']), 21)
        self.assertEqual([hit['key'] for hit in context['active_hits']], ['anchor'])
        self.assertEqual(context['rejected_hits'], [])
        self.assertTrue(all(hit['url'] for hit in context['open_hits']))
        self.store.save_match.assert_not_called()
        self.statuses['other-20'] = 'accepted'
        context = self.comparison('other-20')
        self.assertEqual([hit['key'] for hit in context['active_hits']], ['anchor', 'other-20'])
        self.assertEqual(len(context['open_hits']), 20)

    def test_open_alternatives_stay_in_rank_order_without_a_confirmed_match(self):
        self.statuses.update(anchor='unsure', second='unsure')
        context = self.comparison()
        self.assertEqual(context['open_hits'], [])
        self.assertEqual([hit['key'] for hit in context['active_hits']],
                         ['anchor', 'second', 'unsure', 'selected', 'alternative', 'changed'])

    def test_obsolete_bulk_post_returns_to_comparison_before_opening_store(self):
        request = RequestFactory().post('/pruefen/speichern/', {
            'action': 'dismiss', 'photo': 'photo', 'crop': 'anchor', 'target': ['alternative-binding'],
        })
        request.user = SimpleNamespace(is_authenticated=True, is_staff=True)
        with (patch.object(workbench, 'shell_context', return_value={'workbench_enabled': True}),
              patch.object(workbench.reviews, 'configured_store') as configured_store):
            response = workbench.save_review(request)
        self.assertEqual(response.status_code, 409)
        self.assertContains(response, 'offene Vorschläge ausblenden', status_code=409)
        configured_store.assert_not_called()


class BaselineDecisionTests(SimpleTestCase):
    def setUp(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from django.contrib.messages.storage.cookie import CookieStorage
        from archive_research.web.ui import baseline
        self.baseline = baseline
        self.factory = RequestFactory()
        self.user = SimpleNamespace(is_authenticated=True, is_staff=True, get_username=lambda: 'fixture')
        self.storage = CookieStorage
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.case = dict(id=1, title='Versuch', question='Was steht im Text?', locator='Blatt 1',
                         source='/archive/units/demo/masters/source.pdf', page='1', row={})
        self.project = {'mode': 'local_review', 'manual_baseline': {'workbook': 'fixture'}}
        self.enterContext(override_settings(PROJECT=self.project, RUNTIME_ROOT=self.root,
            DATABASES={'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': ':memory:'}, 'workbench': {}},
            MACHINE={'source_roots': {'archive': '/archive'}, 'workbench': {'review_root': str(self.root)}}))
        self.enterContext(patch.object(baseline, 'workbook_cases', side_effect=lambda path: [dict(self.case)]))

    def request(self, data=None):
        request = self.factory.get('/cases/') if data is None else self.factory.post('/cases/tests/1/', data)
        request.user = self.user
        request._messages = self.storage(request)
        return request

    def test_save_reload_edit_conflict_and_validation(self):
        from archive_research.web.history.caption_review import configured_store
        evidence = self.baseline._evidence(self.case)
        state = configured_store().baseline(evidence)
        from html.parser import HTMLParser
        class FormTokens(HTMLParser):
            def handle_starttag(self, tag, attrs):
                values = dict(attrs)
                if tag == 'input' and values.get('name') == 'workbook_version':
                    self.version = values['value']
        tokens = FormTokens()
        tokens.feed(self.baseline.decision(self.request(), 1).content.decode())
        data = dict(binding=state['binding'], revision='0', workbook_version=tokens.version,
                    status='bearbeitet', finding='Eine Fähre.')
        self.assertContains(self.baseline.decision(self.request(data), 1), 'Fundstelle', status_code=400)
        self.assertFalse(list(self.root.iterdir()))
        data.update(citation='Seite 7', minutes='1,5', corrections='0')
        self.case['row']['I'] = 'Neuere Beobachtung'
        self.assertEqual(self.baseline.decision(self.request(data), 1).status_code, 409)
        self.assertFalse(list(self.root.iterdir()))
        self.case['row'].clear()
        response = self.baseline.decision(self.request(data), 1)
        self.assertEqual(response.url, reverse('workbench_test_decision', args=(1,)))
        current = configured_store().baseline(evidence)['current']
        self.assertEqual(current['metrics'], {'minutes': '1.5', 'corrections': 0})
        self.assertContains(self.baseline.current_tests(self.request()), 'Erfasst (1)')
        detail = self.baseline.decision(self.request(), 1)
        self.assertContains(detail, 'Eine Fähre.')
        self.assertContains(detail, 'Seite 7')
        data.update(status='offen', finding='Eine Rückfrage', citation='')
        self.assertContains(self.baseline.decision(self.request(data), 1), 'Eine Rückfrage', status_code=409)
        self.assertEqual(self.baseline.decision(self.request({**data, 'revision': '1'}), 1).status_code, 302)
        self.assertEqual(configured_store().baseline(evidence)['current']['status'], 'offen')

    def test_workbook_maps_only_the_original_intake_path(self):
        old = '/old/intake/source.jpg'
        new = '/new/intake/source.jpg'
        self.project['manual_baseline'].update(workbook_intake_source=old, intake_source=new)
        self.case['source'] = old
        case, = self.baseline._assignments(self.request())
        self.assertEqual(self.baseline._evidence(case)['source'], 'intake/source.jpg')
        self.assertEqual(self.case['source'], old)
        self.case['source'] = '/elsewhere/source.jpg'
        foreign, = self.baseline._assignments(self.request())
        with self.assertRaises(ValueError):
            self.baseline._evidence(foreign)

    def test_legacy_observation_and_access(self):
        from django.core.exceptions import PermissionDenied
        self.case['row'] = dict(C='nein', D='1', E='0', F='0', G='0', H='offen', I='Bisher ungeklärt')
        self.assertContains(self.baseline.current_tests(self.request()), 'Erfasst (1)')
        self.assertContains(self.baseline.decision(self.request(), 1), 'Bisher ungeklärt')
        self.assertFalse(list(self.root.iterdir()))
        self.user.is_staff = False
        with self.assertRaises(PermissionDenied):
            self.baseline.decision(self.request({'status': 'offen'}), 1)

    def caption_fixture(self):
        from archive_research.workbench_inputs import _key
        self.case.update(source='/archive/units/wf-sender/masters/demo.pdf', locator='Ausgabe A')
        source = dict(root='holdings', path='units/wf-sender/masters/demo.pdf', page=3, sha256='d' * 64)
        basis = dict(source=source, coordinate_space='pdf points', page_key='leaf')
        result = dict(root='research', path='wf-sender/lines.json', sha256='a' * 64, selector='/lines/2')
        image = dict(root='research', path='wf-sender/photo.zip', sha256='b' * 64, member='photo.png',
                     member_sha256='e' * 64)
        page = dict(key=_key('wf-sender', 'page', 'leaf'), payload=dict(basis, pdf_dimensions_pt=[100, 200]))
        line = dict(key=_key('wf-sender', 'passage', 'caption', 'leaf', 'c1'), text='Am W3rk',
                    payload=dict(basis, method='caption', caption_id='c1', box_pdf_pt_xyxy=[4, 101, 80, 110],
                                 result=result))
        crop = dict(key=_key('wf-sender', 'region', 'wf-figure', 'photo'), captions=[line], page=page,
                    box_percent=dict(left=4, top=5, width=76, height=45),
                    payload=dict(basis, method='wf-figure', crop_key='photo', box_pdf_pt_xyxy=[4, 10, 80, 100],
                                 crop=image, result=dict(image, selector='/photos/1'), caption_result=result))
        self.project['manual_baseline']['caption'] = dict(case_id=1, crop_key=crop['key'], passage_key=line['key'],
                                                         location='Foto unten links')
        self.enterContext(patch.object(self.baseline.search, 'get_crop', return_value=crop))
        return crop, line

    def caption_data(self):
        from html.parser import HTMLParser
        data = {}

        class Tokens(HTMLParser):
            def handle_starttag(self, tag, attrs):
                values = dict(attrs)
                if tag == 'input' and values.get('type') == 'hidden':
                    data[values['name']] = values.get('value', '')

        response = self.baseline.decision(self.request(), 1)
        self.assertEqual(response.status_code, 200)
        Tokens().feed(response.content.decode())
        return dict(data, status='bearbeitet', citation='Ausgabe A, PDF-Blatt 3, Foto unten links',
                    role='caption', reading='Am Werk')

    def test_failed_write_preserves_caption_note_and_citation_without_claiming_success(self):
        from django.db import DatabaseError
        from archive_research.web.history.workbench_reviews import ReviewStore
        self.caption_fixture()
        data = dict(self.caption_data(), finding='Testentwurf', citation='Blatt drei')
        with patch.object(ReviewStore, 'save_baseline', side_effect=DatabaseError('test disconnect')):
            response = self.baseline.decision(self.request(data), 1)
        for text in ('Am Werk', 'Testentwurf', 'Blatt drei', 'nicht bestätigt'):
            self.assertContains(response, text, status_code=503)

    def test_missing_passages_do_not_hide_current_captions(self):
        from archive_research.workbench_inputs import _key
        from archive_research.web.history import caption_review
        crop, line = self.caption_fixture()
        store = caption_review.configured_store()
        for i in range(11):
            cid = f'{i:02d}'
            line['payload']['caption_id'] = cid
            line['key'] = _key('wf-sender', 'passage', 'caption', 'leaf', cid)
            store.save_line(crop, line, binding=store.line(crop, line)['binding'], relationship_revision=0,
                            transcription_revision=0, role='caption', text=f'Werk {i}', author='Editor')
        present = dict(line, page=crop['page'], digest='f'*64)
        with patch.object(caption_review.search, 'get_passage',
                          side_effect=lambda key: present if key == present['key'] else None):
            hits = caption_review.enrichment_hits('Werk', caption_review.configured_store())
        self.assertEqual([hit['text'] for hit in hits], ['Werk 10'])

    def test_caption_comparison_reopens_shared_reading_and_keeps_raw_ocr(self):
        from archive_research.web.history.caption_review import configured_store
        crop, line = self.caption_fixture()
        self.assertNotContains(self.baseline.current_tests(self.request()), 'Was steht im Text?')
        detail = self.baseline.decision(self.request(), 1)
        for text in ('Gehört diese Bildunterschrift', 'Welche Wörter', 'Am W3rk', 'PDF-Blatt 3, Foto unten links',
                     'top:50.5%', 'page=3', '/beleg/crop/', '/beleg/leaf/', '/beleg/line/', '/pruefen/?crop='):
            self.assertContains(detail, text)
        data = self.caption_data()
        self.assertEqual(self.baseline.decision(self.request(dict(data, role='')), 1).status_code, 400)
        self.assertFalse(list(self.root.iterdir()))
        self.assertEqual(self.baseline.decision(self.request(data), 1).status_code, 302)
        state = configured_store().line(crop, line)
        self.assertEqual(state['relationship']['current']['role'], 'caption')
        self.assertEqual(state['transcription']['current']['text'], 'Am Werk')
        self.assertContains(self.baseline.current_tests(self.request()), 'Erfasst (1)')
        reopened = self.baseline.decision(self.request(), 1)
        for text in ('Am W3rk', 'Am Werk', 'Gespeicherte Lesung', 'value="caption" selected'):
            self.assertContains(reopened, text)
        edit = dict(self.caption_data(), role='unsure', finding='Name unklar')
        self.assertEqual(self.baseline.decision(self.request(edit), 1).status_code, 302)
        self.assertContains(self.baseline.decision(self.request(), 1), 'Name unklar')
        self.assertEqual(configured_store().line(crop, line)['relationship']['current']['role'], 'unsure')
        self.assertEqual(configured_store().line(crop, line)['transcription']['revision'], 1)

    def test_caption_search_reuses_only_current_line_and_photo_review(self):
        import json
        from archive_research.web.search import archive_search
        from archive_research.web.ui import archive_view as research
        from archive_research.web.history.caption_review import configured_store
        crop, line = self.caption_fixture()
        data = self.caption_data()
        self.assertEqual(self.baseline.decision(self.request(data), 1).status_code, 302)
        passage = dict(line, page=crop['page'], digest='f'*64)
        self.enterContext(patch.object(archive_search.search, 'get_passage', return_value=passage))

        def packet(term):
            hits = archive_search.readings(self.request(), term, 'wf-sender')
            prompt = research.evidence_prompt(dict(readings=hits))
            return json.loads(prompt.split('\n\n', 1)[1]) if prompt else {}

        store = configured_store()
        before = store.path.read_bytes()
        hit, = packet('Am Werk')['Lesungen']
        self.assertEqual(hit['original'], 'Am W3rk')
        self.assertEqual(hit['citation'], data['citation'])
        self.assertEqual(hit['relationship'], 'Bildunterschrift')
        self.assertEqual(hit['url'], '/cases/tests/1/')
        self.assertIn('revision=' + 'f'*64, hit['scan'])
        self.assertIn('/beleg/line/', hit['detail'])
        self.assertIn('#line-review', hit['comparison'])
        self.assertEqual(store.path.read_bytes(), before)
        edit = dict(self.caption_data(), role='unsure', finding='Name unklar')
        self.assertEqual(self.baseline.decision(self.request(edit), 1).status_code, 302)
        question, = packet('Name unklar')['Offene Fragen']
        self.assertEqual(question['note'], 'Name unklar')
        store.save_line(crop, line, binding=data['line_binding'], relationship_revision=2,
                        transcription_revision=1, role='unsure', text='Ein Werk', author='Editor')
        self.assertFalse(packet('Name unklar'))
        self.assertFalse(packet('Am Werk'))
        newer, = packet('Ein Werk')['Lesungen']
        self.assertEqual((newer['author'], newer['revision']), ('Editor', 2))
        self.assertNotIn('relationship', newer)
        self.assertNotIn('Testfall', newer['title'])
        passage['text'] = 'changed OCR'
        self.assertFalse(packet('Ein Werk'))

    def test_photo_search_reuses_current_pruefen_decisions(self):
        import json
        from urllib.parse import parse_qs, urlsplit
        from archive_research.workbench_inputs import _key
        from archive_research.web.search import archive_search
        from archive_research.web.ui import archive_view as research
        from archive_research.web.history.caption_review import configured_store

        crop, line = self.caption_fixture()
        crop['digest'] = 'f' * 64
        passage = dict(line, page=crop['page'], digest='d' * 64)
        photos = {}
        for inventory in ('TFA-1', 'TFA-2'):
            key = _key('tfa', 'catalogue.objects', inventory)
            metadata = dict(inventory=inventory, master_relative_path=f'masters/{inventory}.tif',
                            master_sha256='a' * 64, access_relative_path=f'export/{inventory}.jpg',
                            access_sha256='b' * 64)
            photos[inventory] = dict(key=key, payload={'metadata': metadata}, digest='f' * 64)
        photo_by_key = {photo['key']: photo for photo in photos.values()}
        self.enterContext(patch.object(archive_search, '_inventory_photos', side_effect=lambda term, number: {
            photo['key']: photo for inventory, photo in photos.items() if inventory.casefold() == term}))
        self.enterContext(patch.object(archive_search.search, 'get_photo',
                                     side_effect=lambda key, **kwargs: photo_by_key.get(key)))
        self.enterContext(patch.object(archive_search.search, 'get_passage',
                                     side_effect=lambda key, **kwargs: passage if key == line['key'] else None))
        store = configured_store()

        def save(inventory, status, reason):
            photo = photos[inventory]
            state = store.match(photo, crop)
            return store.save_match(photo, crop, binding=state['binding'], revision=state['revision'],
                                    status=status, reason=reason, author='Reviewer')

        def matches(query):
            return archive_search.photo_matches(query, '', configured_store())

        save('TFA-1', 'accepted', 'Die Fensterfront stimmt überein.')
        save('TFA-2', 'unsure', 'Ist die zweite Aufnahme seitenverkehrt?')
        reading = store.line(crop, line)
        reading = store.save_line(crop, line, binding=reading['binding'], relationship_revision=0,
                                  transcription_revision=0, role='caption', author='Editor')
        self.assertCountEqual([row['inventory'] for row in matches('Am W3rk')], photos)
        store.save_line(crop, line, binding=reading['binding'], relationship_revision=1,
                        transcription_revision=0, role='caption', text='Am Werk', author='Editor')

        before = store.path.read_bytes()
        rows = matches('Am Werk')
        self.assertCountEqual([row['inventory'] for row in rows], photos)
        by_inventory = {row['inventory']: row for row in rows}
        for inventory, status in (('TFA-1', 'accepted'), ('TFA-2', 'unsure')):
            with self.subTest(inventory=inventory):
                row = by_inventory[inventory]
                self.assertEqual((row['status'], row['open'], row['revision']), (status, status == 'unsure', 1))
                caption, = row['lines']
                self.assertEqual((caption['text'], caption['original']), ('Am Werk', 'Am W3rk'))
                comparison = urlsplit(row['comparison'])
                self.assertEqual(comparison.path, reverse('workbench_compare'))
                self.assertEqual(comparison.fragment, 'line-review')
                params = parse_qs(comparison.query)
                self.assertEqual(params['photo'], [photos[inventory]['key']])
                self.assertEqual(params['crop'], [crop['key']])
                self.assertEqual(params['line'], [line['key']])
                image = urlsplit(row['photo'])
                self.assertEqual(image.path, reverse('workbench_media', args=('photo',)))
                self.assertEqual(parse_qs(image.query), {'key': [photos[inventory]['key']],
                                                        'revision': [photos[inventory]['digest']]})
                scan = urlsplit(caption['scan'])
                self.assertEqual(scan.path, reverse('workbench_media', args=('passage-page',)))
                self.assertEqual(parse_qs(scan.query), {'key': [line['key']], 'revision': [passage['digest']]})
        prompt = research.evidence_prompt(dict(matches=rows))
        packet = json.loads(prompt.split('\n\n', 1)[1])
        self.assertEqual([row['inventory'] for row in packet['Belegte Befunde']], ['TFA-1'])
        self.assertEqual([row['inventory'] for row in packet['Offene Fragen']], ['TFA-2'])
        self.assertEqual(store.path.read_bytes(), before)

        found, = matches('fensterfront')
        self.assertEqual(found['note'], 'Die Fensterfront stimmt überein.')
        save('TFA-1', 'accepted', 'Das Geländer stimmt überein.')
        self.assertEqual(matches('fensterfront'), [])
        revised, = matches('geländer')
        self.assertEqual((revised['inventory'], revised['revision']), ('TFA-1', 2))
        save('TFA-1', 'rejected', 'Anderes Negativ.')
        self.assertEqual(matches('geländer'), [])
        self.assertEqual(matches('anderes negativ'), [])
        self.assertEqual([row['inventory'] for row in matches('Am Werk')], ['TFA-2'])

        self.assertFalse(matches('Am W3rk'))
        self.assertFalse(archive_search.photo_matches('Am Werk', 'feb', configured_store()))
        self.assertEqual(matches('TFA-2')[0]['status'], 'unsure')
        state = store.line(crop, line)
        store.save_line(crop, line, binding=state['binding'], relationship_revision=1,
                        transcription_revision=1, role='unrelated', author='Editor')
        self.assertFalse(matches('Am Werk'))
        self.assertEqual(matches('seitenverkehrt')[0]['lines'], [])
        store.save_line(crop, line, binding=state['binding'], relationship_revision=2,
                        transcription_revision=1, role='caption', author='Editor')
        self.assertEqual(len(matches('Am Werk')), 1)
        passage['text'] = 'Aktualisierte OCR'
        self.assertEqual(matches('Am Werk'), [])
        uncertain, = matches('seitenverkehrt')
        self.assertEqual(uncertain['lines'], [])
        photos['TFA-2']['payload']['metadata']['master_sha256'] = 'c' * 64
        self.assertEqual(matches('seitenverkehrt'), [])

    def test_unchanged_multiline_ocr_in_both_editors(self):
        from archive_research.web.history.caption_review import configured_store
        crop, line = self.caption_fixture()
        line['text'] = ' Am Werk\noben '
        data = dict(self.caption_data(), reading=' Am Werk\r\noben ')
        self.assertEqual(self.baseline.decision(self.request(dict(data, reading='   ')), 1).status_code, 400)
        self.assertEqual(self.baseline.decision(self.request(data), 1).status_code, 302)
        saved = configured_store().line(crop, line)
        self.assertEqual(saved['transcription']['revision'], 0)
        self.assertNotContains(self.baseline.decision(self.request(), 1), 'inzwischen geändert')
        request = self.request(dict(data, action='line', crop=crop['key'], line=line['key'],
                                    binding=saved['binding'], relationship_revision='1'))
        self.assertEqual(workbench.save_review(request).status_code, 302)
        self.assertEqual(configured_store().line(crop, line)['transcription']['revision'], 0)

    def test_caption_conflict_does_not_save_partial_answer(self):
        from archive_research.web.history.caption_review import configured_store
        crop, line = self.caption_fixture()
        data = self.caption_data()
        store = configured_store()
        store.save_line(crop, line, binding=data['line_binding'], relationship_revision=0,
                        transcription_revision=0, role='context', text='Im Werk', author='other')
        before = store.path.read_bytes()
        self.assertContains(self.baseline.decision(self.request(data), 1), 'Am Werk', status_code=409)
        self.assertEqual(before, store.path.read_bytes())
        self.assertContains(self.baseline.current_tests(self.request()), 'Ausstehend (1)')
        self.assertContains(self.baseline.decision(self.request(), 1), 'Im Werk')
        self.case['source'] = '/archive/units/wf-sender/masters/other.pdf'
        self.assertContains(self.baseline.decision(self.request(data), 1), data['reading'], status_code=409)
        self.case['source'] = '/archive/units/wf-sender/masters/demo.pdf'
        crop['captions'].clear()
        self.assertContains(self.baseline.decision(self.request(data), 1), data['reading'], status_code=409)
        self.assertEqual(before, store.path.read_bytes())

    def test_caption_concurrent_edit_after_form_validation_preserves_both_revisions(self):
        from archive_research.web.history.caption_review import configured_store
        crop, line = self.caption_fixture()
        data = self.caption_data()
        self.assertEqual(self.baseline.decision(self.request(data), 1).status_code, 302)
        edit = dict(self.caption_data(), role='unrelated', reading='Am Berg', finding='Neue Notiz')
        store = configured_store()
        store.save_line(crop, line, binding=data['line_binding'], relationship_revision=1,
                        transcription_revision=1, role='caption', text='Ein Werk', author='other')
        before = store.path.read_bytes()
        self.assertContains(self.baseline.decision(self.request(edit), 1), 'Neue Notiz', status_code=409)
        self.assertEqual(before, store.path.read_bytes())
        reopened = self.baseline.decision(self.request(), 1)
        self.assertContains(reopened, 'inzwischen geändert')
        self.assertContains(reopened, 'Ein Werk')

    def example_fixture(self):
        from hashlib import sha256
        image = self.root / 'scan.jpg'
        image.write_bytes(b'example source')
        self.case.update(source=str(image))
        target = dict(case_id=1, title='Formular prüfen', question='Stimmen die Daten?',
                      origin='OCR', source='intake/scan.jpg', sha256=sha256(image.read_bytes()).hexdigest(),
                      proposal='Juli 196l', citation='Blatt 1', verdict='Passen die Angaben?',
                      edit_label='Lesung', views=[dict(kind='source', label='Blatt 1')])
        self.project['manual_baseline'].update(intake_source=str(image), comparisons=[target])
        return image, target

    def test_comparison_reopen_change_and_preserve_original(self):
        from archive_research.web.history.caption_review import configured_store
        image, target = self.example_fixture()
        detail = self.baseline.decision(self.request(), 1)
        for text in ('Stimmen die Daten?', 'Juli 196l', 'Passen die Angaben?', '?view=0', 'Vorschlag prüfen'):
            self.assertContains(detail, text)
        self.assertNotContains(detail, 'Was steht im Text?')
        data = dict(self.caption_data(), verdict='partial', reading='Juli 1961', finding='Ziffer geprüft')
        self.assertEqual(self.baseline.decision(self.request(dict(data, verdict='')), 1).status_code, 400)
        self.assertEqual(self.baseline.decision(self.request(data), 1).status_code, 302)
        case = self.baseline._assignments(self.request())[0]
        record = configured_store().baseline(self.baseline._evidence(case))['current']
        self.assertEqual(record['comparison']['original'], target['proposal'])
        self.assertEqual(record['comparison']['verdict'], 'partial')
        self.assertEqual(record['comparison']['reading'], 'Juli 1961')
        self.assertContains(self.baseline.current_tests(self.request()), 'Erfasst (1)')
        detail = self.baseline.decision(self.request(), 1)
        for text in ('Juli 196l', 'Juli 1961', 'Ziffer geprüft', 'value="partial" selected'):
            self.assertContains(detail, text)
        self.assertEqual(self.baseline.decision(self.request(dict(data, verdict='no')), 1).status_code, 409)
        updated = dict(self.caption_data(), verdict='unsure', reading='Juli 196[?]', finding='')
        self.assertEqual(self.baseline.decision(self.request(updated), 1).status_code, 302)
        self.assertContains(self.baseline.decision(self.request(), 1), 'Juli 196[?]')
        target['views'][0]['label'] = 'Anderer Beleg'
        self.assertContains(self.baseline.current_tests(self.request()), 'Ausstehend (1)')
        self.assertEqual(self.baseline.decision(self.request(updated), 1).status_code, 409)
        self.assertEqual(image.read_bytes(), b'example source')

    def test_replaced_intake_scan_cannot_supply_a_current_reading(self):
        from archive_research.web.search import archive_search
        image, _ = self.example_fixture()
        data = dict(self.caption_data(), verdict='partial', reading='Juli 1961', finding='Ziffer geprüft')
        self.assertEqual(self.baseline.decision(self.request(data), 1).status_code, 302)
        hit, = archive_search.readings(self.request(), 'Juli 1961', '')
        self.assertEqual(hit['original'], 'Juli 196l')
        self.assertIn('?view=0&v=', hit['scan'])
        image.write_bytes(b'changed source')
        self.assertFalse(archive_search.readings(self.request(), 'Juli 1961', ''))
        self.assertFalse(archive_search.readings(self.request(), 'Ziffer geprüft', ''))

    def test_changed_proposal_or_source_refuses_old_form(self):
        from archive_research.web.history.caption_review import configured_store
        image, target = self.example_fixture()
        data = dict(self.caption_data(), verdict='yes', reading='Juli 196l')
        target['proposal'] = 'Change'
        self.assertEqual(self.baseline.decision(self.request(data), 1).status_code, 409)
        target['proposal'] = data['reading']
        image.write_bytes(b'different source')
        self.assertContains(self.baseline.decision(self.request(data), 1), data['reading'], status_code=409)
        self.assertFalse(configured_store().path.exists())

    def test_comparison_detail_requires_current_source_staff_and_valid_slot(self):
        self.example_fixture()
        version = self.caption_data()['example_version']
        for view, token in [('1', version), ('-1', version), ('0', 'other'), ('../scan.jpg', version)]:
            req = self.request()
            req.GET = dict(view=view, v=token)
            with self.assertRaises(Http404):
                self.baseline.current_tests(req, 1)
        from django.core.exceptions import PermissionDenied
        self.user.is_staff = False
        with self.assertRaises(PermissionDenied):
            self.baseline.current_tests(self.request(), 1)

    def test_same_pdf_different_leaf_or_mismatched_parent_is_not_the_example(self):
        from archive_research.web.research.baseline_evidence import _reference
        from archive_research.web.history.workbench_reviews import ReviewError
        source = dict(sha256='a' * 64, page=2)
        view = dict(kind='line', key='demo', sha256=source['sha256'], page=2, line_box=[1, 2, 3, 4])
        line = dict(payload=dict(source=source, method='caption', box_pdf_pt_xyxy=view['line_box']),
                    page=dict(payload=dict(source=source.copy())))
        with patch.object(self.baseline.search, 'get_passage', return_value=line):
            self.assertIs(_reference(view), line)
            line['page']['payload']['source']['page'] = 3
            with self.assertRaises(ReviewError):
                _reference(view)
            source['page'] = 3
            with self.assertRaises(ReviewError):
                _reference(view)
        with patch.object(self.baseline.search, 'get_page', return_value=line['page']):
            with self.assertRaises(ReviewError):
                _reference(dict(view, kind='leaf'))
