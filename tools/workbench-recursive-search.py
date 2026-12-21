"""Offline search experiment, launched via workbench-search-expansion.py.

Local immutable panel, independent documents and scoring, no live search writes.
The worker sees short text only. Logs and model results remain on this workstation.
"""
import collections
import hashlib
import json
import math
import os
from pathlib import Path
import re
import runpy
import subprocess
import time
import zipfile

from archive_research.web import search_shortlist as policy, description_leads as dl
from archive_research.web import case_preparation as cp

P = runpy.run_path(str(Path(__file__).with_name('workbench-encoder-pilot.py')))
B = P['PREVIOUS']
PROBE = B['PROBE']
ROOT = P['ROOT']
RUN = os.environ.get('RECURSION_RUN', '20261221')
if not re.fullmatch(r'[0-9A-Za-z_-]{1,48}', RUN):
    raise ValueError('Unsafe run name')
def path(name):
    return ROOT / ('search-recursive-'+RUN+'-'+name)

def sha(b):
    return hashlib.sha256(b).hexdigest()

def dump(data):
    return json.dumps(data,ensure_ascii=False,allow_nan=False,separators=(',',':'))

def save(name,data):
    with path(name).open('x') as out:
        out.write(dump(data))

def read(name):
    return json.loads(path(name).read_text())

def checked(name):
    f=ROOT/('search-'+name+'-20261221-evidence.zip')
    with zipfile.ZipFile(f) as z:
        manifest=json.loads(z.read('manifest.json'))
        for k,v in manifest['sha256'].items():
            if sha(z.read(k))!=v:
                raise ValueError('Manifest mismatch: '+k)
    return f,manifest

def load():
    source,m=checked('expansion')
    other,a=checked('astra')
    assert a['source']==sha(source.read_bytes())
    # No Astra outputs or rewritten queries are used.
    with zipfile.ZipFile(source) as z:
        def get(name):
            return json.loads(z.read(name+'.json'))
        panel=get('panel')
        candidates=get('candidates')
        e5=get('e5')['scores']
        versions=get('environment')['versions']
        old=iter(get('lupe')['scores'])
        gold=get('audit')['rows']
    assert [versions[k] for k in ('ner','lupe','e5','sbb')]==B['VERSIONS']+P['REVISIONS'][:2]
    docs=panel['docs']
    qs=panel['questions']
    assert len(docs)==9978 and len(qs)==98
    assert len({d['text'] for d in docs})==len(docs)
    assert max(len(d['text']) for d in docs)<=640
    cache={}
    varying=set()
    distinct={}
    keys=[]
    for q,r,v in zip(qs,candidates,e5,strict=True):
        query=q['query']
        k=distinct.setdefault(query,dict(query=query,fused=[h['idx'] for h in r['fusion']],dense=v,
                                       n=len(distinct)))
        keys.append(k['n'])
        for idx in r['pool']:
            score=next(old)
            if cache.setdefault((k['n'],idx),score)!=score:
                varying.add((k['n'],idx))
    assert next(old,None) is None and len(distinct)==95 and len(varying)==7
    assert len({n for n,i in varying})==1
    items=list(distinct.values())
    start=time.monotonic()
    bm=policy.BM25(docs)
    for x in items:
        x['bm']=[i for i,_ in bm.search(x['query'])]
        x['pool']=policy.shortlist(docs,x['fused'],x['bm'])
        assert len({docs[i]['leaf'] for i in x['pool']})==10
    seconds=time.monotonic()-start
    # Gate coverage separately from candidate construction.
    def check(field):
        hit=[q['target'] in {docs[i]['leaf'] for i in items[n][field][:10]}
             for q,n in zip(qs,keys,strict=True)]
        return [sum(hit[:30]),sum(hit[30:38]),sum(hit[38:])]
    assert check('fused')==[14,6,51] and check('pool')==[17,6,53]
    pairs={(x['n'],i) for x in items for i in x['pool']}
    assert len(pairs)==950 and len(pairs-cache.keys())==117
    print('Both manifests verified. Coverage before and after',check('fused'),check('pool'),
          'missing Lupe pairs',len(pairs-cache.keys()),flush=True)
    metadata=dict(zip_hashes=[sha(f.read_bytes()) for f in (source,other)],versions=versions,
                  snapshot=panel['snapshot']['fingerprint'],bm_seconds=seconds,
                  conflicts=sorted(varying),cached=833,missing=117)
    return docs,items,cache,bm,(qs,keys,gold),metadata

