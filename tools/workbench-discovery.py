"""Independent discovery pass for the guarded, read-only workbench shell.

Run bash tools/workbench-discovery.sh verify for local replay or pass audit
and the path to an exported decision file for scoring. Keep all evidence
and search-fixtures-20261221.json in the private retained directory. The
fixture holds subjects, the blind prompt, the approved worker hostname,
four regression cases keyed by inventory and the historical bundle digest.
The SSH stages require a separate explicit target. Replay runs offline.
"""
import collections
import contextlib
import hashlib
import json
import math
import os
from pathlib import Path
import random
import re
import runpy
import subprocess
import time
import zipfile

from django.db import connections, transaction, DatabaseError
from archive_research.web import archive_search as ar, case_preparation as cp
from archive_research.web.search_shortlist import BM25,tokens

TOOLS=Path(__file__).resolve().parent
R=runpy.run_path(str(TOOLS/'workbench-recursive-search.py'))
P=R['P']
B=R['B']
ROOT=R['ROOT']
RUN=os.environ.get('DISCOVERY_RUN','20261221b')
# Keep the original metric reproducible only for its immutable historical run.
REVISED=RUN!='20261221'
assert re.fullmatch(r'[\w-]{1,48}',RUN)
PREFIX=ROOT/('search-discovery-'+RUN+'-')
dump=R['dump']
def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()

def path(name):
    return Path(str(PREFIX)+name)
def save(name,value):
    with path(name).open('x') as out:
        out.write(dump(value))
def read(name):
    return json.loads(path(name).read_text())
def lines(name):
    if not path(name).exists():
        return []
    with path(name).open() as f:
        return [json.loads(s) for s in f]
def append(name,obj):
    with path(name).open('a') as f:
        print(dump(obj),file=f)

@contextlib.contextmanager
def snapshot():
    with transaction.atomic(using='workbench'),connections['workbench'].cursor() as cur:
        snap=B['snapshot'](cur)
        if path('snapshot.json').exists():
            if snap['fingerprint']!=read('snapshot.json')['fingerprint']:
                raise RuntimeError('Imports or authored heads changed')
        else:
            save('snapshot.json',snap)
        cur.execute("SET LOCAL statement_timeout = '10s'")
        store=cp.caption_review.configured_store()
        assert store and store.backend
        yield cur,store
        transaction.set_rollback(True,using='workbench')

def questions():
    f,_=R['checked']('expansion')
    with zipfile.ZipFile(f) as z:
        qs=json.loads(z.read('panel.json'))['questions']
    topics={}
    for q in qs:
        kind='photo' if q['cohort']!='fresh' else 'newspaper'
        t=topics.setdefault(q['query'],dict(id='Q%02d'%(len(topics)+1),query=q['query'],kind=kind,
            goal='Welche weitere Einzelheit ist für dieses Motiv oder Thema zuverlässig belegt?',
            cases=[],seeds=[]))
        t['cases'].append(q['inventory'])
        if kind=='photo':
            t['seeds'].append(q['source'])
    assert len(topics)==95 and len(qs)==98
    return list(topics.values())

def norm(s):
    return ' '.join(tokens(s))
def words(query):
    return list(dict.fromkeys(w for w in re.findall(r'[^\W_]+',query)
                 if len(w)>=3 and w.casefold() not in R['STOP'] and not w.isdigit()))
def make_spans(text,query,limit=510):
    """Choose original unmodified substrings and preserve their offsets."""
    bits=words(query)
    regex=re.compile('|'.join(re.escape(w) for w in sorted(bits,key=len,reverse=True)),re.I) if bits else None
    positions=[m.start() for m in regex.finditer(text)][:160] if regex else []
    if REVISED and is_identifier(query):
        positions=[m.start() for m in code_pattern(query).finditer(text)][:160]+positions
    positions=[0]+positions
    choices={}
    for pos in positions:
        start=max(0,min(pos-150,len(text)-limit))
        if start>0:
            end=text.find(' ',start,start+35)
            if end>=0:start=end+1
        part=text[start:start+limit]
        if start+limit<len(text) and part.rfind(' ')>=limit-35:
            part=part[:part.rfind(' ')]
        lo=start+len(part)-len(part.lstrip())
        part=part.strip()
        if len(part)<24:continue
        matched=set(m[0].casefold() for m in regex.finditer(part)) if regex else set()
        score=sum(min(15,len(w)) for w in sorted(matched))
        if REVISED and is_identifier(query) and code_pattern(query).search(part):score+=100
        choices[lo]=dict(text=part,start=lo,score=score)
    result=[]
    for s in sorted(choices.values(),key=lambda s:(-s['score'],s['start'])):
        if result and (not s['score'] or any(abs(s['start']-a['start'])<limit*.78 for a in result)):
            continue
        result.append(s)
        if len(result)==3:break
    return result

def identity(row):
    """Resolve alternate extraction records when _leaf alone uses the result key."""
    p=row['payload']
    c=p.get('content') or {}
    page=(c.get('evidence') or c.get('result') or {}).get('page') if isinstance(c,dict) else None
    if isinstance(page,dict) and page.get('kind')=='pdf':
        source=page.get('source') or {}
        if source.get('sha256') and page.get('index'):
            return dump([row['unit'],source['sha256'],page['index']])
    if row['kind'] in ('catalogue.objects','extract.catalogue_paths'):
        inv=(p.get('metadata') or c).get('inventory')
        if inv:return dump([row['unit'],'inventory',inv])
    if row['kind']=='extract.draft_transcript' and (p.get('source') or {}).get('path'):
        s=p['source']
        return dump([row['unit'],s['path'],s.get('page'),s.get('frame')])
    return dump(cp._leaf(row))

def current_record(row,store,query):
    raw=ar.lookup(row['key'])
    if not raw or not raw.get('revision_hash'):return None,'unresolved'
    hit=cp._current(row,store)
    if not hit:return None,'stale'
    text=hit['text']
    if not text.strip():return None,'empty'
    # Join very short caption fragments to the native page where possible.
    leaf=dump(cp._leaf(hit))
    if len(text.strip())<70 and hit['unit']=='wf-sender' and hit['payload'].get('page_key'):
        native=ar.lookup('wf-sender:passage:["native","'+hit['payload']['page_key']+'"]')
        if native and len(native['text'].strip())>len(text.strip()):
            raw=native
            hit=ar.describe(native)
            text=hit['text']
            assert dump(cp._leaf(hit))==leaf
    spans=make_spans(text,query)
    if not spans:return None,'short'
    return dict(key=hit['key'],unit=hit['unit'],kind=hit['kind'],leaf=leaf,identity=identity(hit),revision=raw['revision_hash'],
                correction=hit.get('correction'),title=str(hit.get('title') or hit['unit']),
                url='http://127.0.0.1:8785'+(hit.get('original') or hit['url']),
                text_hash=sha(text),spans=spans),None

class Retrieval:
    def __init__(self,cur,store):
        self.cur=cur
        self.store=store
        self.frequency={}
        self.gates=[]
        self.cache={}
    def freq(self,t):
        if t not in self.frequency:
            self.cur.execute("""SELECT count(*) FROM (SELECT 1 FROM workbench.record
              WHERE (starts_with(kind,'extract.') OR kind IN ('passage','catalogue.objects'))
              AND search_text<>'' AND to_tsvector('german',search_text) @@ plainto_tsquery('german',%s)
              LIMIT 501) s""",[t])
            self.frequency[t]=self.cur.fetchone()[0]
        return self.frequency[t]
    def technical(self,term,unit):
        """Bound both global and same-collection frequency. Never count failures as absence."""
        began=time.monotonic()
        result=dict(term=term,unit=unit,error=None,accepted=False)
        try:
            with transaction.atomic(using='workbench'):
                total=self.freq(term)
                self.cur.execute("""SELECT count(*) FROM (SELECT 1 FROM workbench.record
                  WHERE unit=%s AND (starts_with(kind,'extract.') OR kind IN ('passage','catalogue.objects'))
                  AND search_text<>'' AND to_tsvector('german',search_text) @@ plainto_tsquery('german',%s)
                  LIMIT 101) s""",[unit,term])
                local=self.cur.fetchone()[0]
            result.update(global_capped=total,unit_capped=local,accepted=0<total<=100 or 0<local<=100)
        except DatabaseError as ex:
            result['error']=type(ex).__name__
        result['seconds']=time.monotonic()-began
        self.gates.append(result)
        return result

    def search(self,topic,phrase,exclude=(),direct=False):
        start=time.monotonic()
        stats=collections.defaultdict(collections.Counter)
        searches=[]
        hits={}
        hashes=set()
        seeds=set(topic['seeds'])
        banned=set(exclude)
        for k in seeds:
            obj=ar.lookup(k)
            if obj:
                banned.add(dump(cp._leaf(obj)))
        def fetch(query):
            if any(r['q']==query for r in searches):return
            rec=dict(q=query,error=None)
            searches.append(rec)
            try:
                with transaction.atomic(using='workbench'):
                    if query not in self.cache:
                        self.cache[query]=ar.text_hits(query,unit='',limit=40)
                    batch=self.cache[query]
                    rec['raw']=len(batch)
                    for row in batch:
                        stat=stats[row['unit']]
                        stat['returned']+=1
                        leaf=dump(cp._leaf(row))
                        if row['key'] in seeds or leaf in banned:
                            stat['excluded']+=1
                            continue
                        if leaf in hits:
                            stat['same_leaf']+=1
                            continue
                        doc,reason=current_record(row,self.store,phrase)
                        if reason:
                            stat[reason]+=1
                            continue
                        if doc['identity'] in banned or any(x['identity']==doc['identity'] for x in hits.values()):
                            stat['alternate_representation']+=1
                            continue
                        h=sha(doc['spans'][0]['text'] if REVISED else norm(doc['spans'][0]['text']))
                        if h in hashes:
                            stat['same_text']+=1
                            continue
                        hashes.add(h)
                        hits[leaf]=doc
                        stat['kept']+=1
                        if len(hits)>=40:break
            except DatabaseError as ex:
                rec['error']=type(ex).__name__
        fetch(cp._forms(phrase,'Kennung')[0] if REVISED and not direct and is_identifier(phrase) else phrase)
        if direct and len(hits)<13:
            terms=[]
            for t in words(phrase):
                try:
                    with transaction.atomic(using='workbench'):
                        n=self.freq(t)
                    if n:terms.append((n,-len(t),t))
                except DatabaseError as ex:
                    searches.append(dict(q=t,error=type(ex).__name__,operation='frequency'))
            terms=[t for _,_,t in sorted(terms)]
            if terms:fetch(' OR '.join(terms[:3]))
            if len(hits)<13 and terms:
                fetch(terms[0])
            if len(hits)<13 and len(terms)>1:
                fetch(terms[1])
        return dict(id=topic['id'],lookup=phrase,stats=stats,searches=searches,
                    hits=list(hits.values()),seconds=time.monotonic()-start)

