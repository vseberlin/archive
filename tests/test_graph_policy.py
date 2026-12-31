"""Installed tests. Synthetic decisions and disposable PostgreSQL only."""
from pathlib import Path
import json
import os
import tempfile
import time
import unittest

# Unconfigured discovery must not import Django models or bind a database.
if not os.environ.get('ARCHIVE_WORKBENCH_TEST_DATABASE'):
    raise unittest.SkipTest('Requires the isolated PostgreSQL workbench fixture')

from django.test import override_settings
from django.db import transaction
from archive_research.contracts import Source
from archive_research.unit_config import UNITS
from archive_research.workbench_inputs import iter_mixed_rows
from archive_research.web.history.workbench_reviews import ReviewStore
from archive_research.web.ingest.graph_policy import (GraphPolicy, STAFF, ANALYSIS, PUBLIC,
                                                       master, field_binding, staff_rules)
from archive_research.web.ingest.graph_sources import Sources
from archive_research.web.ingest.import_graph import _digest
from archive_research.web.ingest.postgres_projection import refresh
from archive_research.web.research import evidence_search as es, question_search as qs
from archive_research.web.search import archive_search
from benchmarks import baseline_checks
from tests import test_g1_search as examples
from tests.test_g1_import import digest

FIRST, SECOND, QUERY = examples.FIRST, examples.SECOND, examples.QUERY
MIXED='trial-mixed'


def grant(u,key,rev,purpose,fields,**kw):
    return dict(unit=u,key=key,folder=UNITS[u].folder,purpose=purpose,decision='allowed',
                fields=fields,revision=rev,rule_id=digest('synthetic '+purpose),
                reviewer='Synthetic fixture',evidence_sha256=digest('synthetic evidence'),**kw)


