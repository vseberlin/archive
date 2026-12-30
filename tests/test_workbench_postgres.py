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

    def test_scoped_metadata_is_checked_before_limit_and_lookup(self):
        from unittest.mock import patch
        from django.db import transaction
        from archive_research.workbench_inputs import ProjectionRow, _key
        from archive_research.web.ingest.postgres_projection import refresh
        from archive_research.web.search import archive_search as search, workbench_records

        unit = 'trafo'
        keys = [_key(unit, 'catalogue.objects', i) for i in range(4)]
        grants = {(unit,k):dict(revision='a'*64, title='Kupferwerk', inventory=str(i), rule_id='b'*64)
                  for i,k in enumerate(keys) if i}

        def reader(unit, **roots):
            for i,k in enumerate(keys):
                meta = dict(title='Kupferwerk', inventory=str(i), description='Geheimnis',
                            access_restriction='closed' if i == 1 else 'publication blocked')
                yield ProjectionRow(unit,'catalogue.objects',k,
                                    dict(metadata=meta, source_revision='a'*64), 'Geheimnis')

        def apply():
            return refresh([unit],Path('/unused'),Path('/unused'),reader=reader,
                           staff_grants=grants,alias=self.alias)['changes']

        rows = workbench_records._rows
        with transaction.atomic(using=self.alias), self.conn.cursor() as cur, patch.object(
                workbench_records,'_rows',lambda alias,*a,**kw: rows(self.alias,*a,**kw)):
            self.assertEqual(apply(),dict(added=4,deleted=0,updated=0))
            self.assertEqual(apply(),dict(added=0,deleted=0,updated=0))
            self.assertEqual(set(search.documents(keys)),set(keys[2:]))
            from archive_research.web.research.evidence_search import Corpus, located
            corpus = Corpus(None, unit=unit)
            self.assertTrue(search.text_hits('Kupferwerk',unit))
            self.assertFalse(corpus.question_candidates('Kupferwerk',limit=10,exclude=lambda row: False))
            self.assertIsNone(located(search.lookup(keys[2])))
            self.assertEqual(search.text_hits('Geheimnis'),[])
            self.assertNotIn('Geheimnis',str(search.lookup(keys[2])))
            cur.execute("DELETE FROM workbench.record WHERE kind='permission.staff_metadata' AND payload->>'target'=%s",[keys[2]])
            self.assertIsNone(search.lookup(keys[2]))
            self.assertEqual([r['key'] for r in search.text_hits('Kupferwerk',limit=1)],[keys[3]])
            self.assertEqual([r['key'] for r in search.catalogue_hits('',limit=1)],[keys[3]])
            cur.execute("UPDATE workbench.record SET search_text='Geheimnis' WHERE record_key=%s",[keys[3]])
            self.assertFalse(search.documents(keys))
            grants[unit,keys[3]]['revision'] = 'f'*64
            grants[unit,keys[2]]['title'] = 'Geändert'
            self.assertEqual(apply()['deleted'],3)
            self.assertFalse(search.documents(keys))
            grants.clear()
            self.assertEqual(apply()['deleted'],0)
            self.assertFalse(search.text_hits('Kupferwerk'))
            transaction.set_rollback(True,using=self.alias)

    def test_local_flags_follow_restrictions_and_do_not_cache_passage_owners(self):
        from django.db import transaction
        from archive_research.web.ingest.postgres_projection import initialize
        from archive_research.web.search import historical as h

        source = dict(root='holdings', path='units/tfa/masters/photo.tif', sha256='a'*64)
        owner = dict(metadata=dict(master_relative_path='masters/photo.tif', master_sha256='a'*64))
        passage = dict(object_key='photo', source=source)
        crop = dict(image_role='newspaper-crop', compatibility='compatible',
                    source=dict(source, path='units/wf-sender/masters/issue.pdf'))
        with transaction.atomic(using=self.alias), self.conn.cursor() as cur:
            initialize(cur)
            cur.executemany("""INSERT INTO workbench.record
                (unit,kind,record_key,payload,search_text,content_sha256)
                VALUES (%s,%s,%s,%s,'Kupfer','test')""",
                [('tfa', 'catalogue.objects', 'photo', json.dumps(owner)),
                 ('tfa', 'passage', 'p', json.dumps(passage)),
                 ('wf-sender', 'embedding', 'e', json.dumps(crop))])

            def check(local, current, visible):
                cur.execute(f"""SELECT {h.TEXT_FLAG}, ({h.TEXT_FLAG} AND {h.TEXT_LINKS}) IS TRUE,
                                ({h.TEXT_SQL}) IS TRUE FROM workbench.record WHERE record_key='p'""")
                self.assertEqual(cur.fetchone(), (local, current, current))
                cur.execute(f"""SELECT {h.CROP_FLAG}, {h.visual_sql('record')}
                                FROM workbench.record WHERE record_key='e'""")
                self.assertEqual(cur.fetchone(), (visible, visible))

            check(True, True, True)
            cur.execute("UPDATE workbench.record SET payload=payload || %s::jsonb WHERE record_key='photo'",
                        [json.dumps(dict(access_restriction='closed'))])
            check(True, False, True)
            cur.execute("UPDATE workbench.record SET payload=payload || %s::jsonb WHERE record_key IN ('p','e')",
                        [json.dumps(dict(representation_access_restriction='closed'))])
            check(False, False, False)
            transaction.set_rollback(True, using=self.alias)

    def test_stored_search_vector_tracks_refresh_and_preserves_positions(self):
        from unittest.mock import patch
        from django.db import transaction
        from archive_research.workbench_inputs import ProjectionRow, _key
        from archive_research.web.ingest.postgres_projection import refresh
        from archive_research.web.search import archive_search, workbench_records

        unit = 'tfa'
        rows = {'one': 'WF Sender', 'two': 'WF neuer Sender', 'empty': ''}
        def read(unit, **roots):
            for key, text in rows.items():
                meta = {'master_relative_path': 'masters/' + key + '.tif'}
                yield ProjectionRow(unit, 'catalogue.objects', _key(unit, 'catalogue.objects', key),
                                    {'metadata': meta}, text)

        fetch = workbench_records._rows
        def redirect(alias, sql, params, **options):
            self.assertEqual(alias, 'workbench')
            return fetch(self.alias, sql, params, **options)

        def apply():
            changes = refresh([unit], Path('/fixture'), Path('/fixture'), alias=self.alias, reader=read)
            with self.conn.cursor() as cur:
                cur.execute("SELECT count(*), bool_and(search_vector IS NOT DISTINCT FROM "
                            "to_tsvector('german',search_text)) FROM workbench.record")
                self.assertEqual(cur.fetchone(), (len(rows), True))
            return changes['changes']

        with transaction.atomic(using=self.alias), patch.object(workbench_records, '_rows', redirect):
            self.assertEqual(apply(), {'added': 3, 'updated': 0, 'deleted': 0})
            for scope in ('', unit):
                matches = archive_search.text_hits('"WF Sender"', scope)
                self.assertEqual([m['text'] for m in matches], ['WF Sender'])
            self.assertEqual(apply(), {'added': 0, 'updated': 0, 'deleted': 0})
            rows['one'] = 'Warnowwerft Rostock'
            del rows['two']
            self.assertEqual(apply(), {'added': 0, 'updated': 1, 'deleted': 1})
            self.assertEqual(archive_search.text_hits('Sender'), [])
            self.assertEqual([m['text'] for m in archive_search.text_hits('Warnowwerft')],
                             ['Warnowwerft Rostock'])
            with self.conn.cursor() as cur:
                cur.execute("ALTER TABLE workbench.record RENAME COLUMN search_vector TO previous_vector")
            with self.assertRaisesRegex(ValueError, 'Incompatible search projection'):
                refresh([unit], Path('/fixture'), Path('/fixture'), alias=self.alias,
                        reader=lambda *a, **kw: self.fail('Should reject before reading a unit'))
            transaction.set_rollback(True, using=self.alias)

    def test_broad_rank_batches_preserve_exact_keys_ties_and_rejections(self):
        from unittest.mock import patch
        from django.db import transaction, OperationalError
        from archive_research.unit_config import UNIT_FOLDERS
        from archive_research.workbench_inputs import ProjectionRow, _key
        from archive_research.web.ingest.postgres_projection import refresh
        from archive_research.web.search import archive_search, workbench_records

        def records(unit, **roots):
            for kind in ('extract.artifact', 'extract.inventory'):
                yield ProjectionRow(unit, kind, _key(unit, kind, 'fixture'), {}, '')
            for i in reversed(range(1100)):
                src = dict(root='holdings', path=f'units/{UNIT_FOLDERS[unit]}/masters/book.pdf',
                           sha256='d' * 64, page=i+1)
                if i == 22:
                    src['access_restriction'] = 'closed'
                key = _key(unit, 'extract.ocr', f'{i:04d} ü "a"')
                yield ProjectionRow(unit, 'extract.ocr', key, dict(source=src),
                                    'Röhre' if i % 2 else 'Kupfer')
            for i in range(2):
                content = dict(record_key='derselbe', role='preservation_master')
                src = dict(root='holdings', path=f'units/{UNIT_FOLDERS[unit]}/masters/book.pdf', sha256='d' * 64)
                yield ProjectionRow(unit, 'extract.catalogue_record', _key(unit, 'extract.catalogue_record', str(i)),
                                    dict(content=content, source=src), 'Kupfer Kupfer Röhre')

        statements = []
        def measure(execute, sql, params, many, context):
            statements.append(sql)
            return execute(sql, params, many, context)

        rows = workbench_records._rows
        def redirect(alias, sql, params, **options):
            return rows(self.alias, sql, params, **options)

        def lookup():
            return [r['key'] for r in archive_search.text_hits('Kupfer OR Röhre', limit=4000)]

        with transaction.atomic(using=self.alias), patch.object(workbench_records, '_rows', redirect):
            with self.conn.cursor() as cur:
                cur.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')
            refresh(['bibliothek', 'feb'], Path('/fixture'), Path('/fixture'), alias=self.alias,
                    reader=records, extracts=True)
            with patch.object(workbench_records, '_score_batches', return_value=None):
                control = lookup()
            self.assertEqual(len(control), 2200)
            with self.conn.execute_wrapper(measure):
                self.assertEqual(lookup(), control)
            self.assertEqual(sum('ts_rank_cd' in q for q in statements), 1)
            self.assertEqual(sum(q.startswith('FETCH FORWARD 512 FROM scores_') for q in statements), 5)
            self.assertEqual(sum('json_to_recordset' in q for q in statements), 1)
            self.assertFalse(any('0022 ü' in k for k in control))
            self.assertEqual(sum(':extract.catalogue_record:' in k for k in control), 2)
            accepted = archive_search.text_hits('Kupfer OR Röhre', limit=1,
                                                exclude=lambda r: r['key'] != control[1025])
            self.assertEqual([r['key'] for r in accepted], [control[1025]])
            self.assertEqual(archive_search.text_hits('Unfindbar OR Fehlanzeige'), [])

            with self.conn.cursor() as cur:
                cur.execute("SET LOCAL extra_float_digits = -2")
                cur.execute("SELECT 0.12345677::real, 0.12345679::real, 0.12345677::real < 0.12345679::real")
                left, right, distinct = cur.fetchone()
                self.assertTrue(distinct)
                self.assertEqual(left, right)
                statements.clear()
                with self.conn.execute_wrapper(measure):
                    self.assertEqual(lookup(), control)
                self.assertFalse(any('scores_' in sql or 'json_to_recordset' in sql for sql in statements))
                cur.execute("SET LOCAL extra_float_digits = 1")

            def interrupt(execute, sql, params, many, context):
                if sql.startswith('FETCH FORWARD 512 FROM scores_'):
                    execute("SET LOCAL statement_timeout = '10ms'", None, False, context)
                    execute('SELECT pg_sleep(0.1)', None, False, context)
                return execute(sql, params, many, context)

            with self.assertRaises(OperationalError) as error, transaction.atomic(using=self.alias):
                with self.conn.execute_wrapper(interrupt):
                    lookup()
            self.assertEqual(error.exception.__cause__.sqlstate, '57014')
            with self.conn.cursor() as cur:
                cur.execute("SELECT name FROM pg_cursors WHERE name LIKE 'scores_%' OR name LIKE 'rank_%'")
                self.assertEqual(cur.fetchall(), [])
            transaction.set_rollback(True, using=self.alias)

    def test_deferred_trafo_readings_keep_full_results_and_eligibility(self):
        from unittest.mock import patch
        from django.db import transaction
        from archive_research.unit_config import UNIT_FOLDERS
        from archive_research.workbench_inputs import ProjectionRow, _key
        from archive_research.web.ingest.postgres_projection import refresh
        from archive_research.web.search import archive_search, workbench_records

        def records(unit, **roots):
            for kind in ('extract.artifact', 'extract.inventory'):
                yield ProjectionRow(unit, kind, _key(unit, kind, 'fixture'), {}, '')
            for i in range(165):
                kind = 'extract.ocr' if i % 2 else 'extract.native_text'
                src = dict(root='holdings', path=f'units/{UNIT_FOLDERS[unit]}/masters/test.pdf',
                           sha256='c'*64, page=i+1)
                if i == 7:
                    src['access_restriction'] = 'closed'
                payload = dict(source=src, value=dict(words=[dict(text='Kupfer', box=[1, 2, 3, i])]),
                               object_key='source', related_source_map='map', related_source=src)
                yield ProjectionRow(unit, kind, _key(unit, kind, f'{i:03d}'), payload, 'Kupfer')

        rows = workbench_records._rows
        def redirect(alias, sql, params, **options):
            return rows(self.alias, sql, params, **options)

        with transaction.atomic(using=self.alias), patch.object(workbench_records, '_rows', redirect):
            with self.conn.cursor() as cur:
                cur.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')
            refresh(['trafo'], Path('/fixture'), Path('/fixture'), alias=self.alias, reader=records, extracts=True)
            query = 'Kupfer OR Metall'
            control = archive_search.text_hits(query, limit=200)
            self.assertEqual(len(control), 164)
            self.assertNotIn(8, [r['payload']['source']['page'] for r in control])
            seen = []
            def skip(row):
                self.assertNotIn('value', row['payload'])
                self.assertEqual(row['payload']['related_source_map'], 'map')
                seen.append(row['key'])
                return len(seen) <= 150

            with patch.object(archive_search, 'documents', wraps=archive_search.documents) as load:
                hits = archive_search.text_hits(query, limit=10, exclude=skip, defer_readings=True)
                self.assertEqual(hits, control[150:160])
                self.assertEqual(load.call_count, 1)
            with patch.object(archive_search, 'documents', return_value={}):
                with self.assertRaises(ValueError):
                    archive_search.text_hits(query, limit=1, defer_readings=True)
            with patch.object(archive_search, 'documents', return_value={control[0]['key']: dict(control[0], revision_hash='x')}):
                with self.assertRaises(ValueError):
                    archive_search.text_hits(query, limit=1, defer_readings=True)
            wrong = dict(control[0], unit='wf-sender')
            with patch.object(archive_search, 'documents', return_value={wrong['key']: wrong}):
                with self.assertRaises(ValueError):
                    archive_search.text_hits(query, limit=1, defer_readings=True)
            # A legacy producer may have emitted a key that cannot be decoded
            # by documents(). Its own tuple still identifies a valid hit.
            with self.conn.cursor() as cur:
                cur.execute("""UPDATE workbench.record SET record_key='legacy-key'
                               WHERE unit='trafo' AND kind=%s AND record_key=%s""",
                            [control[0]['kind'], control[0]['key']])
                self.assertEqual(cur.rowcount, 1)
            legacy = archive_search.text_hits(query, limit=200)
            self.assertIn('legacy-key', [r['key'] for r in legacy])
            self.assertEqual(archive_search.text_hits(query, limit=200, defer_readings=True), legacy)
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
        from archive_research.workbench_inputs import CLIP_SPACE, ProjectionRow, _key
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
                source = {'root': 'holdings', 'path': 'units/wf-sender/masters/issue.pdf',
                          'sha256': 'b' * 64, 'page': 1}
                yield ProjectionRow(unit, 'page', _key(unit, 'page', 'page'),
                                    {'source': source, 'page_key': 'page'})
                for key, vector in [('admin', clip), ('closest', clip), ('second', [0., 1.] + [0.] * 510)]:
                    evidence = {'source': dict(source),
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

    def test_newspaper_parent_controls_search_review_and_saved_captions(self):
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from django.db import transaction
        from archive_research.common import ReviewError
        from archive_research.workbench_inputs import _key
        from archive_research.web.history.workbench_reviews import ReviewStore
        from archive_research.web.ingest.postgres_projection import initialize
        from archive_research.web.research import baseline_evidence, evidence_search
        from archive_research.web.search import archive_search, workbench_records as records
        from tests.workbench.test_review_fixtures import _fixtures

        photo, crop, _, _, line = _fixtures()
        unit = 'wf-sender'
        page = line['page']
        source = line['payload']['source']
        parent = dict(page['payload'], page_key=line['payload']['page_key'])
        other = dict(line['payload'], page_key='second', source=dict(source, page=3))
        second = _key(unit, 'passage', 'caption', 'second', 'line1')
        view = dict(kind='line', key=line['key'], page=2, sha256=source['sha256'],
                    line_box=line['payload']['box_pdf_pt_xyxy'])

        def put(kind, key, payload, text=''):
            cur.execute("""INSERT INTO workbench.record
                (unit,kind,record_key,payload,search_text,content_sha256)
                VALUES (%s,%s,%s,%s::jsonb,%s,%s)""", [unit, kind, key, json.dumps(payload), text, 'b'*64])

        def check(visible):
            expected = line['key'] if visible else second
            for options in ({}, {'passages_only': True}, {'word_part': True}):
                hits = archive_search.text_hits('Montage', unit, limit=1, **options)
                self.assertEqual([r['key'] for r in hits], [expected])
            self.assertEqual(set(archive_search.documents([line['key'], second])),
                             {expected, second})
            self.assertEqual(bool(archive_search.lookup(line['key'])), visible)
            self.assertEqual(bool(records.get_passage(line['key'])), visible)
            self.assertEqual(bool(records.passage_batch([original])), visible)
            current_crop = records.get_crop(crop['key'])
            self.assertEqual(bool(current_crop), visible)
            self.assertEqual(bool(records.page_crops(page['key'])), visible)
            corpus = evidence_search.Corpus(store, unit=unit)
            corrected = corpus.question_candidates('Lötkolben', limit=1, exclude=lambda row: False)
            self.assertEqual([r['key'] for r in corrected], [line['key']] if visible else [])
            if visible:
                self.assertEqual(corpus.resolve(corrected[0])['text'], 'Lötkolben')
                self.assertEqual([r['key'] for r in current_crop['captions']], [line['key']])
                citation = baseline_evidence._reference(view)
                self.assertEqual(citation['page']['key'], page['key'])
                self.assertEqual(store.line(current_crop, citation)['binding'], binding)
            else:
                with self.assertRaises(ReviewError):
                    baseline_evidence._reference(view)

        with (transaction.atomic(using=self.alias), self.conn.cursor() as cur, TemporaryDirectory() as tmp,
              patch.object(records, 'connections', {'workbench': self.conn})):
            initialize(cur)
            put('page', page['key'], parent)
            put('page', _key(unit, 'page', 'second'), dict(parent, page_key='second', source=other['source']))
            put('passage', line['key'], line['payload'], 'Montage Montage')
            put('passage', second, other, 'Montage')
            put('region', crop['key'], dict(crop['payload'], caption_candidates=['line1']))
            original = archive_search.lookup(line['key'])
            store = ReviewStore(Path(tmp))
            region = records.get_crop(crop['key'])
            passage = records.get_passage(line['key'])
            binding = store.line(region, passage)['binding']
            store.save_line(region, passage, binding=binding, relationship_revision=0,
                            transcription_revision=0, role='caption', text='Lötkolben', author='Test')
            check(True)
            self._check_caption_undo(cur, store, photo, line['key'], second, page['key'], parent)
            for case, changed, visible in [
                ('large page', dict(parent, context='large page text ' * 2048), True),
                ('large closed page', dict(parent, context='large page text ' * 2048,
                                           access_restriction='restricted'), False),
                ('closed', dict(parent, access_restriction='restricted'), False),
                ('content', dict(parent, content={'access_restriction': 'closed'}), False),
                ('owner', dict(parent, object_key='different'), False),
                ('source', dict(parent, source=dict(source, representation_access_restriction='closed')), False),
                ('digest', dict(parent, source=dict(source, sha256='9'*64)), False),
                ('leaf', dict(parent, source=dict(source, page=3)), False),
                ('page key', dict(parent, page_key='wrong'), False),
                ('missing', None, False),
                ('legacy', page['payload'], True),
                ('restored', parent, True),
                ('publication', dict(parent, source=dict(source, access_restriction='publication blocked')), True),
            ]:
                with self.subTest(case=case):
                    cur.execute("DELETE FROM workbench.record WHERE record_key=%s", [page['key']])
                    if changed:
                        put('page', page['key'], changed)
                    check(visible)
            transaction.set_rollback(True, using=self.alias)

    def _check_caption_undo(self, cur, store, photo, key, second, page, parent):
        """Use the real resolver and study commands with an in-memory entity journal."""
        from unittest.mock import patch
        from archive_research.common import ReviewError
        from archive_research.web.history import study_findings as study
        from archive_research.web.research import evidence_search, photo_study

        root = photo['key']
        case = dict(photo_study=True, label='Test', questions=[],
                    photos=[dict(key=root, revision='a'*64, group='Original')])
        journal = bytearray()

        def resolve(k):
            if k == root:
                return dict(id=root, title='Test', revision='a'*64)
            return photo_study.evidence(k, store=store)

        def commit(action, revision):
            command = dict(action=action, revision=revision, plan=study.identity(case)[1], bindings={})
            if action != 'undo':
                command.update(key=key, bindings={key: resolve(key)['revision']})
            return study.commit(command, 'Test', resolve, case=case)['state']

        def candidates(state):
            corpus = evidence_search.Corpus(store, unit='wf-sender', dismissed={root: state['ignored']})
            corpus.photos[root] = photo
            exclude = corpus.policy({'seeds': [root]})
            return [r['key'] for r in corpus.question_candidates('Montage', limit=1, exclude=exclude)]

        def replace(payload):
            cur.execute("UPDATE workbench.record SET payload=%s::jsonb WHERE record_key=%s",
                        [json.dumps(payload), page])
            self.assertEqual(cur.rowcount, 1)

        with (patch.object(study, 'transaction'), patch.object(study, 'connections'),
              patch.object(study.authored, '_lock_projection'), patch.object(study.authored, 'Journal') as writer):
            writer.return_value.read.side_effect = lambda: bytes(journal)
            writer.return_value.append.side_effect = lambda before, suffix: journal.extend(suffix)
            pinned = commit('pin', 0)
            dismissed = commit('ignore', 1)
            self.assertEqual(candidates(dismissed), [second])
            saved = bytes(journal)
            replace(dict(parent, access_restriction='closed'))
            with self.assertRaises(ReviewError):
                commit('undo', 2)
            self.assertEqual(bytes(journal), saved)
            replace(parent)
            restored = commit('undo', 2)
            self.assertEqual(restored, pinned)
            self.assertEqual(candidates(restored), [key])
            self.assertTrue(journal.startswith(saved))

    def test_visual_search_binds_vectors_to_current_photo_and_crop(self):
        from unittest.mock import patch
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
        leaf_ids = ['Heft "Übung" p002', 'issue-p003']
        leaves = [_key('wf-sender', 'page', leaf) for leaf in leaf_ids]
        members = ['e' * 64, 'f' * 64]

        def page_payload(index):
            return {'source': dict(page, page=index + 2), 'page_key': leaf_ids[index],
                    'metadata': {'source_path': page['path']}}

        def crop_payload(index):
            return {**page_payload(index), 'region_key': crops[index],
                    'crop': {'root': 'research', 'path': 'crops.zip',
                             'member': f'views/{index}.png', 'member_sha256': members[index]}}

        def region_payload(index):
            return {**crop_payload(index), 'method': 'wf-figure', 'page_box_xyxy': [10, 20, 50, 60]}

        def core(unit, **roots):
            if unit == 'tfa':
                yield ProjectionRow(unit, 'catalogue.objects', photo, {'metadata': photo_metadata})
            else:
                yield ProjectionRow(unit, 'catalogue.objects', _key(unit, 'catalogue.objects', 'issue'), {})
                for index, key in enumerate(crops):
                    yield ProjectionRow(unit, 'page', leaves[index], page_payload(index))
                    yield ProjectionRow(unit, 'region', key, region_payload(index))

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

        def update(key, payload):
            # Keep the embedding, digest and import stamp unchanged. A current
            # target restriction must still apply to every image search.
            with self.conn.cursor() as cur:
                cur.execute("UPDATE workbench.record SET payload=%s::jsonb WHERE record_key=%s",
                            [json.dumps(payload), key])
                self.assertEqual(cur.rowcount, 1)

        def bound():
            with patch.object(reproduction_search, 'connections', {'workbench': self.conn}):
                return reproduction_search._bound_views(crops)

        def visible():
            hit, = comparison()
            self.assertEqual(hit['key'], crops[0])
            self.assertEqual(hit['page']['key'], leaves[0])
            self.assertEqual(general(photo), crop_embeddings[:1])
            self.assertEqual(dino(photo), crops)
            self.assertEqual(dino(crops[0], reverse=True), [photo])
            self.assertIsNotNone(bound()[crops[0]])
            self.assertEqual(workbench_records.get_crop(crops[0], alias=self.alias)['page']['key'], leaves[0])
            self.assertEqual([r['key'] for r in workbench_records.page_crops(leaves[0], alias=self.alias)],
                             crops[:1])

        def denied():
            self.assertEqual([r['key'] for r in comparison()], crops[1:])
            self.assertEqual(general(photo), crop_embeddings[1:])
            self.assertEqual(dino(photo), crops[1:])
            self.assertEqual(dino(crops[0], reverse=True), [])
            self.assertIsNone(bound()[crops[0]])
            self.assertIsNotNone(bound()[crops[1]])
            self.assertIsNone(archive_neighbors.get_vector(crop_embeddings[0], alias=self.alias))
            self.assertIsNone(workbench_records.get_crop(crops[0], alias=self.alias))
            self.assertEqual(workbench_records.page_crops(leaves[0], alias=self.alias), [])

        both = ['tfa', 'wf-sender']
        with transaction.atomic(using=self.alias), override_settings(
                WORKBENCH_VISUAL_SPACE=BATCH_SPACE, WORKBENCH_VISUAL_LIMIT=1):
            load(both, core)
            load(both, vectors, embedding_projection=BATCH_PROJECTION)
            first, = comparison()
            visible()

            region = region_payload(0)
            update(crops[0], dict(region, representation_access_restriction='closed'))
            denied()
            update(crops[0], dict(region, crop=dict(region['crop'], access_restriction='closed')))
            denied()
            update(crops[0], region)

            leaf = page_payload(0)
            update(leaves[0], dict(leaf, metadata=dict(leaf['metadata'], access_restriction='restricted')))
            denied()
            update(leaves[0], dict(leaf, source=dict(leaf['source'], representation_access_restriction='closed')))
            denied()
            update(leaves[0], dict(leaf, source=dict(leaf['source'], path='units/wf-sender/masters/copy.pdf')))
            denied()
            update(leaves[0], dict(leaf, access_restriction='publication blocked'))
            visible()
            for field, value in [('sha256', '9' * 64), ('page', 3), ('root', 'research')]:
                update(leaves[0], dict(leaf, source=dict(leaf['source'], **{field: value})))
                denied()
            update(leaves[0], dict(leaf, source=dict(leaf['source'], access_restriction='publication blocked')))
            visible()
            update(leaves[0], leaf)
            update(crops[0], dict(region, source=dict(region['source'], access_restriction='publication blocked')))
            visible()
            update(crops[0], dict(region, source=dict(region['source'], access_restriction='closed')))
            denied()
            update(crops[0], region)
            visible()

            photo_metadata['accession_hold_reason'] = 'duplicate'
            load(['tfa'], core)
            self.assertFalse(comparison())
            self.assertEqual(general(crops[0]), crop_embeddings[1:])  # The second crop remains visible.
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
            self.assertEqual(general(crops[0]), crop_embeddings[1:])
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

    def test_photo_comparison_fills_the_list_past_restricted_and_repeated_crops(self):
        """Restricted crops and duplicate receipts must not shorten the eligible list."""
        from django.db import transaction
        from django.test import override_settings
        from archive_research.workbench_inputs import ProjectionRow, _key
        from archive_research.web.ingest.postgres_projection import refresh
        from archive_research.web.search.workbench_records import visual_neighbors

        space, blocked, total = 'dinov3:test', 90, 186  # 96 eligible regions with interleaved receipts.
        regions = [_key('wf-sender', 'region', 'wf-figure', f'crop-{n:03}') for n in range(total)]

        def read(unit, **roots):
            yield ProjectionRow(unit, 'catalogue.objects', 'photo', {
                'metadata': {'master_relative_path': 'masters/photo.tif', 'master_sha256': 'a' * 64}})
            common = {'method': 'dinov3', 'compatibility': 'compatible'}
            if unit == 'tfa':
                yield ProjectionRow(unit, 'embedding', 'view', {
                    **common, 'object_key': 'photo', 'image_role': 'photo',
                    'source': {'root': 'holdings', 'path': 'units/tfa/masters/photo.tif', 'sha256': 'a' * 64}},
                    '', [1., 0.], space)
                return
            for n, region in enumerate(regions):
                evidence = {'source': {'root': 'holdings', 'path': 'units/wf-sender/masters/issue.pdf',
                                       'sha256': 'b' * 64, 'page': n + 1},
                            'page_key': f'p{n:03}', 'crop': {'member_sha256': 'c' * 64}}
                page = {'source': evidence['source'], 'page_key': evidence['page_key']}
                if n < blocked:
                    page['access_restriction'] = 'closed'
                yield ProjectionRow(unit, 'page', _key(unit, 'page', page['page_key']), page)
                yield ProjectionRow(unit, 'region', region, {**evidence, 'method': 'wf-figure'})
                # Two receipts of one view. The closer one decides the rank.
                for name, offset in (('near', 0), ('far', .5)):
                    yield ProjectionRow(unit, 'embedding', f'{name}-{n:03}', {
                        **evidence, **common, 'region_key': region, 'image_role': 'newspaper-crop'},
                        '', [1., (n + offset) / 100], space)

        with transaction.atomic(using=self.alias):
            refresh(['tfa', 'wf-sender'], Path('/fixture'), Path('/fixture'), alias=self.alias, reader=read)
            for limit, expected in ((1, regions[90:91]), (4, regions[90:94]), (20, regions[90:110]), (85, regions[90:175]), (100, regions[90:])):
                with self.subTest(limit=limit), override_settings(WORKBENCH_VISUAL_SPACE=space,
                                                                  WORKBENCH_VISUAL_LIMIT=limit):
                    hits = visual_neighbors('photo', alias=self.alias)
                    self.assertEqual([h['key'] for h in hits], expected)
                    self.assertEqual([h['page']['payload']['page_key'] for h in hits],
                                     [h['payload']['page_key'] for h in hits])
                    for n, hit in enumerate(hits, start=blocked):
                        self.assertAlmostEqual(hit['distance'], 1 - 1 / (1 + (n / 100) ** 2) ** .5, places=5)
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