def reuse_direct():
    """Import immutable baseline, common evidence and cached measurements only."""
    assert REVISED
    archive=ROOT/'search-discovery-20261221-evidence.zip'
    assert R['sha'](archive.read_bytes())==B['fixtures']()['historical_bundle']
    with zipfile.ZipFile(archive) as z:
        frozen=json.loads(z.read('manifest.json'))['sha256']
        inputs=['snapshot.json','direct.jsonl','topics.json','census.json','priors.json',
                'models.jsonl','environment.json','identities.json']
        inputs.extend('%s-%02d.txt'%(kind,n) for kind in ('direct','answers') for n in range(1,96,16))
        for name in inputs:
            blob=z.read(name)
            assert R['sha'](blob)==frozen[name]
            dest=path('frozen-identities.json' if name=='identities.json' else name)
            if not dest.exists():
                with dest.open('xb') as f:f.write(blob)
            assert dest.read_bytes()==blob
        if not path('retained.json').exists():
            save('retained.json',dict(archive=R['sha'](archive.read_bytes()),inputs={k:frozen[k] for k in inputs},
                                      cache_rows=len(lines('models.jsonl'))))
    assert questions()==read('topics.json')
    with snapshot():pass
    packets()
    print('Reused original direct results, answers, and matching model cache')

def collect():
    topics=questions()
    if not path('topics.json').exists():save('topics.json',topics)
    assert read('topics.json')==topics
    done=lines('direct.jsonl')
    assert [r['id'] for r in done]==[q['id'] for q in topics[:len(done)]]
    with snapshot() as (cur,store):
        db=Retrieval(cur,store)
        for t in topics[len(done):]:
            result=db.search(t,t['query'],direct=True)
            append('direct.jsonl',result)
            print(t['id'],len(result['hits']),round(result['seconds'],2),
                  sum(bool(s['error']) for s in result['searches']),flush=True)
    with snapshot():pass

if __name__=='__main__' and os.environ['PILOT_TASK']=='recursive_v2collect':
    collect()

def census():
    with snapshot() as (cur,store):
        cur.execute("SET LOCAL statement_timeout = '240s'")
        cur.execute("""SELECT unit,count(*),count(*) FILTER(WHERE kind='passage' OR kind='catalogue.objects' OR starts_with(kind,'extract.')),
            count(*) FILTER(WHERE (kind IN ('passage','catalogue.objects') OR starts_with(kind,'extract.')) AND search_text<>'')
            FROM workbench.record GROUP BY unit ORDER BY unit""")
        stats={unit:dict(total=total,eligible=eligible,searchable=searchable,
                         outside_types=total-eligible,empty=eligible-searchable)
               for unit,total,eligible,searchable in cur.fetchall()}
        save('census.json',stats)
        print(len(stats),'units',sum(v['searchable'] for v in stats.values()),'text records')

if __name__=='__main__' and os.environ['PILOT_TASK']=='recursive_v2counts':
    census()

def single(s):
    return ' '.join(s.split())

def excerpt(h):
    return h['spans'][0]['text']

def direct_block(t,r):
    return ('\n'.join([t['id']+' | '+t['query']]+['D%d | '%(j+1)+single(excerpt(h)) for j,h in enumerate(r['hits'][:10])])+'\n')

def packets():
    ds=lines('direct.jsonl')
    for start in range(0,95,16):
        end=min(start+16,95)
        if len(ds)<end:break
        name='direct-%02d.txt'%(start+1)
        texts=''.join(direct_block(t,r) for t,r in zip(read('topics.json')[start:end],ds[start:end],strict=True))
        if not path(name).exists():
            with path(name).open('x') as out:out.write(texts)
        assert path(name).read_text()==texts
        print(name,len(texts))

class Offline:
    """Use only the existing SSH worker. Count every submitted passage and derived prompt."""
    def __init__(self):
        self.cache={}
        self.sent=set()
        self.payloads=0
        self.process=None
        for row in lines('models.jsonl'):
            self.install(row)
    def install(self,r):
        self.payloads+=len(r['texts'])
        self.sent.update(r['texts'])
        for key,val in zip(r['keys'],r['values'],strict=True):
            self.cache[key]=val
    def open(self):
        if self.process is not None:return
        self.process=subprocess.Popen(P['remote_command'](B['WORKER']),stdin=subprocess.PIPE,stdout=subprocess.PIPE,
            text=True,encoding='utf-8')
        hello=B['read_reply'](self.process)
        if hello['versions']!=B['VERSIONS']:raise ValueError('Model revision mismatch')
        if not path('environment.json').exists():save('environment.json',hello)
        fixed=read('environment.json')
        assert {k:v for k,v in hello.items() if k!='peak_kib'}=={k:v for k,v in fixed.items() if k!='peak_kib'}
    def close(self):
        if self.process:
            self.process.stdin.close()
            if self.process.wait(timeout=45):raise RuntimeError('Model exit')
    def evaluate(self,op,texts,prompt='',stage=''):
        pairs=[(sha(dump([op,prompt,t])),t) for t in texts]
        pending=list({k:v for k,v in pairs if k not in self.cache}.items())
        for s in range(0,len(pending),12):
            keys,part=zip(*pending[s:s+12])
            assert max(map(len,part))<=640 and len(prompt)<=640
            hashes=list(map(sha,part+((prompt,) if prompt else ())))
            if self.payloads+len(hashes)>10000:raise ValueError('Approved text budget exhausted')
            self.open()
            msg=(dict(kind='rank',query=prompt,passages=part) if op=='rank'
                 else dict(kind='ner',texts=part,labels=R['LABELS'],relations=R['RELATIONS']))
            t=time.monotonic()
            print(dump(msg),file=self.process.stdin,flush=True)
            result=B['read_reply'](self.process)
            row=dict(stage=stage,kind=op,keys=keys,texts=hashes,values=result.pop('value'),wall=time.monotonic()-t,**result)
            if op=='rank':assert all(math.isfinite(x) for x in row['values'])
            append('models.jsonl',row)
            self.install(row)
        return [self.cache[k] for k,t in pairs]

def direct_spans(r):
    for h in r['hits'][:3]:
        for s in h['spans']:
            yield h,s

def model_direct():
    engine=Offline()
    try:
        index=0
        start=time.monotonic()
        while index<95:
            rows=lines('direct.jsonl')
            if index<len(rows):
                batch=rows[index:index+10]
                values=engine.evaluate('ner',[s['text'] for r in batch for h,s in direct_spans(r)],stage='direct')
                index+=len(batch)
                packets()
                print('extracted',index,'of 95, unique strings',len(engine.sent),flush=True)
            elif time.monotonic()-start>1200:
                raise RuntimeError('Timed out waiting for direct retrieval')
            else:
                time.sleep(4)
    finally:
        engine.close()

if __name__=='__main__' and os.environ['PILOT_TASK']=='recursive_v2models':
    model_direct()
if __name__=='__main__' and os.environ['PILOT_TASK']=='recursive_v2reuse':
    reuse_direct()

if __name__=='__main__' and os.environ['PILOT_TASK']=='recursive_v2packets':
    packets()

BOUND=R['PROBE']['bound']
WORD=re.compile(r'[^\W_]+')
NOISE=set('''berlin frau herr mitarbeiter mitarbeiterin werk werkteil kollege kollegin kollegen kolleginnen
betrieb volkseigener bild foto brigade jugendbrigade kollektiv sekretär leiter leiterin genosse genossin ddr
fdj ostberlin arbeit werktätigen auszeichnung abteilung bereich kamerad kameradin apparat straße'''.split())
ENDINGS=('ereien','erei','ieren','ierung','iert','ungen','ung','en','er','es','e')
def stem(w):
    w=w.casefold()
    return next((w[:-len(s)] for s in ENDINGS if w.endswith(s) and len(w)-len(s)>=5),w)

def significant(query):
    return {w.casefold() for w in words(query) if w.casefold() not in NOISE}

def aligned(text,obj):
    if not BOUND(text,obj):
        return None
    s,e=obj['start'],obj['end']
    while s<e and not text[s].isalnum():s+=1
    while e>s and not text[e-1].isalnum():e-=1
    if e<=s:return None
    return dict(raw=obj,span=[s,e],term=text[s:e])

def quote_at(text,s,e):
    lo,hi=next(((a,b) for a,b in R['sentences'](text) if a<=s and e<=b),(0,len(text)))
    lo=max(lo,s-144)
    hi=min(hi,e+150)
    return lo,hi,text[lo:hi]

def is_identifier(term):
    m=cp._CODE.fullmatch(term)
    return bool(m and m[1].isupper() and (len(m[1])>=2 or len(m[2])>=3))

def code_pattern(term):
    return cp._forms(term,'Kennung')[1]

def full_code(text,item):
    """Keep the original OCR offsets, including isolated variant letters."""
    a,b=item['span']
    if not is_identifier(item['term']) or cp._CODE.fullmatch(item['term'])[3]:
        return item
    suffix=re.match(r'[ \t]+[A-Z](?!\w)',text[b:])
    if suffix:
        b+=suffix.end()
        return aligned(text,dict(start=a,end=b,text=text[a:b],original=item['raw']))
    return item

def linked(text,term):
    """Match the entire normalized phrase, never independent person-name tokens."""
    if REVISED and is_identifier(term):
        suffix=cp._CODE.fullmatch(term)[3]
        return any(suffix or not re.match(r'[ \t]+[A-Z](?!\w)',text[m.end():])
                   for m in code_pattern(term).finditer(text))
    return ' '+norm(term)+' ' in ' '+norm(text)+' '

def candidate_spans(text,record):
    for obj in record['entities']:
        item=aligned(text,obj)
        if item and obj.get('score',0)>=0.5:
            yield full_code(text,item) if REVISED else item,obj['label']
    for match in re.finditer(r'[„«"](?!\s)([A-ZÄÖÜ][^„"“”»\n]{3,48})[“"”»]',text):
        item=aligned(text,dict(start=match.start(1),end=match.end(1),text=match[1]))
        if item:yield item,'quoted'
    for m in R['dl'].CODE.finditer(text):
        if cp._eligible_code(m):
            item=aligned(text,dict(start=m.start(),end=m.end(),text=m[0]))
            if item:yield full_code(text,item) if REVISED else item,'code'

