"""Historical eligibility at catalogue presentation and exact evidence URLs."""
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

from django.http import Http404
from django.test import RequestFactory, SimpleTestCase

from archive_research.web.search import historical
from archive_research.web.ui import extract_detail, workbench_catalogue, workbench_media


class CatalogueVisibilityTests(SimpleTestCase):
    @staticmethod
    def file(number, role, name, **metadata):
        unit = 'archiv-wf'
        return dict(key=f'{unit}:extract.catalogue_paths:["fixture",{number}]',
                    revision='b' * 64, payload=dict(unit_key=unit, role=role,
                        source_path=f'units/{unit}/{name}', sha256='a' * 64, **metadata))

    def test_only_approved_files_contribute_names_and_links(self):
        files = [
            self.file(1, 'preservation_master', 'masters/approved.pdf'),
            self.file(2, 'access_derivative', 'export/access/approved.jpg'),
            self.file(3, 'restricted_contract_package', 'masters/restricted.pdf'),
            self.file(4, 'reconciliation_evidence', 'metadata/service.json'),
            self.file(5, 'project_document', 'masters/project.pdf'),
            self.file(6, 'preservation_master', 'masters/closed.pdf', access_restriction='restricted'),
        ]
        references = workbench_catalogue._references(dict(unit='archiv-wf', files=files))
        self.assertEqual(references['filenames'], ['approved.pdf', 'approved.jpg'])
        self.assertEqual([link['name'] for link in references['documents']], ['approved.pdf'])
        self.assertEqual([link['name'] for link in references['previews']], ['approved.jpg'])
        for file in files[2:]:
            with self.subTest(key=file['key']):
                self.assertIsNone(workbench_media.finding_format('archiv-wf', file['payload']))
                with (patch.object(workbench_media.search, '_rows', return_value=[file]) as lookup,
                      patch.object(workbench_media, '_stream_file') as stream,
                      patch.object(workbench_media, '_thumbnail') as thumbnail):
                    for kind in ('finding-file', 'finding-thumb'):
                        with self.assertRaises(Http404):
                            workbench_media.open_media(kind, file['key'], holdings_root='/unused')
                    stream.assert_not_called()
                    thumbnail.assert_not_called()
                    self.assertIn(historical.FILE_SQL, lookup.call_args.args[1])
                    self.assertEqual(lookup.call_args.args[2],
                                     ['archiv-wf', 'extract.catalogue_paths', file['key']])

    def test_explicit_masters_and_approved_access_previews_keep_their_formats(self):
        for unit, role, name, expected in [
            ('baeckerhandwerk', 'publication_master', 'documents/book.pdf', 'pdf'),
            ('baeckerhandwerk', 'project_document', 'documents/book.pdf', None),
            ('feb', 'access_preview', 'export/access/photo.jpg', 'image'),
            ('paragon', 'preservation_surrogate', 'masters/scan.pdf', None),
            ('objektsammlung', 'access_derivative', 'export/item__access.jpg', 'image'),
        ]:
            with self.subTest(role=role):
                meta = dict(unit_key=unit, role=role, source_path=f'units/{historical.UNIT_FOLDERS[unit]}/{name}',
                            sha256='a'*64)
                self.assertEqual(workbench_media.finding_format(unit, meta), expected)
                self.assertIsNone(workbench_media.finding_format(unit, dict(meta, sha256='')))

    def test_collection_totals_do_not_fall_back_to_unfiltered_import_counts(self):
        rows = [dict(unit='tfa', catalogue=10, paths=0, views=3, payload={}),
                dict(unit='archiv-wf', catalogue=0, paths=15, views=0, payload={})]
        with (patch.object(workbench_catalogue.archive_search, 'coverage', return_value=rows),
              patch.object(workbench_catalogue.archive_search, 'finding_counts', return_value={'tfa': 2}) as counts):
            tfa, other = workbench_catalogue._units(overview=True)
        counts.assert_called_once_with(['tfa', 'archiv-wf'])
        self.assertEqual(tfa['summary'], '2 Fotoeinträge')
        self.assertEqual(other['summary'], 'Textsuche')

    def test_extract_detail_uses_the_historical_predicate_on_the_exact_key(self):
        unit = 'archiv-wf'
        kind = 'extract.catalogue_paths'
        key = f'{unit}:{kind}:["fixture"]'
        request = RequestFactory().get('/', dict(unit=unit, key=key))
        request.user = SimpleNamespace(is_staff=True, is_authenticated=True)
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        with (patch.object(extract_detail, 'shell_context', return_value={'workbench_enabled': True}),
              patch.object(extract_detail, 'connections', {'workbench': connection}),
              patch.object(extract_detail, 'render') as render):
            cursor.fetchone.return_value = None
            with self.assertRaises(Http404):
                extract_detail.workbench_extracts(request)
            render.assert_not_called()
            sql, params = cursor.execute.call_args.args
            self.assertIn(historical.TEXT_SQL, sql)
            self.assertEqual(params, [unit, kind, key])

            request.GET = request.GET.copy()
            request.GET['key'] = f'{unit}:extract.ocr:["approved"]'
            cursor.fetchone.return_value = ('Approved evidence', None, None, None, None, None)
            extract_detail.workbench_extracts(request)
            self.assertEqual(render.call_args.args[2]['text'], 'Approved evidence')
            self.assertEqual(render.call_args.kwargs['status'], 200)

    def test_native_details_apply_eligibility_to_exact_keys(self):
        cursor = Mock()
        cursor.fetchone.return_value = None
        self.assertIsNone(workbench_catalogue._tfa_details(cursor, 'tfa-key'))
        sql, params = cursor.execute.call_args.args
        self.assertIn(historical.OBJECT_SQL, sql)
        self.assertEqual(params, ['tfa-key'])
        self.assertEqual(workbench_catalogue._issue_pages(cursor, 'issue-key', 0), (None, []))
        sql, params = cursor.execute.call_args.args
        self.assertIn(historical.OBJECT_SQL, sql)
        self.assertEqual(params, ['issue-key'])