# Use the pilot's exact ONNX tokenization, masking and pooling and its SBB decoder.
# GLiNEREL uses the existing technical probe labels with three extra entity types.
LABELS=PROBE['LABELS']+['person','organization','location']
RELATIONS=PROBE['RELATIONS']
ORIG=P['WORKER']
WORKER=ORIG.split('a=receive()',1)[0]+r'''
a=receive()
docs=a['docs']
queries=a['queries']
del a
ner=None
vectors=None
''' + 'import torch\n' + ORIG.split('import torch\n',1)[1].split('a=receive()',1)[0].replace(
    'tok(group,padding=True,','tok(group,padding=True,truncation=True,max_length=512,') + r'''
from glinerel_fast import GLiNERel
scorer,tok=load('lupe')
for line in sys.stdin:
    msg=json.loads(line)
    op=msg['op']
    t=time.monotonic()
    clipped=0
    values=[]
    if op=='rank':
        for group in batches(msg['ids']):
            enc=tok.encode_batch([(queries[n],docs[i]) for n,i in group])
            clipped+=sum(bool(x.overflowing) for x in enc)
            inp={k:np.asarray([getattr(e,v) for e in enc],dtype=np.int64)
                for k,v in [('input_ids','ids'),('attention_mask','attention_mask')]}
            values.extend(scorer.run(['logits'],inp)[0].reshape(-1).tolist())
    elif op=='ner':
        if ner is None:
            ner=GLiNERel.from_pretrained('ner',device='cpu')
        values=[ner.extract(docs[i],entities=msg['labels'],relations=msg['relations']) for i in msg['ids']]
    elif op=='sbb':
        values=berlin([docs[i] for i in msg['ids']])
    elif op=='embed':
        vectors,clipped=encode(['passage: '+s for s in docs],'e5')
        assert vectors.shape==(len(docs),384)
        values=[True]
    elif op=='dense':
        assert vectors is not None
        vec,clipped=encode(['query: '+docs[j][s:e] for j,s,e in msg['ids']],'e5')
        values=(vec@vectors.T).tolist()
    else:
        raise ValueError('Unsupported request')
    send(dict(values=values,seconds=time.monotonic()-t,peak=rss(),clipped=clipped))
'''

class Models:
    def __init__(self,docs,items,cache,online):
        self.docs=docs
        self.items=items
        self.values={'rank':dict(cache),'ner':{},'sbb':{},'dense':{}}
        self.online=online
        self.proc=None
        self.timings=[]
        self.loaded=False
        if path('models.jsonl').exists():
            with path('models.jsonl').open() as f:
                for line in f:
                    obj=json.loads(line)
                    self.remember(obj)

    def remember(self,r):
        self.timings.append({k:v for k,v in r.items() if k!='values'})
        if r['op']=='embed':
            return
        table=self.values[r['op']]
        for key,val in zip(r['ids'],r['values'],strict=True):
            if isinstance(key,list):
                key=tuple(key)
            assert key not in table
            table[key]=val

    def send(self,data):
        print(dump(data),file=self.proc.stdin,flush=True)

    def open(self):
        if self.proc is not None:
            return
        if not self.online:
            raise RuntimeError('Missing offline scores')
        self.proc=subprocess.Popen(P['remote_command'](WORKER),stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                                   text=True,encoding='utf-8')
        hello=B['read_reply'](self.proc)
        assert [hello['versions'][k] for k in ('ner','lupe','e5','sbb')]==B['VERSIONS']+P['REVISIONS'][:2]
        if not path('environment.json').exists():
            save('environment.json',hello)
        assert hello==read('environment.json')
        assert len(self.docs)<=10000 and len(self.items)<=100
        self.send(dict(docs=[d['text'] for d in self.docs],queries=[x['query'] for x in self.items]))

    def close(self):
        if self.proc is not None:
            self.proc.stdin.close()
            if self.proc.wait(timeout=45):
                raise RuntimeError('Inference worker exited with an error')

    def request(self,op,ids,stage):
        self.open()
        msg=dict(op=op,ids=ids)
        if op=='ner':
            msg.update(labels=LABELS,relations=RELATIONS)
        start=time.monotonic()
        self.send(msg)
        reply=json.loads(self.proc.stdout.readline())
        wall=time.monotonic()-start
        assert len(reply['values'])==len(ids)
        if op=='rank':
            assert all(map(math.isfinite,reply['values']))
        record=dict(op=op,stage=stage,ids=ids,wall=wall,**reply)
        with path('models.jsonl').open('a') as f:
            print(dump(record),file=f)
        self.remember(record)
        print(stage,op,len(ids),round(wall,2),flush=True)

    def need(self,op,ids,stage):
        missing=list(dict.fromkeys(i for i in ids if i not in self.values[op]))
        if missing and not self.online:
            raise RuntimeError(f'{stage} missing {len(missing)} local {op} results')
        if op=='dense' and missing and not self.loaded:
            self.request('embed',[0],stage)
            self.loaded=True
        step={'rank':96,'ner':16,'sbb':400,'dense':16}[op]
        for j in range(0,len(missing),step):
            self.request(op,missing[j:j+step],stage)

