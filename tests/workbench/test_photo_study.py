"""Private study contract, using invented citations and an isolated entity stream."""
from contextlib import nullcontext
import json
from types import SimpleNamespace
from unittest.mock import patch

from django.core.exceptions import PermissionDenied
from django.test import SimpleTestCase, RequestFactory, Client
from django.urls import reverse

from archive_research.web.search import archive_search, text_evidence
from archive_research.web.research import description_leads, lead_rules, photo_leads, photo_study
from archive_research.web.history import study_findings as study
from archive_research.web.ui import study_view
from archive_research.web.history.workbench_reviews import ReviewConflict


class StudyTests(SimpleTestCase):
    def setUp(self):
        self.case = dict(label='Testgerät',photos=[dict(key='a', revision='one', group='Original')],
                         questions=[dict(id='type',title='Typ?',group='Gerät',answer='Typ A',
                                         tags=['A'],name='Gerät A',refs=['a'])])
        self.items = {k:dict(id=k,title='Bild '+k,revision='one') for k in 'abc'}
        self.enterContext(patch.object(study, 'plan', return_value=self.case))
        self.enterContext(patch.object(study, 'connections'))
        self.enterContext(patch.object(study.transaction, 'atomic', return_value=nullcontext()))
        self.enterContext(patch.object(study.authored, '_lock_projection'))
        self.journal = self.enterContext(patch.object(study.authored, 'Journal', autospec=True)).return_value
        self.data = study.line(dict(kind='entity',source={'key':'other'}))
        self.journal.read.side_effect = lambda:self.data
        self.journal.append.side_effect = self.append
        self.rev = 0

    def append(self, before, suffix):
        self.assertEqual(self.data, before)
        self.data += suffix
        self.assertFalse(json.loads(suffix)['metadata_adopted'])

    def save(self, action, key='', author='Anna', **kwargs):
        refs = kwargs.get('refs',[key] if key in self.items else [])
        cmd = dict(action=action,key=key,revision=self.rev,plan=study.PLAN,
                   bindings={k:'one' for k in refs})
        result = study.commit({**cmd,**kwargs}, author, self.items.__getitem__)
        self.rev = result['revision']
        return result

    def answer(self, **kw):
        return self.save('answer','type',**{**dict(status='supported',text='Typ A',refs=['a']),**kw})

    def hits(self, term='', key=''):
        return study.matches(self.data,term,key,self.items.__getitem__)

    def test_default_tags_match_comparison_and_deliberate_removal_survives_reload(self):
        self.case['questions'][0]['tags'] = ['SRS 461']

        def check(snapshot, expected):
            self.assertEqual(snapshot['auto']['tags'], ', '.join(expected))
            _, terms = photo_study.comparison_context(self.items['a'], self.items, snapshot['state'], '', self.case)
            self.assertEqual(terms, expected)

        check(self.answer(tags=''), ['SRS 461'])
        self.assertTrue(self.hits('SRS 461'))
        check(self.answer(tags='TT 9', tags_edited=True), ['TT 9'])
        check(self.answer(tags='', tags_edited=True), [])
        check(study.snapshot(self.case, study.history(self.data)), [])
        self.assertFalse(self.hits('SRS 461'))
        check(self.answer(tags=''), [])

    def test_staff_and_csrf(self):
        url = reverse('study')
        req = RequestFactory().get(url)
        req.user = SimpleNamespace(is_authenticated=True,is_staff=False)
        with self.assertRaises(PermissionDenied):
            study_view.study(req)
        self.assertEqual(Client(enforce_csrf_checks=True).post(url, '{}', content_type='application/json').status_code,403)
        self.journal.append.assert_not_called()

    def test_project_restore_reopen_and_undo(self):
        original = self.answer()
        self.assertEqual(original['fields'],dict(title='Gerät A',description='Typ A',tags='A'))
        self.save('edit','title',text='Eigener Titel')
        changed = self.answer(text='Typ B',tags='B')
        self.assertEqual(changed['fields'],dict(title='Eigener Titel',description='Typ B',tags='B'))
        restored = self.save('restore','description', **{'from':1})
        self.assertEqual(restored['fields']['description'],'Typ A')
        self.assertFalse(self.hits('Typ A'))
        self.assertEqual(self.save('auto','description')['fields']['description'],'Typ B')
        self.assertFalse(self.answer(status='open')['fields']['description'])
        self.assertTrue(self.hits('Typ A')[0]['open'])
        undone = self.save('undo')
        self.assertEqual(undone['fields'], changed['fields'])
        self.assertEqual(undone,study.snapshot(self.case,study.history(self.data)))
        self.assertEqual(len(undone['history']),self.rev+1)

    def test_ownership_and_independent_meanings_in_both_directions(self):
        self.answer()
        self.save('link','b',note='Noch prüfen',meanings={'Gleicher Gerätetyp':'supported','Möglicher Abdruck':'open'})
        after=self.save('pin','c',author='Bob')
        self.assertIn('Gleicher Gerätetyp',after['fields']['description'])
        self.assertNotIn('Abdruck',after['fields']['description'])
        self.assertEqual([x['open'] for x in self.hits(key='b')],[False,True,True])
        self.assertTrue(all(x['author']=='Anna' for x in self.hits(key='a')))
        self.assertFalse(self.hits(key='c'))
        self.save('link','b',meanings={'Vergleichsmaterial':'open'})
        self.assertFalse(self.hits('Gleicher Gerätetyp'))
        self.save('unlink','b')
        self.assertFalse(self.hits(key='b'))
        self.save('undo')
        self.assertEqual(len(self.hits(key='b')),1)

    def test_lead_citation_change_and_detach(self):
        self.answer()
        self.save('lead',title='Aufschrift?',group='Gerät',refs=['b'])
        self.assertTrue(self.hits('Aufschrift')[0]['open'])
        self.save('answer','lead-2',text='AA',status='supported',refs=['b'])
        del self.items['b']
        self.assertFalse(self.hits('Aufschrift'))
        self.assertTrue(self.hits('Typ A'))
        with self.assertRaises(ReviewConflict):
            self.save('pin','c')
        after=self.save('detach','b',bindings={'b':'one'})
        self.assertNotIn('lead-2',after['state']['answers'])
        self.assertNotIn('b',after['state']['sources'])
        self.save('remove','lead-2')
        self.assertFalse(self.hits('Aufschrift'))

    def test_concurrent_changed_and_forged_evidence(self):
        self.answer()
        before=self.data
        for kwargs in [dict(revision=0),dict(plan='stale'),dict(bindings={'a':'old'})]:
            with self.assertRaises(ReviewConflict):
                self.answer(**kwargs)
        with self.assertRaises(ValueError):
            self.save('link','b',meanings={'Möglicher Abdruck':'supported'})
        with self.assertRaises(ValueError):
            self.answer(refs=[])
        self.items['a']['revision']='new'
        with self.assertRaises(ReviewConflict):
            self.answer()
        self.assertFalse(self.hits(key='a'))
        self.assertEqual(before,self.data)

    def test_caption_source_change_invalidates_comparison(self):
        key='wf-sender:region:example'
        line=dict(key='line', digest='three', text='Raw')
        row=dict(digest='one',key=key,page=dict(key='page',digest='two'),payload={'page_key':'Nr. 1'},
                 captions=[line])
        with patch.object(photo_study.search,'get_crop',return_value=row):
            previous=photo_study.evidence(key)
            line['digest']='four'
            self.assertNotEqual(previous['revision'],photo_study.evidence(key)['revision'])

    def test_goals_and_pins_are_not_findings(self):
        self.save('direction',goals=['Personen'],roles=['Besteller'])
        self.save('pin','b')
        self.assertFalse(self.hits(key='a'))
        self.assertEqual(self.save('pin','b')['state']['pins'],[])

    def test_pinned_locator_survives_other_edits_and_undo(self):
        state = self.save('pin','b',queries={'b':'TAM 2'})['state']
        self.assertEqual(state['sources']['b']['query'],'TAM 2')
        self.answer()
        self.assertEqual(self.save('undo')['state'],state)
        with self.assertRaises(ValueError):
            self.save('pin','c',queries={'b':'changed'})

    def test_ignore_replaces_pin_and_open_link_without_creating_a_finding(self):
        self.answer()
        self.save('pin','b')
        previous = self.save('link','b',meanings={'Vergleichsmaterial':'open'},note='Prüfen')['state']
        self.assertTrue(self.hits(key='b'))
        state = self.save('ignore','b')['state']
        self.assertEqual(state['ignored']['b'],dict(title='Bild b',revision='one',caption='',origin=4))
        self.assertNotIn('b',state['pins'])
        self.assertNotIn('b',state['links'])
        self.assertEqual(set(state['sources']),{'a'})
        self.assertFalse(self.hits(key='b'))
        self.assertFalse(self.hits('Bild b'))
        self.assertTrue(self.hits('Typ A'))
        self.assertEqual(self.save('undo')['state'],previous)
        self.assertTrue(self.hits(key='b'))

    def test_ignore_rejects_root_citations_and_supported_links(self):
        self.items['d'] = dict(id='d',title='Bild d',revision='one')
        self.answer(status='open',refs=['b'])
        self.save('lead',title='Aufschrift?',group='Gerät',refs=['c'])
        self.save('link','d',meanings={'Gleicher Gerätetyp':'supported','Vergleichsmaterial':'open'})
        before = self.data
        for key in ('a','b','c','d'):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.save('ignore',key)
        self.assertEqual(self.data,before)

    def test_ignore_actions_require_source_bindings(self):
        for action in ('ignore','unignore'):
            before = self.data
            with self.assertRaises(ValueError):
                self.save(action,'b',bindings={})
            with self.assertRaises(ReviewConflict):
                self.save(action,'b',bindings={'b':'old'})
            self.assertEqual(self.data,before)
            self.save(action,'b')

    def test_ignored_record_cannot_be_used_until_unignored(self):
        ignored = self.save('ignore','b')['state']
        before = self.data
        for action, key, kwargs in (
            ('pin','b',{}),
            ('link','b',dict(meanings={'Vergleichsmaterial':'open'})),
            ('answer','type',dict(status='supported',text='Typ A',refs=['a','b'])),
            ('lead','',dict(title='Aufschrift?',group='Gerät',refs=['a','b'])),
        ):
            with self.subTest(action=action), self.assertRaises(ValueError):
                self.save(action,key,**kwargs)
        self.assertEqual(self.data,before)
        state = self.save('unignore','b')['state']
        self.assertNotIn('b',state['ignored'])
        self.assertNotIn('b',state['sources'])
        self.assertEqual(self.save('undo')['state'],ignored)
        self.save('unignore','b')
        self.assertIn('b',self.save('pin','b')['state']['pins'])

    def test_ignored_revision_does_not_bind_later_evidence(self):
        self.save('ignore','b')
        self.save('ignore','c')
        self.items['b']['revision'] = 'two'
        del self.items['c']
        self.answer()
        with self.assertRaises(ReviewConflict):
            self.save('pin','b')
        state = self.save('pin','b',bindings={'b':'two'})['state']
        self.assertEqual(state['sources']['b']['revision'],'two')
        self.assertIn('b',state['pins'])
        self.save('link','b',meanings={'Gleicher Gerätetyp':'supported'},bindings={'b':'two'})
        self.assertTrue(self.hits(key='b'))

    def test_ignore_can_be_saved_and_undone_after_a_legacy_row(self):
        self.save('pin','b')
        lines = self.data.splitlines()
        legacy = json.loads(lines[-1])
        legacy['state'].pop('ignored',None)
        self.data = study.line(json.loads(lines[0])) + study.line(legacy)
        before = self.data
        self.assertIn('b',study.snapshot(self.case,study.history(before))['state']['pins'])
        self.assertFalse(self.hits(key='b'))
        self.assertIn('b',self.save('ignore','b')['state']['ignored'])
        restored = self.save('undo')['state']
        self.assertEqual(restored.get('ignored',{}),{})
        self.assertEqual(restored['pins'],['b'])
        self.assertTrue(self.data.startswith(before))

    def test_exclusion_is_local_and_repeated_search_keeps_other_results(self):
        state = self.save('ignore','b',queries={'b':'Probe'})['state']
        self.assertEqual(state['ignored']['b']['query'],'Probe')
        with patch.object(study,'ENTITY','different:entity'):
            self.assertEqual(study.history(self.data),[])
        for item in self.items.values():
            item.update(text='Probe', caption='OCR', kind='Text')
        hits = [dict(key=k,kind='extract.ocr',unit='test',text='Probe') for k in ('b','c')]
        images = [dict(key=k,unit='test',payload={}) for k in ('b','c')]
        with (patch.object(photo_study,'evidence',side_effect=lambda k:dict(self.items[k])),
              patch.object(archive_search,'result_page',return_value=hits),
              patch.object(photo_study.visual_search,'for_record',return_value=({}, images, [], {})),
              patch.object(photo_study,'_reprints',return_value=([self.items['b'],self.items['c']],[]))):
            for method in ('Archiv','Katalog','DINOv3','CLIP','Abdruck'):
                with self.subTest(method=method):
                    result = photo_study.discovery(self.case,method,'Probe',state=state)
                    self.assertEqual([i['id'] for i in result['items']],['c'])
            self.assertEqual(len(photo_study.discovery(self.case,'Archiv','Probe')['items']),2)
            self.items['b']['revision']='next'
            self.assertEqual(len(photo_study.discovery(self.case,'Archiv','Probe',state=state)['items']),2)

    def test_ignored_record_can_be_released_after_disappearing(self):
        self.save('ignore','b')
        del self.items['b']
        self.assertFalse(self.save('unignore','b',bindings={'b':'one'})['state']['ignored'])

    def test_hidden_study_photo_keeps_original_point_order_and_binding(self):
        self.case['photos'].extend(dict(key=k,revision='one',group='Test') for k in 'bc')
        self.save('ignore','b')
        with (patch.object(photo_study,'resolver',return_value=(self.items.__getitem__,{})),
              patch.object(archive_search,'coverage',return_value=[])):
            view = photo_study.workspace()
        self.assertEqual(view['seedKeys'],['a','b','c'])
        self.assertEqual([i['id'] for i in view['items']],['a','c'])
        with self.assertRaises(ValueError):
            self.answer(refs=['a','b'])


