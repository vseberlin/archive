"""Use invented collections to exercise the shared configuration without real imports."""
from unittest.mock import patch

from django.test import RequestFactory, SimpleTestCase

from archive_research import unit_config as config
from archive_research.web.search import archive_search
from archive_research.web.research import photo_study, photo_leads
from archive_research.web.ui import workbench_catalogue
from archive_research.web.history.workbench_reviews import ReviewConflict


class UnitConfigTests(SimpleTestCase):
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