def ranked(docs,models,x,ids):
    scores=models.values['rank']
    ordered=sorted(ids,key=lambda i:-scores[x['n'],i])[:10]
    assert len({docs[i]['leaf'] for i in ordered})==len(ordered)==10
    view=policy.previews(docs,ordered,x['dense'])
    assert len(view)==len(set(view))==3
    return dict(order=ordered,preview=view,scores=[scores[x['n'],i] for i in ordered])

def baseline(docs,items,models):
    models.need('rank',[(x['n'],i) for x in items for i in x['pool']],'baseline')
    results=[ranked(docs,models,x,x['pool']) for x in items]
    if path('baseline.json').exists():
        assert read('baseline.json')==results
    else:
        save('baseline.json',results)
    return results

def begin(online):
    docs,items,cache,bm,gold,meta=load()
    models=Models(docs,items,cache,online)
    if not path('input.json').exists():
        save('input.json',meta)
    assert read('input.json')['zip_hashes']==meta['zip_hashes']
    try:
        base=baseline(docs,items,models)
        ids=[i for r in base for i in r['preview']]
        models.need('ner',ids,'preview')
        models.need('sbb',ids,'preview')
    finally:
        models.close()



# A shared role or surname alone cannot create a link. These lexical constraints
# are proposal filters. A person still has to verify the quoted chain.
STOP=set("""eine einen einem einer eines einer dieser dieser diese dieses denen unter beim nach
über zwischen durch sowie ohne ihres seiner ihre seine seiner auch einem sich wird aus dem
von der und des das zur zum den die mit gegen oder neben dort jetzt haben wurde über neue neuen
einen einem einer einer seine ihnen bild foto blick frau herr kollege kollegin kollegen betrieb
werk junge jungen arbeiter mitarbeiter dieses zwei drei erste ersten""".split())
BRIDGE=re.compile(
    r'(?:\s*(?:[,:(/\-–]|„|“|”|»|«|")?\s*'
    r'(?:(?:Teil von|hergestellt von|Mitglied (?:der|des)|arbeitet (?:in|bei)|gehört zu|'
    r'(?:Leiter(?:in)?|Brigadier|Vorsitzende[rn]?) (?:der|des)|'
    r'aus|an|mit|bei|von|vom|für|in|im|zum|zur|des|der|Typ|Hersteller|Besteller|Abteilung|Brigade)'
    r'(?:\s+(?:dem|der|den|die|das|des))?[\s:„“»«"]+)?)',re.I)
END=re.compile(r'[.!?](?=\s|$)')
ABBR=re.compile(r'\b(?:Dr|Prof|Nr|Abt|Gen|Koll|bzw|Fa|ca|[A-Z])\.$')
WORD=re.compile(r'[^\W_]+')
def compact(s):
    return ''.join(policy.tokens(s))