class PolicyTests(unittest.TestCase):
    add=examples.SearchTests.add
    reader=examples.SearchTests.reader
    apply=examples.SearchTests.apply
    resolve=examples.SearchTests.resolve

    def setUp(self):
        examples.SearchTests.setUp(self)
        tmp=tempfile.TemporaryDirectory(dir=Path.cwd()/'scratch')
        self.addCleanup(tmp.cleanup)
        self.store=ReviewStore(Path(tmp.name))
        self.cur=self.conn.cursor()
        self.addCleanup(self.cur.close)
        self.policy=GraphPolicy(staff_ledger={('scope','one'):dict(rule_id=digest('only staff'))},masters={},grants={},reviews={},copies=dict(families=[],excluded=[]),
                                mixed={},held=set())
        self.graph=self.policy(es.Corpus(self.store))

    def native(self,*keys):
        self.apply(*sorted({k[0] for k in self.data}),enabled=getattr(self,'committed',False))
        docs=archive_search.documents([k[2] for k in keys])
        fields=list(Sources(self.store)._fields(list(docs.values()),es.Corpus(self.store),lambda _:False))
        self.assertEqual(len(fields),len(keys))
        for f in fields:
            u,key=f['unit'],f['key']
            self.policy.masters[u,key]=master(f)
            for use in (STAFF,ANALYSIS):
                self.policy.grants[u,key,use]=grant(u,key,f['revision'],use,[f['field']],binding=field_binding(f))
        self.graph.rebind(self.cur,keys)

    def verify(self,src,dst):
        edges=[e for e in self.graph.neighbours(self.cur,src,review=True) if e['target']==list(dst)]
        self.assertEqual(len(edges),1)
        token=edges[0]['token']
        self.policy.reviews[token]=dict(pair=token,reviewer='Independent synthetic review',decision='same')
        return token

    def pair(self):
        self.a=self.add('archiv-wf',QUERY+' am '+FIRST,'a')
        self.b=self.add('brigadebuecher',QUERY+' im '+FIRST,'b')
        self.native(self.a,self.b)

    def edges(self,src):
        return self.graph.neighbours(self.cur,src)

    def test_exact_purpose_master_review_and_rebind(self):
        self.pair()
        self.assertFalse(self.edges(self.a))
        token=self.verify(self.a,self.b)
        self.assertEqual(self.edges(self.b)[0]['token'],token)
        pin=self.policy.snapshot()
        for decision in ('unclear','different',None):
            self.policy.reviews[token]['decision']=decision
            self.assertFalse(self.edges(self.a))
            self.assertNotEqual(pin,self.policy.snapshot())
        self.policy.reviews[token]['decision']='same'
        u,kind,key=self.b
        for purpose in (STAFF,ANALYSIS):
            old=self.policy.grants.pop((u,key,purpose))
            self.assertFalse(self.edges(self.a))
            for invalid in [dict(fields=['title','inventory']),dict(rule_id=digest('only staff')),dict(binding='0'*64),dict(decision='unknown'),
                            dict(decision='denied'),dict(purpose=PUBLIC),dict(revision='1'*64),
                            dict(reviewer=''),dict(evidence_sha256=None),dict(folder='other')]:
                self.policy.grants[u,key,purpose]=dict(old,**invalid)
                self.assertFalse(self.edges(self.a))
            self.policy.grants[u,key,purpose]=old
        self.assertEqual(pin,self.policy.snapshot())
        old=self.policy.masters[u,key]
        self.policy.masters[u,key]=dict(old,sha256='b'*64)
        self.assertFalse(self.edges(self.a))
        self.assertFalse(self.edges(self.b))
        self.graph.rebind(self.cur,[self.b])
        self.policy.masters[u,key]=old
        self.assertFalse(self.edges(self.a))
        self.graph.rebind(self.cur,[self.b])
        self.assertEqual(len(self.edges(self.a)),1)
        self.policy.held.add(key)
        self.assertFalse(self.edges(self.a))

    def test_copy_audit_is_transitive_only_for_confirmed_families(self):
        self.pair()
        self.verify(self.a,self.b)
        a,b=self.a[2],self.b[2]
        def make(groups,conflicts):
            return GraphPolicy(staff_ledger={},masters=self.policy.masters,grants=self.policy.grants,reviews=self.policy.reviews,
                copies=dict(families=groups,excluded=conflicts),mixed={},held=set())
        for groups,conflicts in [([[a,'mid'],['mid',b]],[]),([],[[a,b]])]:
            p=make(groups,conflicts)
            self.assertFalse(p(es.Corpus(self.store)).neighbours(self.cur,self.a))
        p=make([],[[a,'mid'],['mid',b]])
        self.assertFalse(p.copied(dict(key=a),dict(key=b)))
        self.assertTrue(p.copied(dict(key=a),dict(key='mid')))
        with self.assertRaises(ValueError):
            make([],None)

    def test_shared_search_obeys_current_decisions(self):
        a=self.add('archiv-wf',(QUERY+' ')*7+FIRST+' im Labor','a')
        b=self.add('brigadebuecher',QUERY+' im '+FIRST+' und '+SECOND+' gemeinsam','b')
        c=self.add('aeb',QUERY+' im '+SECOND+' in Betrieb','c')
        for n in range(18):
            self.add(('archiv-wf','aeb','brigadebuecher')[n%3],(QUERY+' ')*3+'Notiz '+str(n),'other'+str(n))
        self.native(a,b,c)
        def search(factory):
            with override_settings(ARCHIVE_GRAPH=factory):
                return baseline_checks.measured_question(examples.topic(),es.Corpus(self.store),examples.NAMES,[])
        g0=search(None)
        self.assertEqual(g0,search(self.policy))
        ab=self.verify(a,b)
        self.verify(b,c)
        result=search(self.policy)
        self.assertEqual(result['direct'],g0['direct'])
        self.assertEqual([x['hop'] for x in result['additional']],[1,2])
        self.policy.reviews[ab]['decision']='different'
        self.assertEqual(search(self.policy),g0)
        self.policy.reviews[ab]['decision']='same'
        self.policy.grants[b[0],b[2],ANALYSIS]['decision']='denied'
        self.assertEqual(search(self.policy),g0)

    def test_mixed_staff_citations_and_export_scope(self):
        a=self.add('archiv-wf',QUERY+' am '+FIRST,'a')
        self.native(a)
        rows={}
        for medium in ('document','photo','audio','video'):
            path='private/'+medium
            src=Source(MIXED,medium,'trial','work',path,100,0,digest(path))
            loc=dict(root='work',path=path,sha256=src.sha256,representation='trial')
            selector=dict(page=3) if medium=='document' else {} if medium=='photo' else dict(stream=0,start_ms=10,end_ms=230)
            meta=dict(title='Titel '+medium,inventory='test '+medium)
            item=dict(id=medium,media=medium,source=loc,metadata=meta,
                      evidence=[dict(source=loc,text=FIRST+' '+medium,**selector)])
            row,=iter_mixed_rows(MIXED,[item],sources={medium:(src,medium,dict(pages=5,audio_stream=0,duration_ms=400))})
            rows[medium]=row
            self.policy.mixed[MIXED,row.key]=row
            self.policy.masters[MIXED,row.key]=dict(loc)
            for purpose in (STAFF,ANALYSIS,PUBLIC):
                if purpose==ANALYSIS and medium not in ('document','photo') or purpose==PUBLIC and medium!='photo':
                    continue
                fields={STAFF:['title','inventory','evidence'],ANALYSIS:['evidence'],PUBLIC:['title','file']}[purpose]
                self.policy.grants[MIXED,row.key,purpose]=grant(MIXED,row.key,row.payload['source_revision'],purpose,fields,**meta)
        def put():
            staff={(u,k):g for (u,k,p),g in self.policy.grants.items() if u==MIXED and p==STAFF}
            return refresh([MIXED],Path('/fixture'),Path('/fixture'),reader=lambda *a,**kw:list(rows.values()),
                           staff_grants=staff,graph=self.graph)
        put()
        self.assertEqual(put()['changes'],dict(added=0,deleted=0,updated=0))
        for medium,row in rows.items():
            raw=archive_search.lookup(row.key)
            self.assertIsNotNone(raw)
            self.assertIsNone(es.Corpus(self.store).resolve(raw))
            self.assertNotIn('private/',str(raw['payload']))
            self.assertEqual(raw['payload']['citations'],[{k:v for k,v in row.payload['evidence'][0].items() if k!='source'}])
            self.assertEqual(self.policy.public_metadata(row),dict(title='Titel photo') if medium=='photo' else {})
            ident=(MIXED,row.kind,row.key)
            if medium in ('document','photo'):
                token=self.verify(a,ident)
                self.assertEqual(self.edges(ident)[0]['token'],token)
            else:
                self.assertFalse(self.graph.neighbours(self.cur,ident,review=True))
        self.assertEqual(len(self.edges(a)),2)
        doc=rows['document']
        self.policy.grants[MIXED,doc.key,ANALYSIS]['decision']='denied'
        self.assertEqual(len(self.edges(a)),1)
        self.assertFalse(self.edges((MIXED,doc.kind,doc.key)))
        picture=rows['photo']
        self.policy.grants[MIXED,picture.key,PUBLIC]['decision']='denied'
        self.assertFalse(self.policy.public_metadata(picture))
        self.policy.grants[MIXED,picture.key,STAFF]['decision']='denied'
        self.assertFalse(self.edges(a))
        put()
        self.assertIsNone(archive_search.lookup(picture.key))

    def test_large_group_with_no_review_and_throttled_lookup(self):
        a=self.add('archiv-wf',QUERY+' am '+FIRST,'a')
        peers=[self.add('brigadebuecher',QUERY+' beim '+FIRST+' Nummer '+str(i),'p%04d'%i) for i in range(512)]
        start=time.monotonic()
        self.native(a,*peers)
        loaded=time.monotonic()
        self.assertFalse(self.graph.neighbours(self.cur,a,review=True))
        elapsed=time.monotonic()-loaded
        self.assertFalse(self.edges(a))
        print('POLICY SCALE carriers',len(peers)+1,'load_ms',round((loaded-start)*1000,1),
              'held_lookup_ms',round(elapsed*1000,1),flush=True)

    def test_exact_parent_and_copy_hold_withdraw_without_import(self):
        from archive_research.workbench_inputs import ProjectionRow,_key
        u='wf-sender'
        source=dict(root='holdings',path='units/'+UNITS[u].folder+'/masters/i.pdf',sha256=digest('page'),page=3)
        page=_key(u,'page','pg')
        passage=_key(u,'passage','native','pg')
        identity=(u,'passage',passage)
        def rows(unit,**kw):
            yield ProjectionRow(unit,'catalogue.objects',_key(u,'catalogue.objects','issue'),{})
            p=dict(source=source,page_key='pg',object_key='issue',coordinate_space='pdf')
            yield ProjectionRow(unit,'page',page,p)
            yield ProjectionRow(unit,'passage',passage,dict(p,method='native-pdf-text',
                                result=dict(root='research',path='unit/result.json',sha256=digest('output'))),
                                'Bericht über das '+FIRST)
        refresh([u],Path('/fixture'),Path('/fixture'),reader=rows,alias=self.alias)
        a=self.add('archiv-wf',QUERY+' am '+FIRST,'a')
        self.native(a,identity)
        self.verify(a,identity)
        self.assertEqual(len(self.edges(a)),1)
        self.policy.held.add(page)
        self.assertFalse(self.edges(a))
        self.policy.held.clear()
        p=GraphPolicy(staff_ledger={},masters=self.policy.masters,grants=self.policy.grants,
                      reviews=self.policy.reviews,mixed={},held={'other-page'},
                      copies=dict(families=[[page,'other-page']],excluded=[]))
        self.assertFalse(p(es.Corpus(self.store)).neighbours(self.cur,a))

    def test_correction_absent_from_original_and_withdrawal(self):
        from unittest.mock import patch
        a=self.add('archiv-wf',QUERY+' am '+FIRST,'a')
        b=self.add('brigadebuecher',QUERY+' im Werrk','b')
        state=dict(current=dict(text=QUERY+' im '+FIRST,revision=digest('reading')))
        with patch.object(self.store,'has_page_reading',side_effect=lambda u,s:u==b[0]), \
             patch.object(es.page_readings,'comparison',return_value=dict(evidence={})), \
             patch.object(self.store,'page_reading',return_value=state):
            self.native(a,b)
            self.verify(a,b)
            self.assertEqual(len(self.edges(a)),1)
            state['stale']=True
            self.assertFalse(self.edges(a))
            state['stale']=False
            state['current']['revision']=digest('other reading')
            self.assertFalse(self.edges(a))
            state.clear()
            self.assertFalse(self.edges(a))

    def test_isolated_14_and_13_plus_one_graph_and_projection(self):
        from benchmarks.graph_comparison import UNITS14, BRIGADE, projection_digests
        a=self.add('archiv-wf',QUERY+' am '+FIRST,'a')
        b=self.add(BRIGADE,QUERY+' im '+FIRST,'b')
        for u in UNITS14:
            self.add(u,'Unrelated '+u,'extra')
        # Bind decisions in a rolled-back source rehearsal. Both independent
        # branches start with no records from that rehearsal and no graph.
        with transaction.atomic(using=self.alias):
            self.native(a,b)
            self.verify(a,b)
            transaction.set_rollback(True,using=self.alias)
        def signature():
            return projection_digests(self.conn,enabled=True),self.edges(a),self.edges(b),self.policy.snapshot()
        def fresh():
            self.cur.execute("SELECT to_regclass('workbench.graph_fact')")
            self.assertIsNone(self.cur.fetchone()[0])
        with transaction.atomic(using=self.alias):
            fresh()
            self.assertTrue(self.apply(*UNITS14)['graph']['initial'])
            full=signature()
            self.assertEqual(len(full[1]),1)
            transaction.set_rollback(True,using=self.alias)
        fresh()
        self.assertTrue(self.apply(*(u for u in UNITS14 if u!=BRIGADE))['graph']['initial'])
        before=signature()
        self.assertFalse(before[1] or before[2])
        with self.assertRaisesRegex(RuntimeError,'interrupt'),transaction.atomic(using=self.alias):
            self.apply(BRIGADE)
            self.assertEqual(full,signature())
            raise RuntimeError('interrupt')
        self.assertEqual(before,signature())
        g=self.apply(BRIGADE)['graph']
        self.assertFalse(g['initial'])
        self.assertEqual(g['checked'],2)
        self.assertEqual(full,signature())
        again=self.apply(BRIGADE)
        self.assertEqual(again['changes'],dict(added=0,deleted=0,updated=0))
        self.assertEqual(again['graph'],dict(initial=False,checked=0,removed=0,written=0))
        self.assertEqual(full,signature())
        self.cur.execute("UPDATE workbench.record SET content_sha256=%s WHERE record_key=%s",
                         [digest('changed'),next(k[2] for k in self.data if k[0]=='aeb')])
        drift=signature()
        self.assertNotEqual(drift[0]['projection'],full[0]['projection'])
        self.assertEqual(drift[0]['graph'],full[0]['graph'])
        print('14 and 13+1 synthetic digests, directed links, interruption, repeat and non-hit drift passed',flush=True)