WEAK=set('bei vom aus auf für zum zur von mit über die den dem des als bis und der durch sind oder nach arbeit werk abteilung genosse genossin kollege kollegin herr frau montiererin montierer worker mitarbeiterin volkspolizei volkspolizist leiter leiterin sekretär sekretärin unterwachtmeister kamerad arbeiterin arbeiter bild foto gruppe'.split())
TITLES=set('dr prof gen koll kollege kollegin genosse genossin frau herr ing drs'.split())

def grounded(term,label,anchor,quote,overlaps,relation,technical):
    if technical:return True
    if term.casefold() in {'verwaltung','direktion','belegschaft','abteilung','mitarbeiter','beschäftigte'}:return False
    content=set(overlaps)-WEAK
    parts=[w for w in tokens(term) if w not in TITLES]
    if not parts:return False
    # A two-part personal name in the question must travel together. A title
    # before a different person's name does not license a first-name match.
    names=[]
    for a,b in re.findall(r'\b([A-ZÄÖÜ][a-zäöüß]{2,})\s+([A-ZÄÖÜ][a-zäöüß]{2,})\b',anchor):
        if a.casefold() not in WEAK|TITLES|NOISE and b.casefold() not in WEAK|TITLES|NOISE:
            names.append((a.casefold(),b.casefold()))
    for a,b in names:
        if a in content and not linked(quote,a+' '+b):content.discard(a)
        if b in content and not linked(quote,a+' '+b):content.discard(b)
    if not content:return False
    if label=='person':
        if len(parts)<2:return False
        if any(a in parts and b not in parts for a,b in names):return False
        if not relation:
            return linked(anchor,' '.join(parts)) or (len(parts)==2 and len(parts[0])==1 and parts[1] in content)
    if label in ('code','serial number','department','equipment type code') and not relation:
        if not any(len(w)>=5 or any(c.isdigit() for c in w) for w in content):return False
        if re.fullmatch(r'[A-Z]{2,6}-\d{5,}',term):return False
    return True

def options(query,h,s,record,parent=None):
    text=s['text']
    anchor=parent['term'] if parent else query
    anchors=significant(anchor)
    if parent and not linked(text,anchor):return []
    qwords=significant(query)
    used=R['spent']([query]+([parent['term']] if parent else []))
    roots={stem(w) for w in anchors if len(stem(w))>=5}
    links=[]
    for rel in record['relations']:
        a,b=aligned(text,rel['head']),aligned(text,rel['tail'])
        if not a or not b or rel['score']<0.5:continue
        if not (a['span'][1]<=b['span'][0] or b['span'][1]<=a['span'][0]):continue
        for direction,left,right in [('head',a,b),('tail',b,a)]:
            if linked(anchor,left['term']) and significant(left['term']):
                links.append((right['span'],dict(head=a,tail=b,label=rel['label'],anchor=direction,
                                                  score=rel['score'])))
    spans=list(candidate_spans(text,record))
    for m in WORD.finditer(text):
        if stem(m[0]) in roots and len(m[0])>=7 and m[0].casefold() not in qwords:
            spans.append((aligned(text,dict(start=m.start(),end=m.end(),text=m[0])),'stem'))
    result=[]
    for item,label in spans:
        term=item['term']
        key=R['compact'](term)
        parts=tokens(term)
        if (key in used or not (3 if REVISED and is_identifier(term) else 4)<=len(term)<=65 or not key or key.isdigit() or len(parts)>6 or
            not any(c.isalpha() for c in term) or not significant(term) and label!='code'):continue
        if '?' in term or len(parts)==1 and parts[0] in NOISE:continue
        is_code=bool(re.fullmatch(r'[A-Za-z]{1,6}\s*[-./]?\s*\d{1,6}[A-Za-z]?',term))
        shared=any(stem(w) in roots for w in parts)
        technical=shared and len(parts)==1 and len(key)>=7
        if label=='person' and len(parts)<2 and not technical:continue
        if label=='location' and not (technical or is_code):continue
        if len(parts)==1 and not (technical or is_code or len(key)>=9):continue
        if len(parts)==1 and ('sekretär' in key or key.endswith('leiter')):continue
        a,b=item['span']
        lo,hi,quote=quote_at(text,a,b)
        if B['uncertain'](quote):continue
        if 'prior_test_prediction' in h['kind']:continue
        relation=next((v for span,v in links if item['span']==span and
                       all(lo<=v[k]['span'][0]<v[k]['span'][1]<=hi for k in ('head','tail'))),None)
        overlaps=anchors & set(tokens(quote))
        if parent and not linked(quote,anchor):continue
        if not technical and not relation and not overlaps:continue
        if REVISED and not grounded(term,label,anchor,quote,overlaps,relation,technical):continue
        if not REVISED and label=='person' and len(parts)==2 and len(set(parts)&anchors)==1 and not relation:continue
        if not relation and not technical and len(overlaps)<1:continue
        if technical:hint='technical stem'
        elif is_code:hint='code'
        else:hint='name or phrase'
        priority=(0 if relation else 1 if technical or is_code else 2 if label=='person' else 3,
                  -len(overlaps),-min(len(parts),3),-min(len(key),25))
        result.append(dict(term=term,hint=hint,label=label,raw=item['raw'],normalized_span=item['span'],
            quote=quote,quote_span=[lo,hi],source=h['key'],leaf=h['leaf'],revision=h['revision'],
            correction=h.get('correction'),offset=s['start'],context=text,relation=relation,
            matched=sorted(overlaps),priority=priority))
    return result

def regression():
    if REVISED:runpy.run_path(str(TOOLS/'workbench-discovery-checks.py'))['check'](globals())
    frozen,_=R['checked']('recursive')
    source,_=R['checked']('expansion')
    with zipfile.ZipFile(frozen) as z,zipfile.ZipFile(source) as z2:
        panel=json.loads(z2.read('panel.json'))
        docs=panel['docs']
        old=json.loads(z.read('baseline.json'))
        trace=[json.loads(line) for line in z.read('trace.jsonl').splitlines()]
        logs=[json.loads(s) for s in z.read('models.jsonl').splitlines()]
    # Replay shortlist, scores, order and previews from the manifest-checked local fixtures.
    original,items,cache,_,_,_=R['load']()
    assert docs==original
    for entry in logs:
        if entry['op']=='rank':
            for key,score in zip(entry['ids'],entry['values'],strict=True):
                cache[tuple(key)]=score
    from types import SimpleNamespace
    replay=SimpleNamespace(values={'rank':cache})
    assert [R['ranked'](docs,replay,x,x['pool']) for x in items]==old
    ner={i:v for x in logs if x['op']=='ner' for i,v in zip(x['ids'],x['values'])}
    index=BM25(docs)
    checks={}
    cases=B['fixtures']()['regression']
    assert len(cases)==4 and {v['check'] for v in cases.values()}=={'relation','name','stem','fragment'}
    assert len(trace)==98 and len(old)==95
    for r in trace:
        assert r['baseline']==old[r['shared_query']]
        assert len(set(docs[i]['leaf'] for i in r['baseline']['order']))==10
        inv=r['inventory']
        if inv not in cases:continue
        case=cases[inv]
        term=case['term']
        choices=[]
        for i in r['baseline']['preview']:
            d=docs[i]
            choices+=options(r['query'],dict(d,kind='passage'),dict(text=d['text'],start=0),ner[i])
        choices.sort(key=lambda c:c['priority'])
        terms=[c['term'] for c in choices]
        if case['check']=='relation':
            x=next(c for c in choices if c['term']==term and c['relation'])
            assert x['relation']['head']['term']==case['head'] and x['relation']['tail']['term']==term
            assert case['generic'] not in terms or terms.index(term)<terms.index(case['generic'])
            assert not aligned(x['context'],dict(x['raw'],end=x['raw']['end']+1))
        elif case['check']=='name':
            assert linked(case['positive'],term)
            assert all(not linked(t,term) for t in case['negative'])
            assert len([i for i,v in index.search(term) if linked(docs[i]['text'],term)])==1
        elif case['check']=='stem':
            assert term in terms and docs[index.search(term)[0][0]]['leaf']==case['leaf']
        elif case['check']=='fragment':
            assert term not in terms and not linked(case['unrelated'],case['person'])
            tiny=next(d for d in docs if d['text']==term+',')
            joined=' '.join(d['text'] for d in sorted(docs,key=lambda d:d['fragment']) if d['leaf']==tiny['leaf'])
            assert case['context'] in joined and case['surname'] not in joined
        checks[inv]=dict(terms=terms,validated=True)
        if REVISED:
            def select(ids):
                pairs=[(dict(docs[i],kind='passage',title='',url=''),dict(text=docs[i]['text'],start=0))
                       for i in dict.fromkeys(ids)]
                cache={sha(dump(['ner','',docs[i]['text']])):ner[i] for i in ids}
                with snapshot() as (cur,store):
                    db=Retrieval(cur,store)
                    chosen=valid_leads(db,dict(query=r['query']),pairs,SimpleNamespace(cache=cache))
                    assert all(not gate['error'] for gate in db.gates)
                    return [c['term'] for c in chosen],[{k:v for k,v in x.items() if k!='seconds'} for x in db.gates]
            selected,gates=select(r['baseline']['preview'])
            checks[inv].update(selected=selected,frequency=gates)
            if case['check'] in ('relation','stem'):
                assert selected and selected[0]==term,(case['check'],selected)
            else:
                assert not selected,(case['check'],selected)
                if case['check']=='fragment':
                    visible=r['baseline']['order'][:3]
                    assert linked(docs[visible[2]]['text'],case['person'])
                    assert not select(r['baseline']['preview']+visible)[0]
    assert len(checks)==4
    print('All four regressions passed, original frozen baseline verified for 98 records')
    return checks


def valid_leads(db,topic,pairs,engine,parent=None):
    raw=[]
    for order,(h,s) in enumerate(pairs):
        key=sha(dump(['ner','',s['text']]))
        if key not in engine.cache:
            raise RuntimeError('Missing extraction')
        for lead in options(topic['query'],h,s,engine.cache[key],parent):
            lead.update(title=h['title'],url=h['url'],order=order,unit=h['unit'])
            raw.append(lead)
    raw.sort(key=lambda d:(d['priority'],d['order'],d['normalized_span'][0]))
    seen=R['spent']([topic['query']]+([parent['term']] if parent else []))
    approved=[]
    for lead in raw:
        term=lead['term']
        key=R['compact'](term)
        if key in seen:continue
        seen.add(key)
        if lead['hint']=='technical stem' and REVISED:
            gate=db.technical(term,lead['unit'])
            if not gate['accepted']:continue
            lead['frequency']=gate
        elif lead['hint']=='technical stem':
            try:
                with transaction.atomic(using='workbench'):
                    count=db.freq(term)
            except DatabaseError:
                continue
            if count>100:continue
            lead['frequency']=count
        if not parent and lead['hint']!='technical stem' and not lead['relation']:
            if not (significant(topic['query']) & set(tokens(lead['quote']))):continue
        approved.append(lead)
        if len(approved)==(1 if parent else 2):break
    return approved

