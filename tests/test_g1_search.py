"""Private installed G1 tests. Only synthetic records and externally supplied fixture decisions."""
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

# Unconfigured discovery must not import Django models or bind a database.
if not os.environ.get('ARCHIVE_WORKBENCH_TEST_DATABASE'):
    raise unittest.SkipTest('Requires the isolated PostgreSQL workbench fixture')

from django.contrib.auth.models import User
from django.db import connections, transaction
from django.test import RequestFactory, override_settings
from django.urls import resolve, reverse
from archive_research.web.history.workbench_reviews import ReviewStore
from archive_research.web.ingest.import_graph import ImportGraph
from archive_research.web.research import evidence_search as es, question_search as qs
from archive_research.web.research.graph_search import GraphSearch
from archive_research.web.search import archive_search
from archive_research.web.ui import archive_view
from archive_research.web.ui.views import PrivateResponseMiddleware
from benchmarks import baseline_checks as checks
from tests import test_g1_import as fixtures

FIRST='Werk für Fernsehelektronik'
SECOND='Kabelwerk Oberspree'
QUERY='Prüfstand'
NAMES={'test':[]}


def topic(query=QUERY):
    return dict(id='Q19',kind='newspaper',query=query,seeds=[])


class SearchTests(unittest.TestCase):
    add=fixtures.ImportGraphTests.add
    reader=fixtures.ImportGraphTests.reader
    apply=fixtures.ImportGraphTests.apply
    resolve=fixtures.ImportGraphTests.resolve

    def setUp(self):
        self.alias='workbench'
        target=os.environ['ARCHIVE_WORKBENCH_TEST_DATABASE']
        self.assertRegex(target,r'^archive_workbench_test_[a-z0-9_]+$')
        self.conn=connections[self.alias]
        self.conn.close()
        settings=self.conn.settings_dict
        old=settings['NAME']
        self.assertEqual(old,'archive_workbench_test_unbound')
        settings['NAME']=target
        def cleanup():
            self.conn.close()
            settings['NAME']=old
        self.addCleanup(cleanup)
        with self.conn.cursor() as cur:
            cur.execute("SELECT current_database(),inet_server_addr()")
            self.assertEqual(cur.fetchone(),(target,None))
        if self._testMethodName!='test_z_staff_and_independent_replay':
            block=transaction.atomic(using=self.alias)
            block.__enter__()
            def end():
                transaction.set_rollback(True,using=self.alias)
                block.__exit__(None,None,None)
            self.addCleanup(end)
        self.data={}
        self.seen=[]
        self.denied=set()
        self.copies=set()
        self.allowed=set()
        self.graph=ImportGraph(resolve=self.resolve,
            copied=lambda a,b:frozenset([a['key'],b['key']]) in self.copies,
            reviewed=lambda t:'verified' if t in self.allowed else 'pending')

    def index(self):
        self.apply(*sorted({k[0] for k in self.data}))

    def pair(self,a,b):
        with self.conn.cursor() as cur:
            pairs=[e for e in self.graph.neighbours(cur,a,review=True) if e['target']==list(b)]
        self.assertEqual(len(pairs),1)
        self.allowed.add(pairs[0]['token'])
        return pairs[0]['token']

    def fixture(self):
        self.a=self.add('archiv-wf',('Prüfstand '*7)+FIRST+' im Labor','a')
        self.b=self.add('brigadebuecher',QUERY+' im '+FIRST+' und '+SECOND+' gemeinsam','b')
        self.c=self.add('aeb',QUERY+' im '+SECOND+' in Betrieb','c')
        for n in range(18):
            self.add(('archiv-wf','aeb','brigadebuecher')[n%3],('Prüfstand '*3)+'Notiz '+str(n),'other'+str(n))
        self.index()
        self.ab=self.pair(self.a,self.b)
        self.bc=self.pair(self.b,self.c)

    def research(self,enabled=True,**kw):
        with override_settings(ARCHIVE_GRAPH=(lambda corpus:self.graph) if enabled else None):
            return qs.research(topic(),es.Corpus(None),NAMES,**kw)

    def test_graph_paths_revoke_every_hop_and_preserve_g0(self):
        self.fixture()
        base=self.research(False)
        self.assertEqual(len(base['direct']),10)
        self.assertFalse(base['additional'])
        self.assertIn(self.a[2],[e['key'] for e in base['direct'][:3]])
        live=self.research()
        self.assertEqual(base['direct'],live['direct'])
        self.assertEqual(base['trace'],live['trace'][:len(base['trace'])])
        self.assertEqual([x['path'][-1]['key'] for x in live['additional']],[self.b[2],self.c[2]])
        self.assertEqual([x['hop'] for x in live['additional']],[1,2])
        self.assertEqual(live,self.research(replay=live))
        for step in live['additional']:
            self.assertEqual(len(set(x['key'] for x in step['path'])),len(step['path']))
            self.assertEqual(step['question'],QUERY)
        self.assertLessEqual(live['budget']['lookups'],15)
        self.denied.add(self.b[2])
        self.assertEqual(base,self.research())
        self.denied.clear()
        self.copies.add(frozenset([self.a[2],self.c[2]]))
        self.assertEqual(len(self.research()['additional']),1)
        self.copies.clear()
        self.allowed.remove(self.bc)
        self.assertEqual(len(self.research()['additional']),1)
        self.allowed.clear()
        self.assertEqual(base,self.research())
        with override_settings(ARCHIVE_GRAPH=lambda _:self.fail('quick retry cannot open graph')):
            self.assertEqual(self.research(False,hops=0),qs.research(topic(),es.Corpus(None),NAMES,hops=0))

    def test_verified_does_not_override_time_role_or_source(self):
        from archive_research.web.ingest.graph_population import screen
        first=dict(key='one',type='Abteilung',match='labor',reason='candidate',
                   context=['unit=x'],year=1971,role='Leitung')
        second=dict(first,key='two')
        self.assertEqual(screen(first,second,group_size=72),'group_size')
        for change,reason in [({},'candidate'),({'year':1982},'date_gap'),({'year':None},'undated'),
                              ({'role':'Mitglied'},'role_change'),({'key':'one'},'copy_or_same_source'),
                              ({'context':['unit=y']},'department_change')]:
            self.assertEqual(screen(first,dict(second,**change),group_size=72,verified=True),reason)

    def test_unsupported_labels_do_not_consume_lookup_slots_in_either_order(self):
        labels=['Oberspreewerk','Kombinat Robotron','Kabelwerk Oberspree','Berliner Glühlampenwerk',
                'Freie Deutsche Jugend','Kabelwerk Oberschöneweide','Kombinat Mikroelektronik']
        parent=self.add('archiv-wf',' '.join(labels[:4]+[QUERY]*4+labels[4:]),'parent')
        peers=[self.add('brigadebuecher',('Notiz ' if n<6 else QUERY+' am ')+label,'peer'+str(n))
               for n,label in enumerate(labels)]
        for n in range(12):
            self.add('brigadebuecher',(QUERY+' ')*3+'Kurznotiz '+str(n),'note'+str(n))
        self.index()
        for peer in peers:
            self.pair(parent,peer)
        base=self.research(False)
        self.assertFalse(base['additional'])
        live=self.research()
        # The peer repeating the question comes first. Approved links to the
        # others only fill the remaining result slots, in source order.
        self.assertEqual([x['path'][-1]['key'] for x in live['additional']],[p[2] for p in (peers[-1],*peers[:2])])
        self.assertEqual([x['scope'] for x in live['additional']],['question','approved_link','approved_link'])
        self.assertEqual(live['budget']['lookups'],base['budget']['lookups']+3)
        original=self.graph.pairs
        with patch.object(self.graph,'pairs',lambda *a,**kw: reversed(list(original(*a,**kw)))):
            self.assertEqual(live,self.research())

    def test_revoke_first_edge_while_accepting_second(self):
        self.fixture()
        original=GraphSearch.check
        def withdraw(provider,parent,row):
            if row['key']==self.c[2]:
                self.allowed.discard(self.ab)
            return original(provider,parent,row)
        with patch.object(GraphSearch,'check',withdraw):
            self.assertEqual([x['hop'] for x in self.research()['additional']],[1])
        self.assertNotIn(self.ab,self.allowed)
        self.assertFalse(self.research()['additional'])

    def test_code_and_shared_lead_in_both_parent_orders(self):
        code='SRS 461'
        a=self.add('archiv-wf',(code+' ')*7+FIRST+' im Labor','a')
        alt=self.add('archiv-wf',(code+' ')*6+FIRST+' in der Halle','alt')
        b=self.add('brigadebuecher',code+' im '+FIRST+' und '+SECOND,'b')
        c=self.add('aeb',code+' im '+SECOND+' im Betrieb','c')
        for n in range(18):
            self.add(('archiv-wf','aeb','brigadebuecher')[n%3],(code+' ')*3+'Notiz '+str(n),'other'+str(n))
        self.index()
        with self.conn.cursor() as cur:
            for src,dst,label in [(a,b,FIRST),(b,c,SECOND)]:
                token,=[e['token'] for e,l,r in self.graph.pairs(cur,src,review=True)
                        if l['label']==label and r['key']==dst[2]]
                self.allowed.add(token)
        def run(order,enabled):
            corpus=es.Corpus(None)
            search=corpus.question_candidates
            def ordered(q,**kw):
                hits=search(q,**kw)
                if q==code:
                    self.assertTrue(set(order).issubset({r['key'] for r in hits}))
                    return sorted(hits,key=lambda r:order.index(r['key']) if r['key'] in order else 2)
                return hits
            corpus.question_candidates=ordered
            with override_settings(ARCHIVE_GRAPH=(lambda _:self.graph) if enabled else None):
                return qs.research(topic(code),corpus,NAMES)
        for order in [[a[2],alt[2]],[alt[2],a[2]]]:
            base=run(order,False)
            self.assertFalse(base['additional'])
            live=run(order,True)
            self.assertEqual(live['direct'],base['direct'])
            self.assertEqual([[p['key'] for p in entry['path']] for entry in live['additional']],
                             [[a[2],b[2]],[a[2],b[2],c[2]]])
            self.denied.add(a[2])
            self.assertEqual(base,run(order,True))
            self.denied.clear()

    def test_cutoff_covers_40_41_many_after_exclusions(self):
        a=self.add('archiv-wf',QUERY+' am '+FIRST,'start')
        peers=[self.add('brigadebuecher',QUERY+' beim '+FIRST+' Notiz '+str(i),'n%03d'%i) for i in range(85)]
        self.index()
        # Explicit fixture authority for the stress group only.
        self.graph.reviewed=lambda _:'verified'
        corpus=es.Corpus(None)
        parent=archive_search.lookup(a[2])
        evidence=qs._evidence(parent,corpus.identity(parent),*next(qs.scopes(parent['text'],[],[QUERY])))
        dismissed={peers[1][2]}
        def run(count):
            self.denied={v[2] for v in peers[count+3:]} | {peers[0][2]}
            self.copies={frozenset([a[2],peers[2][2]])}
            provider=GraphSearch(self.graph,corpus,topic(),NAMES,lambda r:r['key'] in dismissed,None)
            provider.remember(parent,evidence)
            parents=[dict(binding=p,path=[evidence],anchor=QUERY,context={QUERY}) for p in provider(evidence)]
            self.assertEqual(len(parents),count)
            found=provider.bound(list(reversed(parents)),1,40)
            self.assertEqual(provider.truncated,max(0,count-40))
            self.assertEqual([x['binding']['target']['key'] for x in found],[p[2] for p in peers[3:43]])
        run(40)
        with self.assertLogs('archive_research.web.research.graph_search',level='INFO') as captured:
            run(41)
            run(82)
        self.assertIn('truncated 1',captured.output[0])
        self.assertIn('truncated 42',captured.output[1])

    def test_filtered_seed_and_dismissed_copy_families(self):
        self.fixture()
        corpus=es.Corpus(None,dismissed={'seed':{'dismissed':1}})
        provider=GraphSearch(self.graph,corpus,dict(topic(),seeds=['seed']),NAMES,lambda _:False,None)
        row=archive_search.lookup(self.b[2])
        self.assertTrue(provider.eligible(row))
        for key in ('seed','dismissed'):
            self.copies={frozenset([key,row['key']])}
            self.assertFalse(provider.eligible(row))
        self.copies.clear()
        self.assertFalse(provider.check(dict(path=[dict(key='directory',directory={})]),row))

    def test_revoke_after_lead_before_acceptance(self):
        self.fixture()
        original=GraphSearch.check
        def revoke(provider,parent,row):
            self.allowed.discard(self.ab)
            return original(provider,parent,row)
        with patch.object(GraphSearch,'check',revoke):
            self.assertFalse(self.research()['additional'])
        self.assertNotIn(self.ab,self.allowed)

    def test_z_staff_and_independent_replay(self):
        self.fixture()
        handler=PrivateResponseMiddleware(resolve(reverse('archive_research')).func)
        with tempfile.TemporaryDirectory(dir=Path.cwd()/'scratch') as sd:
            root=Path(sd)
            def run(enabled):
                self.conn.close()
                with override_settings(ARCHIVE_GRAPH=(lambda corpus:self.graph) if enabled else None), \
                     patch.object(archive_view.caption_review,'configured_store',side_effect=lambda:ReviewStore(root)), \
                     patch.object(archive_view.wf_directory,'snapshot',return_value=({},NAMES)), \
                     patch.object(archive_view,'render',wraps=archive_view.render) as rendered:
                    params=dict(q=QUERY,scope='full',question_id='Q19')
                    req=RequestFactory().get(reverse('archive_research'),params,HTTP_HOST='localhost')
                    req.user=User(username='sandbox',is_staff=True)
                    start=time.monotonic()
                    response=handler(req)
                    staff=time.monotonic()-start
                    try:
                        self.assertEqual(response.status_code,200)
                        self.assertEqual(response['Cache-Control'],'no-store')
                        ctx=rendered.call_args.args[2]
                        actual=ctx['full_result']
                        self.assertEqual(len(ctx['direct']),len(actual['direct']))
                        self.assertEqual(len(ctx['further']),len(actual['additional']))
                        self.assertIn('Recherche abgeschlossen',response.content.decode())
                        for card,step in zip(ctx['further'],actual['additional'],strict=True):
                            self.assertEqual(card['evidence'],step['path'][-1])
                            self.assertIn(step['path'][-1]['text'],response.content.decode())
                    finally:
                        response.close()
                    self.conn.close()
                    with transaction.atomic(using=self.alias),self.conn.cursor() as cur:
                        cur.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
                        cur.execute(qs.FULL_TIMEOUT_SQL)
                        timing=[]
                        start=time.monotonic()
                        expected=checks.measured_question(topic(),es.Corpus(ReviewStore(root)),NAMES,timing)
                        replay=time.monotonic()-start
                    self.assertEqual(actual,expected)
                    print('STAFF REPLAY',enabled,'direct',len(actual['direct']),'additional',len(actual['additional']),
                          'staff_ms',round(staff*1000,1),'replay_ms',round(replay*1000,1),'trace',checks._digest(actual),flush=True)
                    return actual
            base=run(False)
            graph=run(True)
            self.assertEqual(graph['direct'],base['direct'])
            self.assertEqual([r['hop'] for r in graph['additional']],[1,2])
            self.allowed.clear()
            self.assertEqual(run(True),base)
