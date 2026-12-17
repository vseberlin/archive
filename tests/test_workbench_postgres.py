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
        from archive_research.web.postgres_projection import refresh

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

    def test_visual_search_uses_configured_space_and_shortlist_size(self):
        from django.db import transaction
        from django.test import override_settings
        from archive_research.workbench_inputs import CLIP_SPACE, ProjectionRow
        from archive_research.web.postgres_projection import refresh
        from archive_research.web.workbench_search import visual_neighbors

        clip = [1., 0.] + [0.] * 510
        photo = {'object_key': 'photo', 'image_role': 'photo'}

        def read(unit, **roots):
            yield ProjectionRow(unit, 'catalogue.objects', 'photo' if unit == 'tfa' else 'issue', {})
            if unit == 'tfa':
                yield ProjectionRow(unit, 'embedding', 'dino-view', photo, '', [1., 0.], 'dinov3:test')
                yield ProjectionRow(unit, 'embedding', 'clip-view', photo, '', clip, CLIP_SPACE)
            else:
                for key, vector in [('closest', clip), ('second', [0., 1.] + [0.] * 510)]:
                    yield ProjectionRow(unit, 'region', key, {'method': 'wf-figure', 'page_key': 'page'})
                    yield ProjectionRow(unit, 'embedding', key, {'region_key': key, 'method': 'clip',
                                        'image_role': 'newspaper-crop'}, '', vector, CLIP_SPACE)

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

    def test_interruption_offline_retry_and_clean_rebuild(self):
        import psycopg
        from django.db import transaction
        from archive_research.workbench_inputs import InputOfflineError, ProjectionRow
        from archive_research.web.postgres_projection import refresh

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
                c.execute("SELECT current_database(), to_regclass('workbench.record')")
                self.assertEqual(c.fetchone(), (name, None))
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