def near_copy(a,b):
    if norm(a)==norm(b):return True
    def grams(t):
        w=tokens(t)
        return set(zip(w,w[1:],w[2:],w[3:]))
    left,right=grams(a),grams(b)
    return bool(left and right and len(left&right)>=.78*min(len(left),len(right)))

def candidates(db,t,direct,lead,visited,prior,diagnostic=None):
    text=lead['term']
    found=db.search(t,text,exclude=visited)
    kept=[]
    rejected=collections.Counter()
    documents=found.pop('hits')
    if diagnostic is not None:
        diagnostic.update({doc['leaf']:'branch limit' for doc in documents})
    for doc in documents:
        # No model tag qualifies a location or proves who appears.
        if doc['kind'] in ('extract.prior_test_prediction','extract.specialist_evidence'):
            rejected['non_source']+=1
            if diagnostic is not None:diagnostic[doc['leaf']]='non_source'
            continue
        match=next((s for s in doc['spans'] if linked(s['text'],text) and len(tokens(s['text']))>=8),None)
        if not match:
            rejected['phrase_or_context']+=1
            if diagnostic is not None:diagnostic[doc['leaf']]='phrase_or_context'
            continue
        if any(near_copy(match['text'],v) for v in prior):
            rejected['copy']+=1
            if diagnostic is not None:diagnostic[doc['leaf']]='copy'
            continue
        # A partial name, job, surname, first name or locality never resolves identity.
        if lead['label']=='person' and len(tokens(text))<2:
            rejected['name']+=1
            if diagnostic is not None:diagnostic[doc['leaf']]='name'
            continue
        if diagnostic is not None:diagnostic[doc['leaf']]='kept'
        doc['spans']=[match]
        kept.append(doc)
        visited.update((doc['leaf'],doc.get('identity',doc['leaf'])))
        prior.append(match['text'])
        if len(kept)==6:break
    return dict(lead=lead,lookup=found,kept=kept,rejected=rejected)

def find_first():
    topics=read('topics.json')
    done=lines('first.jsonl')
    start=time.monotonic()
    while len(done)<95:
        engine=Offline()
        ds=lines('direct.jsonl')
        batch=[]
        for r in ds[len(done):]:
            if any(sha(dump(['ner','',s['text']])) not in engine.cache for h,s in direct_spans(r)):
                break
            batch.append(r)
        if not batch:
            if time.monotonic()-start>1600:raise RuntimeError('Incomplete direct stage')
            time.sleep(4)
            continue
        with snapshot() as (cur,store):
            db=Retrieval(cur,store)
            ids=read('frozen-identities.json') if REVISED and path('frozen-identities.json').exists() else {}
            for d in batch:
                t=topics[len(done)]
                assert d['id']==t['id']
                visited={v for h in d['hits'][:10] for v in (h['leaf'],h.get('identity',h['leaf']))}
                visited.update(ids[h['key']] for h in d['hits'][:10] if h['key'] in ids)
                prior=[excerpt(h) for h in d['hits'][:10]]
                db.gates.clear()
                options=valid_leads(db,t,direct_spans(d),engine)
                choices=[candidates(db,t,d,lead,visited,prior) for lead in options]
                entry=dict(id=t['id'],paths=choices,gates=list(db.gates))
                append('first.jsonl',entry)
                done.append(entry)
                print(t['id'],'leads',len(choices),'candidates',sum(len(a['kept']) for a in choices),flush=True)
    with snapshot():pass

if __name__=='__main__' and os.environ['PILOT_TASK']=='recursive_v2find':
    find_first()

def prior_check():
    with snapshot() as (cur,store):
        collector=runpy.run_path(str(TOOLS/'workbench-discovery-priors.py'))['collect']
        result=collector(cur,read('topics.json'))
        save('priors.json',result)
        print('Topics with checked reference',sum(bool(v['references']) for v in result['topics'].values()))

def rank_path(engine,branch,stage):
    lead=branch['lead']
    prompt=lead['term']+'\n'+lead['quote']
    scores=engine.evaluate('rank',[excerpt(h) for h in branch['kept']],prompt,stage=stage)
    return [dict(doc=h,score=float(v),lead=lead) for h,v in zip(branch['kept'],scores,strict=True)]

def follow():
    topics=read('topics.json')
    done=lines('follow.jsonl')
    engine=Offline()
    start=time.monotonic()
    try:
        while len(done)<95:
            ds=lines('direct.jsonl')
            first=lines('first.jsonl')
            if len(first)==len(done):
                if time.monotonic()-start>2000:raise RuntimeError('First-hop collection incomplete')
                time.sleep(3)
                continue
            for n in range(len(done),min(len(first),len(done)+12)):
                t=topics[n]
                assert t['id']==first[n]['id']==ds[n]['id']
                candidates1=[]
                for branch in first[n]['paths']:
                    candidates1.extend(rank_path(engine,branch,'first'))
                candidates1.sort(key=lambda c:-c['score'])
                gates=[]
                second=None
                candidates2=[]
                # Look for one new outgoing lead across the best surviving source per branch.
                chosen=[]
                for item in candidates1:
                    if any(c['lead']['term']==item['lead']['term'] for c in chosen):continue
                    chosen.append(item)
                if chosen:
                    engine.evaluate('ner',[excerpt(c['doc']) for c in chosen],stage='second')
                    visited={h['leaf'] for h in ds[n]['hits'][:10]}|{c['doc']['leaf'] for c in candidates1}
                    visited.update(h.get('identity',h['leaf']) for h in ds[n]['hits'][:10]+[c['doc'] for c in candidates1])
                    if REVISED and path('frozen-identities.json').exists():
                        ids=read('frozen-identities.json')
                        visited.update(ids[h['key']] for h in ds[n]['hits'][:10])
                    prior=[excerpt(h) for h in ds[n]['hits'][:10]]+[excerpt(c['doc']) for c in candidates1]
                    used=R['spent']([t['query']]+[p['lead']['term'] for p in first[n]['paths']])
                    with snapshot() as (cur,store):
                        db=Retrieval(cur,store)
                        for c in chosen:
                            h=c['doc']
                            opts=valid_leads(db,t,[(h,h['spans'][0])],engine,c['lead'])
                            if not opts or R['compact'](opts[0]['term']) in used:continue
                            new=dict(opts[0],previous=c['lead'])
                            second=candidates(db,t,ds[n],new,visited,prior)
                            break
                    gates=list(db.gates)
                    if second:candidates2=rank_path(engine,second,'second')
                ranked=sorted(candidates1+candidates2,key=lambda c:-c['score'])[:3]
                record=dict(id=t['id'],ranked=ranked,second=second,gates=gates,
                            first_scores=[(c['doc']['key'],c['score']) for c in candidates1],
                            second_scores=[(c['doc']['key'],c['score']) for c in candidates2])
                append('follow.jsonl',record)
                done.append(record)
                print(t['id'],'additional',len(ranked),'second',bool(second),'budget',len(engine.sent),flush=True)
    finally:
        engine.close()
    with snapshot():pass

if __name__=='__main__' and os.environ['PILOT_TASK']=='recursive_v2priors':
    prior_check()
if __name__=='__main__' and os.environ['PILOT_TASK']=='recursive_v2follow':
    follow()

PROMPT=B['fixtures']()['prompt']
def answers(start):
    rows={}
    for s in path('answers-%02d.txt'%start).read_text().splitlines():
        ident,ids,text=s.split('|')
        assert ident not in rows
        rows[ident]=dict(refs=[] if ids=='-' else [int(k.strip()[1:])-1 for k in ids.split(',')],text=text)
    assert list(rows)==['Q%02d'%j for j in range(start,min(96,start+16))]
    return rows

def source_id(h):
    s=h['spans'][0]
    return (h['key'],h['revision'],h.get('correction'),h['unit'],h['kind'],h['leaf'],s['start'],s['text'])

def is_second(c):
    return 'previous' in c.get('lead',{})

def pool(t,d,f):
    """Hide origin, ranks and scores. Share exactly one judgment per source passage."""
    by_text={}
    for arm,choices in [('ordinary',[dict(doc=h) for h in d['hits'][10:13]]),('discovery',f['ranked'])]:
        for c in choices:
            key=(source_id(c['doc']),is_second(c)) if REVISED else norm(excerpt(c['doc']))
            match=by_text.setdefault(key,dict(doc=c['doc'],methods={}))
            match['methods'][arm]=c
    ordered=list(by_text.values())
    random.Random(sha(('v3-order-' if REVISED else 'v2-order-')+t['id'])).shuffle(ordered)
    if REVISED:
        # Keep each intermediate source out of the common packet.
        ordered.sort(key=lambda x:any(is_second(c) for c in x['methods'].values()))
    return {chr(65+i):r for i,r in enumerate(ordered)}

def anchor_alias(d,lead):
    root=lead.get('previous',lead)
    for i,doc in enumerate(d['hits'][:3],1):
        if (doc['key'],doc['revision'],doc['correction'])!=(root['source'],root['revision'],root['correction']):
            continue
        for j,s in enumerate(doc['spans']):
            if (s['start'],s['text'])==(root['offset'],root['context']):
                return 'D'+str(i)+(chr(96+j) if j else '')
    raise ValueError('Missing direct anchor')

def evidence_hint(d,t,p):
    c=p['methods'].get('discovery')
    if c:return anchor_alias(d,c['lead'])
    # Suggest a direct passage for comparison on both sides. A prompt
    # never substitutes for the evaluator's independent citation decision.
    terms=significant(excerpt(p['doc']))
    pool=[]
    for i,h in enumerate(d['hits'][:3],1):
        for j,s in enumerate(h['spans']):
            pool.append((len(terms & significant(s['text'])), 'D'+str(i)+(chr(96+j) if j else '')))
    return max(pool,key=lambda x:x[0])[1] if pool else '-'