def spent(values):
    # Compare contiguous token sequences after removing whitespace and hyphenation.
    # This rejects both 'Alt-Stralau' vs 'Alt- Stralau' and 'LU 18340' vs 'LU18340'.
    result=set()
    for value in values:
        words=WORD.findall(value.casefold())
        for i in range(len(words)):
            for j in range(i+1,len(words)+1):
                result.add(''.join(words[i:j]))
    return result

def sentences(text):
    start=0
    for m in END.finditer(text):
        if m[0]=='.' and ABBR.search(text[:m.end()]):
            continue
        yield start,m.end()
        start=m.end()
    if start<len(text):
        yield start,len(text)

def anchor_pattern(q,hop):
    terms=([q] if hop==2 else [w for w in WORD.findall(q) if len(w)>=4
           and w.casefold() not in STOP and not w.isdigit()])
    if not terms:
        return None
    return re.compile(r'(?<!\w)(?:'+'|'.join(re.escape(s) for s in sorted(set(terms),key=lambda s:(-len(s),s)))+r')(?!\w)',re.I)

def entities(text,record,sbb,sources):
    if 'ner' in sources:
        for item in record['entities']:
            if item['label'] in LABELS and PROBE['bound'](text,item) and item['score']>=0.5:
                yield 'ner',item
    if 'sbb' in sources:
        for item in sbb:
            if item['label'] in ('PER','LOC','ORG') and PROBE['bound'](text,item):
                yield 'sbb',item
    if 'rule' in sources:
        for match in dl.CODE.finditer(text):
            if cp._eligible_code(match):
                yield 'rule',dict(label='equipment type code',start=match.start(),end=match.end(),text=match[0])
        for item in dl.detailed_candidates(text,{}):
            if (item['role'] in ('Besteller','Fotograf','Abteilung','Motiv vor Kennung','Tätigkeit',
                                 'Berichtstitel','Person','Brigade') and item.get('asserted',True)
                    and not item.get('uncertain') and item['phrase']):
                for m in re.finditer(re.escape(item['phrase']),text):
                    yield 'rule',dict(label=item['role'],start=m.start(),end=m.end(),text=m[0])

def relationship(text,record,anchor,item):
    for rel in record['relations']:
        if rel['label'] not in RELATIONS or rel.get('score',0)<0.5:
            continue
        if not all(PROBE['bound'](text,rel[k]) for k in ('head','tail')):
            continue
        for direction,end in [('head','tail'),('tail','head')]:
            t=rel[end]
            source=rel[direction]
            if ((t['start'],t['end'])==(item['start'],item['end']) and
                source['start']<=anchor.start()<anchor.end()<=source['end'] and
                (source['end']<=t['start'] or source['start']>=t['end'])):
                return dict(**rel,anchor_endpoint=direction)
    return None

def choose(docs,models,query,anchor,hop,frontier,previous,ranking,sources):
    pattern=anchor_pattern(anchor,hop)
    if not pattern:
        return None
    used=spent(previous+[query])
    original=' '+' '.join(policy.tokens(query))+' '
    options=[]
    pages=[docs[j]['leaf'] for j in ranking]
    for pos,i in enumerate(frontier):
        text=docs[i]['text']
        page=docs[i]['leaf']
        rank=pages.index(page)+1
        record=models.values['ner'][i]
        candidates=list(entities(text,record,models.values['sbb'].get(i,[]),sources))
        for lo,hi in sentences(text):
            quote=text[lo:hi]
            if B['uncertain'](quote):
                continue
            for match in pattern.finditer(text,lo,hi):
                for provider,item in candidates:
                    s,e=item['start'],item['end']
                    if s<lo or e>hi or (s<match.end() and e>match.start()):
                        continue
                    term=item['text']
                    if (not cp._usable(term,set()) or len(term)>80 or len(compact(term))<3 or
                        not any(c.isalpha() for c in term) or compact(term) in used|STOP or
                        ' '+' '.join(policy.tokens(term))+' ' in original or
                        not term[0].isalnum() or not term[-1].isalnum() or
                        (s and text[s-1].isalnum()) or (e<len(text) and text[e].isalnum())):
                        continue
                    rel=relationship(text,record,match,item) if provider=='ner' else None
                    if rel and any(rel[k]['start']<lo or rel[k]['end']>hi for k in ('head','tail')):
                        rel=None
                    gap=text[e:match.start()] if e<=match.start() else text[match.end():s]
                    if not rel and (len(gap)>45 or not BRIDGE.fullmatch(gap)):
                        continue
                    lead=dict(provider=provider,role=item['label'],term=term,anchor=match[0],
                              anchor_span=list(match.span()),span=[s,e],relation=rel,bridge=gap,
                              excerpt=i,parent=page,page_rank=rank,quote=quote,quote_span=[lo,hi])
                    options.append(((not bool(rel),rank,pos,len(gap),s,-len(term),provider),lead))
    return min(options,key=lambda pair:pair[0])[1] if options else None


