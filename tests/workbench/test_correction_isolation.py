"""Independent corrections survive optional manual workbook failures."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from zipfile import ZipFile

from django.core.exceptions import PermissionDenied
from django.test import RequestFactory, SimpleTestCase

from archive_research.web.history.workbench_reviews import ReviewStore
from archive_research.web.research import page_readings
from archive_research.web.search import archive_search
from archive_research.web.ui import baseline, reading_review


class CorrectionIsolationTests(SimpleTestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.store = ReviewStore(root)
        self.workbook = root / 'valid.xlsx'
        self.damaged = root / 'damaged.xlsx'
        self.damaged.write_bytes(b'not a workbook')
        with ZipFile(self.workbook, 'w') as archive:
            archive.writestr('xl/_rels/workbook.xml.rels', '<Relationships>'
                             '<Relationship Id="t" Target="worksheets/t.xml"/>'
                             '<Relationship Id="r" Target="worksheets/r.xml"/></Relationships>')
            archive.writestr('xl/workbook.xml', '<workbook xmlns:r="http://schemas.openxmlformats.org/'
                             'officeDocument/2006/relationships"><sheets><sheet name="Aufgaben" r:id="t"/>'
                             '<sheet name="Erfassung" r:id="r"/></sheets></workbook>')
            for name, cells in (('t', ['1', 'Testfall', 'Frage', 'PDF-Blatt 1', '/archive/units/aeb/a.pdf']),
                                ('r', ['1'])):
                archive.writestr(f'xl/worksheets/{name}.xml', '<worksheet><sheetData><row>' + ''.join(
                    f'<c r="{column}1" t="inlineStr"><is><t>{value}</t></is></c>'
                    for column, value in zip('ABCDE', cells)) + '</row></sheetData></worksheet>')

        self.project = {'mode': 'local_review'}
        self.enterContext(patch.object(baseline, 'settings', SimpleNamespace(
            DATABASES={'workbench': {}}, PROJECT=self.project)))
        self.request = RequestFactory().get('/recherche/', {'q': 'März'})
        self.request.user = SimpleNamespace(is_staff=True)
        source = dict(root='holdings', path='units/aeb/masters/a.pdf', page=1, sha256='a'*64)
        row = dict(unit='aeb', kind='extract.ocr', key='aeb:extract.ocr:["a"]', text='März [?]',
                   digest='b'*64, payload={'source': source})
        with (patch.object(page_readings, 'record', return_value=row),
              patch.object(page_readings, 'siblings', return_value=[row])):
            detail = page_readings.comparison(row['key'])
        evidence = detail['evidence']
        self.store.save_page_reading(evidence, binding=self.store.page_reading(evidence)['binding'],
                                     revision=0, text='März 1960', author='Editor')
        self.enterContext(patch.object(page_readings, 'comparison', return_value=detail))

        source = dict(source, path='units/wf-sender/masters/example.pdf')
        saved = dict(author='Editor', revision=1, binding='caption-binding', created_at='today',
                     evidence={'line': {'source': source, 'raw_ocr': 'Mär2'}})
        caption = dict(saved=saved, key='wf-sender:passage:["a"]', text='März',
                       page='Ausgabe A', digest='c'*64)
        self.enterContext(patch.object(archive_search.caption_review, 'enrichment_hits', return_value=[caption]))

    def test_missing_damaged_absent_and_valid_workbook(self):
        for path, error in ((None, False), (self.workbook.with_name('missing.xlsx'), True),
                            (self.damaged, True), (self.workbook, False)):
            with self.subTest(path=path):
                self.project.pop('manual_baseline', None)
                if path:
                    self.project['manual_baseline'] = {'workbook': path}
                self.request = RequestFactory().get('/recherche/', {'q': 'März'})
                self.request.user = SimpleNamespace(is_staff=True)
                warnings = []
                with patch.object(baseline, 'workbook_cases', wraps=baseline.workbook_cases) as parse:
                    hits = archive_search.readings(self.request, 'März', '', store=self.store, warnings=warnings)
                    # The entity projection may request the same workbook again.
                    self.assertEqual(hits, archive_search.readings(self.request, 'März', '', store=self.store))
                    detail_warnings = []
                    self.assertEqual(reading_review._excerpts(self.request, self.store, {},
                                                              warnings=detail_warnings), [])
                    self.assertEqual(detail_warnings, warnings)
                    self.assertEqual(parse.call_count, int(path is not None))
                self.assertEqual(warnings, ['workbook_error'] if error else [])
                self.assertEqual([row['text'] for row in hits], ['März 1960', 'März'])
                self.assertEqual([row['revision'] for row in hits], [1, 1])
                self.assertIn('Blatt 1', hits[0]['citation'])
                self.assertIn('PDF-Blatt 1', hits[1]['citation'])
                self.assertIn('revision=' + 'b'*64, hits[0]['scan'])
                self.assertIn('revision=' + 'c'*64, hits[1]['scan'])

    def test_workbook_failure_does_not_bypass_staff_check(self):
        self.project['manual_baseline'] = {'workbook': self.damaged}
        self.request.user.is_staff = False
        with self.assertRaises(PermissionDenied):
            archive_search.readings(self.request, 'März', '', store=self.store, warnings=[])


class MediaProbeTests(SimpleTestCase):
    def test_http_and_streamed_binary_media_are_hashed_without_decoding(self):
        import runpy
        from hashlib import sha256
        from urllib.parse import urlsplit
        from django.http import HttpResponse, StreamingHttpResponse

        module = Path(__file__).resolve().parents[2] / 'tools/workbench-search-requests.py'
        probe = runpy.run_path(str(module))
        spec = dict(id='sample/page-media', mode='page-media', url='/media/?sample=1')
        png = b'\x89PNG\r\n\x1a\n\x00\xff'
        for response in (HttpResponse(png, content_type='image/png'),
                         StreamingHttpResponse([png[:5], png[5:]], content_type='image/png'),
                         HttpResponse(b'login', content_type='text/html')):
            match = SimpleNamespace(func=lambda request: response, args=(), kwargs={})
            with patch.dict(probe['request'].__globals__, safe_url=lambda url: (urlsplit(url), match)):
                result = probe['request'](spec, self, verify_connections=False)
            if result['type'] == 'text/html':
                self.assertEqual(result['outcome'], 'failed')
            else:
                self.assertEqual(result['outcome'], 'complete')
                self.assertEqual(result['sha256'], sha256(png).hexdigest())
                self.assertEqual(result['bytes'], len(png))