def stimulus(t,d,f,answer,isolated=False):
    # Subject and evidence text only. Source aliases are resolved to keys and revisions in the trace.
    opts=pool(t,d,f)
    out=[t['id']+' | '+t['query'],'Bisher: '+answer['text']]
    for i,doc in enumerate(d['hits'][:10],1):
        out.append(f'D{i} | '+single(excerpt(doc)))
    # Show the same context set for both sides, including hidden passages and
    # a parent from outside the ten when it is needed to verify a second hop.
    context={}
    for k,h in enumerate(d['hits'][:3],1):
        for j,s in enumerate(h['spans'][1:]):
            context[f'D{k}{chr(97+j)}']=s['text']
    if REVISED:
        out.extend(k+' | '+single(s) for k,s in context.items())
        shown=0
        for k,p in opts.items():
            c=p['methods'].get('discovery',{})
            if is_second(c)!=isolated:continue
            hint=evidence_hint(d,t,p)
            if isolated:
                out.append('X'+k+' | '+single(c['lead']['context']))
                hint+=',X'+k
            out.append(k+' ['+hint+'] | '+single(excerpt(p['doc'])))
            shown+=1
        if not shown and isolated:return ''
        if not shown:out.append('EMPTY')
        return '\n'.join(out)+'\n'
    for cand in f['ranked']:
        if 'previous' in cand['lead']:
            context.setdefault('P1',cand['lead']['context'])
    for k,s in context.items():out.append(k+' | '+single(s))
    for k,c in opts.items():
        out.append(k+' | '+single(excerpt(c['doc'])))
    if not opts:out.append('EMPTY')
    return '\n'.join(out)+'\n'

def screen_packets():
    topics=read('topics.json')
    ds=lines('direct.jsonl')
    fs=lines('follow.jsonl')
    for start in range(1,96,16):
        end=min(start+15,95)
        if end>len(fs) or not path('answers-%02d.txt'%start).exists():continue
        known=answers(start)
        for pos in range(start,end+1,4):
            text=''
            extra=''
            for n in range(pos,min(pos+4,end+1)):
                t,d,f=topics[n-1],ds[n-1],fs[n-1]
                assert t['id']==d['id']==f['id']
                answer=known[t['id']]
                assert all(0<=idx<len(d['hits'][:10]) for idx in answer['refs'])
                text+=stimulus(t,d,f,answer)
                if REVISED:extra+=stimulus(t,d,f,answer,True)
            if extra:
                supplemental=path('extra-%02d.txt'%pos)
                if not supplemental.exists():
                    with supplemental.open('x') as out:out.write(extra)
                assert supplemental.read_text()==extra
            name='blind-%02d.txt'%pos
            if not path(name).exists():
                with path(name).open('x') as out:out.write(text)
            assert path(name).read_text()==text
        print('Blind block ready',start,end,flush=True)

if __name__=='__main__' and os.environ['PILOT_TASK']=='recursive_v2blind':
    screen_packets()

ARMS=('ordinary','discovery')
UNTRUSTED={'extract.prior_test_prediction','extract.specialist_evidence'}
MODEL='Codex gpt-6.2-sol / medium, fresh sol_worker sessions, build identifier unavailable'

def verified_doc(h,store):
    row=ar.lookup(h['key'])
    assert row and row['revision_hash']==h['revision'],h['key']
    if row['kind']=='extract.paddle':
        parts=row['payload']['content']['record'].get('candidates',[])
        row['text']='\n'.join(p['text'] for p in parts if p.get('text') and not ar.page_readings.anomaly(p['text']))
    current=cp._current(ar.describe(row),store)
    assert current and current.get('correction')==h.get('correction')
    assert dump(cp._leaf(current))==h['leaf'] and sha(current['text'])==h['text_hash'],h['key']
    for s in h['spans']:
        assert s['start']>=0 and current['text'][s['start']:s['start']+len(s['text'])]==s['text']
    return True

def verify_path(lead,doc,parents):
    parent=parents[lead['source']]
    assert parent['revision']==lead['revision'] and parent['correction']==lead['correction']
    assert parent['leaf']==lead['leaf']!=doc['leaf']
    text=lead['context']
    assert any(s['text']==text and s['start']==lead['offset'] for s in parent['spans'])
    assert linked(excerpt(doc),lead['term'])
    a,b=lead['quote_span']
    assert text[a:b]==lead['quote']
    obj=aligned(text,lead['raw'])
    assert obj and obj['term']==lead['term'] and obj['span']==lead['normalized_span']
    assert a<=obj['span'][0]<obj['span'][1]<=b
    if lead['relation']:
        for k in ('head','tail'):
            v=lead['relation'][k]
            assert aligned(text,v['raw'])==v and a<=v['span'][0]<v['span'][1]<=b
    if 'previous' in lead:
        assert 'previous' not in lead['previous'] and linked(lead['quote'],lead['previous']['term'])
        verify_path(lead['previous'],parent,parents)

def load_run():
    qs=read('topics.json')
    ds,firsts,fs=[lines(name+'.jsonl') for name in ('direct','first','follow')]
    assert len(qs)==len(ds)==len(firsts)==len(fs)==95 and questions()==qs
    return list(zip(qs,ds,firsts,fs,strict=True))

def validate_sources(data):
    engine=Offline()
    checked=set()
    spans=0
    with snapshot() as (cur,store):
        for t,d,b,f in data:
            assert t['id']==d['id']==b['id']==f['id'] and t['query']==d['lookup']
            assert len(b['paths'])<=2 and len(f['ranked'])<=3
            parents={h['key']:h for h in d['hits'][:3]}
            docs=d['hits'][:13]
            visited={h['leaf'] for h in d['hits'][:10]}
            assert len(set(h['leaf'] for h in docs))==len(docs)
            scores=[]
            for branch in b['paths']+([f['second']] if f['second'] else []):
                lead=branch['lead']
                assert lead['source'] in parents
                for h in branch['kept']:
                    verify_path(lead,h,parents)
                    assert h['leaf'] not in visited
                    visited.add(h['leaf'])
                    docs.append(h)
                    parents[h['key']]=h
                    key=sha(dump(['rank',lead['term']+'\n'+lead['quote'],excerpt(h)]))
                    scores.append(dict(doc=h,lead=lead,score=engine.cache[key]))
            assert sorted(scores,key=lambda c:-c['score'])[:3]==f['ranked']
            for h in docs:
                ident=sha(dump(h))
                if ident in checked:continue
                verified_doc(h,store)
                checked.add(ident)
                spans+=len(h['spans'])
        again=runpy.run_path(str(TOOLS/'workbench-discovery-priors.py'))['collect'](cur,read('topics.json'))
        assert again==read('priors.json')
    with snapshot():pass
    print('Validated document windows',len(checked),'spans',spans,'unique CPX strings',len(engine.sent))
    return dict(documents=len(checked),spans=spans,strings=len(engine.sent))

if __name__=='__main__' and os.environ['PILOT_TASK']=='recursive_v2check':
    validate_sources(load_run())


def screen(start):
    rows={}
    detail={}
    for s in path('screen-%02d.txt'%start).read_text().splitlines():
        if not s.strip():continue
        ident,*args=map(str.strip,s.split('|'))
        if len(args)==1:
            args[0]=''.join(args[0].split())
            assert ident not in rows and re.fullmatch(r'[NKCDU?]+|-',args[0]),s
            rows[ident]=args[0].replace('-','')
        else:
            alias,refs,q,text=args
            assert (ident,alias) not in detail
            detail[ident,alias]=dict(refs=[] if refs=='-' else refs.replace(' ','').split(','),quote=q,text=text)
    assert sorted(rows)==['Q%02d'%j for j in range(start,min(96,start+16))]
    if REVISED and path('extra-screen.txt').exists():
        for line in path('extra-screen.txt').read_text().splitlines():
            if not line.strip():continue
            ident,alias,label,refs,q,text=map(str.strip,line.split('|'))
            if ident not in rows:continue
            assert alias==chr(65+len(rows[ident])) and label in 'NKCDU?' and len(label)==1
            rows[ident]+=label
            if q!='-':
                detail[ident,alias]=dict(refs=[] if refs=='-' else refs.replace(' ','').split(','),quote=q,text=text)
    return rows,detail

def reference(h,s=None,q=None):
    s=s or h['spans'][0]
    return dict(key=h['key'],unit=h['unit'],revision=h['revision'],correction=h['correction'],
        kind=h['kind'],url=h['url'],title=h['title'],text=s['text'],offset=s['start'],quote=q or s['text'])

def cite(h,q):
    # Return the original characters and offsets, including OCR line breaks.
    if len(q.strip())<12:return None
    match=re.search(r'\s+'.join(map(re.escape,q.split())),excerpt(h))
    if not match:return None
    return dict(reference(h,q=match[0]),absolute_start=h['spans'][0]['start']+match.start(),
                absolute_end=h['spans'][0]['start']+match.end())

def contexts(d,b,f):
    refs={}
    for k,h in enumerate(d['hits'][:10],1):
        refs[f'D{k}']=reference(h)
        if k<=3:
            for j,s in enumerate(h['spans'][1:]):
                refs[f'D{k}{chr(97+j)}']=reference(h,s)
    if REVISED:return refs
    for c in f['ranked']:
        if 'previous' in c['lead']:
            hit=next(h for path in b['paths'] for h in path['kept'] if h['key']==c['lead']['source'])
            refs.setdefault('P1',reference(hit))
    return refs

def known_pages():
    f,_=R['checked']('expansion')
    with zipfile.ZipFile(f) as z:
        panel=json.loads(z.read('panel.json'))
    source=ROOT/'archive-workbench-independent-labels-20261210.json'
    assert R['sha'](source.read_bytes())==panel['source_hash']
    photos={c['inventory']:c['issue']+'-p%03d'%c['crop_source']['page'] for c in json.loads(source.read_text())['cases']}
    assert len(photos)==38
    assert all(photos[t['inventory']]==t['target'] for t in panel['questions'] if t['cohort']!='fresh')
    return photos

def page_ids(hits):
    return {p for h in hits for p in re.findall(r'WFS-\d{4}-\d+-p\d{3}',h['leaf'])}

SCREEN_RULE=('Judge each offered addition on its own with the frozen answer and direct passages. '
    'Check the suggested anchor and cite it when it supports the connection. '
    'For a supplemental source cite both the direct anchor and the matching intermediate. '
    'N=new detail with exact subject, role and date connection beyond the direct evidence. '
    'K=independent corroboration, C=useful historical context, D=duplicate, U=unrelated, ?=uncertain. '
    'Do not infer identity or photo matches. For N/K/C give an exact quote and a conservative German sentence.')

