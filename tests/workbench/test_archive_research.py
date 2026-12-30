"""Safety boundaries and evidence rules for cross-collection research."""
from contextlib import closing, nullcontext
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from zipfile import ZipFile

from django.core.exceptions import PermissionDenied
from django.db import DatabaseError
from django.http import Http404
from django.template.loader import render_to_string
from django.test import RequestFactory, SimpleTestCase, override_settings

from archive_research.web.links import _url, search_origin, with_origin
from archive_research.web.search import archive_search
from archive_research.web.research import reproduction, reproduction_evidence
from archive_research.web.ui import reproduction_view, archive_view as research, workbench_catalogue, workbench_media
from archive_research.web.search import reproduction_search


class ResearchTests(SimpleTestCase):
    def test_staff_metadata_result_is_not_enriched(self):
        row = dict(kind='catalogue.objects',unit='trafo',key='trafo:catalogue.objects:["x"]',
                   payload=dict(source_revision='a'*64,metadata=dict(title='Kupferwerk',inventory='777')),
                   text='777\nKupferwerk')
        with (patch.object(archive_search,'coverage',return_value=[]),
              patch.object(archive_search,'lookup',return_value=row),
              patch.object(archive_search,'result_page',return_value=[row]),
              patch.object(archive_search,'related_images') as images,
              patch.object(research,'trail') as trail,
              patch.object(research.caption_review,'configured_store',return_value=None),
              patch.object(archive_search,'photo_matches',return_value=[]),
              patch.object(research.vocabulary,'hints',return_value={}) as hints,
              patch.object(research.question_search,'related_hits') as retry,
              patch.object(research.wf_directory,'enrich',side_effect=lambda c: self.assertEqual(c['hits'],[])),
              patch.object(research.research_links,'research',side_effect=lambda c: self.assertEqual(c['hits'],[]))):
            context = dict(q='',unit='trafo',item=row['key'],bild='',after='')
            research._results(RequestFactory().get('/'),context)
            self.assertEqual(context['record']['title'],'777')
            images.assert_not_called()
            trail.assert_not_called()
            context = dict(q='Kupferwerk',unit='trafo',item='',bild='',after='')
            research._results(RequestFactory().get('/'),context)
            hints.assert_called_once_with('Kupferwerk','trafo',[])
            retry.assert_not_called()
            self.assertEqual(context['hits'],[row])

    def test_partial_hits_are_labelled_and_never_fill_a_later_page(self):
        body = 'Montage am Empfänger. ' + 'Ein weiterer Satz. ' * 19 + 'Ende der Bildunterschrift.'
        row = dict(key='caption', kind='passage', unit='wf-sender', payload={'method': 'caption'}, text=body)
        hit = archive_search.describe(row, 'Montage')
        self.assertNotIn('Ende der Bildunterschrift', hit['snippet'])
        self.assertEqual(hit['display_snippet'], body)
        query = 'Montage am Empfänger in Berlin'
        with (patch.object(archive_search, 'coverage', return_value=[]),
              patch.object(archive_search, 'result_page', return_value=[]) as normal,
              patch.object(research.caption_review, 'configured_store', return_value=None),
              patch.object(archive_search, 'photo_matches', return_value=[]),
              patch.object(research.vocabulary, 'hints', return_value={}),
              patch.object(research.research_links, 'research'),
              patch.object(research.wf_directory, 'enrich'),
              patch.object(research.transaction, 'atomic', return_value=nullcontext()),
              patch.object(research.question_search, 'related_hits', return_value=[hit]) as retry):
            def results(page):
                context = dict(q=query, unit='wf-sender', item='', bild='', after='')
                research._results(self.request(page=page), context)
                return context
            context = results(1)
            self.assertEqual(context['hits'], [])
            self.assertEqual(context['question_hits'], [hit])
            self.assertIn('from_q=', hit['url'])
            html = render_to_string('research_web/research.html', context)
            self.assertIn('Ähnliche Fundstellen', html)
            self.assertIn('Ende der Bildunterschrift', html)
            self.assertNotIn('question_hits', results(2))
            normal.return_value = [dict(hit)]
            self.assertNotIn('question_hits', results(1))
            retry.assert_called_once_with(query, 'wf-sender', completed=[])

    def test_only_completed_retries_survive_a_cancelled_statement(self):
        query = 'Versuch im Werkstattgebäude in Dresden'

        def row(key):
            return dict(key=key, revision_hash='r-' + key, kind='passage', unit='wf-sender',
                        payload={'method': 'native', 'page_key': key},
                        text='Versuch im Werkstattgebäude in Dresden. Seite ' + key)

        def db_error(state):
            error = DatabaseError('database failure')
            error.__cause__ = Exception()
            error.__cause__.sqlstate = state
            return error

        describe = archive_search.describe
        def display(item, *args, **kwargs):
            if item['key'] == 'interrupted':
                raise db_error('57014')
            return describe(item, *args, **kwargs)

        first = [row('one'), row('two')]
        for steps, expected in (([first, db_error('57014')], ['one', 'two']),
                                ([db_error('57014')], []),
                                ([first, db_error('08006')], []),
                                ([first, [row('partial'), row('interrupted')]], ['one', 'two'])):
            with (self.subTest(steps=steps),
                  patch.object(archive_search, 'coverage', return_value=[]),
                  patch.object(archive_search, 'result_page', return_value=[]),
                  patch.object(research.caption_review, 'configured_store', return_value=None),
                  patch.object(archive_search, 'photo_matches', return_value=[]),
                  patch.object(research.vocabulary, 'hints', return_value={}),
                  patch.object(research.research_links, 'research'),
                  patch.object(research.wf_directory, 'enrich'),
                  patch.object(research.wf_directory, 'snapshot', return_value=None),
                  patch.object(research, 'shell_context', return_value={'workbench_enabled': True}),
                  patch.object(research, 'connections'),
                  patch.object(research, 'render', wraps=research.render) as rendered,
                  patch.object(research.transaction, 'atomic', side_effect=lambda **kw: nullcontext()),
                  patch.object(archive_search, 'text_hits', side_effect=steps),
                  patch.object(archive_search, 'describe', side_effect=display)):
                response = research.research(self.request(q=query, unit='wf-sender', page=1))
                self.assertEqual(response.status_code, 503)
                context = rendered.call_args.args[2]
                self.assertEqual(context['hits'], [])
                self.assertTrue(context['retry_error'])
                self.assertEqual([r['key'] for r in context.get('question_hits', [])], expected)
                html = render_to_string('research_web/research.html', context)
                self.assertIn('wurde unterbrochen' if expected else 'nicht verfügbar', html)
                self.assertNotIn('Seite partial', html)

    def test_path_fanout_does_not_hide_the_end_of_the_second_page(self):
        def ranked(term, unit, resources, **kwargs):
            return [dict(unit='aeb', kind='extract.catalogue_paths', key=f'path{i}', text='Probe',
                         payload=dict(content=dict(record_key=f'r{i // 3}'))) for i in range(150)]
        with (patch.object(archive_search, '_ranked_text_rows', side_effect=ranked),
              patch.object(archive_search, '_compound_rows', return_value=[])):
            first = archive_search.result_page('Probe')
            second = archive_search.result_page('Probe', offset=40)
        self.assertEqual((len(first), len(second)), (41, 10))
        self.assertEqual(first[-1]['key'], second[0]['key'])
        self.assertEqual([r['key'] for r in first[:40] + second], [f'path{i}' for i in range(0, 150, 3)])

    def test_search_pages_keep_anonymous_rows_and_group_keyed_paths_and_records(self):
        def row(index, object_key, kind):
            return dict(unit='aeb', kind=kind, key=f'row{index}', text='Brigadebuch ' + str(index % 2),
                        payload=dict(content=dict(record_key=object_key, inventory='same')))
        rows = [row(i, ['','  ','\t',None][i % 4], 'extract.catalogue_paths') for i in range(150)]
        rows += [row(i+150, f'object{i // 3}',
                     'extract.catalogue_record' if i % 3 == 2 else 'extract.catalogue_paths')
                 for i in range(150)]
        expected = [r['key'] for r in rows[:150] + rows[150::3]]
        def ranked(term, unit, resources, **kwargs):
            return rows
        for word_part in (False, True):
            with (patch.object(archive_search, '_ranked_text_rows', side_effect=ranked),
                  patch.object(archive_search, '_prefix_rows', return_value=[]),
                  patch.object(archive_search, '_word_part_rows', side_effect=ranked),
                  patch.object(archive_search, '_compound_rows', return_value=[])):
                pages = [archive_search.result_page('Brigadebuch', offset=offset, word_part=word_part)
                         for offset in range(0, 200, 40)]
                self.assertEqual([len(page) for page in pages], [41, 41, 41, 41, 40])
                self.assertEqual([r['key'] for page in pages for r in page[:40]], expected)

    def test_sql_groups_finding_aids_before_text_limits(self):
        with patch.object(archive_search.search, '_rows', return_value=[]) as rows:
            archive_search._ranked_text_rows('Brigadebuch', '', 40)
            list(archive_search._prefix_rows('Brigadebuch', '', 40))
            archive_search._word_part_rows('Brigadebuch', '', 40)
        for call in rows.call_args_list:
            sql = call.args[1]
            if 'search_vector @@ q' in sql:
                self.assertIn(archive_search.historical.TEXT_FLAG, sql)
                self.assertIn(archive_search.historical.TEXT_LINKS, sql)
            else:
                self.assertIn(archive_search.historical.TEXT_SQL, sql)
            self.assertNotIn("extract.catalogue_paths", sql)
            self.assertIn("payload->'content'->>'record_key'", sql)
            self.assertIn("SELECT DISTINCT ON (unit,identity)", sql)
            self.assertNotIn('LIMIT %s', sql)
            self.assertIn('resources', call.kwargs)

    def test_seed_and_verified_copies_are_removed_before_both_page_limits(self):
        key = 'tfa:catalogue.objects:seed'
        seed = dict(key=key, unit='tfa', kind='catalogue.objects', text='Röhrenaufbau',
                    payload=dict(metadata=dict(master_relative_path='a.tif', master_sha256='a'*64)))
        rows = [seed, dict(seed, key='copy', unit='feb', kind='extract.ocr',
                          payload=dict(source=dict(sha256='sha256:' + 'a'*64))),
                dict(seed, key='reading', payload=dict(object_key=key))]
        rows += [dict(seed, key=f'other{i}', payload=dict(metadata=dict(title=seed['text']))) for i in range(5)]

        def fetch(q, unit, limit, offset=0, **kwargs):
            return rows[offset:offset+limit] if isinstance(limit, int) else rows[offset:]

        with (patch.object(archive_search.search, 'get_photo', return_value=seed),
              patch.object(archive_search, 'catalogue_hits', side_effect=fetch),
              patch.object(archive_search, '_ranked_text_rows', side_effect=fetch),
              patch.object(archive_search, '_compound_rows', return_value=[])):
            for catalogue in (False, True):
                options = dict(size=2, catalogue_only=catalogue)
                self.assertEqual(archive_search.result_page('Probe', **options)[0]['key'], key)
                first = archive_search.result_page('Probe', exclude_photo=key, **options)
                next_rows = archive_search.result_page('Probe', offset=2, exclude_photo=key, **options)
                self.assertEqual([r['key'] for r in first], ['other0', 'other1', 'other2'])
                self.assertEqual([r['key'] for r in next_rows], ['other2', 'other3', 'other4'])

    def test_collection_entry_uses_text_or_catalogue_when_there_are_no_images(self):
        row = dict(unit='aeb', label='AEB', views=0, paths=0, catalogue=0, catalogue_records=0, payload={})
        with (patch.object(archive_search, 'coverage', return_value=[row]),
              patch.object(archive_search, 'gallery') as gallery,
              patch.object(archive_search, 'finding_counts', side_effect=lambda units: {u: 7 for u in units})):
            self.assertEqual(workbench_catalogue._units(overview=True)[0]['summary'], 'Textsuche')
            context = dict(unit='aeb', q='', item='', bild='', after='')
            research._results(self.request(), context)
            gallery.assert_not_called()
            self.assertEqual(context['text_only'], 'AEB')
            row['catalogue_records'] = 7
            entry, = workbench_catalogue._units(overview=True)
            self.assertEqual(entry['summary'], '7 Einträge')
            self.assertEqual(entry['url'], '/bestand/?unit=aeb')

    def test_evidence_keeps_archive_scope_separate_from_its_own_collection(self):
        for unit in ('', 'aeb'):
            origin = dict(q='Röhre & Glas', unit=unit, page=2, wortteil='1', scope='')
            link = with_origin(_url('workbench_extracts', unit='aeb', key='aeb:extract.ocr:a'), origin)
            params = self.request(**{k: v[0] for k, v in parse_qs(urlsplit(link).query).items()}).GET
            self.assertEqual(params['unit'], 'aeb')
            self.assertEqual(search_origin(params), origin)
        self.assertEqual(search_origin(dict(from_q='x', from_unit='https://invalid.example/')), {})

    def test_live_actions_use_bound_keys_and_do_not_need_a_saved_panel(self):
        photo = 'tfa:catalogue.objects:example'
        crop = 'wf-sender:region:example'
        no_master = dict(unit='tfa', key=photo, kind='catalogue.objects', payload=dict(metadata={}), text='')
        html = render_to_string('research_web/research_hit.html', {'hit': archive_search.describe(no_master)})
        self.assertIn('keine Bilddatei', html)
        self.assertNotIn('In der Werkbank öffnen', html)
        self.assertNotIn('quelle=', html)
        eligible = dict(no_master, payload=dict(metadata=dict(master_relative_path='image.tif')))
        region = dict(unit='wf-sender', key='vector', kind='embedding', payload=dict(region_key=crop), text='')
        for row, key, reverse in [(eligible, photo, False), (region, crop, True)]:
            link = archive_search.describe(row)['reproduction_url']
            self.assertEqual(parse_qs(urlsplit(link).query), dict(quelle=[key]))
            for panel in ({}, {'reproduction_panel': dict(report='saved')}):
                with (override_settings(PROJECT=panel),
                      patch.object(reproduction_view, 'shell_context', return_value=dict(workbench_enabled=True)),
                      patch.object(reproduction_search, '_results', return_value=dict(reverse=reverse)) as run):
                    response = reproduction_view.search(self.request(quelle=key))
                    run.assert_called_once_with(key, reverse)
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual('gespeicherter Test' in response.content.decode(), bool(panel))

    def test_partial_reading_keeps_raw_only_hits_and_groups_shared_matches(self):
        raw = dict(unit='paragon', kind='extract.ocr', key='old', text='Rohtext',
                   payload={'result': {'path': 'paragon/evidence/' + archive_search.RETURN_NAME}})
        alternative = dict(unit='paragon', kind='extract.ocr_excerpt', key='new', text='',
                           payload={'prior_record': 'old', 'reason': 'clipped'})
        with patch.object(archive_search.search, '_rows', return_value=[alternative]):
            hit, = archive_search._with_excerpts([raw])
        self.assertEqual(hit['text'], 'Rohtext')
        self.assertIn('new', hit['excerpt'])
        alternative.update(text='Rohtext ergänzt', payload={'prior_record': 'old', 'reason': 'excerpt'})
        with patch.object(archive_search, '_ranked_text_rows', return_value=[raw, alternative]):
            hit, = archive_search.text_hits('Roh', limit=1)
        self.assertEqual(hit['key'], 'new')

    def test_trial_geometry_can_confirm_a_pair_without_sift_rank(self):
        trial = dict(supported=True, method='RootSIFT', inliers=22, matched=23)
        ranks = dict(dino=1, sift=None)
        pairs = {('p', 'c'): dict(master='m', raster='r', to_crop=ranks,
                                  forward=dict(supported=False), trial=trial)}
        for reverse in (True, False):
            ev = reproduction_evidence.evidence(pairs, 'p', 'c', 'sha256:m', 'r', reverse=reverse)
            self.assertIsNone(ev['to_crop']['sift'])
            html = render_to_string('research_web/reproduction_geometry.html', {'evidence': ev})
            self.assertIn('Geometrie bestätigt · 22/23', html)
            self.assertIn('RootSIFT + RANSAC · Versuch', html)
        for changed in [('p', 'c', 'new', 'r'), ('p', 'c', 'm', 'new'), ('p', 'other', 'm', 'r')]:
            self.assertIsNone(reproduction_evidence.evidence(pairs, *changed))

    def test_geometry_distinguishes_unchecked_from_insufficient(self):
        template = 'research_web/reproduction_geometry.html'
        self.assertIn('Keine Geometrieprüfung', render_to_string(template))
        ev = dict(check=dict(supported=False, matched=6, method='SIFT'))
        html = render_to_string(template, {'evidence': ev})
        self.assertIn('Geometrie offen', html)
        self.assertIn('6 von 12', html)
        self.assertNotIn('RANSAC', html)

    @override_settings(PROJECT={'reproduction_panel': dict(geometry_report='g', geometry_report_sha256='h',
                                                           report_sha256='a', reverse_report_sha256='b')})
    @patch('archive_research.web.ui.incoming._bound')
    def test_changed_optional_geometry_snapshot_never_prevents_review(self, bound):
        bound.return_value = b'{"panel_sha256":["x","b"],"pairs":[{"photo":"p","crop":"c"}]}'
        self.assertEqual(reproduction_evidence.saved_pairs(), {})
        bound.side_effect = Http404()
        self.assertEqual(reproduction_evidence.saved_pairs(), {})

    def test_reverse_suggestions_keep_crop_fixed_and_block_changed_evidence(self):
        report = {'rows': [{'photo': 'photo', 'expected': 'known', 'leads': [{'key': 'candidate'}]}],
                  'pins': {'photo': 'a', 'known': 'b', 'candidate': 'c'}}
        row, = research._panel_links(report, report['pins'], reverse=True)
        self.assertIn('quelle=known', row['search'])
        self.assertIn('photo=candidate&crop=known', row['leads'][0]['url'])
        row, = research._panel_links(report, dict(report['pins'], known='changed'), reverse=True)
        self.assertFalse(row['url'] or row['search'] or row['leads'][0]['url'])

    @override_settings(PROJECT={'reproduction_panel': {'report': 'p'}})
    @patch.object(reproduction_view, 'shell_context', return_value={'workbench_enabled': True})
    def test_live_search_only_accepts_single_local_staff_seed(self, _shell):
        with self.assertRaises(PermissionDenied):
            reproduction_view.search(self.request(False))
        for value in ('../p', 'tfa:embedding:[]', ['wf-sender:region:1','wf-sender:region:2']):
            with self.assertRaises(Http404):
                reproduction_view.search(self.request(quelle=value))
        with reproduction_search._LOCK:
            response = reproduction_view.search(self.request(quelle='wf-sender:region:1'))
            self.assertEqual(response.status_code, 429)

    def test_live_search_deduplicates_views_with_both_ranks(self):
        a, b = 'tfa:catalogue.objects:a', 'tfa:catalogue.objects:b'
        hits = reproduction_search._merge([(a, 'x')], [(b, 'y'), (a, 'x')], True)
        self.assertEqual(len(hits), 2)
        self.assertEqual(hits[0], dict(key=a, dino=1, sift=2, digest='x'))
        self.assertEqual(hits[1], dict(key=b, sift=1, digest='y'))
        with self.assertRaises(ValueError):
            reproduction_search._merge([(a, 'x')], [(a, 'y')], True)

    def test_dino_access_view_must_belong_to_same_catalogue_object(self):
        view = dict(digest='master', access='jpeg')
        self.assertEqual(reproduction_search._dino_digest(view, 'jpeg'), 'master')
        self.assertEqual(reproduction_search._dino_digest(view, 'master'), 'master')
        for digest in ('', None, 'another-jpeg'):
            with self.assertRaises(ValueError):
                reproduction_search._dino_digest(view, digest)

    def test_unavailable_sift_leaves_dino_and_reimport_blocks_results(self):
        key, other = 'wf-sender:region:a', 'tfa:catalogue.objects:b'
        views = {key: {'digest': 'r'}, other: {'digest': 'p'}}
        with patch.object(reproduction_search, '_imports', side_effect=[1, 1, 1, 2]), \
                patch.object(reproduction_search, '_sift', side_effect=ValueError), \
                patch.object(reproduction_search, '_dino', return_value=('r', [(other,'p')])), \
                patch.object(reproduction_search, '_bound_views', return_value=views):
            context = reproduction_search._results(key, True)
            self.assertEqual(context['missing'], ['SIFT'])
            self.assertEqual(context['hits'][0]['dino'], 1)
            with self.assertRaisesRegex(ValueError, 'Import changed'):
                reproduction_search._results(key, True)

    @override_settings(PROJECT={'mode': 'synthetic'})
    def test_sift_panel_requires_staff_and_bound_local_report(self):
        with self.assertRaises(PermissionDenied):
            research.reproductions(self.request(False))
        with self.assertRaises(Http404):
            research.reproductions(self.request())

    def test_sift_stale_evidence_invalidates_only_affected_links(self):
        report = {'rows': [{'photo': 'photo', 'expected': 'known', 'leads': [{'key': 'candidate'}]}],
                  'pins': {'photo': 'a', 'known': 'b', 'candidate': 'c'}}
        current = dict(report['pins'], candidate='new')
        row, = research._panel_links(report, current)
        self.assertIn('crop=known', row['url'])
        self.assertFalse(row['leads'][0]['url'])
        current.update(photo='new', candidate='c')
        row, = research._panel_links(report, current)
        self.assertFalse(row['url'])
        self.assertFalse(row['leads'][0]['url'])

    def request(self, staff=True, **params):
        request = RequestFactory().get('/recherche/', params)
        request.user = SimpleNamespace(is_authenticated=True, is_staff=staff)
        return request

    @override_settings(PROJECT={'mode': 'synthetic'})
    def test_staff_and_local_only(self):
        with self.assertRaises(PermissionDenied):
            research.research(self.request(False))
        with self.assertRaises(Http404):
            research.research(self.request())

    @patch.object(research, 'shell_context', return_value={'workbench_enabled': True})
    def test_invalid_queries_fail_before_lookup(self, _shell):
        for params in ({'unit': '../units'}, {'q': 'x' * 161}, {'q': 'a', 'bild': 'b'}, {'after': 'x'}):
            with self.assertRaises(Http404):
                research.research(self.request(**params))

    @override_settings(PROJECT={})
    def test_reviewed_photo_lookup_uses_exact_passage_or_image_region_instead_of_issue(self):
        for kind, expected in [('passage', 'caption-key'), ('embedding', 'region-key')]:
            row = dict(unit='wf-sender', key='caption-key', kind=kind,
                       payload=dict(object_key='whole-issue', region_key='region-key'))
            context = dict(item=row['key'], unit='', q='', bild='', after='')
            with (self.subTest(kind=kind), patch.object(archive_search, 'coverage', return_value=[]),
                  patch.object(archive_search, 'lookup', return_value=row),
                  patch.object(archive_search, 'describe', return_value=row),
                  patch.object(archive_search, 'related_images', return_value=[]),
                  patch.object(archive_search, 'image_context', return_value=[]),
                  patch.object(research.caption_review, 'configured_store', return_value='reviews'),
                  patch.object(archive_search, 'photo_matches', return_value=[]) as matches):
                research._results(self.request(), context)
                matches.assert_called_once_with('', '', 'reviews', record_key=expected)

    def test_incomplete_inventory_still_finds_photos_without_treating_years_as_numbers(self):
        with patch.object(archive_search.search, '_rows', return_value=[]) as rows:
            list(archive_search._compound_rows('1963', '', 10))
            rows.assert_not_called()
            list(archive_search._compound_rows('TFA 1963', 'tfa', 10))
            self.assertEqual(rows.call_args.args[2], ['tfa', 'tfa', '%TFA-1963%', 'TFA-1963'])

    def test_exact_inventory_projections_have_matching_revision_columns(self):
        with patch.object(archive_search.search, '_rows', return_value=[]) as rows:
            archive_search.text_hits('TFA-1234567')
        sql, = [call.args[1] for call in rows.call_args_list if 'FROM distinct_hits hit' in call.args[1]]
        self.assertIn('r.content_sha256 AS revision_hash', sql)
        self.assertIn('SELECT DISTINCT ON (unit,identity)', sql)
        self.assertIn('extract.catalogue_record', sql)

    def test_saved_case_results_keep_current_links_and_skip_ineligible_reviews(self):
        from archive_research.web.history import records
        row = dict(key='answer', value='Messgerät', review='accepted', reviewer='Anna', revision=2)
        case = SimpleNamespace(key='C01', title='Geräte', revision='rev', payload=dict(
            synthetic=False, assertions=[row, dict(row, review='rejected'), dict(row, component_assertions=['a'])]))
        with (patch.object(records, 'checked_cases', return_value=[case]),
              patch.object(archive_search.search, '_rows', return_value=[{'n': 1}]) as matches):
            result, = archive_search.case_findings('Messgerät')
        self.assertEqual(len(matches.call_args.args[2][-1]), 1)
        self.assertEqual(result['url'], '/cases/C01/?assertion=answer&revision=rev')
        self.assertFalse(result['open'])

    def test_shared_caption_preserves_both_case_judgments(self):
        passage = dict(page=True, text='OCR', digest='rev', payload={'page_key': 'leaf'})
        cases = [dict(id=n, locator='Blatt', caption={'passage_key': 'same'}) for n in (1, 2)]
        def baseline(case):
            return dict(current=dict(caption={'role': 'caption'}, reading='Titel', status='bearbeitet',
                                     citation='Blatt', finding=f"Foto {case['id']}", author='Anna',
                                     revision=1, binding='rev', created_at='today'))
        store = SimpleNamespace(baseline=baseline, transcription=lambda p: {})
        comparison = dict(saved={}, line=passage, updated=False, stale=False, link='/review/')
        with (patch.object(archive_search.caption_review, 'enrichment_hits', return_value=[]),
              patch.object(archive_search.baseline, '_evidence', side_effect=lambda c: c),
              patch.object(archive_search.baseline, '_comparison', return_value=comparison),
              patch.object(archive_search.search, 'get_passage', return_value=passage)):
            hits = archive_search._caption_hits('Foto', cases, store)
        self.assertEqual([h['note'] for h in hits], ['Foto 1', 'Foto 2'])
        self.assertEqual(len({h['url'] for h in hits}), 2)

    def test_identifiers_keep_namespace_and_suffix(self):
        for value in ('12 34 567', 'TFA-1234567', '1234567'):
            self.assertEqual(archive_search.photo_number(value), '1234567')
        for value in ('OTHER-1234567', 'TFA-1234567-11', 'md:1234567', '1234567A'):
            self.assertFalse(archive_search.photo_number(value))

    def test_title_compounds_follow_full_text_results_and_respect_unit(self):
        exact = dict(unit='tfa', kind='catalogue.objects', key='exact', text='Röhre',
                     payload={'metadata': {'title': 'Röhre'}})
        compound = dict(unit='tfa', kind='catalogue.objects', key='compound', text='Bildröhrenfertigung',
                        payload={'metadata': {'title': 'Bildröhrenfertigung'}})
        with patch.object(archive_search.search, '_rows', side_effect=[[exact], [exact, compound]]) as rows:
            hits = archive_search.text_hits('Röhre', 'tfa', 2)
        self.assertEqual([hit['key'] for hit in hits], ['exact', 'compound'])
        self.assertEqual(hits[1]['snippet'], 'Bildröhrenfertigung')
        self.assertEqual(rows.call_args.args[2], ['tfa', 'tfa', '%Röhre%'])
        self.assertIn("payload->'metadata'->>'title' ILIKE %s", rows.call_args.args[1])

    def test_compound_supplement_skips_phrases_and_full_results(self):
        with patch.object(archive_search.search, '_rows', return_value=[]) as rows:
            self.assertEqual(archive_search.text_hits('Röhre OR Kolben'), [])
        rows.assert_called_once()
        exact = dict(unit='tfa', kind='catalogue.objects', key='exact', text='Röhre', payload={})
        with patch.object(archive_search.search, '_rows', return_value=[exact]) as rows:
            self.assertEqual(len(archive_search.text_hits('Röhre', limit=1)), 1)
        rows.assert_called_once()

    def test_literal_word_part_search_includes_ocr_and_ignores_patterns(self):
        row = dict(unit='aeb', kind='extract.ocr', key='ocr', payload={}, text='Bildröhrenfertigung')
        with patch.object(archive_search.search, '_rows', return_value=[row]) as rows:
            hit, = archive_search.text_hits('Röhre', 'aeb', word_part=True)
            self.assertEqual(hit['snippet'], 'Bildröhrenfertigung')
            self.assertIn('search_text ILIKE %s', rows.call_args.args[1])
            self.assertEqual(rows.call_args.args[2], ['aeb', 'aeb', '%Röhre%'])
            self.assertFalse(archive_search.text_hits('Röhre%', word_part=True))
            rows.assert_called_once()

    def test_inventory_batch_preserves_same_number_and_other_review_hits(self):
        photos = {
            'a': dict(key='a', digest='a', payload={'metadata': {'inventory': 'TFA-1234567'}}),
            'b': dict(key='b', digest='b', payload={'metadata': {'inventory': '12 34 567'}}),
            'c': dict(key='c', digest='c', payload={'metadata': {'inventory': 'TFA-0000000'}}),
        }
        pairs = [(dict(keys=[key, 'crop'], author='Reviewer', binding='version', created_at='today',
                       revision=1, status='accepted', reason='12 34 567' if key == 'c' else ''), {})
                 for key in ['a', 'unknown', 'b', 'c']]
        current = {candidate['keys'][0]: candidate for candidate, _ in pairs}
        store = SimpleNamespace(reviewed_pairs=lambda: iter(pairs),
                                match=lambda photo, _: {'current': current[photo['key']]})
        crop = dict(key='crop', digest='d', page={'key': 'issue'},
                    payload={'source': {'page': 1}, 'page_key': 'issue'})
        with (patch.object(archive_search.search, '_rows', return_value=[photos['a'], photos['b']]) as batch,
              patch.object(archive_search.search, 'get_photo', return_value=photos['c']) as single,
              patch.object(archive_search.search, 'get_crop', return_value=crop)):
            hits = archive_search.photo_matches('12 34 567', '', store)
        self.assertEqual([hit['inventory'] for hit in hits], ['TFA-1234567', '12 34 567', 'TFA-0000000'])
        batch.assert_called_once()
        expected = archive_search.inventory_pattern('TFA-1234567', postgres=True)
        self.assertEqual(batch.call_args.args[2][1], '^'+expected+'$')
        self.assertIn('\u00a0', expected)
        single.assert_called_once_with('c')

    def test_inventory_review_lookup_accepts_six_digit_spellings(self):
        for term in ('tfa495878', 'tfa 495878', 'tfa-495878'):
            with patch.object(archive_search.search, '_rows', return_value=[]) as batch:
                archive_search._inventory_photos(term, '')
            expected = archive_search.inventory_pattern('TFA-495878', postgres=True)
            self.assertEqual(batch.call_args.args[2][1], '^'+expected+'$')

    def test_full_number_line_and_late_conflict(self):
        self.assertTrue(reproduction._number_agrees('1234567\nBlatt Nr.', '1234567'))
        for line in ('OTHER-1234567', '1234567A', '1234567-11', '76 54 321', '7654321'):
            self.assertFalse(reproduction._number_agrees('1234567\n' + 'x'*13000 + '\n' + line, '1234567'))

    def test_changed_receipt_is_not_used(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / 'receipt.json'
            path.write_bytes(b'{}')
            with self.assertRaisesRegex(ValueError, 'receipt changed'):
                reproduction.receipt({'receipt': str(path), 'sha256': '0'*64})

    @patch('archive_research.web.search.archive_neighbors.get_vector')
    def test_bound_zip_member_and_unit(self, vector):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / 'trafo/evidence/a.zip'
            path.parent.mkdir(parents=True)
            data = workbench_media.PNG_HEADER + b'\x00\x00\x00\x01' * 6
            with ZipFile(path, 'w') as archive:
                archive.writestr('a.png', data)
            inp = {'root': 'research', 'path': 'trafo/evidence/a.zip', 'member': 'a.png',
                   'sha256': sha256(path.read_bytes()).hexdigest(), 'member_sha256': sha256(data).hexdigest()}
            vector.return_value = {'unit': 'trafo', 'payload': {'input': inp}}
            def read():
                return workbench_media.open_media('archive-image', 'key', research_root=tmp)
            self.assertEqual(read().content, data)
            vector.return_value['unit'] = 'aeb'
            with self.assertRaises(Http404):
                read()
            vector.return_value['unit'] = 'trafo'
            inp['member_sha256'] = '0'*64
            with self.assertRaises(Http404):
                read()

    @patch.object(archive_search.baseline, '_evidence', return_value={'source': 'units/aeb/masters/page'})
    @patch.object(archive_search.baseline, '_assignments', return_value=[{'id': 5, 'title': 'A', 'example': True}])
    @patch.object(archive_search.baseline, 'stale_example', return_value=False)
    @patch.object(archive_search.caption_review, 'configured_store')
    def test_only_current_corrections_from_selected_unit(self, store, stale, cases, evidence):
        current = dict(status='bearbeitet', author='Editor', revision=2, binding='version', created_at='today',
                       citation='Blatt 4', finding='Teilweise', comparison=dict(
                           original='vorher', reading='nachher', verdict='partial', origin='OCR'))
        self.enterContext(patch.object(archive_search.baseline, 'comparison_views', return_value=[{'url': '/scan'}]))
        store.return_value.baseline.return_value = {'current': current}
        hit, = archive_search.readings(None, 'nachher', 'aeb')
        self.assertEqual((hit['original'], hit['scan'], hit['revision']), ('vorher', '/scan', 2))
        self.assertFalse(archive_search.readings(None, 'vorher', 'aeb'))
        self.assertFalse(archive_search.readings(None, 'nachher', 'trafo'))
        stale.return_value = True
        self.assertFalse(archive_search.readings(None, 'nachher', 'aeb'))


class FindingFileTests(SimpleTestCase):
    def test_only_unit_bound_access_copies_and_preservation_pdfs(self):
        meta = dict(unit_key='archiv-wf', role='access_derivative',sha256='a'*64,
                    source_path='units/archiv-wf/export/access/test.jpg')
        self.assertEqual(workbench_media.finding_format('archiv-wf',meta),'image')
        for change in (dict(unit_key='trafo'),dict(role='preservation_master'),dict(sha256=''),
                       dict(source_path='units/archiv-wf/export/access/../x.jpg'),
                       dict(source_path='units/trafo/export/access/test.jpg'),
                       dict(source_path='units/archiv-wf/export/access/test.zip')):
            with self.subTest(change=change):
                self.assertIsNone(workbench_media.finding_format('archiv-wf',{**meta,**change}))

    @patch.object(workbench_media.search,'_rows')
    def test_bound_pdf_fails_closed_on_redirect_change_or_wrong_format(self, rows):
        key='archiv-wf:extract.catalogue_paths:["fixture",1]'
        name='units/archiv-wf/masters/test.pdf'
        original=b'%PDF-1.6 test'
        meta=dict(unit_key='archiv-wf',role='preservation_master',
                  source_path=name,sha256=sha256(original).hexdigest())
        rows.return_value=[{'payload':meta}]
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/name
            path.parent.mkdir(parents=True)
            path.write_bytes(original)
            def read(kind='finding-file'):
                return workbench_media.open_media(kind,key,holdings_root=tmp)
            with closing(read()) as response:
                self.assertEqual(response['Content-Type'],'application/pdf')
                self.assertEqual(b''.join(response.streaming_content),original)
            with self.assertRaises(Http404):
                read('finding-thumb')
            path.write_bytes(b'%PDF-1.6 changed')
            with self.assertRaises(Http404):
                read()
            path.write_bytes(b'wrong format')
            meta['sha256']=sha256(path.read_bytes()).hexdigest()
            with self.assertRaises(Http404):
                read()
            real=path.with_name('real.pdf')
            real.write_bytes(original)
            meta['sha256']=sha256(original).hexdigest()
            link=path.with_name('linked.pdf')
            link.symlink_to(real)
            meta['source_path']=str(link.relative_to(tmp))
            with self.assertRaises(Http404):
                read()

    def test_catalogue_result_has_direct_parts_and_preview(self):
        from archive_research.web.ui import workbench_catalogue as wc
        def file(number, role, name):
            return dict(key=f'archiv-wf:extract.catalogue_paths:["fixture",{number}]',unit='archiv-wf',
                        identity='object:ref-1',revision=str(number)*64,payload=dict(
                            unit_key='archiv-wf',inventory='ref-1',record_key='ref-1',title='Handbuch',
                            role=role,source_path='units/archiv-wf/'+name,sha256='a'*64))
        files=[file(1,'access_derivative','export/access/cover.jpg'),
               file(2,'preservation_master','masters/first.pdf'),
               file(3,'preservation_master','masters/second.pdf')]
        entry=dict(unit='archiv-wf',kind='extract.catalogue_paths',text='Handbuch',
                   key=files[1]['key'],payload={'content':files[1]['payload']})
        with patch.object(archive_search.search,'_rows',side_effect=[[entry],files]) as sql:
            rows=wc._objects('archiv-wf','',0)
            self.assertEqual(sql.call_args.args[2],[['archiv-wf'],['object:ref-1']])
        html=render_to_string('research_web/workbench_catalogue.html',{'rows':rows})
        for label in ('ref-1','Handbuch','PDF 1 öffnen','PDF 2 öffnen','second.pdf','finding-thumb',
                      'revision='+'2'*64,'revision='+'3'*64,'Vorschau vergrößern'):
            self.assertIn(label,html)
        self.assertNotIn('units/archiv-wf/',html)
        self.assertNotIn('Findmittel öffnen',html)

    def test_overview_counts_entries_instead_of_files(self):
        from archive_research.web.ui import workbench_catalogue as wc
        units=[dict(unit='archiv-wf',paths=163,catalogue=0,payload={}),
               dict(unit='wf-sender',paths=200,catalogue=20,payload={'page':54}),
               dict(unit='aeb',paths=0,catalogue=0,views=5,payload={})]
        with patch.object(archive_search,'coverage',return_value=units), \
             patch.object(archive_search,'finding_counts',return_value={'archiv-wf':55,'wf-sender':20}) as counts:
            archive,issues,search=wc._units(overview=True)
        counts.assert_called_once_with(['archiv-wf','wf-sender'])
        self.assertEqual(archive['summary'],'55 Einträge')
        self.assertEqual(issues['summary'],'20 Ausgaben · 54 Seiten')
        self.assertIn('Bild- und Textsuche',search['summary'])
        self.assertIn('unit=archiv-wf',archive['url'])

    def test_inventory_text_alone_cannot_connect_files(self):
        def entry(key, object_key):
            return dict(key=key,unit='archiv-wf',kind='extract.catalogue_paths',
                        payload={'content':dict(inventory='same',record_key=object_key)})
        rows=[entry('first',''),entry('second',None),entry('third','first')]
        files=[dict(unit='archiv-wf',identity='row:first'),dict(unit='archiv-wf',identity='object:first')]
        with patch.object(archive_search.search,'_rows',return_value=files) as sql:
            archive_search.finding_files(rows)
        self.assertEqual(sql.call_args.args[2][1],['row:first','row:second','object:first'])
        self.assertEqual([r['files'] for r in rows],[[files[0]],[],[files[1]]])
