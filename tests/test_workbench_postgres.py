"""Opt-in real PostgreSQL recovery test on a fresh disposable workbench database."""
import os
from pathlib import Path
import unittest


@unittest.skipUnless(os.environ.get('ARCHIVE_WORKBENCH_TEST_DATABASE'), 'requires an isolated PostgreSQL database')
class PostgresImportRecoveryTest(unittest.TestCase):
    def test_interruption_offline_retry_and_clean_rebuild(self):
        import django
        import psycopg
        from django.db import connections, transaction

        from archive_research.workbench_inputs import InputOfflineError, ProjectionRow
        from archive_research.web.postgres_projection import refresh

        django.setup()
        name = os.environ['ARCHIVE_WORKBENCH_TEST_DATABASE']
        self.assertRegex(name, r'^archive_workbench_test_[a-z0-9_]+$')
        live = connections['workbench']
        self.assertNotEqual(name, live.settings_dict['NAME'])
        alias = 'workbench_test'
        connections.databases[alias] = {**live.settings_dict, 'NAME': name}
        conn = connections[alias]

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
        with psycopg.connect(dbname=name, host=live.settings_dict['HOST'],
                             port=live.settings_dict['PORT'], autocommit=True) as observer:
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
        conn.close()
