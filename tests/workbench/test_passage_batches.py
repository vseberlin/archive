"""Exercise batched reading of selected raw WF-Sender captions."""
from copy import deepcopy
import json
import os
import unittest
from unittest.mock import MagicMock, patch

from archive_research.workbench_inputs import _key
from archive_research.web.search import workbench_records as records
from .test_review_fixtures import _fixtures


def _raw_rows():
    _, _, _, _, fixture = _fixtures()
    page = dict(fixture['page'], digest='a' * 64, text='Full page OCR')
    payload = fixture['payload']

    def line(number, **changes):
        return dict(unit='wf-sender', kind='passage',
                    key=_key('wf-sender', 'passage', 'caption', payload['page_key'], str(number)),
                    payload=dict(deepcopy(payload), caption_id=str(number), **changes),
                    text=f'Montage line {number}', revision_hash='b' * 64)

    valid = line(1)
    invalid_box = line(2, box_pdf_pt_xyxy=[10, 52, 101, 56])
    missing_page = line(3, page_key='missing-page')
    different_source = line(4, source=dict(payload['source'], sha256='e' * 64))
    denied = line(5, access_restriction='restricted')
    changed = line(6)
    return page, [valid, invalid_box, missing_page, different_source, denied, changed]


class PassageBatchTests(unittest.TestCase):
    def test_selected_payloads_and_parent_bindings(self):
        page, rows = _raw_rows()
        valid, invalid_box, missing_page, different_source, denied, changed = rows
        before = deepcopy(rows)
        cursor = MagicMock()
        cursor.fetchall.return_value = [(row['key'],) for row in rows[:4]]
        connection = MagicMock()
        connection.cursor.return_value.__enter__.return_value = cursor
        with (patch.object(records, 'connections', {'fixture': connection}),
              patch.object(records, '_rows', return_value=[page]) as parent_query):
            found = records.passage_batch([*rows, valid], alias='fixture')

        self.assertEqual(list(found), [valid['key'], invalid_box['key']])
        self.assertEqual(found[valid['key']], dict(key=valid['key'], payload=valid['payload'],
                         digest=valid['revision_hash'], text=valid['text'], page=page,
                         box_percent={'left': 10, 'top': 52, 'width': 40, 'height': 4}))
        self.assertEqual(found[invalid_box['key']]['page'], page)
        self.assertIsNone(found[invalid_box['key']]['box_percent'])
        for row in (missing_page, different_source):
            self.assertNotIn(row['key'], found)
        self.assertEqual(rows, before)
        cursor.execute.assert_called_once()
        sql, params = cursor.execute.call_args.args
        self.assertIn('record.content_sha256=want.revision', sql)
        self.assertIn('record.payload=want.expected_payload::jsonb AND record.search_text=want.text', sql)
        self.assertIn(records.historical.WF_PASSAGE_SQL, sql)
        self.assertNotIn('permission.staff_metadata', sql)
        self.assertNotIn("unit='paragon'", sql)
        self.assertIn('JOIN LATERAL', sql)
        self.assertEqual(params[0], [row['key'] for row in rows])
        parent_query.assert_called_once()
        alias, sql, params = parent_query.call_args.args
        self.assertEqual(alias, 'fixture')
        self.assertIn(records.historical.wf_page_sql('record'), sql)
        self.assertEqual(params, [[page['key'], _key('wf-sender', 'page', 'missing-page')]])

    def test_no_caption_candidates_skips_the_database(self):
        _, rows = _raw_rows()
        with patch.object(records, 'connections', {}) as connections:
            self.assertEqual(records.passage_batch([]), {})
            self.assertEqual(records.passage_batch([dict(rows[0], unit='tfa'),
                                                   dict(rows[0], kind='page')]), {})
            self.assertEqual(connections, {})


@unittest.skipUnless(os.environ.get('ARCHIVE_WORKBENCH_TEST_DATABASE'), 'requires an isolated PostgreSQL database')
class PostgresPassageBatchTests(unittest.TestCase):
    def test_same_passages_and_geometry_as_individual_lookup(self):
        import django
        from django.db import connections, transaction

        django.setup()
        name = os.environ['ARCHIVE_WORKBENCH_TEST_DATABASE']
        self.assertRegex(name, r'^archive_workbench_test_[a-z0-9_]+$')
        self.assertNotEqual(name, connections['workbench'].settings_dict['NAME'])
        alias = 'workbench_test'
        connections.databases[alias] = {**connections['workbench'].settings_dict, 'NAME': name}
        conn = connections[alias]
        self.addCleanup(conn.close)
        page, rows = _raw_rows()
        valid, invalid_box, missing_page, different_source, denied, changed = rows
        stale = dict(changed, revision_hash='f' * 64)
        forged = deepcopy(valid)
        forged['payload']['source']['sha256'] = 'f' * 64
        with transaction.atomic(using=alias):
            with conn.cursor() as cursor:
                # The test-only schema must be empty. Roll back all fixture DDL and data.
                cursor.execute("""
                    CREATE TABLE workbench.record (
                        unit text, kind text, record_key text, payload jsonb,
                        search_text text, content_sha256 text,
                        PRIMARY KEY (unit,kind,record_key)
                    )
                """)
                inputs = [dict(page, unit='wf-sender', kind='page', revision_hash=page['digest']), *rows]
                cursor.executemany("INSERT INTO workbench.record VALUES (%s,%s,%s,%s::jsonb,%s,%s)", [
                    (row['unit'], row['kind'], row['key'], json.dumps(row['payload']), row['text'],
                     row['revision_hash']) for row in inputs
                ])
            statements = []

            def measure(execute, sql, params, many, context):
                statements.append(sql)
                return execute(sql, params, many, context)

            with conn.execute_wrapper(measure):
                batch = records.passage_batch([valid, invalid_box, missing_page, different_source,
                                               denied, stale], alias=alias)
            self.assertEqual(len(statements), 2)
            expected = {row['key']: records.get_passage(row['key'], alias=alias) for row in rows[:2]}
            self.assertEqual(batch, expected)
            for row in (missing_page, different_source, denied):
                self.assertIsNone(records.get_passage(row['key'], alias=alias))
            self.assertEqual(records.passage_batch([forged], alias=alias), {})
            self.assertEqual(records.passage_batch([dict(valid, text='Altered')], alias=alias), {})
            transaction.set_rollback(True, using=alias)