class StaffTests(unittest.TestCase):
    # This suite runs last. It commits only to the disposable test cluster
    # because the staff request opens its own read-only transaction.
    committed=True
    add=PolicyTests.add
    apply=PolicyTests.apply
    reader=PolicyTests.reader
    resolve=PolicyTests.resolve
    setUp=PolicyTests.setUp
    native=PolicyTests.native
    verify=PolicyTests.verify

    def render_and_replay(self,factory):
        from unittest.mock import patch
        from benchmarks.graph_comparison import capture_staff
        self.conn.close()
        url=examples.reverse('archive_research')
        handler=examples.PrivateResponseMiddleware(examples.resolve(url).func)
        with override_settings(ARCHIVE_GRAPH=factory), \
             patch.object(examples.archive_view.caption_review,'configured_store',return_value=self.store), \
             patch.object(examples.archive_view.wf_directory,'snapshot',return_value=({},examples.NAMES)), \
             patch.object(examples.archive_view,'render',wraps=examples.archive_view.render) as rendered:
            params=dict(q=QUERY,scope='full',question_id='Q19')
            req=examples.RequestFactory().get(url,params,HTTP_HOST='localhost')
            req.user=examples.User(username='sandbox',is_staff=True)
            start=time.monotonic()
            response=handler(req)
            try:
                self.assertEqual(rendered.call_count,1)
                capture=capture_staff(response,rendered.call_args.args[2])
                self.assertNotIn(b'private/document.pdf',response.content)
                self.assertEqual('Über eine geprüfte Verknüpfung gefunden' in response.content.decode(),
                                 any(x['scope']=='approved_link' for x in capture['result']['additional']))
            finally:
                response.close()
            elapsed=time.monotonic()-start
            self.conn.close()
            with transaction.atomic(using=self.alias),self.conn.cursor() as cur:
                cur.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
                cur.execute(qs.FULL_TIMEOUT_SQL)
                start=time.monotonic()
                result=baseline_checks.measured_question(examples.topic(),es.Corpus(self.store),examples.NAMES,[])
                self.assertEqual(capture['result'],result)
                if result['additional']:
                    print('BOUND STAFF REPLAY',len(result['direct']),len(result['additional']),
                          round(elapsed*1000,1),round((time.monotonic()-start)*1000,1),flush=True)
                return result

    def test_z_staff_and_independent_replay(self):
        # Both endpoints compete in canonical retrieval. Change only synthetic
        # term frequency to place one direct and the other below the first ten.
        for reverse,word in ((False,QUERY),(True,QUERY),(False,'Besuch')):
            with self.subTest(reverse=reverse,word=word):
                self.data={}
                self.policy.grants.clear()
                self.policy.masters.clear()
                self.policy.reviews.clear()
                self.policy.mixed.clear()
                a=self.add('archiv-wf',(QUERY+' ')*(1 if reverse else 8)+'am '+FIRST,'a')
                c=self.add('aeb',(QUERY+' ')*(8 if reverse else 1)+'im '+SECOND,'c')
                # Canonical ranking interleaves collections. Fill one full
                # round so the weaker endpoint stays outside the direct ten.
                from archive_research.unit_config import CORE
                pool=sorted(set(UNITS)-set(CORE)-{MIXED})
                for i,unit in enumerate(pool):
                    self.add(unit,(QUERY+' ')*4+'Notiz '+str(i),'note'+str(i))
                with transaction.atomic(using=self.alias),self.conn.cursor() as cur:
                    self.cur=cur
                    self.native(a,c)
                path='private/document.pdf'
                src=Source(MIXED,'item','trial','work',path,100,0,digest(path))
                loc=dict(root='work',path=path,sha256=src.sha256,representation='trial')
                meta=dict(title='Titel',inventory='test')
                # 'Besuch' leaves only the approved link to reach this record.
                text=(word+' ')*9+'im '+FIRST+' und '+SECOND
                item=dict(id='item',media='document',source=loc,metadata=meta,
                          evidence=[dict(source=loc,text=text,page=3)])
                row,=iter_mixed_rows(MIXED,[item],sources={'item':(src,'document',dict(pages=5))})
                self.policy.mixed[MIXED,row.key]=row
                self.policy.masters[MIXED,row.key]=dict(loc)
                for purpose,fields in [(STAFF,['title','inventory','evidence']),(ANALYSIS,['evidence'])]:
                    self.policy.grants[MIXED,row.key,purpose]=grant(MIXED,row.key,row.payload['source_revision'],
                                                                     purpose,fields,**meta)
                refresh([MIXED],Path('/fixture'),Path('/fixture'),reader=lambda *a,**kw:[row],
                        staff_grants={(MIXED,row.key):self.policy.grants[MIXED,row.key,STAFF]},graph=self.graph)
                def run(factory):
                    return self.render_and_replay(factory)
                base=run(None)
                self.assertEqual(base,run(self.policy))
                with self.conn.cursor() as cur:
                    self.cur=cur
                    self.verify(a,(MIXED,row.kind,row.key))
                    self.verify(c,(MIXED,row.kind,row.key))
                result=run(self.policy)
                expected=[c[2],row.key,a[2]] if reverse else [a[2],row.key,c[2]]
                self.assertEqual(result['direct'],base['direct'])
                self.assertEqual(result['trace'][:len(base['trace'])],base['trace'])
                self.assertEqual([[p['key'] for p in h['path']] for h in result['additional']],[expected[:2],expected],
                                 [x['key'] for x in result['direct']])
                for lead in result['additional']:
                    self.assertEqual(lead['path'][1]['citation'],dict(page=3))
                self.assertEqual(result['additional'][0]['scope'],'question' if word==QUERY else 'approved_link')
                self.assertNotIn(path,json.dumps(result))
                self.assertEqual(run(None),base)
                for purpose in (ANALYSIS,STAFF):
                    g=self.policy.grants[MIXED,row.key,purpose]
                    g['decision']='denied'
                    self.assertEqual(run(self.policy),base)
                    g['decision']='allowed'