def assessed_source(alias, offered, label, answer, d, b, common, ids):
    """Check only the current method's evidence, even for an identical pooled passage."""
    h=offered['doc']
    direct={ids[v['key']] for v in d['hits'][:10]}
    refs=dict(common)
    required=[]
    reasons=[]
    lead=offered.get('lead')
    if lead:
        required.append(anchor_alias(d,lead))
        if is_second(offered):
            parent=next(x for branch in b['paths'] for x in branch['kept'] if x['key']==lead['source'])
            if ids[parent['key']] in direct or ids[parent['key']]==ids[h['key']]:
                reasons.append('repeated intermediate source')
            if parent['revision']!=lead['revision'] or parent['correction']!=lead['correction'] or (
                    excerpt(parent),parent['spans'][0]['start'])!=(lead['context'],lead['offset']):
                raise ValueError('Intermediate span changed')
            required.append('X'+alias)
            refs['X'+alias]=reference(parent)
    citation=cite(h,answer['quote']) if answer else None
    if ids[h['key']] in direct:reasons.append('same underlying source')
    if h['kind'] in UNTRUSTED:reasons.append('non-source')
    if label in 'NKC' or answer:
        if not citation:reasons.append('untraceable quote')
        cited=answer['refs'] if answer else []
        if any(k not in refs or refs[k]['kind'] in UNTRUSTED for k in cited):
            reasons.append('unverified bridge')
        if not set(required)<=set(cited):reasons.append('missing bridge')
        if any(near_copy(excerpt(h),excerpt(dh)) for dh in d['hits'][:10]):
            reasons.append('direct reprint')
    return dict(assessed='?' if reasons else label,withheld=reasons,citation=citation,
                required=required,links={k:refs[k] for k in (answer or {}).get('refs',[]) if k in refs},
                proposal_id=sha(dump([source_id(h),lead])))

def adjudicate(data,partial=False):
    priors=read('priors.json')['topics']
    photos=known_pages()
    ids=read('identities.json')
    records=[]
    for i,(t,d,b,f) in enumerate(data):
        ident=t['id']
        start=i//16*16+1
        if not path('screen-%02d.txt'%start).exists() and partial:continue
        if (i%16)==0:
            baseline=answers(start)
            labels,detail=screen(start)
        ans=baseline[ident]
        choices=pool(t,d,f)
        refs=contexts(d,b,f)
        if len(labels[ident])!=len(choices):
            print('Count mismatch',ident,labels[ident],list(choices))
            if partial:continue
            raise ValueError(ident)
        items=[]
        original={ids[h['key']] for h in d['hits'][:10]}
        for (alias,p),label in zip(choices.items(),labels[ident],strict=True):
            answer=detail.get((ident,alias))
            h=p['doc']
            if REVISED:
                for arm,own in p['methods'].items():
                    verdict=assessed_source(alias,own,label,answer,d,b,refs,ids)
                    if verdict['withheld']:print('Withheld',ident,alias,arm,label,verdict['withheld'])
                    items.append(dict(alias=alias,doc=own['doc'],identity=ids[own['doc']['key']],
                        methods={arm:own},label=label,proposal=answer,shared=len(p['methods'])>1,**verdict))
                continue
            citation=cite(h,answer['quote']) if answer else None
            reasons=[]
            if ids[h['key']] in original:
                reasons.append('same underlying source')
            for c in p['methods'].values():
                lead=c.get('lead',{})
                if 'previous' in lead and (ids[lead['source']] in original or ids[lead['source']]==ids[h['key']]):
                    reasons.append('repeated intermediate source')
            if label in 'NK' or answer:
                if not citation:reasons.append('untraceable quote')
                if h['kind'] in UNTRUSTED:reasons.append('non-source')
                if answer and any(k not in refs or refs[k]['kind'] in UNTRUSTED for k in answer['refs']):
                    reasons.append('unverified bridge')
                if label in 'NK' and any(near_copy(excerpt(h),excerpt(dh)) for dh in d['hits'][:10]):
                    reasons.append('direct reprint')
            if reasons:print('Withheld',ident,alias,label,reasons)
            items.append(dict(alias=alias,doc=h,identity=ids[h['key']],methods=p['methods'],label=label,
                              assessed='?' if reasons else label,withheld=reasons,proposal=answer,citation=citation))
        primary='tfa' if t['kind']=='photo' else 'wf-sender'
        outcome={}
        docs={'direct':d['hits'][:10]}
        for arm in ARMS:
            opts=[x for x in items if arm in x['methods']]
            docs[arm]=[x['methods'][arm]['doc'] for x in opts]
            new=[x for x in opts if x['assessed']=='N']
            outcome[arm]=dict(offered=len(opts),new=bool(new),corroborated=any(x['assessed']=='K' for x in opts),
                              cross=any(x['doc']['unit']!=primary for x in new),
                              second=any('previous' in x['methods'][arm].get('lead',{}) for x in new))
        a,c=[outcome[arm]['new'] for arm in ARMS]
        winner='both' if a and c else 'ordinary' if a else 'discovery' if c else 'neither'
        pages={k:page_ids(v) for k,v in docs.items()}
        prior=priors[ident]
        targets=dict(review=set(re.findall(r'WFS-\d{4}-\d+-p\d{3}',dump(prior['verified_reference_source_keys']))),
                      independent={photos[key] for key in t['cases'] if key in photos})
        recovery={k:dict(pages=sorted(v),direct=sorted(v&pages['direct']),
                        **{arm:sorted((v-pages['direct'])&pages[arm]) for arm in ARMS}) for k,v in targets.items()}
        records.append(dict(topic=t,answer=ans,direct=docs['direct'],direct_identities=[ids[h['key']] for h in docs['direct']],contexts=refs,proposals=items,
            outcome=outcome,winner=winner,review=prior,recovery=recovery,
            screening=dict(model=MODEL,prompt=PROMPT,block=start,stimulus_sha256=sha(stimulus(t,d,f,ans)),
                           labels=labels[ident],versions=read('environment.json')['versions']),
            snapshot=read('snapshot.json')['fingerprint']))
        if REVISED:
            records[-1]['screening']['isolated_sha256']=sha(stimulus(t,d,f,ans,True))
            records[-1]['screening']['prompt']=SCREEN_RULE
            for arm in ARMS:
                outcome[arm]['context']=any(x['assessed']=='C' and arm in x['methods'] for x in items)
    print('Screened',len(records),collections.Counter(r['winner'] for r in records))
    return records

if __name__=='__main__' and os.environ['PILOT_TASK']=='recursive_v2screen':
    adjudicate(load_run(),True)


def group(rows):
    wins=collections.Counter(r['winner'] for r in rows)
    out=dict(questions=len(rows),**{k:wins[k] for k in ('neither','both')})
    for arm in ARMS:
        counts=collections.Counter(x['assessed'] for r in rows for x in r['proposals'] if arm in x['methods'])
        side=[r['outcome'][arm] for r in rows]
        out[arm]=dict(wins=wins[arm],empty=sum(not s['offered'] for s in side),labels=dict(sorted(counts.items())),
                      **{k:sum(s[k] for s in side) for k in ('offered','new','corroborated','cross','second')})
        if REVISED:out[arm]['context']=sum(s['context'] for s in side)
    return out

def summary(data,rows):
    groups={k:group([r for r in rows if r['topic']['kind']==k]) for k in ('photo','newspaper')}
    groups['all']=group(rows)
    groups['full_direct']=group([r for r in rows if r['outcome']['ordinary']['offered']==3])
    groups['three_each']=group([r for r in rows if all(r['outcome'][arm]['offered']==3 for arm in ARMS)])
    stats=collections.defaultdict(collections.Counter)
    errors=collections.Counter()
    reject=collections.Counter()
    times=collections.Counter()
    for t,d,b,f in data:
        for stage,branches in [('direct',[dict(lookup=d)]),('first',b['paths']),('second',[f['second']] if f['second'] else [])]:
            for pathdata in branches:
                item=pathdata['lookup']
                times[stage]+=item['seconds']
                errors[stage]+=sum(bool(s['error']) for s in item['searches'])
                reject.update(pathdata.get('rejected',{}))
                for unit,counts in item['stats'].items():stats[unit].update(counts)
    m=lines('models.jsonl')
    extras={}
    if REVISED:
        reuse=read('retained.json')['cache_rows'] if path('retained.json').exists() else 0
        fresh=m[reuse:]
        gates=[gate for _,_,b,f in data for stage in (b,f) for gate in stage.get('gates',[])]
        errors['frequency']=sum(bool(gate['error']) for gate in gates)
        times['frequency']=sum(gate['seconds'] for gate in gates)
        extras=dict(frequency_checks=len(gates),cached_calls=reuse,
                    new_inputs=sum(len(r['texts']) for r in fresh),
                    new_unique=len({s for r in fresh for s in r['texts']}-{s for r in m[:reuse] for s in r['texts']}))
    for item in m[extras.get('cached_calls',0):]:times['CPX '+item['stage']+' '+item['kind']]+=item['wall']
    totals={k:dict(**v,streams=dict(stats[k])) for k,v in read('census.json').items()}
    recovered={}
    for name in ('review','independent'):
        recovered[name]={k:sum(len(r['recovery'][name][k]) for r in rows) for k in ('pages','direct',*ARMS)}
    return dict(**extras,groups=groups,seconds={k:round(v,3) for k,v in times.items()},errors=errors,
        units=totals,post_filter=reject,recovered=recovered,
        direct_fallback=sum(len(d['searches'])>1 for t,d,b,f in data),
        paths=sum(len(b['paths']) for t,d,b,f in data),second=sum(bool(f['second']) for t,d,b,f in data),
        second_offered=sum(any('previous' in c['lead'] for c in f['ranked']) for t,d,b,f in data),
        shared=sum(len({x['alias'] for x in r['proposals'] if x.get('shared',len(x['methods'])==2)}) for r in rows),
        withheld=[(r['topic']['id'],x['alias'],x['label'],x['withheld']) for r in rows for x in r['proposals'] if x['withheld']],
        payloads=sum(len(row['texts']) for row in m),peak_kib=max(row['peak_kib'] for row in m),
        truncated=sum(row.get('truncated',0) for row in m))

def candidate_card(r,arm):
    opts=[x for x in r['proposals'] if arm in x['methods']]
    if not opts:return None,None
    x=min(opts,key=lambda x:('NKCD?U'.index(x['assessed']),not bool(x['citation'])))
    proposal=x['proposal']
    if x['citation'] and not x['withheld']:
        text=proposal['text']
        evidence=[x['citation']]
        for key in proposal['refs']:
            evidence.append(x.get('links',r['contexts'])[key])
    else:
        text='Belegstelle zum Vergleich'
        h=x['doc']
        spans=R['sentences'](excerpt(h))
        quote=next((excerpt(h)[a:b] for a,b in spans if 42<=b-a<=220),excerpt(h)[:180])
        evidence=[reference(h,q=quote)]
        if path('audit-wording.txt').exists():
            for line in path('audit-wording.txt').read_text().splitlines():
                ident,alias,snippet,wording=line.split('|')
                if (ident,alias)==(r['topic']['id'],x['alias']):
                    citation=cite(h,snippet)
                    assert citation,(ident,alias)
                    text=wording
                    evidence=[citation]
    return dict(text=text,evidence=evidence),x['alias']

