"""Normal import and G1 use one disposable database and one transaction."""
import os
import unittest
from pathlib import Path
from unittest.mock import patch
from hashlib import sha256

# Unconfigured discovery must not import Django models or bind a database.
if not os.environ.get('ARCHIVE_WORKBENCH_TEST_DATABASE'):
    raise unittest.SkipTest('Requires the isolated PostgreSQL workbench fixture')

from django.db import connections,transaction
from archive_research.workbench_inputs import InputOfflineError,ProjectionRow,_key
from archive_research.web.ingest.postgres_projection import refresh
from archive_research.web.ingest.import_graph import ImportGraph
from archive_research.unit_config import UNIT_FOLDERS

def digest(s):
    return sha256(s.encode()).hexdigest()

def ident(u,id='one',kind='extract.ocr'):
    return (u,kind,_key(u,kind,id))


class ImportGraphTests(unittest.TestCase):
    def setUp(self):
        self.alias='workbench_test'
        target=os.environ['ARCHIVE_WORKBENCH_TEST_DATABASE']
        self.assertRegex(target,r'^archive_workbench_test_[a-z0-9_]+$')
        live=connections['workbench']
        self.assertNotEqual(target,live.settings_dict['NAME'])
        connections.databases[self.alias]={**live.settings_dict,'NAME':target}
        db=connections[self.alias]
        self.addCleanup(db.close)
        outer=transaction.atomic(using=self.alias)
        outer.__enter__()
        def close():
            transaction.set_rollback(True,using=self.alias)
            outer.__exit__(None,None,None)
        self.addCleanup(close)
        self.cur=db.cursor()
        self.addCleanup(self.cur.close)
        self.data={}
        self.seen=[]
        self.denied=set()
        self.confirmed=set()
        self.copies=set()
        self.graph=ImportGraph(resolve=self.resolve,copied=lambda a,b: frozenset([a['key'],b['key']]) in self.copies,
                               reviewed=lambda token:'verified' if token in self.confirmed else 'pending')
        self.a=self.add('archiv-wf','Werk für Fernsehelektronik am ersten Standort')
        self.b=self.add('brigadebuecher','Besuch beim Werk für Fernsehelektronik im Mai')
        self.c=self.add('aeb','Kein gemeinsamer Verweis')

    def add(self,u,text,id='one',**kw):
        ident1=ident(u,id)
        path='units/'+UNIT_FOLDERS[u]+'/masters/'+id+'.pdf'
        source=dict(root='holdings',path=path,sha256=digest(path),page=3)
        self.data[ident1]=ProjectionRow(*ident1,dict(source=source,**kw),text)
        return ident1

    def reader(self,unit,**kwargs):
        for kind in ('extract.inventory','extract.artifact'):
            yield ProjectionRow(unit,kind,_key(unit,kind,'anchor'),{})
        yield from [v for k,v in self.data.items() if k[0]==unit]

    def resolve(self,r):
        self.seen.append(r['key'])
        if r['key'] in self.denied:
            return
        src=r['payload']['source']
        yield dict(unit=r['unit'],kind=r['kind'],key=r['key'],revision=r['revision_hash'],field='search_text',
                   path=src['path'],source_sha=src['sha256'],origin=src['sha256'],page=src['page'],
                   text=r['text'],year=1971,purpose='automated_analysis',decision='allowed',
                   rule_id=digest('synthetic grant'),eligible=True,located=True,current=True)

    def apply(self,*units,enabled=True,reader=None):
        return refresh(units,Path('/fixture'),Path('/fixture'),reader=reader or self.reader,
                       alias=self.alias,extracts=True,graph=self.graph if enabled else None)

    def links(self,key,review=False):
        return self.graph.neighbours(self.cur,key,review=review)

    def facts(self):
        self.cur.execute('SELECT * FROM workbench.graph_fact ORDER BY 1,2,3,4,5,6')
        return self.cur.fetchall()

    def before(self):
        self.cur.execute('SELECT record_key,content_sha256,ctid::text FROM workbench.record ORDER BY 1')
        return self.cur.fetchall(),self.facts()

    def test_reverse_enrichment_independent_full_and_incremental(self):
        with transaction.atomic(using=self.alias):
            full=self.apply(self.a[0],self.b[0],self.c[0])
            self.assertTrue(full['graph']['initial'])
            expected=self.facts()
            full_pairs=self.links(self.a,True)
            self.assertEqual(len(full_pairs),1)
            transaction.set_rollback(True,using=self.alias)
        self.cur.execute("SELECT to_regclass('workbench.graph_fact')")
        self.assertIsNone(self.cur.fetchone()[0])
        self.apply(self.c[0],self.a[0])
        self.assertFalse(self.links(self.a,True))
        old=self.before()
        self.seen.clear()
        change=self.apply(self.b[0])['graph']
        self.assertFalse(change['initial'])
        self.assertEqual((change['checked'],change['written'],self.seen),(1,1,[self.b[2]]))
        self.assertEqual(self.facts(),expected)
        self.assertTrue(set(old[0])<=set(self.before()[0]))
        self.assertEqual(self.links(self.a,True),full_pairs)
        self.assertEqual(self.links(self.b,True)[0]['target'],list(self.a))
        self.assertFalse(self.links(self.a))
        self.confirmed.add(full_pairs[0]['token'])
        ab,=self.links(self.a)
        ba,=self.links(self.b)
        self.assertEqual(ab['target'],list(self.b))
        self.assertEqual(ab['source_citation'],ba['target_citation'])
        self.assertEqual(ab['source_revision'],ba['target_revision'])
        self.assertEqual(ab['token'],ba['token'])
        self.assertNotIn('masters',str(ab))
        self.assertNotIn('Fernsehelektronik',str(ab))
        self.seen.clear()
        snapshot=self.before()
        change=self.apply(self.b[0])
        self.assertEqual(change['graph'],dict(initial=False,checked=0,removed=0,written=0))
        self.assertEqual((self.seen,self.before()),([],snapshot))

    def test_revise_remove_revoke_and_fail_closed(self):
        self.apply(self.a[0],self.b[0])
        first,=self.links(self.a,True)
        self.confirmed.add(first['token'])
        for key in (self.a,self.b):
            self.denied.add(key[2])
            self.assertFalse(self.links(self.a,True) or self.links(self.b,True))
            self.denied.clear()
        self.copies.add(frozenset([self.a[2],self.b[2]]))
        self.assertFalse(self.links(self.b,True) or self.links(self.a,True))
        self.copies.clear()
        self.assertTrue(self.links(self.a))
        self.add(self.b[0],'Werk für Fernsehelektronik im Dezember')
        self.assertEqual(self.apply(self.b[0])['graph']['removed'],1)
        self.assertFalse(self.links(self.a) or self.links(self.b))
        self.assertNotEqual(first['token'],self.links(self.a,True)[0]['token'])
        self.add(self.b[0],'Werk für Fernsehelektronik im Dezember',metadata={'access_restriction':'closed'})
        self.apply(self.b[0])
        self.assertFalse(self.links(self.a,True) or self.links(self.b,True))
        self.add(self.b[0],'Werk für Fernsehelektronik im Dezember')
        self.apply(self.b[0])
        self.assertTrue(self.links(self.b,True))
        del self.data[self.b]
        self.add(self.b[0],'Andere Seite','two')
        self.assertEqual(self.apply(self.b[0])['changes']['deleted'],1)
        self.assertFalse(self.links(self.a,True) or self.links(self.b,True))

    def test_rollback_offline_and_disabled(self):
        self.apply(self.a[0],enabled=False)
        self.cur.execute("SELECT to_regclass('workbench.graph_fact')")
        self.assertIsNone(self.cur.fetchone()[0])
        self.apply(self.b[0])
        self.assertTrue(self.links(self.a,True))
        before=self.before()
        self.add(self.b[0],'Geänderte Seite')
        finish=self.graph.finish
        def fail(*args):
            finish(*args)
            self.assertFalse(self.links(self.a,True))
            raise RuntimeError('interrupted after graph update')
        with patch.object(self.graph,'finish',side_effect=fail), self.assertRaisesRegex(RuntimeError,'interrupted'):
            self.apply(self.b[0])
        self.assertEqual(self.before(),before)
        self.assertTrue(self.links(self.a,True))
        def disconnected(unit,**kw):
            yield from self.reader(unit)
            raise InputOfflineError('fixture offline')
        self.assertEqual(self.apply(self.b[0],reader=disconnected)[self.b[0]]['status'],'offline')
        self.assertEqual(self.before(),before)
        with self.assertRaisesRegex(ValueError,'current graph policy'):
            self.apply(self.b[0],enabled=False)
        self.assertEqual(self.before(),before)

    def test_untrusted_or_missing_policy(self):
        original=self.resolve
        for wrong in (dict(purpose='internal_research'),dict(revision='a'*64),dict(decision='unknown'),
                      dict(current=False),dict(held=True),dict(located=False),dict(rule_id=None)):
            self.graph.resolve=lambda r:[dict(v,**wrong) for v in original(r)]
            with transaction.atomic(using=self.alias):
                self.apply(self.a[0],self.b[0])
                self.assertEqual(self.facts(),[])
                transaction.set_rollback(True,using=self.alias)

    def test_analysis_grant_changes_without_record_refresh(self):
        self.apply(self.a[0],self.b[0])
        prior=self.before()
        pair,=self.links(self.a,True)
        self.confirmed.add(pair['token'])
        self.denied.add(self.b[2])
        self.assertFalse(self.links(self.a) or self.links(self.b))
        change=self.graph.rebind(self.cur,[self.b,self.b])
        self.assertEqual((change['checked'],change['removed'],change['written']),(1,1,0))
        self.assertEqual(len(self.facts()),1)
        self.denied.clear()
        change=self.graph.rebind(self.cur,[self.b])
        self.assertEqual(change['written'],1)
        self.assertEqual(self.before(),prior)
        self.assertEqual(self.links(self.a)[0]['token'],pair['token'])
        self.graph.copied=lambda a,b:None
        self.assertFalse(self.links(self.a,True))

    def test_mixed_field_requires_exact_staff_citation_and_live_analysis(self):
        from archive_research.workbench_inputs import iter_mixed_rows
        from archive_research.contracts import Source
        from archive_research.unit_config import UNITS
        u='trial-mixed'
        item='synthetic'
        path='private/document.pdf'
        src=Source(u,item,'trial','work',path,100,0,digest(path))
        binding=dict(root='work',path=path,sha256=src.sha256,representation='trial')
        title='Werk für Fernsehelektronik'
        data=dict(id=item,source=binding,media='document',metadata=dict(title=title,inventory='test'),
                  evidence=[dict(source=binding,text=title,page=7)])
        row,=iter_mixed_rows(u,[data],sources={item:(src,'document',dict(pages=8))})
        key=(u,row.kind,row.key)
        def grant(purpose,fields):
            return dict(unit=u,key=row.key,folder=UNITS[u].folder,purpose=purpose,decision='allowed',fields=fields,
                        title=title,inventory='test',revision=row.payload['source_revision'],rule_id=digest(purpose))
        staff=grant('internal_research',['inventory','title'])
        analysis=grant('automated_analysis',['evidence'])
        selector=dict(page=7)
        def resolve(r):
            if r['unit']!=u:
                yield from self.resolve(r)
                return
            yield dict(unit=u,kind=row.kind,key=row.key,revision=r['revision_hash'],origin=src.sha256,
                       path=path,source_sha=src.sha256,field='evidence',text=title,citation=selector,
                       eligible=True,current=True,located=True,purpose=analysis['purpose'],decision=analysis['decision'],
                       rule_id=analysis['rule_id'],mixed=(row,analysis,staff))
        self.graph.resolve=resolve
        def put():
            refresh([u],Path('/fixture'),Path('/fixture'),reader=lambda *a,**kw:[row],
                    alias=self.alias,staff_grants={(u,row.key):staff},graph=self.graph)
        self.apply(self.a[0])
        put()
        self.assertFalse(self.links(self.a,True))
        self.assertEqual(len(self.facts()),1)
        staff['fields'].append('evidence')
        put()
        pair,=self.links(self.a,True)
        self.confirmed.add(pair['token'])
        self.assertEqual(self.links(key)[0]['source_citation']['citation'],dict(page=7))
        self.assertEqual(self.links(self.a)[0]['target'],list(key))
        selector['path']=path
        self.assertFalse(self.links(self.a,True))
        del selector['path']
        selector['page']=8
        self.assertFalse(self.links(key,True))
        selector['page']=7
        analysis['decision']='denied'
        self.assertFalse(self.links(key) or self.links(self.a))
        self.graph.rebind(self.cur,[key])
        self.assertEqual(len(self.facts()),1)
        self.assertNotIn('private/',str(self.facts()))

    def test_page_restrictions_withdraw_and_restore_unchanged_passage(self):
        u='wf-sender'
        source=dict(root='holdings',path='units/'+UNIT_FOLDERS[u]+'/masters/i.pdf',sha256=digest('page'),page=3)
        page=_key(u,'page','pg')
        passage=_key(u,'passage','native','pg')
        def put(restricted):
            def rows(unit,**kw):
                yield ProjectionRow(unit,'catalogue.objects',_key(u,'catalogue.objects','issue'),{})
                p=dict(source=source,page_key='pg',object_key='issue')
                if restricted is not None:
                    yield ProjectionRow(unit,'page',page,dict(p,access_restriction='closed' if restricted else ''))
                yield ProjectionRow(unit,'passage',passage,dict(p,method='native-pdf-text'),
                                    'Bericht über das Werk für Fernsehelektronik')
            return refresh([u],Path('/fixture'),Path('/fixture'),reader=rows,alias=self.alias,graph=self.graph)
        self.apply(self.a[0])
        put(None)
        self.assertFalse(self.links(self.a,True))
        self.assertEqual(put(False)['changes']['added'],1)
        pair,=self.links(self.a,True)
        self.assertEqual(pair['target'][2],passage)
        self.assertEqual(put(True)['changes']['updated'],1)
        self.assertFalse(self.links(self.a,True))
        put(False)
        self.assertEqual(self.links(self.a,True),[pair])
        put(None)
        self.assertFalse(self.links(self.a,True))