def new_ids(docs,ids,visited,limit=3):
    chosen={}
    for i in ids:
        leaf=docs[i]['leaf']
        if leaf not in visited:
            chosen.setdefault(leaf,i)
        if len(chosen)==limit:
            break
    return list(chosen.values()) if limit else []

def more_passages(docs,x,r):
    # At most one extra query-bearing excerpt per top-three page.
    selected=list(r['preview'])
    anchor=anchor_pattern(x['query'],1)
    if anchor:
        leaves=[docs[j]['leaf'] for j in r['order'][:3]]
        by_leaf=collections.defaultdict(list)
        for i,d in enumerate(docs):
            if d['leaf'] in leaves and i not in selected and anchor.search(d['text']):
                by_leaf[d['leaf']].append(i)
        for leaf in leaves:
            if by_leaf[leaf]:
                selected.append(max(by_leaf[leaf],key=x['dense'].__getitem__))
    return selected

def hybrid_ids(docs,lexical,dense):
    dense_ids=new_ids(docs,sorted(range(len(dense)),key=lambda i:-dense[i]),set(),100)
    scores=collections.Counter()
    first={}
    for stream in (lexical,dense_ids):
        for rank,i in enumerate(stream,1):
            leaf=docs[i]['leaf']
            first.setdefault(leaf,i)
            scores[leaf]+=1/(60+rank)
    return [first[k] for k,_ in scores.most_common()]

def run_arm(name,docs,items,base,models,bm,sources=(),wide=False,hybrid=False,limits=None):
    control=not sources
    results=[dict(steps=[],visited=[docs[i]['leaf'] for i in r['order']]) for r in base]
    frontier=[more_passages(docs,x,r) if wide else r['preview'] for x,r in zip(items,base,strict=True)]
    for hop in (1,2):
        stage=f'{name}.{hop}'
        active=[n for n,res in enumerate(results) if not res.get('stop')]
        if not control:
            required=list(dict.fromkeys(i for n in active for i in frontier[n]))
            if 'ner' in sources:
                models.need('ner',required,stage)
            if 'sbb' in sources:
                models.need('sbb',required,stage)
        todo={}
        for n in active:
            x=items[n]
            res=results[n]
            before=base[n] if hop==1 else res['steps'][-1]['ranking']
            step=dict(hop=hop,added=[],ranking=before,examined=[] if control else frontier[n])
            start=time.monotonic()
            if control:
                limit=3 if limits is None else limits[n][hop-1]
                extra=new_ids(docs,x['fused'],res['visited'],limit)
                step.update(added=extra,limit=limit)
            else:
                previous=[s['lead']['term'] for s in res['steps']]
                anchor=previous[-1] if previous else x['query']
                lead=choose(docs,models,x['query'],anchor,hop,frontier[n],previous,before['order'],sources)
                if lead:
                    step['lead']=lead
                    step['bm']=[i for i,_ in bm.search(lead['term'])]
                    if hybrid:
                        step['dense_key']=(lead['excerpt'],*lead['span'])
                else:
                    res['stop']='no supported unused lead'
            step['local_seconds']=time.monotonic()-start
            res['steps'].append(step)
            if 'stop' not in res:
                todo[n]=step
        if hybrid:
            models.need('dense',[s['dense_key'] for s in todo.values()],stage)
        if not control:
            for n,step in todo.items():
                start=time.monotonic()
                ids=step['bm']
                if hybrid:
                    ids=hybrid_ids(docs,ids,models.values['dense'][step['dense_key']])
                step['added']=new_ids(docs,ids,results[n]['visited'])
                step['local_seconds']+=time.monotonic()-start
        models.need('rank',[(n,i) for n,s in todo.items() for i in s['added']],stage)
        for n,step in todo.items():
            res=results[n]
            fresh=step['added']
            if not fresh:
                res['stop']='no new page' if not control else 'no additional candidates'
                continue
            start=time.monotonic()
            res['visited'].extend(docs[i]['leaf'] for i in fresh)
            updated=ranked(docs,models,items[n],step['ranking']['order']+fresh)
            step['ranking']=updated
            step['new_scores']=[models.values['rank'][n,i] for i in fresh]
            frontier[n]=[i for i in updated['order'] if i in fresh]
            if not control and not frontier[n]:
                res['stop']='no new page survived'
            elif hop==2:
                res['stop']='hop limit'
            step['local_seconds']+=time.monotonic()-start
        print(stage,sum(bool(s['added']) if control else True for s in todo.values()),'searches',sum(len(r['added']) for r in todo.values()),'candidates',flush=True)
    for res in results:
        assert len(res['visited'])==len(set(res['visited']))<=16
        assert 'stop' in res
    f=name+'-checked.json'
    if path(f).exists():
        old=read(f)
        def stable(data):
            return json.loads(dump([{**r,'steps':[{k:v for k,v in s.items() if k!='local_seconds'}
                                for s in r['steps']]} for r in data]))
        assert stable(old)==stable(results)
        return old
    save(f,results)
    return results