def audit(rows):
    seed='discovery-audit-'+RUN if REVISED else 'discovery-v2-audit-20261221'
    rng=random.Random(seed)
    selected=[]
    if REVISED:
        # Draw genuine pairs. Prefer subjects that did not appear in the prior audit.
        with zipfile.ZipFile(ROOT/'search-discovery-20261221-evidence.zip') as z:
            seen={c['topic'] for c in json.loads(z.read('audit-key.json'))['cards'].values()}
        paired=[r for r in rows if all(r['outcome'][arm]['offered'] for arm in ARMS)]
        rng.shuffle(paired)
        paired.sort(key=lambda r:r['topic']['id'] in seen)
        for groupname in ('discovery','ordinary','ties'):
            pool=[r for r in paired if r['winner']==groupname or
                  (groupname=='ties' and r['winner'] in ('both','neither'))]
            selected+=pool[:4]
        selected+=[r for r in paired if r not in selected][:12-len(selected)]
    else:
        for groupname in ('discovery','ordinary','ties'):
            pool=[r for r in rows if r['winner']==groupname or
                  (groupname=='ties' and r['winner'] in ('both','neither'))]
            selected+=rng.sample(pool,min(4,len(pool)))
        selected+=rng.sample([r for r in rows if r not in selected],12-len(selected))
    rng.shuffle(selected)
    assert len({r['topic']['kind'] for r in selected})==2
    cards=[]
    hidden={}
    for r in selected:
        ident=sha(seed+r['topic']['id'])[:16]
        sides=list(ARMS)
        rng.shuffle(sides)
        # Expose the same supplementary context on the shared side of the card.
        baseline=[r['contexts']['D%d'%(k+1)] for k in r['answer']['refs']]
        baseline+=[v for k,v in r['contexts'].items() if v not in baseline]
        card=dict(id=ident,question=r['topic']['query']+' – '+r['topic']['goal'],answer=r['answer']['text'],baseline=baseline)
        mapping=dict(topic=r['topic']['id'],group=r['winner'])
        for side,arm in zip(('left','right'),sides):
            card[side],alias=candidate_card(r,arm)
            mapping[side]=dict(arm=arm,alias=alias,new=r['outcome'][arm]['new'])
            if REVISED:
                item=next((x for x in r['proposals'] if x['alias']==alias and arm in x['methods']),None)
                mapping[side].update(label=item['assessed'] if item else '?',
                                     proposal_id=item['proposal_id'] if item else None)
        cards.append(card)
        hidden[ident]=mapping
    if REVISED:
        return runpy.run_path(str(TOOLS/'workbench-discovery-cards.py'))['render_bound'](
            cards,dict(seed=seed,cards=hidden),dict(run=RUN,snapshot=rows[0]['snapshot'],trace=sha(dump(rows))))
    assert any(v['group']=='neither' for v in hidden.values())
    html=runpy.run_path(str(TOOLS/'workbench-discovery-cards.py'))['render'](cards)
    assert html.count('<article data-id=')==12 and '<mark>' in html and 'discovery' not in html
    return html,dict(seed=seed,cards=hidden)

def human_decisions(filename):
    if REVISED:
        score=runpy.run_path(str(TOOLS/'workbench-discovery-cards.py'))['score_bound']
        key=read('audit-key.json')
        if key['run']['run']!=RUN or key['run']['trace']!=sha(dump(lines('trace.jsonl'))):
            raise ValueError('Audit run or evidence changed')
        print(dump(score(key,json.loads(Path(filename).read_text()))))
        return
    mapping=read('audit-key.json')['cards']
    # Legacy exports carry no packet digest. Limit them to the frozen original
    # mapping and keep archival usefulness separate from factual novelty.
    old=ROOT/'search-discovery-20261221-evidence.zip'
    if R['sha'](old.read_bytes())!=B['fixtures']()['historical_bundle']:
        raise ValueError('Legacy archive changed')
    with zipfile.ZipFile(old) as z:
        if mapping!=json.loads(z.read('audit-key.json'))['cards']:
            raise ValueError('Legacy assignment changed')
    export=json.loads(Path(filename).read_text())
    if set(export)!={'answers'}:raise ValueError('Expected original legacy export')
    decisions=export['answers']
    used=set()
    counts=collections.Counter()
    for ans in decisions:
        key=ans['id']
        assert key not in used
        used.add(key)
        card=mapping[key]
        vote=ans['decision']
        assert vote in ('left','right','both','neither','unsure')
        if vote=='unsure':
            counts['unsure']+=1
            continue
        for side in ('left','right'):
            expected=card[side]
            save=vote in ('both',side)
            if not expected['alias']:
                assert not save
                continue
            counts[expected['arm']+('_saved' if save else '_rejected')]+=1
            counts['factual_judgments']+=0
    print(dump(dict(legacy_unbound=True,counts=counts,unreviewed=len(mapping)-len(used))))

if __name__=='__main__' and os.environ['PILOT_TASK']=='recursive_v2audit':
    human_decisions(os.environ['AUDIT_FILE'])


if __name__=='__main__' and os.environ['PILOT_TASK']=='recursive_v2preview':
    data=load_run()
    rows=adjudicate(data,True)
    result=summary(data,rows)
    print(dump({k:v for k,v in result.items() if k!='units'}))
    for r in rows:
        if r['outcome']['discovery']['new']:
            print(r['topic']['id'],r['winner'],[(x['alias'],x['methods']['discovery']['lead']['term'],x['doc']['title'],x['proposal']['text'][:92]) for x in r['proposals'] if x['assessed']=='N' and 'discovery' in x['methods']])
    if len(rows)==95:
        html,key=audit(rows)
        print('Audit sample',[(v['topic'],v['group']) for v in key['cards'].values()],len(html))


def bindings(data):
    ids={}
    with snapshot() as (cur,store):
        for t,d,b,f in data:
            for h in d['hits'][:13]+[c['doc'] for c in f['ranked']]+[h for p in b['paths'] for h in p['kept']]:
                if h['key'] not in ids:
                    row=ar.lookup(h['key'])
                    assert row['revision_hash']==h['revision']
                    ids[h['key']]=identity(row)
    if path('identities.json').exists():
        assert read('identities.json')==ids
    else:save('identities.json',ids)
    print('Physical identity map',len(ids))
if __name__=='__main__' and os.environ['PILOT_TASK']=='recursive_v2identity':
    bindings(load_run())


def report(s,rows,checks):
    g=s['groups']
    a=g['all']
    o=a['ordinary']
    d=a['discovery']
    table=['| Questions | n | Ordinary adds | Discovery adds | Ordinary only | Discovery only | Both | Neither |',
           '|---|---:|---:|---:|---:|---:|---:|---:|']
    for name,title in [('photo','Photo subjects'),('newspaper','Newspaper clues'),('all','All'),
                       ('full_direct','Full control available'),('three_each','Three offered on each side')]:
        v=g[name]
        table.append(f"| {title} | {v['questions']} | {v['ordinary']['new']} | {v['discovery']['new']} | {v['ordinary']['wins']} | {v['discovery']['wins']} | {v['both']} | {v['neither']} |")
    counts=['| Collection | Searchable | Outside text types | Empty text | Inspected hits | Excluded or repeated | Stale or unresolved | Kept |',
            '|---|---:|---:|---:|---:|---:|---:|---:|']
    for unit,v in s['units'].items():
        h=collections.Counter(v['streams'])
        counts.append(f"| {unit} | {v['searchable']:,} | {v['outside_types']:,} | {v['empty']:,} | {h['returned']} | {h['excluded']+h['same_leaf']+h['same_text']+h['short']+h['empty']+h['alternate_representation']} | {h['stale']+h['unresolved']} | {h['kept']} |")
    timed=s['seconds']
    unique=', '.join(r['topic']['id'] for r in rows if r['winner']=='discovery')
    union=o['new']+d['wins']
    text=f"""# Archive discovery v2 · {RUN}

Reading ranks 11–13 supplied a provisional new detail on {o['new']}/95 questions. Following leads did so on {d['new']}/95. Looking at both lists would raise coverage to {union}/95 at up to six additional sources. This union uses both complete lists. Discovery-only questions were {unique or 'none'}.

{chr(10).join(table)}

- Counts include empty runs. Ordinary offered {o['offered']} excerpts and was empty on {o['empty']} questions. Discovery offered {d['offered']} and was empty on {d['empty']}. {s['shared']} identical offered passage(s) received one shared judgment. The fully populated subset is selected by successful retrieval and cannot replace the main comparison.
- Independent corroboration appeared on {o['corroborated']} ordinary and {d['corroborated']} discovery questions. New evidence from a collection other than the subject's origin appeared on {o['cross']} and {d['cross']} respectively. The origin is TFA for photo subjects and WF-Sender for newspaper clues.
- Of {s['paths']} first leads, the search took a further step on {s['second']} questions. Second-hop items entered {s['second_offered']} shortlists and added a supported detail on {d['second']} questions.

## Evidence and limits

The archive-wide run covers {sum(x['searchable'] for x in s['units'].values()):,} records with nonempty searchable text in {len(s['units'])} collections. Replaying all frozen orders, scores and previews reproduced the baseline. All four regression tests passed.

A separate check of current authored reviews found {s['recovered']['review']['pages']} linked source pages. The direct ten recovered {s['recovered']['review']['direct']}, ordinary recovered {s['recovered']['review']['ordinary']} further pages and discovery recovered {s['recovered']['review']['discovery']}. The earlier 38 photo/crop checks yielded {s['recovered']['independent']['pages']} distinct question–page pairs after grouping. Direct recovered {s['recovered']['independent']['direct']}, ordinary added {s['recovered']['independent']['ordinary']} and discovery added {s['recovered']['independent']['discovery']}. These overlap with the reviews. Only an explicit WF page identifier counted. Page recovery alone does not verify a pictured identity or a fact.

## Protocol

- Each original subject had a fixed question before retrieval. Search used only the supplied subjects, with seed photo records excluded. Targets, review links and answers were kept out of query construction. No external model API or catalogue write was used.
- Search called archive_search.text_hits across all units, limit 40 per call, with current corrections and case_preparation._leaf. The literal query produced fewer than 13 usable records for {s['direct_fallback']} questions. For those, the offline runner appended results from an OR of up to three rare subject words, then up to two single terms as needed. It preserved order within each stream. The control was empty on {o['empty']} questions. Both arms used the same saved direct set. This full-index comparison tests the declared fallback, not production ranking or the old panel's hybrid.
- GLiNEREL-72m and deterministic checks examined up to three passages per top-three source. Up to two leads and one subsequent lead were searched. Up to six eligible sources per branch went to Lupe Multilingual Small with the current phrase and sentence. Raw scores across leads selected the top three. OCR, draft transcripts, column mixing and different scores across leads can all mislead.
- Six fresh Codex sessions fixed the answers from direct evidence. Six separate sessions evaluated shuffled, anonymous excerpts using the same evidence format. {MODEL}. No token or cost telemetry was available. Reprints, uncertain matches, generic context and corroboration received no new-detail credit. A source may be relevant to the subject without identifying the particular photograph.
- Replay checked {checks['documents']} document windows and {checks['spans']} original spans, revision and correction bindings, the raw lead and both relation endpoints, all path connections, ranks and verbatim claim quotes. The check proves traceability. It cannot certify the interpretation. Post-screen checks withheld {len(s['withheld'])} suggestions including {sum(label=='N' for _,_,label,_ in s['withheld'])} proposed new details. Aggregate scores remain provisional.
- The paired audit draws four wins per side and four ties from a seeded shuffle, across both cohorts, including rejected proposals. A separate blind wording pass supplied factual summaries for comparison excerpts that lacked a proposed sentence. It changed no labels. Open audit.html locally, then export explicit decisions before closing it. Original links require the local workbench. Score human decisions separately. Unreviewed and unsure items have no human score.

## Coverage and timing

{chr(10).join(counts)}

Counts in the last four columns are repeated hit inspections across all stages, before lead-specific filters. No database error could be attributed to an individual unit. There were {s['errors']['direct']} direct, {s['errors']['first']} first-lead and {s['errors']['second']} second-lead global query errors (OperationalError with a 10-second statement limit). Failed calls were retained. No unit was presumed error-free. Lead filters further excluded {dump(s['post_filter'])}.

Direct lookups took {timed['direct']:.1f} s in aggregate. Additional lookups took {timed['first']+timed['second']:.1f} s. CPX32 model calls took {sum(v for k,v in timed.items() if k.startswith('CPX')):.1f} s including SSH waits, excluding cold starts. Stages overlapped. These are accumulated service times, not end-to-end latency. CPX32 received {s['payloads']} text inputs including repeated passages and derived prompts, {checks['strings']} distinct, under the 10,000 limit. Peak model RSS was {s['peak_kib']/1024:.0f} MiB. Lupe truncated {s['truncated']} pairs.

## Local replay

Run the following command on the original workstation with the matching index, authored heads and retained fixtures. It validates stored inputs and regenerates scores and audit cards in memory, without SSH or new judging.

    bash /home/vladimir/archive-local/source/tools/workbench-discovery.sh verify

To compare explicit decisions after review, pass the downloaded local JSON path.

    bash /home/vladimir/archive-local/source/tools/workbench-discovery.sh audit /absolute/path/to/archiv-entdeckungen-bewertungen.json

The private evidence bundle includes all frozen inputs to the score, model revisions, prompts, trace, anonymous packets, raw judgments, audit key and scripts. Keep the key away from reviewers. The original locally retained expansion, Astra manifest and recursive fixtures remain prerequisites for the frozen regression replay. No new Astra calls were made.
"""
    return text