class PhotoLeadTests(SimpleTestCase):
    def test_new_label_and_scope_are_configured_without_record_names(self):
        data = dict(defaults=dict(search='Archiv',unit='',inputs=['description']),image_search={},
                    rule=[dict(name='Leitung',group='Personen',labels=['Projektleitung'],
                               fields=['supervisor'],unit='example',search='Katalog',
                               question='Welche Funktion hatte {value}?')])
        rules,_ = lead_rules.load(data)
        with patch.object(description_leads,'LABEL',description_leads.label_pattern(rules[0]['labels'])):
            results = photo_leads.extract(dict(description='Projektleitung: Gärtner.',
                                               title='Projektleitung: Nichtlesen.',supervisor='Pohl'),rules=rules)
        self.assertEqual([r['term'] for r in results],['Gärtner','Pohl'])
        self.assertEqual(results[0]['question'],'Welche Funktion hatte Gärtner?')
        self.assertEqual((results[0]['search'],results[0]['unit']),('Katalog','example'))
        data['rule'][0]['search']='external'
        with self.assertRaises(ValueError):
            lead_rules.load(data)

    def test_batch_uses_only_visible_bound_photographs_and_keeps_each_reading_separate(self):
        items = [dict(kind='Foto', id=k, revision='rev') for k in ('a', 'b', 'c', 'd')]
        items[2]['stale'] = True
        items[3]['revision'] = 'old'
        photos = {k:dict(key=k, digest='rev', payload=dict(metadata=dict(
            record_key=k, master_relative_path=k+'.tif', master_sha256='sha256:'+k*64)))
                  for k in 'abcd'}
        rows = [dict(photo_key=k, key='ocr-'+k, text='TT 1', revision_hash='rev-'+k) for k in 'ba']
        with (patch.object(photo_leads.workbench_records, '_rows', return_value=rows) as query,
              patch.object(photo_leads.workbench_records, 'get_photo') as get):
            photo_leads.annotate(items, photos=photos)
        get.assert_not_called()
        query.assert_called_once()
        alias, sql, args = query.call_args.args
        self.assertEqual(alias, 'workbench')
        self.assertEqual(args[0], ['a', 'b'])
        self.assertEqual(args[3:], [['a'*64, 'b'*64], ['units/tfa/a.tif', 'units/tfa/b.tif']])
        for condition in ('LIMIT 8', 'want.photo_key', 'want.digest', 'want.path'):
            self.assertIn(condition, sql)
        self.assertEqual([i['ocr'][0]['revision'] for i in items[:2]], ['rev-a', 'rev-b'])
        self.assertTrue(all('ocr' not in i for i in items[2:]))

    def test_annotates_all_proposals_and_keeps_each_source(self):
        def photo(k):
            return dict(key=k,digest='rev',payload=dict(metadata=dict(
                title='Maschine X 317',description='Maschine X317. Besteller: '+k+', Abteilung: RA 9.')))
        items = [dict(kind='Foto',id=k,revision='rev') for k in ('Walter','Adler','Müller')]
        items.append(dict(kind='Foto',id='old',stale=True))
        with patch.object(photo_leads.workbench_records,'get_photo',side_effect=photo), \
             patch.object(photo_leads.photo_suggestions,'_photo_ocr',side_effect=[
                 [],[dict(key='reading',text='KB 56',revision_hash='hash')],[]]) as read, \
             patch.object(archive_search,'text_hits') as search:
            photo_leads.annotate(items)
        self.assertEqual(read.call_count,3)
        search.assert_not_called()
        self.assertNotIn('leads',items[-1])
        for item in items[:3]:
            self.assertIn(item['id'],[l['term'] for l in item['leads'] if l['role']=='Besteller'])
            codes = [l for l in item['leads'] if l['identity']==('Kennung','x317')]
            self.assertEqual([l['field'] for l in codes],['Titel','Beschreibung'])
        self.assertEqual(next(l['ref'] for l in items[1]['leads'] if l['term']=='KB 56'),'reading')

    def test_same_spelling_different_roles_and_uncertainty(self):
        results = photo_leads.extract(dict(description='Fotograf: Beck. Besteller: Beck. Abteilung: unbekannt.'))
        self.assertEqual({l['role'] for l in results},{'Besteller','Fotografie'})
        self.assertEqual(len({l['identity'] for l in results}),2)

    def test_bound_other_collection_and_caption(self):
        row = dict(vector_revision='rev',payload={})
        items = [dict(kind='Bild',id='image',revision='rev'),
                 dict(kind='Zeitung',crop=True,text='Fotograf: Alt.',reviewed='Fotograf: Neu.')]
        hit = dict(kind='extract.ocr',key='source')
        with patch.object(photo_leads.archive_neighbors,'get_vector',return_value=row), \
             patch.object(archive_search,'image_context',return_value=[hit]), \
             patch.object(archive_search,'lookup',return_value=dict(hit,text='Architekt: Kern.',revision_hash='two')):
            photo_leads.annotate(items)
        self.assertEqual(items[0]['leads'][0]['term'],'Kern')
        self.assertEqual(items[0]['leads'][0]['ref'],'source')
        self.assertEqual([l['term'] for l in items[1]['leads']],['Neu'])