def run_all(online,include_dense=True):
    docs,items,cache,bm,gold,meta=load()
    assert read('input.json')['zip_hashes']==meta['zip_hashes']
    models=Models(docs,items,cache,online)
    try:
        base=baseline(docs,items,models)
        args=docs,items,base,models,bm
        main=run_arm('glinerel',*args,sources=('ner',))
        limits=[([len(s['added']) for s in r['steps']]+[0,0])[:2] for r in main]
        run_arm('matched',*args,limits=limits)
        run_arm('control',*args)
        run_arm('combined',*args,sources=('ner','sbb','rule'))
        run_arm('wider',*args,sources=('ner','sbb','rule'),wide=True)
        if include_dense:
            run_arm('hybrid',*args,sources=('ner','sbb','rule'),hybrid=True)
    finally:
        models.close()


ARMS=('glinerel','matched','control','combined','wider','hybrid')
def positions(docs,q,ref,ranking):
    page=next((k for k,i in enumerate(ranking['order'],1) if docs[i]['leaf']==q['target']),None)
    passage=next((k for k,i in enumerate(ranking['preview'],1) if str(i) in ref.get('matching',{})),None)
    if passage:
        assert page is not None and page<=3
    return dict(page=page,passage=passage)

def audit_trace(docs,x,base,res):
    previous=base
    phrases=[x['query']]
    visited=[docs[i]['leaf'] for i in base['order']]
    assert 1<=len(res['steps'])<=2
    for hop,s in enumerate(res['steps'],1):
        assert s['hop']==hop and len(s['added'])<=3
        lead=s.get('lead')
        if lead:
            i=lead['excerpt']
            assert i in s['examined']
            text=docs[i]['text']
            assert docs[i]['leaf']==lead['parent']==docs[previous['order'][lead['page_rank']-1]]['leaf']
            for name,key in [('term','span'),('anchor','anchor_span'),('quote','quote_span')]:
                left,right=lead[key]
                assert text[left:right]==lead[name]
                assert lead['quote_span'][0]<=left<right<=lead['quote_span'][1]
            assert compact(lead['term']) not in spent(phrases)
            assert not B['uncertain'](lead['quote'])
            if hop==2:
                assert lead['anchor'].casefold()==phrases[-1].casefold()
                assert i in res['steps'][0]['added'] and i in previous['order']
            phrases.append(lead['term'])
        for i in s['added']:
            assert docs[i]['leaf'] not in visited
            visited.append(docs[i]['leaf'])
        supplied=previous['order']+s['added']
        scores=dict(zip(supplied,previous['scores']+s.get('new_scores',[]),strict=True))
        order=sorted(supplied,key=lambda j:-scores[j])[:10]
        previous=s['ranking']
        assert order==previous['order']
        assert previous['preview']==policy.previews(docs,order,x['dense'])
    assert visited==res['visited']