def outputs():
    data=load_run()
    for start in range(1,96,16):
        ans=answers(start)
        end=min(start+16,96)
        assert path('direct-%02d.txt'%start).read_text()==''.join(direct_block(t,d) for t,d,b,f in data[start-1:end-1])
        for pos in range(start,end,4):
            expected=''.join(stimulus(t,d,f,ans[t['id']]) for t,d,b,f in data[pos-1:min(pos+4,end)-1])
            assert path('blind-%02d.txt'%pos).read_text()==expected
            if REVISED:
                isolated=''.join(stimulus(t,d,f,ans[t['id']],True) for t,d,b,f in data[pos-1:min(pos+4,end)-1])
                packet=path('extra-%02d.txt'%pos)
                assert packet.exists()==bool(isolated)
                if isolated:assert packet.read_text()==isolated
    rows=adjudicate(data)
    html,key=audit(rows)
    results=summary(data,rows)
    assert len(rows)==95 and len(set(r['topic']['query'] for r in rows))==95
    assert sum(len(r['topic']['cases']) for r in rows)==98
    assert all(r['screening']['versions']==B['VERSIONS'] for r in rows)
    tests=regression()
    bindings(data)
    checks=validate_sources(data)
    assert checks['strings']<=10000 and results['payloads']<=10000
    for r in rows:
        for x in r['proposals']:
            if x['assessed'] in 'NK':
                assert x['citation'] and x['citation']['quote'] in x['citation']['text']
                assert x['identity'] not in r['direct_identities']
    results.update(validation=checks,regression=tests)
    if REVISED:
        analysis=runpy.run_path(str(TOOLS/'workbench-discovery-analysis.py'))
        results.update(analysis['analyze'](globals(),data,rows,key))
        narrative=analysis['report'](RUN,results,rows)
    else:
        narrative=report(results,rows,checks)
    return {'trace.jsonl':''.join(dump(r)+'\n' for r in rows),'audit.html':html,
            'audit-key.json':dump(key),'summary.json':dump(results),'report.md':narrative}

def bundle(verify):
    artifacts=outputs()
    files=['snapshot.json','topics.json','direct.jsonl','first.jsonl','follow.jsonl','priors.json',
           'environment.json','census.json','models.jsonl','identities.json']
    files+=['%s-%02d.txt'%(label,start) for label in ('direct','answers','screen','blind')
            for start in range(1,96,4 if label=='blind' else 16)]
    files+=[name for name in ('audit-texts.txt','audit-wording.txt') if path(name).exists()]
    sources=['workbench-'+name for name in ['discovery.py','discovery.sh','discovery-cards.py','discovery-priors.py',
             'recursive-search.py','search-expansion.py','encoder-pilot.py','search-benchmark.py','extraction-probe.py']]
    if REVISED:
        files+=['retained.json','frozen-identities.json','fetches.json','comparison.json','extra-screen.txt']
        files+=['extra-%02d.txt'%n for n in range(1,96,4) if path('extra-%02d.txt'%n).exists()]
        files+=['rank-%02d.txt'%n for n in range(1,96,4)]
        files+=['order-%02d.txt'%n for n in range(1,96,24)]
        sources+=['workbench-discovery-checks.py','workbench-discovery-analysis.py','workbench-shortlist-comparison.py']
    members={name:path(name).read_bytes() for name in files}
    if REVISED:
        for name in ('src/archive_research/web/search_shortlist.py','tests/test_search_shortlist.py',
                     'tests/test_discovery_cards.py'):
            members[name]=(TOOLS.parent/name).read_bytes()
    members.update({'tools/'+name:(TOOLS/name).read_bytes() for name in sources})
    members.update({name:content.encode() for name,content in artifacts.items()})
    bundle=path('evidence.zip')
    if not verify:
        for name,value in artifacts.items():
            dest=path(name)
            if dest.exists():
                assert dest.read_text()==value
            else:
                with dest.open('x') as out:out.write(value)
        manifest=dict(sha256={name:R['sha'](content) for name,content in members.items()},
            fixture_sha256={k:R['sha']((ROOT/('search-'+k+'-20261221-evidence.zip')).read_bytes())
                            for k in ('expansion','recursive','astra')},model=MODEL,prompt=SCREEN_RULE if REVISED else PROMPT,
            rubric='N new, K independent corroboration, C context, D duplicate, U unrelated, ? uncertain. Cite aliases with a continuous verbatim quote and cautious German sentence. No inferred identity, roles, dates or unseen image matches.',
            mapping='aliases in trace.jsonl bind to full revision, source and passage. Offsets count Unicode characters.')
        with zipfile.ZipFile(bundle,'x',compression=zipfile.ZIP_DEFLATED) as z:
            for name,value in members.items():z.writestr(name,value)
            z.writestr('manifest.json',dump(manifest))
    with zipfile.ZipFile(bundle) as z:
        manifest=json.loads(z.read('manifest.json'))
        # The original private bundle predates separating its subjects and study
        # notes from the scripts. Pin that exact archive, verify its old source
        # and narrative in place, and independently regenerate every data file.
        if REVISED:
            assert manifest['prompt']==SCREEN_RULE and manifest['model']==MODEL
            assert set(manifest['sha256'])==set(members)
        if verify and RUN=='20261221':
            assert R['sha'](bundle.read_bytes())==B['fixtures']()['historical_bundle']
            for name in sources:
                members['tools/'+name]=z.read('tools/'+name)
            members['report.md']=z.read('report.md')
            artifacts['report.md']=members['report.md'].decode()
        assert set(z.namelist())==set(members)|{'manifest.json'} and z.testzip() is None
        for name,content in members.items():
            assert z.read(name)==content and R['sha'](content)==manifest['sha256'][name],name
        for k,digest in manifest['fixture_sha256'].items():
            assert R['sha']((ROOT/('search-'+k+'-20261221-evidence.zip')).read_bytes())==digest
        for name,value in artifacts.items():
            assert path(name).read_text()==value
    assert all((path(name).stat().st_mode & 0o077)==0 for name in [*files,*artifacts,'evidence.zip'])
    print('Verified replay and bundle',len(members),'members plus manifest, 95 scores and 12 cards')
    print(dump(json.loads(artifacts['summary.json'])['groups']['all']))

if __name__=='__main__' and os.environ['PILOT_TASK'] in ('recursive_v2publish','recursive_v2verify'):
    bundle(os.environ['PILOT_TASK']=='recursive_v2verify')

if __name__=='__main__' and os.environ['PILOT_TASK']=='recursive_v2test':
    regression()

def replay_fetches(data):
    """Measure raw hit coverage independently after the methods have frozen."""
    cache={}
    checks=[]
    with snapshot() as (cur,store):
        for t,d,b,f in data:
            for branch in b['paths']+([f['second']] if f['second'] else []):
                log=branch['lookup']
                assert len(log['searches'])==1
                rec=log['searches'][0]
                query=rec['q']
                if rec['error']:
                    checks.append(dict(id=t['id'],query=query,error=rec['error'],hits=[]))
                    continue
                if query not in cache:
                    with transaction.atomic(using='workbench'):
                        hits=ar.text_hits(query,unit='',limit=40)
                    cache[query]=[dict(key=h['key'],leaf=dump(cp._leaf(h))) for h in hits]
                assert len(cache[query])==rec['raw'],(t['id'],query)
                assert {h['key'] for h in branch['kept']}<= {h['key'] for h in cache[query]} or all(
                    h['leaf'] in {v['leaf'] for v in cache[query]} for h in branch['kept'])
                checks.append(dict(id=t['id'],query=query,error=None,hits=cache[query]))
    with snapshot():pass
    if not path('fetches.json').exists():save('fetches.json',checks)
    assert checks==read('fetches.json')
    print('Verified replay of raw hit counts and kept sources',len(checks))

if __name__=='__main__' and os.environ['PILOT_TASK']=='recursive_v2fetches':
    replay_fetches(load_run())