class EvidenceSearchTests(SimpleTestCase):
    def test_earlier_copy_requires_same_pdf_leaf_and_reading(self):
        source = dict(path='units/wf-sender/example.pdf',sha256='one')
        leaf = dict(kind='pdf',index=2,source=source)
        row = dict(key='earlier',unit='wf-sender',kind='extract.positioned_evidence',
                   text='TAM 2 TAM 2',payload=dict(content=dict(result=dict(page=leaf))))
        passage = dict(page={'key':'scan'},payload=dict(source=dict(source,page=2)),text='TAM 2')
        with patch.object(photo_study.search,'get_passage',return_value=passage):
            self.assertIn('example-p002',photo_study._passage_key(row))
            self.assertEqual(photo_study._passage_key(dict(row,text='TAM 2 other')),'earlier')
            source['sha256']='changed'
            self.assertEqual(photo_study._passage_key(row),'earlier')

    def test_identical_search_for_compact_and_spaced_codes(self):
        for value in ('TAM','G','HKR'):
            self.assertEqual(text_evidence.terms(value+'2'),text_evidence.terms(value+' 2'))
        self.assertEqual(text_evidence.terms('TFA-7328944'),('TFA-7328944',''))
        text = 'TAM 23, TAM 2, TAM2, TAM und dann 2, STAM2'
        self.assertEqual([text[a:b] for a,b in text_evidence.spans(text,'tam2')],['TAM 2','TAM2'])
        self.assertEqual(text_evidence.marked_text('📷 Purps','Purps'),[[3,8]])

    def test_page_alignment_and_repeated_words(self):
        words = [dict(flow=1,block=1,line=2,text=w,box_xyxy=[x,30,x+10,40])
                 for x,w in [(0,'TAM'),(12,'2'),(50,'TAM2')]]
        marks = text_evidence.word_marks(words,[100,100],'TAM 2 TAM2','TAM2')
        self.assertEqual(marks,[[0,.3,.22,.1],[.5,.3,.1,.1]])
        self.assertEqual(text_evidence.word_marks(words,[100,100],'TAM2 TAM2','TAM2'),[])
        words[1]['line'] = 3
        self.assertEqual(len(text_evidence.word_marks(words,[100,100],'TAM 2 TAM2','TAM2')),3)
        words[0]['box_xyxy'][0] = -1
        self.assertFalse(text_evidence.word_marks(words,[100,100],'TAM 2 TAM2','TAM2'))

    def test_missing_map_has_explicit_fallback(self):
        row = dict(payload=dict(method='native-pdf-text'),page=dict(payload={}),text='Purps')
        with patch('archive_research.web.research.article_reading.positioned_words',side_effect=ValueError):
            marks,note = text_evidence.page_marks(row,'Purps')
        self.assertFalse(marks)
        self.assertIn('Keine gesicherte',note)

    def test_manual_search_excludes_starting_record_and_preserves_pagination_and_exclusions(self):
        seed = 'tfa:catalogue.objects:seed'
        case = dict(photos=[dict(key=seed,revision='rev')])
        rows = [dict(key=f'tfa:catalogue.objects:{i}',kind='catalogue.objects',
                     unit='tfa',text='Besteller: Wegert') for i in range(1,46)]
        state = study.initial()
        state['ignored'][rows[0]['key']] = dict(revision='rev')

        def result_page(term, unit, offset, *, catalogue_only, exclude_photo):
            self.assertEqual(exclude_photo,seed)
            self.assertIn(offset,(0,archive_search.PAGE_SIZE))
            return rows[offset:offset+archive_search.PAGE_SIZE+1]

        def resolve(key):
            return dict(id=key,revision='rev',text='Besteller: Wegert',caption='Bild')

        with patch.object(archive_search,'result_page',side_effect=result_page), \
             patch.object(photo_study,'evidence',side_effect=resolve):
            for method in ('Archiv','Katalog'):
                first = photo_study.discovery(case,method,'Wegert',state=state)
                second = photo_study.discovery(case,method,'Wegert',offset=archive_search.PAGE_SIZE,state=state)
                self.assertTrue(first['more'])
                self.assertFalse(second['more'])
                self.assertEqual([i['id'] for i in first['items']+second['items']],
                                 [r['key'] for r in rows[1:]])
                self.assertEqual(first['items'][0]['snippetRanges'],[[11,17]])

    def test_archive_uses_all_units_and_reopens_a_text_source(self):
        case = dict(photos=[dict(key='tfa:catalogue.objects:x',revision='rev')])
        row = dict(key='trafo:extract.catalogue_paths:x',kind='extract.catalogue_paths',unit='trafo',
                   text='Abteilung TAM2',revision_hash='two',payload={'content':{'inventory':'TR-1'}})
        photo = dict(digest='rev',payload={'metadata':{'inventory':'TFA-1','title':'Foto'}})
        with patch.object(archive_search,'result_page',return_value=[row]) as find, \
             patch.object(archive_search,'lookup',return_value=row), \
             patch.object(photo_study.search,'get_photo',return_value=photo):
            hit, = photo_study.discovery(case,'Archiv','TAM 2')['items']
            self.assertEqual(photo_study.current_evidence()(hit['id'])['revision'],'two')
        find.assert_called_once_with('TAM 2','',0,catalogue_only=False,
                                     exclude_photo=case['photos'][0]['key'])
        self.assertEqual(hit['ranges'],[[10,14]])
        self.assertEqual(hit['unit'],'trafo')