def metrics(trace):
    def stats(subset,stage):
        output={}
        for field,k in [('page',1),('page',3),('page',10),('passage',3)]:
            if field=='passage' and subset[0]['cohort']!='fresh':
                continue
            def winners(method):
                return {r['inventory'] for r in subset if (r['scores'][method][field] or 999)<=k}
            old=winners('base')
            new=winners(stage)
            output[field+str(k)]=dict(count=len(new),gained=sorted(new-old),lost=sorted(old-new),
                                      tied=len(subset)-len(old^new))
        return output
    frequency=collections.Counter(r['query'] for r in trace)
    groups={'pilot':trace[:30],'extra':trace[30:38],'photos':trace[:38],
            'fresh':trace[38:],'photos_no_repeats':[r for r in trace[:38] if frequency[r['query']]==1]}
    return {stage:{k:stats(group,stage) for k,group in groups.items()} for stage in trace[0]['scores']}

def model_costs(models,cache,records):
    """Prorate observed batches over individual inputs, counting shared work once.

    This estimates compute for the standalone GLiNEREL arm. It is not latency.
    """
    lookup={}
    for t in models.timings:
        for i in t['ids']:
            key=tuple(i) if isinstance(i,list) else i
            lookup[t['op'],key]=t['seconds']/len(t['ids'])
    users=collections.defaultdict(set)
    costs=[]
    for n,r in enumerate(records):
        costs.append(dict(lookup_and_selection=sum(s['local_seconds'] for s in r['steps']),
                          extraction=0.0,ranking=0.0))
        for step in r['steps']:
            for i in step['examined']:
                users[i].add(n)
            for i in step['added']:
                if (n,i) not in cache:
                    costs[n]['ranking']+=lookup['rank',(n,i)]
    for i,ns in users.items():
        for n in ns:
            costs[n]['extraction']+=lookup['ner',i]/len(ns)
    return costs


