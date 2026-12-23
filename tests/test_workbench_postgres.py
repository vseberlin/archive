"""Opt-in real PostgreSQL recovery test on a fresh disposable workbench database."""
import json
import os
from pathlib import Path
import unittest


@unittest.skipUnless(os.environ.get('ARCHIVE_WORKBENCH_TEST_DATABASE'), 'requires an isolated PostgreSQL database')
class PostgresImportRecoveryTest(unittest.TestCase):
    def setUp(self):
        import django
        from django.db import connections

        django.setup()
        self.name = os.environ['ARCHIVE_WORKBENCH_TEST_DATABASE']
        self.assertRegex(self.name, r'^archive_workbench_test_[a-z0-9_]+$')
        live = connections['workbench']
        self.assertNotEqual(self.name, live.settings_dict['NAME'])
        self.alias = 'workbench_test'
        connections.databases[self.alias] = {**live.settings_dict, 'NAME': self.name}
        self.conn = connections[self.alias]
        self.addCleanup(self.conn.close)

    def test_dinov3_refresh_and_core_refresh_keep_each_others_rows(self):
        from django.db import transaction
        from archive_research.workbench_dinov3 import PILOT_PROJECTION
        from archive_research.workbench_inputs import InputOfflineError, ProjectionRow, _key
        from archive_research.web.ingest.postgres_projection import refresh

        unit = 'tfa'
        root = Path('/fixture')
        legacy_parts = ('md:1', 'dinov3', 'receipt')
        legacy_key = _key(unit, 'embedding', *legacy_parts)
        independent_parts = ('md:1', 'dinov3', 'independent-receipt')
        independent_key = _key(unit, 'embedding', *independent_parts)
        pilot_key = _key(unit, 'embedding', PILOT_PROJECTION, 'pilot-view')
        keep = {'old': True, 'offline': False}

        def core(key, space):
            return ProjectionRow(unit, 'embedding', key, {'method': 'dinov3'}, '', [1., 0.], space)

        def legacy(space):
            return ProjectionRow(unit, 'embedding', legacy_key, {
                'method': 'dinov3', 'binding_key': _key(unit, 'feature_binding', *legacy_parts),
            }, '', [1., 0.], space)

        def read_core(unit, **roots):
            yield ProjectionRow(unit, 'catalogue.objects', 'object', {})
            yield ProjectionRow(unit, 'embedding', 'clip', {'method': 'openclip'}, '', [1., 0.], 'clip')
            yield core('independent-dino', 'other-dino')
            if keep['old']:
                yield ProjectionRow(unit, 'embedding', independent_key, {
                    'method': 'dinov3', 'projection': 'independent',
                    'binding_key': _key(unit, 'feature_binding', *independent_parts),
                }, '', [1., 0.], 'other-dino')
            yield legacy(None if keep['old'] else 'pilot-space')

        def read_dinov3(unit, **roots):
            yield legacy('pilot-space')
            if keep['offline']:
                raise InputOfflineError('pilot index unavailable')
            yield ProjectionRow(unit, 'embedding', pilot_key, {
                'method': 'dinov3', 'projection': PILOT_PROJECTION,
            }, '', [0., 1.], 'pilot-space')

        def run(reader, **scope):
            return refresh([unit], root, root, alias=self.alias, reader=reader, **scope)

        def embeddings():
            with self.conn.cursor() as cursor:
                cursor.execute("SELECT record_key, vector_space FROM workbench.record WHERE kind='embedding'")
                return dict(cursor.fetchall())

        with transaction.atomic(using=self.alias):
            run(read_core)
            self.assertEqual(run(read_dinov3, dinov3=True)['changes'],
                             {'added': 1, 'updated': 1, 'deleted': 0})
            keep['old'] = False
            expected = {'clip': 'clip', 'independent-dino': 'other-dino', legacy_key: 'pilot-space',
                        independent_key: 'other-dino', pilot_key: 'pilot-space'}
            self.assertEqual(embeddings(), expected)
            self.assertEqual(run(read_core)['changes'], {'added': 0, 'updated': 0, 'deleted': 0})
            self.assertEqual(run(read_dinov3, dinov3=True)['changes'],
                             {'added': 0, 'updated': 0, 'deleted': 0})
            keep['offline'] = True
            self.assertEqual(run(read_dinov3, dinov3=True)[unit]['status'], 'offline')
            self.assertEqual(embeddings(), expected)

            from archive_research.workbench_dinov3_batch import BATCH_PROJECTION
            def batch(unit, **roots):
                yield ProjectionRow(unit, 'embedding', 'batch-view', {
                    'method': 'dinov3', 'projection': BATCH_PROJECTION,
                }, '', [0., 1.], 'batch-space')

            self.assertEqual(run(batch, embedding_projection=BATCH_PROJECTION)['changes'],
                             {'added': 1, 'updated': 0, 'deleted': 0})
            keep['offline'] = False
            run(read_dinov3, dinov3=True)
            run(read_core)
            self.assertEqual(run(batch, embedding_projection=BATCH_PROJECTION)['changes'],
                             {'added': 0, 'updated': 0, 'deleted': 0})
            self.assertEqual(embeddings(), {**expected, 'batch-view': 'batch-space'})
            with self.conn.cursor() as cursor:
                cursor.execute("SELECT source_counts FROM workbench.unit_import WHERE unit=%s", [unit])
                self.assertEqual(json.loads(cursor.fetchone()[0]), {'catalogue.objects': 1, 'embedding': 6})
            transaction.set_rollback(True, using=self.alias)

    def test_historical_discovery_filters_before_ranking_grouping_and_exact_lookup(self):
        from unittest.mock import patch
        from django.db import transaction
        from archive_research.workbench_inputs import ProjectionRow, _key
        from archive_research.web.ingest.postgres_projection import refresh
        from archive_research.web.search import archive_search as search, workbench_records
        from archive_research.web.research import question_search

        master = dict(root='holdings', path='units/bibliothek/masters/book.pdf', sha256='a'*64)
        content = dict(role='preservation_master', unit_key='bibliothek', record_key='book',
                       inventory='B-123', source_path=master['path'], sha256=master['sha256'])
        title = 'Industriekultur'
        def read(unit, **roots):
            def row(kind, key, payload, text=title):
                return ProjectionRow(unit, kind, _key(unit, kind, key), payload, text)

            if unit == 'tfa':
                for state in ('held', 'approved'):
                    owner = _key(unit, 'catalogue.objects', state)
                    path = 'masters/'+state+'.tif'
                    yield row('catalogue.objects', state, dict(metadata=dict(
                        master_relative_path=path, master_sha256='sha256:'+'c'*64,
                        accession_hold_reason='duplicate' if state == 'held' else '')), state)
                    yield row('passage', state, dict(object_key=owner, source=dict(
                        root='holdings', path='units/tfa/'+path, sha256='c'*64)), 'Fotolesung')
                return
            yield row('extract.artifact', 'packet', {}, 'Digitalisierung')
            yield row('extract.inventory', 'index', {}, 'Digitalisierung')
            for index in range(2):
                yield row('extract.catalogue_record', str(index), dict(content=content, source=master))
            yield row('extract.catalogue_paths', 'master', dict(content=content), 'book.pdf')
            for name, role in [('md-request.json', 'reconciliation_evidence'),
                               ('md-export.json', 'object_metadata'),
                               ('master-confirmation-receipt.json', 'evidence'),
                               ('Digitalisierungsprojekt.pdf', 'project_document'),
                               ('Vertrag.pdf', 'restricted_contract_package')]:
                yield row('extract.catalogue_paths', name, dict(content=dict(content,
                    role=role, source_path='units/bibliothek/metadata/'+name)), name)
            yield row('extract.ocr', 'service', dict(source=dict(master, representation='project_document')),
                      'Industriekultur Industriekultur Digitalisierung')
            yield row('extract.native_text', 'foreign', dict(source=dict(master,
                      path='units/feb/masters/book.pdf')), 'Digitalisierung')
            yield row('extract.technical_inspection', 'inspect', dict(source=master), 'Digitalisierung')
            yield row('extract.ocr', 'approved', dict(source=master), 'Buchlesung')
            # Research evidence must resolve to a specific page. A loose
            # document match remains browsable, but cannot supply a citation.
            yield row('extract.ocr', 'unbound', dict(source=master), 'Modellbahnausstellung Friedrichshain')
            yield row('extract.ocr', 'caption', dict(source=dict(master, page=2)),
                      'Die Modell¬ bahnausstellung in Friedrichshain.')

        rows = workbench_records._rows
        def redirect(alias, sql, params, **options):
            self.assertEqual(alias, 'workbench')
            return rows(self.alias, sql, params, **options)

        with transaction.atomic(using=self.alias), patch.object(workbench_records, '_rows', redirect):
            refresh(['bibliothek'], Path('/fixture'), Path('/fixture'), alias=self.alias, reader=read, extracts=True)
            refresh(['tfa'], Path('/fixture'), Path('/fixture'), alias=self.alias, reader=read)
            self.assertEqual(search.finding_counts(['bibliothek', 'tfa']), {'bibliothek': 1, 'tfa': 1})
            for text in ['md-request.json', 'md-export.json', 'master-confirmation-receipt.json',
                         'Digitalisierungsprojekt', 'Vertrag', 'Digitalisierung']:
                self.assertEqual(search.catalogue_hits(text), [])
                self.assertEqual(search.text_hits(text), [])
            self.assertEqual(search.text_hits('Digitalisierung', word_part=True), [])
            self.assertIsNone(search.lookup(_key('bibliothek', 'extract.ocr', 'service')))
            self.assertIsNone(search.lookup(_key('tfa', 'catalogue.objects', 'held')))
            self.assertEqual([r['key'] for r in search.text_hits('Fotolesung')],
                             [_key('tfa', 'passage', 'approved')])
            self.assertEqual([r['kind'] for r in search.text_hits('Buchlesung')], ['extract.ocr'])
            query = 'Modellbahnausstellung in Friedrichshain für Besucher'
            self.assertFalse(search.text_hits(query))
            with patch.object(question_search.wf_directory, 'snapshot', return_value=None):
                hits = question_search.related_hits(query, 'bibliothek')
                self.assertEqual([r['display_snippet'] for r in hits], ['Die Modell¬ bahnausstellung in Friedrichshain.'])
            self.assertEqual([r['kind'] for r in search.text_hits(title, limit=1)], ['extract.catalogue_record'])
            results = search.catalogue_hits('B-123')
            self.assertEqual(len(results), 1)
            self.assertEqual(search.catalogue_hits('B-123', offset=1), [])
            search.finding_files(results)
            self.assertEqual([f['payload'] for f in results[0]['files']], [content])
            transaction.set_rollback(True, using=self.alias)

    def test_rank_once_past_320_rejections_and_close_even_on_error(self):
        from unittest.mock import patch
        from django.db import transaction, OperationalError
        from archive_research.workbench_inputs import ProjectionRow, _key
        from archive_research.web.ingest.postgres_projection import refresh
        from archive_research.web.search import archive_search, workbench_records

        def records(unit, **roots):
            for kind in ('extract.artifact', 'extract.inventory'):
                yield ProjectionRow(unit, kind, _key(unit, kind, 'fixture'), {}, '')
            source = dict(root='holdings', path='units/bibliothek/masters/book.pdf', sha256='d' * 64)
            for i in range(400):
                key = _key(unit, 'extract.ocr', f'{i:03d}')
                yield ProjectionRow(unit, 'extract.ocr', key, dict(source=dict(source, page=i+1)), 'Kupfer')

        statements = []
        def measure(execute, sql, params, many, context):
            statements.append(sql)
            return execute(sql, params, many, context)

        def assert_closed():
            with self.conn.cursor() as cur:
                cur.execute("SELECT name FROM pg_cursors WHERE name LIKE 'rank_%' OR name LIKE 'results_%'")
                self.assertEqual(cur.fetchall(), [])

        rows = workbench_records._rows
        def redirect(alias, sql, params, **options):
            self.assertEqual(alias, 'workbench')
            return rows(self.alias, sql, params, **options)

        with transaction.atomic(using=self.alias), patch.object(workbench_records, '_rows', redirect):
            refresh(['bibliothek'], Path('/fixture'), Path('/fixture'), alias=self.alias,
                    reader=records, extracts=True)
            with self.conn.execute_wrapper(measure):
                matches = archive_search.text_hits('Kupfer', limit=1,
                    exclude=lambda row: row['payload']['source']['page'] <= 321)
            self.assertEqual([r['payload']['source']['page'] for r in matches], [322])
            self.assertEqual(sum('ts_rank_cd' in s for s in statements), 1)
            self.assertEqual(sum(s.startswith('FETCH FORWARD 80 FROM rank_') for s in statements), 5)
            assert_closed()

            def fail(row):
                raise ValueError('Rejected by consumer')

            with self.assertRaisesRegex(ValueError, 'Rejected by consumer'):
                archive_search.text_hits('Kupfer', exclude=fail)
            assert_closed()

            def timeout(row):
                with self.conn.cursor() as cur:
                    cur.execute("SET LOCAL statement_timeout = '10ms'")
                    cur.execute('SELECT pg_sleep(0.1)')

            with self.assertRaises(OperationalError) as ctx, transaction.atomic(using=self.alias):
                archive_search.text_hits('Kupfer', exclude=timeout)
            self.assertEqual(ctx.exception.__cause__.sqlstate, '57014')
            assert_closed()
            transaction.set_rollback(True, using=self.alias)

    def test_visual_search_uses_configured_space_and_shortlist_size(self):
        from django.db import transaction
        from django.test import override_settings
        from archive_research.workbench_inputs import CLIP_SPACE, ProjectionRow
        from archive_research.web.ingest.postgres_projection import refresh
        from archive_research.web.search.workbench_records import visual_neighbors

        clip = [1., 0.] + [0.] * 510
        photo = {'object_key': 'photo', 'image_role': 'photo', 'compatibility': 'compatible',
                 'source': {'root': 'holdings', 'path': 'units/tfa/masters/photo.tif', 'sha256': 'a' * 64}}

        def read(unit, **roots):
            yield ProjectionRow(unit, 'catalogue.objects', 'photo' if unit == 'tfa' else 'issue',
                                {'metadata': {'master_relative_path': 'masters/photo.tif', 'master_sha256': 'sha256:' + 'a' * 64}})
            if unit == 'tfa':
                yield ProjectionRow(unit, 'embedding', 'dino-view', photo, '', [1., 0.], 'dinov3:test')
                yield ProjectionRow(unit, 'embedding', 'clip-view', photo, '', clip, CLIP_SPACE)
            else:
                for key, vector in [('admin', clip), ('closest', clip), ('second', [0., 1.] + [0.] * 510)]:
                    evidence = {'source': {'root': 'holdings', 'path': 'units/wf-sender/masters/issue.pdf',
                                           'sha256': 'b' * 64, 'page': 1},
                                'crop': {'member_sha256': 'c' * 64}}
                    if key == 'admin':
                        # Even an otherwise current crop with a perfect score must stay out.
                        evidence['source']['representation'] = 'project_document'
                    yield ProjectionRow(unit, 'region', key,
                                        {**evidence, 'method': 'wf-figure', 'page_key': 'page'})
                    yield ProjectionRow(unit, 'embedding', key, {
                        **evidence, 'region_key': key, 'method': 'openclip',
                        'image_role': 'newspaper-crop', 'compatibility': 'compatible',
                    }, '', vector, CLIP_SPACE)

        def keys():
            return [row['key'] for row in visual_neighbors('photo', alias=self.alias)]

        with transaction.atomic(using=self.alias):
            refresh(['tfa', 'wf-sender'], Path('/fixture'), Path('/fixture'), alias=self.alias, reader=read)
            with override_settings(WORKBENCH_VISUAL_SPACE=CLIP_SPACE, WORKBENCH_VISUAL_LIMIT=2):
                self.assertEqual(keys(), ['closest', 'second'])
                with override_settings(WORKBENCH_VISUAL_LIMIT=1):
                    self.assertEqual(keys(), ['closest'])
                with override_settings(WORKBENCH_VISUAL_SPACE='dinov3:test'):
                    self.assertEqual(keys(), [])
            transaction.set_rollback(True, using=self.alias)

    def test_visual_search_binds_vectors_to_current_photo_and_crop(self):
        from django.db import transaction
        from django.test import override_settings
        from archive_research.workbench_dinov3_batch import BATCH_PROJECTION, BATCH_SPACE
        from archive_research.workbench_inputs import ProjectionRow, _key
        from archive_research.web.search import archive_neighbors, workbench_records
        from archive_research.web.search import reproduction_search
        from archive_research.web.ingest.postgres_projection import refresh

        photo = _key('tfa', 'catalogue.objects', 'photo')
        crops = [_key('wf-sender', 'region', 'wf-figure', name) for name in ('closest', 'second')]
        photo_embedding = _key('tfa', 'embedding', BATCH_PROJECTION, photo)
        crop_embeddings = [_key('wf-sender', 'embedding', BATCH_PROJECTION, key) for key in crops]
        photo_metadata = {
            'master_relative_path': 'masters/photo.tif', 'master_sha256': 'sha256:' + 'a' * 64,
            'access_relative_path': 'export/photo.jpg', 'access_sha256': 'sha256:' + 'b' * 64,
        }
        page = {'root': 'holdings', 'path': 'units/wf-sender/masters/issue.pdf',
                'sha256': 'd' * 64, 'page': 2, 'representation': 'master'}
        members = ['e' * 64, 'f' * 64]

        def crop_payload(index):
            return {'source': page, 'page_key': 'issue-p002', 'region_key': crops[index],
                    'crop': {'root': 'research', 'path': 'crops.zip',
                             'member': f'views/{index}.png', 'member_sha256': members[index]}}

        def core(unit, **roots):
            if unit == 'tfa':
                yield ProjectionRow(unit, 'catalogue.objects', photo, {'metadata': photo_metadata})
            else:
                yield ProjectionRow(unit, 'catalogue.objects', _key(unit, 'catalogue.objects', 'issue'), {})
                for index, key in enumerate(crops):
                    yield ProjectionRow(unit, 'region', key, {**crop_payload(index), 'method': 'wf-figure'})

        def vectors(unit, **roots):
            common = {'method': 'dinov3', 'projection': BATCH_PROJECTION, 'compatibility': 'compatible'}
            if unit == 'tfa':
                payload = {
                    **common, 'object_key': photo, 'image_role': 'photo',
                    'source': {'root': 'holdings', 'path': 'units/tfa/masters/photo.tif',
                               'sha256': photo_metadata['master_sha256'].removeprefix('sha256:')},
                    'input': {'sha256': photo_metadata['access_sha256'].removeprefix('sha256:')},
                }
                yield ProjectionRow(unit, 'embedding', photo_embedding, payload, '', [1., 0.] + [0.] * 382,
                                    BATCH_SPACE)
            else:
                for index, key in enumerate(crop_embeddings):
                    vector = [1., 0.] if index == 0 else [0., 1.]
                    payload = {**crop_payload(index), **common, 'image_role': 'newspaper-crop'}
                    yield ProjectionRow(unit, 'embedding', key, payload, '', vector + [0.] * 382, BATCH_SPACE)

        def load(units, reader, **kwargs):
            fixture = Path('/fixture')
            refresh(units, fixture, fixture, alias=self.alias, reader=reader, **kwargs)

        def comparison():
            return workbench_records.visual_neighbors(photo, alias=self.alias)

        def general(seed):
            return [r['key'] for r in archive_neighbors.visual_neighbors(seed, space=BATCH_SPACE,
                                                                         limit=1, alias=self.alias)]

        def dino(seed, reverse=False):
            return [key for key, _ in reproduction_search._dino(seed, reverse, alias=self.alias)[1]]

        both = ['tfa', 'wf-sender']
        with transaction.atomic(using=self.alias), override_settings(
                WORKBENCH_VISUAL_SPACE=BATCH_SPACE, WORKBENCH_VISUAL_LIMIT=1):
            load(both, core)
            load(both, vectors, embedding_projection=BATCH_PROJECTION)
            first, = comparison()
            self.assertEqual(first['key'], crops[0])
            self.assertEqual(general(photo), crop_embeddings[:1])
            self.assertEqual(dino(photo), crops)
            self.assertEqual(dino(crops[0], reverse=True), [photo])

            photo_metadata['accession_hold_reason'] = 'duplicate'
            load(['tfa'], core)
            self.assertFalse(comparison())
            self.assertFalse(general(crops[0]))
            self.assertFalse(dino(photo))
            del photo_metadata['accession_hold_reason']
            load(['tfa'], core)

            members[0] = '3' * 64
            load(['wf-sender'], core)
            self.assertEqual([r['key'] for r in comparison()], crops[1:])
            self.assertEqual(general(photo), crop_embeddings[1:])
            self.assertFalse(archive_neighbors.get_vector(crop_embeddings[0], alias=self.alias))
            self.assertEqual(dino(photo), crops[1:])
            self.assertEqual(dino(crops[0], reverse=True), [])
            load(['wf-sender'], vectors, embedding_projection=BATCH_PROJECTION)
            restored, = comparison()
            self.assertEqual(restored['key'], crops[0])
            self.assertNotEqual(first['crop_revision'], restored['crop_revision'])

            photo_metadata['access_sha256'] = 'sha256:' + '4' * 64
            load(['tfa'], core)
            self.assertEqual(comparison(), [])
            self.assertEqual(general(photo), [])
            self.assertEqual(general(crops[0]), [])
            self.assertEqual(dino(photo), [])
            self.assertEqual(dino(crops[0], reverse=True), [])
            load(['tfa'], vectors, embedding_projection=BATCH_PROJECTION)
            self.assertNotEqual(first['photo_revision'], comparison()[0]['photo_revision'])

            photo_metadata['master_sha256'] = 'sha256:' + '5' * 64
            load(['tfa'], core)
            self.assertEqual(comparison(), [])
            self.assertEqual(dino(crops[0], reverse=True), [])
            load(['tfa'], vectors, embedding_projection=BATCH_PROJECTION)
            self.assertEqual([r['key'] for r in comparison()], crops[:1])
            self.assertEqual(general(photo_embedding), crop_embeddings[:1])
            self.assertEqual(dino(crops[0], reverse=True), [photo])
            transaction.set_rollback(True, using=self.alias)

    def test_import_cannot_enter_between_final_photo_lookup_and_save(self):
        import psycopg
        from types import SimpleNamespace
        from unittest.mock import Mock, patch
        from django.test import RequestFactory
        from archive_research.web.history import authored
        from archive_research.web.ui import workbench

        request = RequestFactory().post('/pruefen/speichern/', {
            'action': 'match', 'photo': 'photo', 'crop': 'crop', 'binding': 'old',
            'revision': 0, 'status': 'unsure', 'reason': 'Mein Entwurf'})
        request.user = SimpleNamespace(is_staff=True, is_authenticated=True, get_username=lambda: 'tester')
        settings = self.conn.settings_dict
        store = Mock()
        lock = "SELECT pg_try_advisory_xact_lock(hashtext('iss_archive_workbench_import'))"
        with (psycopg.connect(dbname=self.name, host=settings['HOST'], port=settings['PORT']) as other,
              patch.object(authored, 'ALIAS', self.alias),
              patch.object(workbench, 'shell_context', return_value={'workbench_enabled': True}),
              patch.object(workbench.reviews, 'configured_store', return_value=store),
              patch.object(workbench.search, 'get_photo') as lookup,
              patch.object(workbench.search, 'get_crop', return_value={'page': {'key': 'page'}}),
              patch.object(workbench.messages, 'success') as success):
            # The importer is already publishing. No reads or decisions may slip through.
            self.assertTrue(other.execute(lock).fetchone()[0])
            response = workbench.save_review(request)
            self.assertEqual(response.status_code, 409)
            self.assertIn(b'Mein Entwurf', response.content)
            lookup.assert_not_called()
            store.save_match.assert_not_called()
            other.rollback()

            def check_lock(*args, **kwargs):
                self.assertFalse(other.execute(lock).fetchone()[0])
                return {'key': 'photo'}

            lookup.side_effect = check_lock
            store.save_match.side_effect = check_lock
            self.assertEqual(workbench.save_review(request).status_code, 302)
            store.save_match.assert_called_once()
            success.assert_called_once()
            self.assertTrue(other.execute(lock).fetchone()[0])
            other.rollback()

    def test_import_and_committed_reading_use_one_generation(self):
        """Exercise both lock orders with real imports, journal commits and a fresh reader."""
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from django.db import OperationalError, connections, transaction
        from django.test import override_settings
        from archive_research.workbench_inputs import ProjectionRow, _key
        from archive_research.web.history import authored
        from archive_research.web.research import page_readings
        from archive_research.web.ingest import postgres_projection
        from archive_research.web.history.workbench_reviews import ReviewConflict, ReviewStore

        root = Path(self.enterContext(TemporaryDirectory()))
        cfg = dict(database=self.name, cutover='2026-01-01T00:00:00Z', backup=str(root / 'test.dump'))
        self.enterContext(override_settings(PROJECT=dict(mode='local_review', authored_history=cfg)))
        self.enterContext(patch.object(authored, 'ALIAS', self.alias))
        self.enterContext(patch.object(page_readings.search, 'connections', {'workbench': self.conn}))
        importer = 'reading_test_import'
        self.assertNotIn(importer, connections.databases)
        connections.databases[importer] = dict(self.conn.settings_dict)
        self.addCleanup(connections.databases.pop, importer)
        self.addCleanup(connections.__delitem__, importer)
        self.addCleanup(connections[importer].close)
        key = _key('aeb', 'extract.ocr', 'page')
        source = dict(root='holdings', path='units/aeb/masters/report.pdf', page=2, sha256='a'*64)

        def refresh(secondary):
            def rows(unit, **roots):
                yield ProjectionRow(unit, 'extract.artifact', 'manifest', {})
                yield ProjectionRow(unit, 'extract.inventory', 'index', {})
                yield ProjectionRow(unit, 'extract.ocr', key, dict(source=source), 'M0ntage')
                yield ProjectionRow(unit, 'extract.prior_ocr', _key(unit, 'extract.prior_ocr', 'page'),
                                    dict(source=source), secondary)
            postgres_projection.refresh(['aeb'], root, root, alias=importer, reader=rows, extracts=True)

        # Refuse to replace an existing journal or projection, even in a test database.
        with self.conn.cursor() as cur:
            cur.execute("SELECT current_database(), to_regclass('workbench.record'), "
                        "to_regclass('workbench.unit_import'), to_regclass('workbench.authored_stream'), "
                        "to_regclass('workbench.authored_entry')")
            self.assertEqual(cur.fetchone(), (self.name, None, None, None, None))
        refresh('first')
        old = page_readings.comparison(key)['evidence']
        seed = ReviewStore(root)
        seed.save_page_reading(old, binding=seed.page_reading(old)['binding'], revision=0,
                               text='Montage', author='first')
        with transaction.atomic(using=self.alias), self.conn.cursor() as cur:
            authored.initialize(cur, dict(reviews=seed.path.read_bytes(), entities=b'{}\n',
                                          assertions=b'{}\n'), cfg['cutover'])

        def cleanup():
            with self.conn.cursor() as cur:
                cur.execute('DROP TABLE workbench.authored_entry, workbench.authored_stream, '
                            'workbench.record, workbench.unit_import')
        self.addCleanup(cleanup)

        def reopen():
            return ReviewStore(root, backend=authored.Journal('reviews'))

        store = reopen()
        with transaction.atomic(using=importer), transaction.atomic(using=self.alias):
            refresh('second')
            with self.conn.cursor() as cur:
                cur.execute("SET LOCAL lock_timeout = '200ms'")
            with self.assertRaises(ReviewConflict), authored.stable_projection(store):
                self.fail('Writer entered during an import')
        with self.assertRaises(ReviewConflict), authored.stable_projection(store):
            page_readings.verify_inputs(old)
        current = page_readings.comparison(key)['evidence']
        self.assertEqual(current['inputs'][0], old['inputs'][0])
        self.assertNotEqual(current['inputs'][1], old['inputs'][1])
        state = store.page_reading(current)
        self.assertTrue(state['can_reuse'])
        edit = dict(binding=state['binding'], revision=1, text='Montage geprüft', author='second',
                    confirm_scan=True)
        with authored.stable_projection(store):
            page_readings.verify_inputs(current)
            with self.assertRaises(OperationalError) as blocked, transaction.atomic(using=importer):
                with connections[importer].cursor() as cur:
                    cur.execute("SET LOCAL lock_timeout = '200ms'")
                refresh('third')
            self.assertEqual(blocked.exception.__cause__.sqlstate, '55P03')
            store.save_page_reading(current, **edit)
        self.assertTrue(Path(cfg['backup']).read_bytes().startswith(b'PGDMP'))
        self.conn.close()
        saved = reopen().page_reading(current)
        self.assertEqual([r['text'] for r in saved['history']], ['Montage', 'Montage geprüft'])
        self.assertEqual(reopen().save_page_reading(current, **edit), saved)
        refresh('third')
        self.assertTrue(reopen().page_reading(page_readings.comparison(key)['evidence'])['stale'])

    def test_interruption_offline_retry_and_clean_rebuild(self):
        import psycopg
        from django.db import transaction
        from archive_research.workbench_inputs import InputOfflineError, ProjectionRow
        from archive_research.web.ingest.postgres_projection import refresh

        name, alias, conn = self.name, self.alias, self.conn

        def snapshot(reader):
            with reader.cursor() as c:
                c.execute('SELECT unit,kind,record_key,content_sha256 FROM workbench.record ORDER BY 1,2,3')
                return c.fetchall()

        root = Path('/fixture')
        def read(unit, **roots):
            self.assertEqual(roots, {'holdings_root': root, 'research_root': root})
            yield ProjectionRow(unit, 'catalogue.objects', 'same-key', {'value': version[unit]})
            yield ProjectionRow(unit, 'passage', 'caption', {'page': 2}, 'Gerätewerk')
            if unit == 'tfa' and version[unit] == 1:
                yield ProjectionRow(unit, 'passage', 'retired', {}, 'old')
            if unit == 'tfa' and version[unit] == 2:
                yield ProjectionRow(unit, 'embedding', 'new', {}, '', [1.0, 0.0], 'fixture')
            if unit == 'wf-sender' and offline[0]:
                raise InputOfflineError('fixture root disconnected during COPY')

        def run():
            return refresh(['tfa', 'wf-sender'], root, root, alias=alias, reader=read)

        version = {'tfa': 1, 'wf-sender': 1}
        offline = [False]
        with psycopg.connect(dbname=name, host=conn.settings_dict['HOST'],
                             port=conn.settings_dict['PORT'], autocommit=True) as observer:
            with observer.cursor() as c:
                c.execute("SELECT current_database(), to_regclass('workbench.record'), "
                          "to_regclass('workbench.unit_import')")
                self.assertEqual(c.fetchone(), (name, None, None))
            self.assertEqual(run()['changes']['added'], 5)
            first = snapshot(observer)
            self.assertEqual(run()['changes'], {'added': 0, 'updated': 0, 'deleted': 0})
            version.update(tfa=2)
            observed = []
            def interrupt(execute, sql, params, many, context):
                result = execute(sql, params, many, context)
                if sql.lstrip().startswith('UPDATE workbench.record r'):
                    observed.append(snapshot(observer))
                    raise InterruptedError('disposable interruption after DELETE and UPDATE')
                return result
            with conn.execute_wrapper(interrupt), self.assertRaises(InterruptedError):
                run()
            self.assertEqual(observed, [first])
            self.assertEqual(snapshot(observer), first)
            offline[0] = True
            r = run()
            self.assertEqual(r['wf-sender']['status'], 'offline')
            self.assertEqual(r['changes'], {'added': 1, 'updated': 1, 'deleted': 1})
            recovered = snapshot(observer)
            self.assertEqual([x for x in first if x[0]=='wf-sender'],
                             [x for x in recovered if x[0]=='wf-sender'])
            offline[0] = False
            self.assertEqual(run()['changes'], {'added': 0, 'updated': 0, 'deleted': 0})
            def extracts(unit, **roots):
                yield ProjectionRow(unit, 'extract.artifact', 'manifest-file', {'fixture': True})
                yield ProjectionRow(unit, 'extract.inventory', 'index-row', {'fixture': True})
                yield ProjectionRow(unit, 'extract.ocr', 'ocr-result', {}, 'Gerätewerk')
            def refresh_extracts():
                return refresh(['tfa'], root, root, alias=alias, reader=extracts, extracts=True)
            self.assertEqual(refresh_extracts()['changes']['added'], 3)
            self.assertEqual(run()['changes'], {'added': 0, 'updated': 0, 'deleted': 0})
            self.assertEqual(refresh_extracts()['changes'], {'added': 0, 'updated': 0, 'deleted': 0})
            with self.assertRaises(ValueError):
                refresh(['tfa'], root, root, alias=alias, reader=read, extracts=True)
            with observer.cursor() as c:
                c.execute("SELECT source_counts FROM workbench.unit_import WHERE unit='tfa'")
                self.assertEqual(c.fetchone()[0]['extract.ocr'], 1)
            self.assertEqual(len(snapshot(observer)), len(recovered) + 3)
            # These tables were created by this test in an initially empty fixture.
            with transaction.atomic(using=alias), conn.cursor() as c:
                c.execute('DROP TABLE workbench.record, workbench.unit_import')
            run()
            self.assertEqual(snapshot(observer), recovered)
            with conn.cursor() as c:
                c.execute('DROP TABLE workbench.record, workbench.unit_import')