class ComparisonContextTests(SimpleTestCase):
    def test_only_confirmed_current_sources_explain_hits_without_reordering(self):
        root = dict(id='seed',kind='Foto',revision='first',title='Original',text='Messgerät')
        peer = dict(root,id='peer',title='Vergleich',text='Drehmaschine')
        state = study.initial()
        state['links']['peer'] = dict(meanings={'Gleiche Aufnahmeserie':'supported'})
        state['answers']['a'] = dict(status='supported',refs=['peer'],tags=['Spindel','Antrieb'])
        sources = {'seed':root,'peer':peer}
        peers,terms = photo_study.comparison_context(root,sources,state,'Antrieb')
        self.assertEqual(peers,[root,peer])
        self.assertEqual(terms,['Spindel'])
        rows = [dict(peer,id='other',text='Fremdes Motiv',reason='Foto'),
                dict(peer,id='new',text='Drehmaschine Spindel',reason='Foto')]
        ranked = photo_study.photo_ranking.annotate_study(rows,peers,terms)
        self.assertEqual([r['id'] for r in ranked], ['other','new'])
        self.assertIn('Vergleich mit Vergleich',ranked[1]['reason'])
        self.assertIn('Spindel',ranked[1]['reason'])
        for changes in ({'stale':True},{'stale':False}):
            peer.update(changes)
            if not peer['stale']:
                state['ignored']['peer']=dict(revision='first')
            self.assertEqual(photo_study.comparison_context(root,sources,state,'Antrieb'),([root],[]))