def summarize(verify=False):
    docs,items,cache,bm,(qs,keys,gold),meta=load()
    models=Models(docs,items,cache,False)
    base=baseline(docs,items,models)
    arms={arm:read(arm+'-checked.json') for arm in ARMS}
    summary={}
    for arm,records in arms.items():
        for x,r,res in zip(items,base,records,strict=True):
            audit_trace(docs,x,r,res)
        rounds=[]
        for hop in range(2):
            steps=[r['steps'][hop] for r in records if len(r['steps'])>hop]
            rounds.append(dict(searches=sum('lead' in step or bool(step['added']) for step in steps),
                with_candidates=sum(bool(s['added']) for s in steps),
                pages=sum(len(s['added']) for s in steps),
                kept=sum(len(set(s['added'])&set(s['ranking']['order'])) for s in steps),
                entered_top3=sum(len(set(s['added'])&set(s['ranking']['order'][:3])) for s in steps),
                links=sum(bool(s.get('lead',{}).get('relation')) for s in steps),
                providers=collections.Counter(s['lead']['provider'] for s in steps if 'lead' in s)))
        summary[arm]=dict(rounds=rounds,stops=collections.Counter(r['stop'] for r in records),
                          local_seconds=sum(s['local_seconds'] for r in records for s in r['steps']),
                          changed_first_three=sum(r['steps'][-1]['ranking']['order'][:3]!=b['order'][:3]
                                                  for r,b in zip(records,base)))
    for m,c in zip(arms['glinerel'],arms['matched'],strict=True):
        amounts=lambda r: ([len(s['added']) for s in r['steps']]+[0,0])[:2]
        assert amounts(m)==amounts(c)
    costs=model_costs(models,cache,arms['glinerel'])
    summary['glinerel']['estimated_incremental_seconds']={
        key:sum(row[key] for row in costs) for key in costs[0]}
    trace=[]
    for q,n,ref in zip(qs,keys,gold,strict=True):
        assert q['inventory']==ref['id']
        r=base[n]
        scores={'base':positions(docs,q,ref,r)}
        paths={}
        for arm,records in arms.items():
            res=records[n]
            paths[arm]=res
            for hop in (1,2):
                stage=arm+str(hop)
                state=res['steps'][min(hop,len(res['steps']))-1]['ranking']
                scores[stage]=positions(docs,q,ref,state)
        trace.append(dict(inventory=q['inventory'],cohort=q['cohort'],query=q['query'],shared_query=n,
            target=q['target'],pool=items[n]['pool'],baseline=r,arms=paths,scores=scores,
            glinerel_amortized_seconds=costs[n],errors=[]))
    total=collections.defaultdict(lambda:dict(calls=0,inputs=0,inference=0,wall=0,clipped=0))
    for t in models.timings:
        key=t['stage']+'-'+t['op']
        st=total[key]
        st['calls']+=1
        st['inputs']+=len(t['ids'])
        st['inference']+=t['seconds']
        st['wall']+=t['wall']
        st['clipped']+=t['clipped']
    results=dict(metrics=metrics(trace),summary=summary,actual_batches=total,distinct_queries=len(items),
                 cases=len(trace),errors=[],peak_kib=max(t['peak'] for t in models.timings))
    lines=''.join(dump(row)+'\n' for row in trace)
    if verify:
        assert json.loads(dump(results))==read('results.json')
        assert lines==path('trace.jsonl').read_text()
        print('Replay reproduced 98 cases, all shortlist rankings, preview slots, scores and paths')
    else:
        save('results.json',results)
        with path('trace.jsonl').open('x') as out:
            out.write(lines)
    for k,v in results['metrics'].items():
        print(k,'photos@3',v['photos']['page3']['count'],'passages@3',v['fresh']['passage3']['count'])

def selftest():
    from types import SimpleNamespace
    assert compact('Alt- Stralau') in spent(['Lehrling in Alt-Stralau'])
    assert compact('LU18340') in spent(['Fabrikat LU 18340'])
    assert compact('Röhrenwerk') not in spent(['Röhren und Werk'])
    assert new_ids([{'leaf':s} for s in 'abbcd'],[0,1,2,3,4],['a'],2)==[1,3]
    assert new_ids([{'leaf':'p'}],[0],[],0)==[]
    examples=[
        ('Müller arbeitet in Berlin.',True),
        ('Müller arbeitet in Berlin?',False),
        ('Müller arbeitet. In Berlin.',False),
        ('Müller vermutlich in Berlin.',False),
    ]
    for text,expected in examples:
        start=text.index('Berlin')
        span=dict(start=start,end=start+6,text='Berlin',label='location',score=.9)
        relation=dict(head=dict(start=0,end=6,text='Müller'),tail=span,label='works in',score=.9)
        record=dict(entities=[span],relations=[relation])
        fake=SimpleNamespace(values={'ner':{0:record},'sbb':{}})
        docs=[dict(leaf='a',text=text)]
        args=docs,fake,'Müller','Müller',1,[0],[],[0],('ner',)
        result=choose(*args)
        assert bool(result)==expected
        if expected:
            assert result['relation']['anchor_endpoint']=='head'
        assert choose(docs,fake,'Müller','Müller',1,[0],['Berlin'],[0],('ner',)) is None
        span['start']+=1
        assert choose(*args) is None
    print('Synthetic span, uncertainty, sentence, direction and cycle checks passed')


if __name__=='__main__':
    task=os.environ['PILOT_TASK']
    selftest()
    if task.startswith('recursive_v2'):
        runpy.run_path(str(Path(__file__).with_name('workbench-discovery.py')),run_name='__main__')
    elif task=='recursive':
        begin(True)
    elif task=='recursive_more':
        run_all(True)
    elif task=='recursive_score':
        summarize()
    elif task=='recursive_verify':
        run_all(False)
        summarize(True)
    else:
        raise ValueError('Unknown recursive benchmark task')
