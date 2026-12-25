"""Whole-page corrections stay source-bound and reuse the private workbench history."""
from copy import deepcopy
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.test import RequestFactory, SimpleTestCase, override_settings
from django.urls import reverse

from archive_research.web.search import archive_search
from archive_research.web.research import page_readings as pg
from archive_research.web.ui import reading_review as rv
from archive_research.web.history.workbench_reviews import ReviewStore, ReviewConflict, ReviewError


class PageReadingTests(SimpleTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = ReviewStore(Path(tmp.name))
        self.src = {'root': 'holdings', 'path': 'units/aeb/masters/a.pdf', 'page': 3, 'sha256': 'a'*64}
        self.row = {'unit': 'aeb', 'kind': 'extract.ocr', 'key': 'aeb:extract.ocr:["a"]',
                    'text': 'Test 5', 'digest': 'b'*64, 'payload': {'source': self.src}}
        with patch.object(pg, 'record', return_value=self.row), patch.object(pg, 'siblings', return_value=[self.row]):
            self.detail = pg.comparison(self.row['key'])
        self.evidence = self.detail['evidence']
        self.state = self.store.page_reading(self.evidence)

    def test_excerpt_scan_requires_matching_leaf_through_both_readings(self):
        excerpt = dict(prior_record='aeb:extract.trial_ocr:["a"]', source=self.src)
        trial = dict(source=self.src, prior_record=self.row['key'])
        with patch.object(pg.search, '_rows', return_value=[dict(payload=trial)]), \
                patch.object(pg, 'record', return_value=self.row):
            self.assertIn('reading-page', pg.excerpt_scan('aeb', excerpt))
            trial['source'] = dict(self.src, page=4)
            self.assertEqual(pg.excerpt_scan('aeb', excerpt), '')
            self.assertEqual(pg.excerpt_scan('aeb', dict(excerpt, source=trial['source'])), '')

    def test_formatting_preserves_tables_digits_and_alphabets(self):
        self.assertEqual(pg.normalize('\ufeffАБ  4-5 \r\nN  Hü\t10\n'), 'АБ  4-5\nN  Hü\t10')
        words = [dict(block=1, paragraph=1, line=n, text=t) for n,t in enumerate(('Test','5'))]
        self.assertEqual(pg._lines(words, 'Test 5'), 'Test\n5')
        self.assertEqual(pg._lines(words, 'Test  5'), 'Test  5')
        self.assertEqual(pg._lines(words, 'Test 6'), 'Test 6')

    def test_exact_tsv_word_groups_and_escaped_differences(self):
        tsv = 'level\tblock_num\tpar_num\tline_num\ttext\n5\t1\t1\t1\tA\n5\t1\t1\t2\tB'
        self.assertEqual(pg._tsv_lines(tsv), 'A\nB')
        diff = pg._differences('A B', 'A <script>')
        self.assertEqual(''.join(i['text'] for i in diff), 'A <script>')
        self.assertTrue(diff[-1]['changed'])

    def test_crop_only_compares_matching_transport_and_coordinates(self):
        frame = dict(width=30, height=30, orientation=1, id='a', transport_sha256='e'*64)
        ocr = dict(frame, words=[dict(text='OK', source_xywh=[1, 1, 6, 6]),
                                 dict(text='foreign', source_xywh=[12, 12, 6, 6])])
        paddle = dict(frame, candidates=[dict(text='OK', box_xyxy=[0, 0, 10, 10])])
        self.assertTrue(pg.compare_regions(ocr, paddle)[0]['same'])
        self.assertFalse(pg.compare_regions(ocr, dict(paddle, orientation=2))[0]['bound'])
        self.assertTrue(pg.anomaly('The image is too blurry to recognize any text content.'))
        self.assertTrue(pg.anomaly('1 ' * 14))
        self.assertFalse(pg.anomaly('A 100 000'))

    def test_missing_page_and_foreign_units_fail_closed(self):
        for changed in ({'page': None}, {'page': 0}, {'path': 'units/tfa/masters/b.pdf'}, {'sha256': None}):
            with self.assertRaises((ReviewError,TypeError)):
                pg.source(dict(self.row, payload={'source': {**self.src, **changed}}))

    @override_settings(MACHINE={'source_roots': {'archive': '/fixture'}})
    def test_tiff_preview_uses_verified_descriptor_and_preserves_orientation(self):
        source = dict(self.src, path='units/aeb/masters/page.tif')
        row = dict(self.row, payload={'source': source})
        with (patch.object(rv, 'open_evidence') as op, patch.object(rv, 'verify_evidence') as verify,
              patch.object(Path, 'is_file', return_value=True), patch.object(subprocess, 'run') as run):
            handle = op.return_value.__enter__.return_value
            handle.fileno.return_value = 55
            handle.read.return_value = b'II*\0'
            run.return_value.stdout = b'\xff\xd8\xffimage'
            self.assertEqual(rv._scan(row)['Content-Type'], 'image/jpeg')
            verify.assert_called_once_with(handle, source['sha256'])
            self.assertIn('--no-rotate', run.call_args.args[0])
            self.assertIn('/proc/self/fd/55', run.call_args.args[0])
            self.assertEqual(run.call_args.kwargs['pass_fds'], (55,))
            handle.read.return_value = b'bad!'
            with self.assertRaises(ReviewError):
                rv._scan(row)
            run.assert_called_once()

    def test_prepared_frame_and_pdf_leaf_are_verified(self):
        for kind, filename, index in [('tiff', 'a.tif', 0), ('pdf', 'a.pdf', 2)]:
            src = dict(self.src, member=1, path='units/brigadebuecher/masters/' + filename)
            if kind == 'pdf':
                src['page'] = index
            else:
                del src['page']
            view = dict(kind=kind, source=src, member=1, index=index)
            row = dict(self.row, kind='extract.draft_transcript', unit='brigadebuecher',
                       payload={'source': src, 'content': {'prepared_view': view}})
            self.assertEqual(pg.source(row), src)
            view['index'] += 1
            with self.assertRaises(ReviewError):
                pg.source(row)

    @patch.object(pg.search, '_rows')
    def test_sibling_must_match_exact_file_and_page(self, rows):
        rows.return_value = [self.row, dict(self.row, payload={'source': dict(self.src, page=4)})]
        self.assertEqual(pg.siblings(self.row), [self.row])
        image = dict(self.src, path='units/aeb/masters/a.tif')
        del image['page']
        seed = dict(self.row, payload={'source': image})
        rows.return_value = [seed]
        self.assertEqual(pg.siblings(seed), [seed])
        self.assertIsNone(rows.call_args.args[2][-1])

    def save(self, text='März', **kwargs):
        params = dict(binding=self.state['binding'], revision=0, text=text, author='reviewer')
        return self.store.save_page_reading(self.evidence, **{**params, **kwargs})

    def test_revision_retry_stale_binding_and_new_producer(self):
        self.save()
        self.assertEqual(self.save()['revision'], 1)
        with self.assertRaises(ReviewConflict):
            self.save(text='Eins', author='second')
        self.assertEqual(self.save('Zwei', revision=1)['revision'], 2)
        changed = deepcopy(self.evidence)
        changed['key'] = 'aeb:extract.native_text:["b"]'
        changed['inputs'].insert(0, dict(key=changed['key'], digest='c'*64))
        state = ReviewStore(self.store.root).page_reading(changed)
        self.assertTrue(state['stale'])
        self.assertIsNone(state['current'])
        self.assertEqual(len(state['history']), 2)
        self.assertEqual(self.store.page_reading(dict(changed, source=dict(self.src, page=4)))['revision'], 0)
        self.assertFalse(self.store.find_transcriptions('Zwei'))

    def test_stale_pages_do_not_consume_the_twenty_visible_places(self):
        pages = {}
        for page in range(1, 23):
            key = f'aeb:extract.ocr:["{page}"]'
            evidence = dict(self.evidence, key=key, source=dict(self.src, page=page),
                            inputs=[dict(key=key, digest='a'*64)])
            self.store.save_page_reading(evidence, binding=self.store.page_reading(evidence)['binding'],
                                         revision=0, text=f'Lesung {page}', author='Tester')
            pages[key] = dict(evidence=deepcopy(evidence), filename='a.pdf')
            if page <= 20:
                pages[key]['evidence']['inputs'][0]['digest'] = 'b'*64
        with (patch.object(archive_search.baseline, '_assignments', return_value=[]),
              patch.object(pg, 'comparison', side_effect=pages.__getitem__)):
            hits = archive_search.readings(None, 'Lesung', 'aeb', store=self.store)
        self.assertEqual([hit['text'] for hit in hits], ['Lesung 21', 'Lesung 22'])

    def test_changed_ocr_requires_confirmation_and_identical_physical_scan(self):
        first = self.save()
        changed = dict(self.evidence, inputs=[dict(key=self.row['key'], digest='c'*64)])
        state = self.store.page_reading(changed)
        self.assertTrue(state['can_reuse'])
        def carry(evidence, confirm):
            return self.store.save_page_reading(evidence, binding=self.store.page_reading(evidence)['binding'],
                                                revision=1, text='März', author='Editor', confirm_scan=confirm)
        with self.assertRaises(ReviewConflict):
            carry(changed, False)
        replaced = dict(changed, source=dict(self.src, sha256='d'*64))
        self.assertFalse(self.store.page_reading(replaced)['can_reuse'])
        with self.assertRaises(ReviewConflict):
            carry(replaced, True)
        saved = carry(changed, True)
        self.assertEqual(saved['revision'], 2)
        self.assertEqual(saved['history'][0], first['current'])
        self.assertEqual(saved['current']['evidence'], changed)

    def test_second_producer_changes_between_scan_and_save_preserve_draft(self):
        other = dict(self.row, key='aeb:extract.prior_ocr:["b"]', kind='extract.prior_ocr', digest='c'*64)
        request = RequestFactory().post('/', dict(binding=self.state['binding'], revision=0, text='Entwurf'))
        request.user = SimpleNamespace(is_staff=True, is_authenticated=True, get_username=lambda:'reviewer')
        with (patch.object(rv.caption_review, 'configured_store', return_value=self.store),
              patch.object(rv, '_excerpts', return_value=[]), patch.object(rv, '_scan'),
              patch.object(pg, 'comparison', return_value=self.detail),
              patch.object(pg, 'record', return_value=self.row),
              patch.object(pg, 'siblings', return_value=[self.row, other])):
            response = rv._detail(request, self.row['key'])
        self.assertContains(response, 'Entwurf', status_code=409)
        self.assertFalse(self.store.path.exists())

    def test_only_latest_bound_page_is_searchable(self):
        self.save()
        with (patch.object(archive_search.caption_review, 'configured_store', return_value=self.store),
              patch.object(archive_search.baseline, '_assignments', return_value=[]),
              patch.object(pg, 'comparison', return_value=self.detail)):
            self.assertEqual(archive_search.readings(None, 'März', 'aeb')[0]['text'], 'März')
            self.assertEqual(archive_search.readings(None, 'März', 'feb'), [])
            self.evidence['inputs'][0]['digest'] = 'f'*64
            self.assertEqual(archive_search.readings(None, 'März', 'aeb'), [])

    def test_brigadebuch_and_report_keep_their_own_scans_and_latest_readings(self):
        import json
        from archive_research.web.ui import archive_view as research
        src = dict(self.src, path='units/brigadebuecher/masters/diary.pdf', member=1)
        view = dict(kind='pdf', source=src, member=1, index=src['page'])
        diary = dict(unit='brigadebuecher', kind='extract.draft_transcript', text='März [?]',
                     key='brigadebuecher:extract.draft_transcript:["b"]', digest='c'*64,
                     payload={'source': src, 'content': {'prepared_view': view}})
        self.enterContext(patch.object(archive_search.caption_review, 'configured_store', return_value=self.store))
        self.enterContext(patch.object(archive_search.baseline, '_assignments', return_value=[]))
        self.enterContext(patch.object(pg, 'record', side_effect={row['key']: row for row in (diary, self.row)}.__getitem__))
        self.enterContext(patch.object(pg.search, '_rows', return_value=[self.row]))
        evidence = pg.comparison(diary['key'])['evidence']
        self.store.save_page_reading(evidence, binding=self.store.page_reading(evidence)['binding'],
                                     revision=0, text='März 1961 [?]', author='Diary reviewer')
        self.save('März 1960')
        self.save('März 1962', revision=1)
        rows = archive_search.readings(None, 'März', '')
        packet = json.loads(research.evidence_prompt(dict(readings=rows)).split('\n\n', 1)[1])
        diary_hit, report_hit = sorted(packet['Lesungen'], key=lambda row: row['author'])
        self.assertEqual(diary_hit['text'], 'März 1961 [?]')
        self.assertEqual(diary_hit['original'], 'März [?]')
        self.assertIn('diary.pdf · Blatt 3', diary_hit['citation'])
        self.assertIn('revision=' + diary['digest'], diary_hit['scan'])
        self.assertEqual((report_hit['text'], report_hit['revision']), ('März 1962', 2))
        self.assertIn('revision=' + self.row['digest'], report_hit['scan'])
        self.assertFalse(archive_search.readings(None, 'März 1960', 'aeb'))
        diary['digest'] = 'f'*64
        self.assertFalse(archive_search.readings(None, 'März', 'brigadebuecher'))

    @override_settings(PROJECT={'mode': 'synthetic'})
    def test_local_staff_only(self):
        request = RequestFactory().get(reverse('workbench_reading'))
        request.user = SimpleNamespace(is_staff=False, is_authenticated=True)
        with self.assertRaises(PermissionDenied):
            rv.reading_review(request)
        request.user.is_staff = True
        with self.assertRaises(Http404):
            rv.reading_review(request)

    def test_render_failure_cannot_create_a_revision(self):
        request = RequestFactory().post('/recherche/lesungen/', {'binding':self.state['binding'],
                                      'revision':0,'text':'Corrected'})
        request.user = SimpleNamespace(is_staff=True, is_authenticated=True, get_username=lambda:'reviewer')
        with (patch.object(rv.caption_review, 'configured_store', return_value=self.store),
              patch.object(rv, '_excerpts', return_value=[]),
              patch.object(pg, 'comparison', return_value=self.detail),
              patch.object(pg, 'record', return_value=self.row),
              patch.object(rv, '_scan', side_effect=subprocess.CalledProcessError(1,'pdftoppm'))):
            self.assertEqual(rv._detail(request, self.row['key']).status_code, 400)
        self.assertFalse(self.store.path.exists())
