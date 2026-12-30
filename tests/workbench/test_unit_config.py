"""Use invented collections to exercise the shared configuration without real imports."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.test import RequestFactory, SimpleTestCase

from archive_research import unit_config as config
from archive_research.web.search import archive_search, visual_search
from archive_research.web.research import photo_study, photo_leads
from archive_research.web.ui import workbench_catalogue
from archive_research.web.history.workbench_reviews import ReviewConflict


class MixedInventoryTests(SimpleTestCase):
    def setUp(self):
        from archive_research.contracts import Source
        from archive_research.workbench_inputs import iter_mixed_rows

        slug = 'trial'
        media = ('photo', 'document', 'audio', 'video')
        self.enterContext(patch.dict(config.UNITS, {slug: config.Unit(slug, 'Trial', slug, 'mixed', media=media)}))
        self.sources = {}
        self.items = []
        for i, medium in enumerate(media, 1):
            source = Source(slug, medium, 'input', 'work', f'candidate/{i}', 42, 0, str(i) * 64)
            binding = dict(root=source.root, path=source.path, sha256=source.sha256, representation='input')
            limits, part = {}, dict(source=binding, text='Private text')
            if medium == 'document':
                limits.update(pages=5)
                part.update(page=5)
            elif medium in ('audio', 'video'):
                limits.update(audio_stream=i, duration_ms=7000)
                part.update(stream=i, start_ms=1200, end_ms=7000)
            self.sources[medium] = source, medium, limits
            self.items.append(dict(id=medium, media=medium, source=binding, evidence=[part],
                                   metadata=dict(title=medium, inventory=str(i))))
        self.read = lambda items: list(iter_mixed_rows(slug, items, sources=self.sources))

    def test_bound_items_and_metadata_only_recording(self):
        rows = self.read(self.items)
        self.assertEqual(rows, self.read(self.items[::-1])[::-1])
        self.assertEqual(len({r.key for r in rows}), 4)
        self.assertTrue(all(not r.search_text for r in rows))
        self.assertEqual(rows[1].payload['evidence'][0]['page'], 5)
        self.assertEqual(rows[2].payload['evidence'][0]['start_ms'], 1200)
        self.items[-1]['evidence'].clear()
        updated = self.read(self.items)
        self.assertEqual(rows[:-1], updated[:-1])
        self.assertEqual(rows[-1].key, updated[-1].key)
        self.assertNotEqual(rows[-1].payload['source_revision'], updated[-1].payload['source_revision'])
        self.assertEqual(updated[-1].payload['metadata']['title'], 'video')
        self.assertEqual(updated[-1].payload['evidence'], [])

    def test_reject_stale_duplicate_or_out_of_range_evidence(self):
        photo, doc, audio, video = self.items
        for item, changes in [(photo, dict(page=1)), (doc, dict(page=True)), (doc, dict(page=6)),
                              (audio, dict(stream=0)), (audio, dict(start_ms=-1)), (video, dict(end_ms=7001)),
                              (video, dict(start_ms=7000)), (video, dict(end_ms=False)), (video, dict(text='')),
                              (video, dict(source=audio['source']))]:
            with self.subTest(changes=changes), self.assertLogs('archive_research.workbench_inputs', 'WARNING'):
                self.assertEqual(self.read([dict(item, evidence=[dict(item['evidence'][0], **changes)])]), [])
        with self.assertRaises(ValueError):
            self.read([photo, photo])
        for items in [[dict(video, media='audio')], [dict(doc, id='unknown')],
                      [dict(photo, source=doc['source'])], [dict(doc, internal_research=True)]]:
            with self.subTest(items=items), self.assertLogs('archive_research.workbench_inputs', 'WARNING'):
                self.assertEqual(self.read(items), [])
        self.sources['photo'] = (replace(self.sources['photo'][0], sha256=''), 'photo', {})
        with self.assertLogs('archive_research.workbench_inputs', 'WARNING'):
            self.assertEqual(self.read([photo, video]), self.read([video]))

    def test_staff_projection_requires_independent_matching_grant(self):
        from archive_research.web.ingest.postgres_projection import _staff_pairs

        rows = self.read(self.items)
        self.assertEqual(list(_staff_pairs('trial', rows, {})), [])
        row = rows[-1]
        grant = dict(row.payload['metadata'], revision=row.payload['source_revision'], rule_id='b' * 64)
        grants = {('trial', row.key): grant}
        pair, permission = _staff_pairs('trial', rows, grants)
        self.assertEqual(pair.key, row.key)
        self.assertEqual(set(pair.payload), {'metadata', 'source_revision'})
        self.assertNotIn('Private text', str((pair, permission)))
        self.items[-1]['evidence'][0]['start_ms'] += 1
        self.assertEqual(list(_staff_pairs('trial', self.read(self.items), grants)), [])

    def test_scoped_citations_and_preview_do_not_promote_a_title_match(self):
        from archive_research.web.ingest.postgres_projection import _staff_pairs

        self.items[1]['evidence'].insert(0, dict(self.items[1]['evidence'][0], page=1, text='Preface'))
        doc = self.read(self.items)[1]
        grant = dict(doc.payload['metadata'], revision=doc.payload['source_revision'], rule_id='b' * 64,
                     unit='trial', key=doc.key, folder='trial', purpose='internal_research',
                     decision='allowed', fields=['title', 'inventory', 'evidence'])

        def project(**changes):
            return list(_staff_pairs('trial', [doc], {('trial', doc.key):dict(grant, **changes)}))

        pair, permission = project()
        self.assertNotIn('candidate/', str((pair, permission)))
        self.assertIn('Private text', pair.search_text)
        hit = dict(unit='trial', key=pair.key, kind=pair.kind, payload=pair.payload, text=pair.search_text)
        self.assertEqual(archive_search.describe(dict(hit), 'Private')['citations'],
                         [dict(label='Seite 5', text='Private text')])
        for query in ('document', 'unrelated', 'Private OR other'):
            preview = archive_search.describe(dict(hit), query)
            self.assertEqual(preview['citations'], [])
            self.assertEqual(preview['display_snippet'], 'document')
        self.assertEqual(len(archive_search.describe(dict(hit))['citations']), 2)
        parts = [dict(page=1, text='Speisen'), dict(page=3, text='Arbeit mit Eisen')]
        example = dict(hit, payload=dict(hit['payload'], citations=parts))
        normal = archive_search.describe(dict(example), 'Eisen')['citations']
        partial = archive_search.describe(dict(example), 'Eisen', word_part=True)['citations']
        self.assertEqual([x['label'] for x in normal], ['Seite 3'])
        self.assertEqual([x['label'] for x in partial], ['Seite 1'])
        self.assertNotIn('Private text', str(project(fields=['title','inventory'])))
        for changes in (dict(key='other'), dict(unit='other'), dict(folder='other'), dict(decision='denied'),
                        dict(decision='unknown'), dict(purpose='public_export'), dict(fields=['evidence'])):
            with self.subTest(changes=changes):
                self.assertEqual(project(**changes), [])
        doc.payload['evidence'][0]['text'] = 'substitution'
        self.assertEqual(project(), [])

    def test_mixed_uses_require_independent_current_grants(self):
        from archive_research.workbench_inputs import mixed_permitted

        row = self.read(self.items)[0]
        grant = dict(unit='trial', key=row.key, folder='trial', revision=row.payload['source_revision'],
                     rule_id='e' * 64, decision='allowed', purpose='automated_analysis', fields=['file'])
        self.assertTrue(mixed_permitted(row, grant, 'automated_analysis', 'file'))
        self.assertFalse(mixed_permitted(row, grant, 'public_export', 'file'))
        self.assertFalse(mixed_permitted(row, grant, 'automated_analysis', 'title'))
        self.assertFalse(mixed_permitted(row, {}, 'automated_analysis', 'file'))
        self.items[0]['metadata']['access_restriction'] = 'publication blocked'
        restricted = self.read(self.items)[0]
        grant.update(revision=restricted.payload['source_revision'], purpose='public_export')
        self.assertFalse(mixed_permitted(restricted, grant, 'public_export', 'file'))


class UnitConfigTests(SimpleTestCase):
    def test_runtime_registry_is_additive_and_closed_by_default(self):
        registration = '''[units.probe-mixed]
label = "Neue Sammlung"
type = "mixed"
media = ["photo", "document", "audio", "video"]
internal_research = false
automated_analysis = false
public_export = false
'''
        with TemporaryDirectory() as name:
            root = Path(name)
            path = root / 'units.toml'
            defaults = config.registry(root)
            path.write_text(registration)
            current = config.registry(root)
            added = current.pop('probe-mixed')
            self.assertEqual(current, defaults)
            self.assertEqual(added.folder, added.slug)
            self.assertEqual(added.media, ('photo','document','audio','video'))
            for old, new in [('probe-mixed','tfa'), ('Neue Sammlung','HF-Sender'),
                             ('"audio"','"photo"'), ('"video"','"code"'), ('false','true'),
                             ('public_export = false',''), ('type = "mixed"', 'type = "documents"'),
                             ('[units.probe-mixed]', '[units.probe-mixed]\nfolder = "TRAFO"')]:
                with self.subTest(new=new), self.assertRaises(ValueError):
                    path.write_text(registration.replace(old, new))
                    config.registry(root)
            path.unlink()
            path.symlink_to(root / 'missing')
            with self.assertRaises(ValueError):
                config.registry(root)

    def test_registered_mixed_unit_does_not_enter_legacy_bulk_readers(self):
        from django.core.management.base import CommandError
        from archive_research.extract_import import iter_extract_rows
        from archive_research.web.ingest.postgres_projection import refresh, append_supplements
        from archive_research.web.management.commands.workbench_import import Command
        from unittest.mock import Mock

        slug = 'new-collection'
        extra = config.Unit(slug,'New collection',slug,'mixed',media=('document',))
        reader = Mock(side_effect=AssertionError('unexpected legacy read'))
        with patch.dict(config.UNITS,{slug:extra}), self.settings(MACHINE={'workbench':{}}):
            command = Command()
            parser = command.create_parser('archive', 'workbench_import')
            for mode in ('--all','--extracts'):
                options = vars(parser.parse_args([mode, '--unit', slug]))
                with self.assertRaises(CommandError):
                    command.handle(**options)
            with self.assertRaises(ValueError):
                list(iter_extract_rows(slug,holdings_root=None,research_root=None))
            with self.assertRaises(ValueError):
                refresh([slug],None,None,reader=reader,extracts=True)
            with self.assertRaises(ValueError):
                append_supplements([slug],None,None)
            reader.assert_not_called()

    def setUp(self):
        self.spec = dict(label='Die Probe', type='newspaper', aliases=['Die Probe (Ost)'],
                         formats=['native_text','ocr'], dino=['batch'], lookups=['research'])
        self.units = config.load({'units':{'probe':self.spec}})
        self.enterContext(patch.dict(config.UNITS, self.units))

    def test_validate_paths_names_and_reader_contracts(self):
        for change in (dict(folder='../file'), dict(folder='/tmp'), dict(lookups=['script']),
                       dict(formats=['ocr_passage']), dict(requires_context='yes'),
                       dict(aliases=['']), dict(unknown='option'), dict(dino=['wrong'])):
            with self.subTest(change=change), self.assertRaises(ValueError):
                config.load({'units':{'probe':dict(self.spec,**change)}})
        for change in (dict(label='DIE PROBE (OST)'), dict(folder='Probe')):
            with self.assertRaises(ValueError):
                config.load({'units':{'probe':self.spec, 'extra':dict(
                    dict(label='Zusatz',type='documents'),**change)}})

    def test_gallery_order_and_views_ignore_declaration_order_and_display_labels(self):
        extra = config.load({'units': {'photos': dict(label='Weitere Fotos', type='photographs')}})
        units = dict(reversed({**config.UNITS, **extra}.items()))
        units['wf-sender'] = replace(units['wf-sender'], label='New')
        with patch.dict(config.UNITS, units, clear=True):
            self.assertEqual(list(config._core(units)), ['tfa', 'wf-sender'])
            payload = dict(object_key='object', region_key='region', view_key='ordinary')
            for unit, group, view in [('tfa', 'tfa', 'object'), ('wf-sender', 'wf-sender', 'region'),
                                      ('probe', 'archive', 'ordinary'), ('photos', 'archive', 'ordinary')]:
                self.assertEqual(visual_search._group(unit), group)
                self.assertEqual(visual_search._view(dict(unit=unit, payload=payload)), view)

    def test_extra_issue_binding_cannot_claim_a_core_gallery(self):
        extra = config.load({'units': {'probe': dict(self.spec, catalogue='issue')}})
        with self.assertRaisesRegex(ValueError, 'Incompatible catalogue binding'):
            config._core({**config.UNITS, **extra})

    def test_installed_collection_labels_and_no_default_issue_route(self):
        self.assertEqual(config.publications()['Die Probe (Ost)'], 'probe')
        with patch.object(archive_search.search, '_rows', return_value=[
                dict(unit='probe',payload={'extract.ocr':3,'extract.native_text':2})]):
            entry, = workbench_catalogue._units()
            self.assertEqual(entry['label'], 'Die Probe')
            row, = archive_search.coverage()
            self.assertEqual((row['ocr'],row['pdf_text']), (3,2))
        hit = archive_search.describe(dict(unit='probe',key='probe:catalogue.objects:a',
                                           kind='catalogue.objects',text='Beispiel',payload={}))
        self.assertNotIn('original',hit)
        self.assertEqual(hit['unit_label'], 'Die Probe')

    def test_reading_counts_use_imported_records_and_skip_expensive_detail_for_menus(self):
        rows = [dict(unit='wf-sender',payload={'passage':20}),dict(unit='tfa',payload={'passage':4})]
        with patch.object(archive_search.search, '_rows', side_effect=[
                rows, rows, [dict(total=7)], [dict(total=5)]]) as query:
            archive_search.coverage(details=False)
            self.assertEqual(query.call_count,1)
            issue, photo = archive_search.coverage()
            self.assertEqual((issue['passages'],issue['ocr'],issue['pdf_text'],photo['ocr']), (20,7,5,4))
            self.assertEqual(query.call_args_list[2].args[-1],
                             ['wf-sender','wf-sender:passage:["ocr",','wf-sender:passage:["ocr"]'])

    def test_no_vectors_does_not_disable_an_independent_gallery(self):
        with patch.object(archive_search,'coverage',return_value=[dict(unit='wf-sender',views=0)]), \
                patch.object(photo_study.reproduction_search,'_results',return_value=dict(hits=[],missing=['DINOv3'])) as pair:
            _, missing = photo_study._reprints('tfa:catalogue.objects:a',None)
            pair.assert_called_once_with('tfa:catalogue.objects:a',False)
            self.assertEqual(missing, ['WF-Sender · DINOv3'])

    def test_newspaper_match_keeps_its_own_method_and_bound_page(self):
        key = 'probe:embedding:a'
        src = dict(root='holdings',path='units/probe/masters/a.tif',sha256='f'*64,page=1)
        vector = dict(unit='probe',kind='embedding',key=key,payload=dict(source=src),vector_revision='test')
        bound = dict(unit='probe',key='probe:extract.ocr:a',kind='extract.ocr',text='Test',
                     payload=dict(source=src),revision_hash='a'*64)
        with (patch.object(archive_search, 'coverage',return_value=[dict(unit='probe',views=1)]),
              patch.object(photo_study.archive_neighbors,'visual_neighbors',return_value=[vector]) as find,
              patch.object(photo_study.reproduction_search,'_results') as pair,
              patch.object(photo_study.archive_neighbors,'get_vector',return_value=vector),
              patch.object(archive_search,'image_context',return_value=[bound]),
              patch.object(archive_search,'lookup',return_value=bound),
              patch.dict(config.UNIT_FOLDERS,{'probe':'probe'})):
            hits, missing = photo_study._reprints('seed',lambda k:dict(id=k,kind='Bild',revision='test'))
            item, = photo_leads.annotate(hits)
            pair.assert_not_called()
            self.assertEqual(find.call_args.kwargs['unit'],'probe')
            self.assertEqual(missing,[])
            self.assertIn('ohne SIFT',item['reason'])
            self.assertIn('reading-page',item['page'])
            self.assertNotIn('compare',item)
            vector['payload']['source'] = dict(src,page=2)
            other, = photo_leads.annotate([dict(id=key,kind='Bild',revision='test')])
            self.assertNotIn('page',other)
            self.assertEqual(other['ocr'],[])

    def test_newspaper_hit_identifies_the_actual_reading(self):
        for method, name in [('ocr','OCR'), ('native-pdf-text','PDF-Text'), ('pdf-text','PDF-Text'),
                             ('caption','Mögliche Bildunterschrift')]:
            data = dict(page=dict(key='leaf',digest='a'), payload=dict(page_key='leaf',method=method),
                        digest='b',text='Test')
            with self.subTest(method=method), patch.object(photo_study.search,'get_passage',return_value=data):
                item = photo_study.evidence('wf-sender:passage:test')
                self.assertEqual(item['caption'],name)
                self.assertTrue(item['markable'])

    def test_marks_require_current_revision_and_bound_scan(self):
        key = 'probe:extract.ocr:a'
        request = RequestFactory().get('/',dict(marks=key,revision='a',q='Test'))
        row = dict(key=key,unit='probe',kind='extract.ocr',revision_hash='b',payload={})
        with patch.object(archive_search,'lookup',return_value=row), patch.object(photo_study.text_evidence,'extract_marks') as mark:
            with self.assertRaises(ReviewConflict):
                photo_study._positions(request)
            row['revision_hash'] = 'a'
            with self.assertRaises(KeyError):
                photo_study._positions(request)
            mark.assert_not_called()
