"""Individual photograph studies in a disposable in-memory entity journal."""
from contextlib import nullcontext
from copy import deepcopy
from hashlib import sha256
import json
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.test import RequestFactory, SimpleTestCase
from django.urls import reverse

from archive_research.web.ui import intake
from archive_research.web.research import photo_study
from archive_research.web.history import study_findings as study
from archive_research.web.ui import study_view
from archive_research.web.history.workbench_reviews import ReviewConflict


class PhotoHistoryTests(SimpleTestCase):
    def setUp(self):
        self.a = 'tfa:catalogue.objects:["test-a"]'
        self.b = 'tfa:catalogue.objects:["test-b"]'
        self.c = 'tfa:catalogue.objects:["test-c"]'
        self.items = {k: dict(id=k, title='Foto '+label, revision='one')
                      for k, label in ((self.a, 'A'), (self.b, 'B'), (self.c, 'C'))}
        self.cases = {k: dict(photo_study=True, label=self.items[k]['title'],
                              photos=[dict(key=k, revision='one', group='Ausgangsfoto')],
                              questions=[]) for k in (self.a, self.b)}
        self.configured = dict(label='Testgerät', photos=[dict(key=self.c, revision='one', group='Original')],
                               questions=[])
        self.enterContext(patch.object(study, 'plan', return_value=self.configured))
        self.enterContext(patch.dict(study.STUDY, photo_key_sha256=sha256(self.c.encode()).hexdigest()))
        self.enterContext(patch.object(study, 'connections'))
        self.enterContext(patch.object(study.transaction, 'atomic', return_value=nullcontext()))
        self.enterContext(patch.object(study.authored, '_lock_projection'))
        self.journal = self.enterContext(patch.object(study.authored, 'Journal', autospec=True)).return_value
        self.data = study.line(dict(kind='entity', source={'key': 'other'}))
        self.journal.read.side_effect = lambda: self.data
        self.journal.append.side_effect = self.append

    def append(self, before, suffix):
        self.assertEqual(self.data, before)
        self.assertFalse(json.loads(suffix)['metadata_adopted'])
        self.data += suffix

    def save(self, case, action, key='', **kwargs):
        _, digest = study.identity(case)
        bindings = {key: self.items[key]['revision']} if key in self.items else {}
        cmd = dict(action=action, key=key, bindings=bindings, plan=digest,
                   revision=len(study.history(self.data, case)))
        return study.commit({**cmd, **kwargs}, 'Anna', self.items.__getitem__, case=case)

    def test_interleaved_revisions_and_reopening(self):
        original = self.data
        self.save(None, 'edit', 'title', text='Configured')
        legacy = self.data
        first = self.save(self.cases[self.a], 'edit', 'description', text='Alpha')
        second = self.save(self.cases[self.b], 'edit', 'description', text='Beta')
        third = self.save(self.cases[self.a], 'edit', 'title', text='Edited A')
        self.assertEqual((first['revision'], second['revision'], third['revision']), (1, 1, 2))
        self.assertEqual(study.snapshot(self.cases[self.b], study.history(self.data, self.cases[self.b])), second)
        self.assertEqual(study.snapshot(self.cases[self.a], study.history(self.data, self.cases[self.a])), third)
        self.assertEqual(study.history(self.data), study.history(legacy))
        self.assertTrue(self.data.startswith(original))
        self.assertTrue(self.data.startswith(legacy))
        self.assertEqual(study.history(self.data, self.cases[self.a])[0]['entity'], self.a)
        self.assertEqual(study.saved_case(self.data, self.a), self.cases[self.a])
        self.assertEqual(study.saved_case(self.data, self.b), self.cases[self.b])
        self.assertIsNone(study.saved_case(self.data, self.c))

    def test_conflicts_preserve_journal(self):
        case = self.cases[self.a]
        self.save(case, 'pin', self.b)
        previous = self.data
        for kwargs in (dict(revision=0), dict(plan=study.identity(self.cases[self.b])[1]),
                       dict(bindings={self.b: 'old'})):
            with self.subTest(kwargs=kwargs), self.assertRaises(ReviewConflict):
                self.save(case, 'pin', self.b, **kwargs)
        replacement = dict(case, label='Replaced plan')
        with self.assertRaises(ReviewConflict):
            study.history(self.data, replacement)
        self.items[self.a]['revision'] = 'two'
        with self.assertRaises(ReviewConflict):
            self.save(case, 'edit', 'title', text='Changed')
        self.assertEqual(self.data, previous)

    def test_first_photo_plan_is_bound_to_its_history(self):
        case = self.cases[self.a]
        self.save(case, 'pin', self.b)
        entry = study.history(self.data, case)[0]
        entry['source']['label'] = 'Tampered'
        with self.assertRaises(ValueError):
            study.history(study.line(entry), case)
        with self.assertRaises(ReviewConflict):
            study.saved_case(study.line(entry), self.a)
        invalid = deepcopy(case)
        invalid['photos'][0]['key'] = study.ENTITY
        with self.assertRaises(ValueError):
            study.identity(invalid)

    def test_ignoring_is_local_and_undo_restores_connection(self):
        a, b = self.cases[self.a], self.cases[self.b]
        prior = self.save(a, 'link', self.c, meanings={'Vergleichsmaterial': 'open'})
        second = self.save(b, 'pin', self.c)
        excluded = self.save(a, 'ignore', self.c)
        self.assertTrue(study.ignored(excluded['state'], self.c, 'one'))
        self.assertFalse(study.ignored(excluded['state'], self.c, 'two'))
        self.assertNotIn(self.c, excluded['state']['links'])
        self.assertIn(self.c, second['state']['pins'])
        self.assertEqual(study.snapshot(b, study.history(self.data, b)), second)
        self.assertEqual(self.save(a, 'undo')['state'], prior['state'])

    def test_findings_use_each_study_link_and_current_revisions(self):
        a, b = self.cases[self.a], self.cases[self.b]
        self.save(a, 'link', self.c, meanings={'Vergleichsmaterial': 'supported'})
        self.save(b, 'link', self.c, meanings={'Vergleichsmaterial': 'open'})
        self.save(None, 'link', self.b, meanings={'Gleicher Gerätetyp': 'supported'})
        hits = study.matches(self.data, '', self.c, self.items.__getitem__)
        self.assertEqual([hit['entity'] for hit in hits], [self.a, self.b, study.ENTITY])
        for hit in hits[:2]:
            url = urlsplit(hit['url'])
            self.assertEqual(url.path, reverse('intake'))
            self.assertEqual(parse_qs(url.query), {'item': [hit['entity']], 'focus': [self.c]})
        self.assertEqual(urlsplit(hits[-1]['url']).path, reverse('study'))
        self.items[self.a]['revision'] = 'two'
        hits = study.matches(self.data, 'Vergleichsmaterial', '', self.items.__getitem__)
        self.assertEqual([hit['entity'] for hit in hits], [self.b])

    def photograph(self, key):
        meta = dict(inventory='Foto A', title='Prüfgerät 1959', date_text='Januar 1960',
                    description='Besteller: Walter, Abteilung: RA 9.', master_relative_path='a.tif')
        return dict(key=key, payload={'metadata':meta}, digest='one')

    def test_questions_separate_requester_from_depicted_people_and_conflicting_years(self):
        case = photo_study._photo_case(self.photograph(self.a))
        qs = {q['id']:q for q in case['questions']}
        self.assertIn('Walter', qs['order']['answer'])
        self.assertIn('RA 9', qs['department']['answer'])
        self.assertIn('1960', qs['date']['hint'])
        for key in ('date','people','print'):
            self.assertFalse(qs[key]['answer'])
        self.assertTrue(all(q['refs']==[self.a] for q in case['questions']))

    def test_direct_item_and_api_share_one_study_and_reject_cross_photo_post(self):
        self.enterContext(patch.object(photo_study.authored,'enabled',return_value=True))
        for module in (intake, study_view):
            self.enterContext(patch.object(module,'shell_context',return_value={'workbench_enabled':True}))
        self.enterContext(patch.object(study_view,'connections'))
        self.enterContext(patch.object(photo_study.search,'get_photo',side_effect=self.photograph))
        self.enterContext(patch.object(photo_study,'resolver',return_value=(self.items.__getitem__,{})))
        self.enterContext(patch.object(photo_study,'current_evidence',return_value=self.items.__getitem__))
        self.enterContext(patch.object(photo_study.archive_search,'coverage',return_value=[]))
        self.enterContext(patch.object(study_view,'render',side_effect=lambda r,t,d:d['study']))
        self.items[self.a]['text']=''
        factory = RequestFactory()
        user = SimpleNamespace(is_staff=True,is_authenticated=True,get_username=lambda:'Anna')

        def open_photo(key):
            request = factory.get(reverse('intake'),{'item':key})
            request.user = user
            return intake.intake(request)

        first = open_photo(self.a)
        self.assertTrue(first['photoStudy'])
        self.assertEqual(urlsplit(first['endpoint']).path, reverse('photo_study'))
        self.assertEqual(parse_qs(urlsplit(first['endpoint']).query),{'item':[self.a]})
        self.assertEqual(open_photo(self.c)['plan'],study.PLAN)
        self.journal.append.assert_not_called()
        cmd = dict(action='edit',key='title',text='New title',revision=0,bindings={},plan=first['plan'])
        for key, code in ((self.b,409),(self.a,200)):
            request = factory.post(reverse('study')+'?item='+key,cmd,content_type='application/json')
            request.user = user
            self.assertEqual(study_view.study(request).status_code, code)
        with patch.object(photo_study,'_photo_case',side_effect=AssertionError):
            self.assertEqual(open_photo(self.a)['fields']['title'],'New title')
        self.assertEqual(study.history(self.data),[])
        self.assertIsNone(study.saved_case(self.data,self.b))

    def test_unrelated_photo_open_search_answer_and_reopen_without_study_plan(self):
        self.enterContext(patch.object(photo_study.authored,'enabled',return_value=True))
        for module in (intake, study_view):
            self.enterContext(patch.object(module,'shell_context',return_value={'workbench_enabled':True}))
        self.enterContext(patch.object(study_view,'connections'))
        self.enterContext(patch.object(photo_study.search,'get_photo',side_effect=self.photograph))
        self.enterContext(patch.object(photo_study,'resolver',return_value=(self.items.__getitem__,{})))
        self.enterContext(patch.object(photo_study,'current_evidence',return_value=self.items.__getitem__))
        self.enterContext(patch.object(photo_study,'evidence',side_effect=self.items.__getitem__))
        self.enterContext(patch.object(photo_study.archive_search,'coverage',return_value=[]))
        self.enterContext(patch.object(study_view,'render',side_effect=lambda r,t,d:d['study']))
        self.enterContext(patch.object(study_view.research_links,'study'))
        self.items[self.a]['text']=''
        self.items[self.b].update(text='Ein Prüfgerät', caption='Katalog')
        row = dict(key=self.b, kind='catalogue.objects', unit='tfa', text='Ein Prüfgerät')
        page = self.enterContext(patch.object(photo_study.archive_search,'result_page',return_value=[row]))
        factory = RequestFactory()
        user = SimpleNamespace(is_staff=True,is_authenticated=True,get_username=lambda:'Anna')

        def direct():
            request = factory.get(reverse('intake'),{'item':self.a})
            request.user = user
            return intake.intake(request)

        for error in (FileNotFoundError('missing plan'), ValueError('Changed study'), None):
            with self.subTest(error=error), patch.object(study,'plan',side_effect=error,return_value=self.configured) as plan:
                first = direct()
                request = factory.get(first['endpoint']+'&method=Archiv&q=Prüfgerät')
                request.user = user
                result = study_view.study(request,photo_only=True)
                self.assertEqual(result.status_code,200)
                item, = json.loads(result.content)['items']
                self.assertEqual(item['id'],self.b)
                page.assert_called_with('Prüfgerät','',0,catalogue_only=False,exclude_photo=self.a)
                command = dict(action='answer', key='subject', status='supported',
                               text='Prüfgerät laut weiterem Katalog', refs=[self.b],
                               bindings={self.b:'one'}, revision=first['revision'], plan=first['plan'])
                request = factory.post(first['endpoint'],command,content_type='application/json')
                request.user = user
                self.assertEqual(study_view.study(request,photo_only=True).status_code,200)
                state = direct()['state']
                self.assertEqual(state['answers']['subject']['text'],command['text'])
                self.assertEqual(state['answers']['subject']['refs'],[self.b])
                self.assertEqual(state['sources'][self.b]['revision'],'one')
                plan.assert_not_called()
                request = factory.get(reverse('study'))
                request.user = user
                special = study_view.study(request)
                if error:
                    self.assertEqual(special.status_code,400)
                else:
                    self.assertEqual(special['plan'],study.PLAN)
                plan.assert_called_once_with()
        self.assertEqual(study.history(self.data),[])

    def test_local_preparation_shows_page_first_and_filters_duplicate_and_ignored_hits(self):
        photo = self.items[self.a]
        page = self.items[self.b]
        candidate = self.items[self.c]
        def prepare(bundle, key, purpose):
            bundle.update(description={'page':dict(key=page['id'],phrase='Ausgabe A')},
                          groups=[], warnings=[], images=[
                              dict(profile='photo',payload={'object_key':k},key='view')
                              for k in (self.a,self.b,self.c)])
            yield 'Lesen'
        with patch.object(photo_study.photo_suggestions,'prepare',side_effect=prepare):
            rows = photo_study._suggestions(photo['id'],'compare',self.items.__getitem__,{})
            self.assertEqual([r['id'] for r in rows['items']],[self.b,self.c])
            state = {'ignored':{self.c:candidate}}
            rows = photo_study._suggestions(self.a,'compare',self.items.__getitem__,state)
            self.assertEqual([r['id'] for r in rows['items']],[self.b])

    def test_corrected_reading_is_bound_on_save_and_reuse(self):
        def reading(version):
            source = dict(self.items[self.b], revision='one', text='Maschine 12', caption='OCR', markable=True)
            return photo_study._bind_reading(source,dict(current=dict(
                binding='same scan',revision=version,text='Maschine 17')))
        self.items[self.b] = reading(1)
        self.assertEqual(self.items[self.b]['originalText'],'Maschine 12')
        self.assertFalse(self.items[self.b]['markable'])
        self.save(self.cases[self.a], 'link', self.b, meanings={'Vergleichsmaterial':'supported'})
        self.assertEqual(len(study.matches(self.data,'',self.b,self.items.__getitem__)),1)
        self.items[self.b] = reading(2)
        self.assertFalse(study.matches(self.data,'',self.b,self.items.__getitem__))
        with self.assertRaises(ReviewConflict):
            self.save(self.cases[self.a], 'edit','title',text='Changed')

    def test_recent_studies_show_the_latest_title_once_without_writing(self):
        self.save(self.cases[self.a], 'edit','title',text='First')
        self.save(None, 'edit','title',text='Configured')
        self.save(self.cases[self.b], 'edit','title',text='Other')
        self.save(self.cases[self.a], 'edit','title',text='Updated')
        entries = study.recent(self.data)
        self.assertEqual([x['title'] for x in entries],['Updated','Other','Configured'])
        self.assertEqual(entries[0]['revision'],2)
        self.assertEqual(parse_qs(urlsplit(entries[0]['url']).query),{'item':[self.a]})
        self.assertEqual(entries[-1]['url'],reverse('study'))
        self.assertEqual(study.recent(self.data,limit=1), entries[:1])
        self.assertEqual(self.journal.append.call_count,4)
