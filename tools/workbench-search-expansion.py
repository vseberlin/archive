"""Frozen newspaper retrieval comparison. Guarded workbench shell, read only."""
import collections
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import time

from django.db import connections, transaction
from archive_research.web import archive_search as ar

P = runpy.run_path(str(Path(__file__).with_name('workbench-encoder-pilot.py')))
ROOT = P['ROOT']
digest = P['digest']
RUN = os.environ.get('EXPANSION_RUN','20261221')
if not re.fullmatch(r'[0-9A-Za-z_-]{1,48}',RUN):
    raise ValueError('Unsafe run name')
PREFIX = ROOT / ('search-expansion-'+RUN+'-')

def path(name):
    return Path(str(PREFIX)+name+'.json')

def save(name, value):
    with path(name).open('x') as out:
        json.dump(value,out,ensure_ascii=False,allow_nan=False)

def read(name):
    return json.loads(path(name).read_text())

def snapshot(cur):
    result = P['PREVIOUS']['snapshot'](cur)
    cur.execute("SET LOCAL statement_timeout = '60s'")
    return json.loads(json.dumps(result))

def issue(leaf):
    return leaf.rsplit('-p',1)[0]

def sample():
    previous = P['read']('-panel.json')
    used = {issue(d['leaf']) for d in previous['docs'] if d['unit']=='wf-sender'}
    with transaction.atomic(using='workbench'), connections['workbench'].cursor() as cur:
        snap = snapshot(cur)
        assert snap['fingerprint']==previous['snapshot']['fingerprint']
        cur.execute(r"""SELECT record_key,payload->>'page_key',search_text,content_sha256
            FROM workbench.record WHERE unit='wf-sender' AND kind='passage'
            AND record_key>='wf-sender:passage:["caption",'
            AND record_key<'wf-sender:passage:["caption"]'
            AND length(search_text) BETWEEN 105 AND 330
            AND search_text ~* '\m(Fotos?|Bild|Aufnahme|Abbildung)\M'
            ORDER BY md5(record_key || 'expansion21'),record_key LIMIT 3000""")
        leads = []
        for key,leaf,text,rev in cur.fetchall():
            if not leaf or issue(leaf) in used or not re.fullmatch(r'WFS-19\d\d-\d\d-p\d{3}',leaf):
                continue
            used.add(issue(leaf))
            leads.append(dict(source=key,target=leaf,clue=' '.join(text.split()),revision=rev))
            if len(leads)==90:
                break
        transaction.set_rollback(True,using='workbench')
    save('leads',leads)
    print('Candidate leads',len(leads))


def chunks(text):
    text = ' '.join(text.split())
    while text:
        end = len(text) if len(text)<=640 else max(540,text.rfind(' ',540,641))
        yield text[:end]
        text = text[end:].lstrip()

def freeze():
    pilot = P['read']('-panel.json')
    source = ROOT/'archive-workbench-independent-labels-20261210.json'
    assert digest(source.read_bytes())==pilot['source_hash']
    photos = json.loads(source.read_text())['cases']
    qs = [dict(cohort='pilot' if i<30 else 'extra',inventory=c['inventory'],source=c['photo_postgres_key'],
               target=c['issue']+'-p%03d'%c['crop_source']['page'],query=q)
          for i,(c,q) in enumerate(zip(photos,P['PREVIOUS']['fixtures']()['subjects'],strict=True))]
    leads = read('leads')
    prior = {d['leaf'] for d in pilot['docs'] if d['unit']=='wf-sender'}
    blocked = {issue(p) for p in prior}|{issue(q['target']) for q in qs}
    for line in Path(str(PREFIX)+'questions.txt').read_text().splitlines():
        n,query=line.split(' ',1)
        item=leads[int(n)-1]
        assert issue(item['target']) not in blocked
        blocked.add(issue(item['target']))
        qs.append(dict(**item,cohort='fresh',inventory='N'+n,query=query))
    assert len(qs)<=100
    issues = {issue(q['target']) for q in qs}
    docs = [d for d in pilot['docs'] if d['unit']!='wf-sender']
    assert not {d['key'] for d in docs} & {q['source'] for q in qs}
    with transaction.atomic(using='workbench'), connections['workbench'].cursor() as cur:
        snap=snapshot(cur)
        assert snap['fingerprint']==pilot['snapshot']['fingerprint']
        for q in qs[38:]:
            r=ar.lookup(q['source'])
            assert r['revision_hash']==q['revision'] and r['payload']['page_key']==q['target']
            assert ' '.join(r['text'].split())==q['clue']
        cur.execute("""SELECT payload->>'page_key' FROM workbench.record
                 WHERE unit='wf-sender' AND kind='passage'
                 AND record_key>='wf-sender:passage:["native",'
                 AND record_key<'wf-sender:passage:["native"]'
                 ORDER BY record_key""")
        universe=[r[0] for r in cur.fetchall() if r[0]]
        required={p for p in universe if issue(p) in issues}
        empty=[]
        for p in sorted(universe,key=lambda x:(x not in required,x not in prior,digest(x))):
            row=ar.lookup('wf-sender:passage:["native","'+p+'"]')
            assert row and row['payload']['page_key']==p
            parts=list(chunks(row['text']))
            if not parts:
                empty.append(p)
                continue
            if len(docs)+len(parts)>10000:
                assert p not in required
                break
            docs.extend(dict(unit='wf-sender',key=row['key'],leaf=p,fragment=i,text=t,
                             revision=row['revision_hash']) for i,t in enumerate(parts))
        transaction.set_rollback(True,using='workbench')
    docs.sort(key=lambda d:digest(d['key']+str(d['fragment'])))
    leaves={d['leaf'] for d in docs}
    assert required-leaves<=set(empty) and {q['target'] for q in qs}<=leaves
    assert max(len(d['text']) for d in docs)<=640
    save('panel',dict(snapshot=snap,source_hash=pilot['source_hash'],questions=qs,docs=docs,
                      issue_pages=sorted(required),empty=empty))
    print(len(qs),'queries',len(docs),'excerpts',len(leaves),'leaves',len(required),'same issue',len(empty),'empty')

def lexical():
    data=read('panel')
    t=time.monotonic()
    with transaction.atomic(using='workbench'), connections['workbench'].cursor() as cur:
        assert snapshot(cur)['fingerprint']==data['snapshot']['fingerprint']
        values=[d['text'] for d in data['docs']]
        results=[P['lexical'](cur,values,q['query']) for q in data['questions']]
        transaction.set_rollback(True,using='workbench')
    save('lexical',dict(seconds=time.monotonic()-t,scores=results))
    print('Lexical queries',len(results))


ORIGINAL=P['WORKER']
# Retain the checked tokenization, model loading and batch sizes from the pilot.
WORKER=ORIGINAL.split("a=receive()",1)[0]+r'''
a=receive()
queries,docs=a['queries'],a['docs']
t=time.monotonic()
vec,tr=encode(['query: '+q for q in queries]+['passage: '+d for d in docs],'e5')
assert vec.shape==(len(queries)+len(docs),384)
scores=vec[:len(queries)]@vec[len(queries):].T
send(dict(model='e5',seconds=time.monotonic()-t,peak=rss(),clipped=tr,scores=scores.tolist()))
del vec,scores
gc.collect()
import torch
'''+ORIGINAL.split('import torch\n',1)[1].split('a=receive()',1)[0].replace(
    'tok(group,padding=True,','tok(group,padding=True,truncation=True,max_length=512,')+r'''
t=time.monotonic()
spans=berlin(['Angela Merkel besuchte die Deutsche Bank in Berlin.']+queries)
assert [x['text'] for x in spans[0]]==['Angela Merkel','Deutsche Bank','Berlin']
assert [x['label'] for x in spans[0]]==['PER','ORG','LOC']
send(dict(model='queries',seconds=time.monotonic()-t,peak=rss(),spans=spans[1:]))
ids=receive()
t=time.monotonic()
hits=berlin([docs[i] for i in ids]) if ids else []
send(dict(model='mentions',seconds=time.monotonic()-t,peak=rss(),spans=hits))
pool=receive()
t=time.monotonic()
lupe,tr=encode([(queries[i],docs[d]) for i,ls in enumerate(pool) for d in ls],'lupe')
send(dict(model='lupe',seconds=time.monotonic()-t,peak=rss(),clipped=tr,scores=lupe.reshape(-1).tolist()))
'''

def norm(text):
    return ' '.join(re.findall(r'\w+',text.casefold()))

def names(spans):
    return {(s['label'],norm(s['text'])) for s in spans
            if s['label'] in ('PER','LOC') and len(norm(s['text']))>=4}

def entity_ids(docs,queries):
    terms={n for spans in queries for _,n in names(spans)}
    candidates=[]
    for i,d in enumerate(docs):
        text=' '+norm(d['text'])+' '
        if any(' '+n+' ' in text for n in terms):
            candidates.append(i)
    return candidates

def combine(docs,streams):
    first={}
    votes=collections.Counter()
    for stream in streams:
        for i,r in enumerate(stream[:100],1):
            first.setdefault(r['leaf'],r['idx'])
            votes[r['leaf']]+=1/(60+i)
    return P['ranked'](docs,[(idx,votes[k]) for k,idx in first.items()])

def prepare(data,e5,lexical,queries,mentions):
    docs=data['docs']
    found={i:names(spans) for i,spans in zip(mentions['ids'],mentions['spans'],strict=True)}
    frequencies=collections.Counter(pair for pairs in found.values() for pair in pairs)
    rows=[]
    for dense_scores,lex_scores,spans in zip(e5['scores'],lexical['scores'],queries['spans'],strict=True):
        assert len(dense_scores)==len(docs)
        dense=P['ranked'](docs,enumerate(dense_scores))[:100]
        lex=P['ranked'](docs,lex_scores)[:100]
        request=names(spans)
        matched=[(i,sum(1/frequencies[p] for p in sorted(request & v))) for i,v in found.items() if request & v]
        sbb=P['ranked'](docs,matched)
        fusion=combine(docs,[lex,dense])
        plus=combine(docs,[lex,dense,sbb])
        assert fusion==P['fuse'](docs,lex,dense)
        pool=list(dict.fromkeys(r['idx'] for stream in [fusion,plus] for r in stream[:10]))
        rows.append(dict(lexical=lex,e5=dense,sbb=sbb,fusion=fusion,plus=plus,pool=pool))
    return rows

def infer():
    data=read('panel')
    docs=[d['text'] for d in data['docs']]
    queries=[q['query'] for q in data['questions']]
    if len(docs)>10000 or len(queries)>100 or max(map(len,docs))>640 or max(map(len,queries))>180:
        raise ValueError('Outside approved text budget')
    if any(path(k).exists() for k in ('environment','e5','queries','mentions','candidates','lupe')):
        raise FileExistsError('Refusing to overwrite an existing inference run')
    with subprocess.Popen(P['remote_command'](WORKER),stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                          text=True,encoding='utf-8') as p:
        def send(obj):
            print(json.dumps(obj,ensure_ascii=False),file=p.stdin,flush=True)
        def get(model):
            reply=json.loads(p.stdout.readline())
            if reply.get('model')!=model:
                raise ValueError('Unexpected reply')
            print('Received',model,round(reply.get('seconds',0),2),flush=True)
            return reply
        try:
            hello=get(None)
            expected=P['PREVIOUS']['VERSIONS']+P['REVISIONS']
            if [hello['versions'][m] for m in ['ner','lupe','e5','sbb','ner128','ner314']]!=expected:
                raise ValueError('Unexpected model revisions')
            save('environment',hello)
            send(dict(queries=queries,docs=docs))
            e5=get('e5')
            save('e5',e5)
            spans=get('queries')
            save('queries',spans)
            ids=entity_ids(data['docs'],spans['spans'])
            print('SBB candidate count',len(ids),flush=True)
            send(ids)
            mentions=get('mentions')
            mentions['ids']=ids
            save('mentions',mentions)
            rows=prepare(data,e5,read('lexical'),spans,mentions)
            pool=[r['pool'] for r in rows]
            print('Lupe pairs',sum(map(len,pool)),flush=True)
            send(pool)
            save('candidates',rows)
            lupe=get('lupe')
            assert len(lupe['scores'])==sum(map(len,pool))
            save('lupe',lupe)
        finally:
            p.stdin.close()
            if p.wait(timeout=45):
                raise RuntimeError('Model subprocess did not exit cleanly')


METHODS=('lexical','e5','fusion','winner','reranked','sbb','plus','plus_winner')
KS=(1,3,5,10,20,40)
def promote(stream,scores):
    top=sorted(stream[:10],key=lambda r:-scores[r['idx']])
    winner=top[0]
    rest=[r for r in stream if r!=winner]
    out=[winner]+rest
    full=top+stream[10:]
    assert len(out)==len(stream)==len({r['leaf'] for r in stream})
    assert out[1:]==rest and out[10:]==stream[10:]
    assert {r['leaf'] for r in out[:10]}=={r['leaf'] for r in stream[:10]}
    return out,full

def evaluate(verify=False):
    panel=read('panel')
    docs=panel['docs']
    rows=read('candidates')
    assert rows==prepare(panel,read('e5'),read('lexical'),read('queries'),read('mentions'))
    lupe=read('lupe')
    vals=iter(lupe['scores'])
    results=[]
    for q,r in zip(panel['questions'],rows,strict=True):
        scores={i:next(vals) for i in r['pool']}
        r['winner'],r['reranked']=promote(r['fusion'],scores)
        r['plus_winner'],_=promote(r['plus'],scores)
        ranks={}
        first={}
        for m in METHODS:
            ranks[m]=next((i for i,h in enumerate(r[m],1) if h['leaf']==q['target']),None)
            first[m]=[h['idx'] for h in r[m][:10]]
            assert all(docs[h['idx']]['leaf']==h['leaf'] for h in r[m])
        results.append(dict(inventory=q['inventory'],cohort=q['cohort'],query=q['query'],target=q['target'],
                            ranks=ranks,first=first,lupe_scores=scores))
    assert next(vals,None) is None
    def hit(r,m,k):
        return (r['ranks'][m] or 10000)<=k
    summary={}
    frequency=collections.Counter(r['query'] for r in results)
    for cohort in ('pilot','extra','fresh','fresh_without_match','fresh_with_match','extra_unique','photo_unique'):
        group=[r for r in results if r['cohort']==cohort]
        if cohort.startswith('fresh_'):
            group=[r for r in results[38:] if bool(r['first']['sbb'])==(cohort=='fresh_with_match')]
        if cohort in ('extra_unique','photo_unique'):
            group=[r for r in results[30 if cohort=='extra_unique' else 0:38] if frequency[r['query']]==1]
        counts={m:[sum(hit(r,m,k) for r in group) for k in KS] for m in METHODS}
        pairs={}
        for base,new in [('lexical','fusion'),('fusion','winner'),('fusion','plus'),
                         ('winner','plus_winner'),('fusion','reranked'),('lexical','e5')]:
            pairs[base+'>'+new]={k:dict(
                gains=[r['inventory'] for r in group if hit(r,new,k) and not hit(r,base,k)],
                losses=[r['inventory'] for r in group if hit(r,base,k) and not hit(r,new,k)])
                for k in KS}
        summary[cohort]=dict(size=len(group),counts=counts,changes=pairs)
        if cohort in ('pilot','extra','fresh'):
            print(cohort,counts)
    with transaction.atomic(using='workbench'), connections['workbench'].cursor() as cur:
        now=snapshot(cur)
        assert now['fingerprint']==panel['snapshot']['fingerprint']
        transaction.set_rollback(True,using='workbench')
    if verify:
        old=read('evaluation')
        assert list(KS)==old['depths']
        assert json.loads(json.dumps(summary))==old['summary']
        assert json.loads(json.dumps(results))==old['results']
        print('Ranking replay and source fingerprints verified')
    else:
        save('evaluation',dict(depths=KS,summary=summary,results=results,checked=now))


REVIEW=r"""<!doctype html>
<html lang="de"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'none'; base-uri 'none'; form-action 'none'">
<title>Quellenprobe · WF-Sender</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#f6f4ee;color:#192f34;font:17px/1.48 system-ui,sans-serif}
main{width:min(920px,94%);margin:2rem auto}header,.row{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:.65rem}
header{padding-bottom:.9rem;border-bottom:2px solid #134e50}small,header{font-weight:600;letter-spacing:.04em}
h1{font:600 clamp(1.7rem,4vw,2.4rem)/1.2 Georgia,serif;margin:1.5rem 0 1rem}
button{color:#174445;background:white;border:1px solid #749595;border-radius:6px;cursor:pointer;padding:.65rem .95rem;font:inherit}
button:hover,button:focus-visible,button.chosen{color:white;background:#126360}
button:disabled{opacity:.5;pointer-events:none}section{margin:1rem 0;padding:1.25rem;background:#fff;border:1px solid #d5dad4;border-radius:8px}
#passage,#full{white-space:pre-wrap;overflow-wrap:anywhere;font:1.21rem/1.56 Georgia,serif}
#full{max-height:43vh;overflow:auto;background:#faf9f5;padding:1rem}mark{background:#ffefb0}summary{cursor:pointer;color:#16605a}
[hidden]{display:none!important}.muted{color:#486164;font-size:.94rem}footer{margin-top:2rem;border-top:1px solid #aebeb8;padding-top:1rem}
</style>
<main><header><span>WF-SENDER &nbsp; / &nbsp; QUELLENPROBE</span><span id="status"></span></header>
<div id="intro"><h1>Wie schnell finden Sie einen brauchbaren Beleg?</h1>
<p>Öffnen Sie bis zu drei Vorschläge pro Thema. Entscheiden Sie anhand des Textes, ob er das Thema belegt. Bei Bedarf können Sie den ganzen verfügbaren Seitentext lesen. Die Originalbilder sind hier nicht enthalten.</p>
<p>Die Zeit läuft ab Anzeige des Themas. Gemessen werden das erste Öffnen und Ihre Entscheidung. Die nächste Aufgabe beginnt erst nach einem Klick. Ausgeblendete Tabs pausieren die Uhr.</p>
<p>Wählen Sie für zwei Personen unterschiedliche Listen. Jede Person bearbeitet dieselben Themen nur einmal. Die Suchverfahren bleiben bis zum Export verborgen.</p>
<div class="row"><button id="a" class="chosen">Liste A beginnen</button><button id="b">Liste B beginnen</button></div></div>
<div id="task" hidden><h1 id="subject"></h1><div id="options" class="row"></div>
<section id="card" hidden><small id="source"></small><p id="passage"></p>
<details id="details"><summary>Seitentext öffnen</summary><div id="full"></div></details>
<div class="row" style="margin-top:1rem"><button id="good" class="chosen">Ausschnitt belegt das Thema</button>
<button id="elsewhere">Beleg nur an anderer Stelle auf der Seite</button></div></section>
<div class="row" style="margin-top:1.3rem"><button id="miss">Kein Beleg in den drei Vorschlägen</button><button id="skip">Unklar / überspringen</button></div></div>
<div id="rest" hidden><h1 id="restTitle"></h1><div class="row"><button id="undo">Letzte Antwort ändern</button><button class="chosen" id="next">Nächstes Thema</button></div></div>
<footer><div class="row"><button id="export" disabled>Zwischenstand als JSON sichern</button><span class="muted">Lokal · keine Übertragung</span></div>
<p class="muted">Antworten bleiben bis zum Schließen im Arbeitsspeicher. Bitte vor dem Schließen exportieren. Die Datei enthält vertrauliche Prüfdaten. Das Archiv bleibt unverändert.</p></footer></main>
<script id="data" type="application/json">__DATA__</script>
<script>
'use strict';
const $=id=>document.getElementById(id);
const {cases,pages}=JSON.parse($('data').textContent);
let list,arm,current,chosen,start,hiddenAt,events,answers=[];
const elapsed=()=>Math.round((hiddenAt??performance.now())-start);
document.addEventListener('visibilitychange',()=>{
 if($('task').hidden)return;
 if(document.hidden)hiddenAt=performance.now();
 else if(hiddenAt!=null){start+=performance.now()-hiddenAt;hiddenAt=null}
});
function begin(which){
 list=which;$('intro').hidden=true;next();
}
function next(){
 current=cases[answers.length];
 arm=(current.flip ^ list)?'winner':'fusion';
 chosen=null;events=[];hiddenAt=null;
 $('rest').hidden=true;$('task').hidden=false;$('card').hidden=true;
 $('subject').textContent=current.query;
 $('status').textContent=(answers.length+1)+' / '+cases.length;
 $('options').replaceChildren();$('miss').disabled=true;
 current[arm].forEach((_,i)=>{
   const b=document.createElement('button');b.textContent=(i+1)+' · Vorschlag öffnen';
   b.onclick=()=>openHit(i);$('options').append(b)
 });
 start=performance.now();
}
function openHit(i){
 chosen=i;
 const h=current[arm][i],page=pages[h.page];
 events.push({i,ms:elapsed(),action:'open'});
 $('card').hidden=false;$('details').open=false;$('details').hidden=!page.full;
 $('elsewhere').disabled=true;
 $('source').textContent=page.title;$('passage').textContent=page.parts[h.pos];
 $('full').replaceChildren();
 if(page.full)page.parts.forEach((s,j)=>{
   const el=document.createElement(h.pos===j?'mark':'span');el.textContent=s+' ';$('full').append(el);
 });
 Array.from($('options').children).forEach((b,j)=>b.className=i===j?'chosen':'');
 $('miss').disabled=new Set(events.filter(e=>e.action==='open').map(e=>e.i)).size<3;
}
$('details').ontoggle=()=>{
 if(!$('details').open||chosen==null)return;
 events.push({i:chosen,ms:elapsed(),action:'page'});$('elsewhere').disabled=false;
 const mark=$('full').querySelector('mark');if(mark)$('full').scrollTop=mark.offsetTop-$('full').offsetTop;
};
function finish(verdict){
 if($('task').hidden)return;
 const ms=elapsed();
 answers.push({case:current.id,arm,shown:current[arm],events,ms,verdict,
   selection:['excerpt','page'].includes(verdict)?chosen:null});
 $('task').hidden=true;$('rest').hidden=false;$('export').disabled=false;
 $('next').hidden=answers.length===cases.length;
 $('restTitle').textContent=$('next').hidden?'Fertig. Bitte Ergebnisse sichern.':'Antwort erfasst';
}
$('a').onclick=()=>begin(0);$('b').onclick=()=>begin(1);
$('next').onclick=next;$('undo').onclick=()=>{answers.pop();$('export').disabled=!answers.length;next()};
$('good').onclick=()=>finish('excerpt');$('elsewhere').onclick=()=>finish('page');
$('miss').onclick=()=>finish('none');$('skip').onclick=()=>finish('uncertain');
$('export').onclick=()=>{
 const link=document.createElement('a');
 link.href=URL.createObjectURL(new Blob([JSON.stringify({study:'search-expansion-20261221',list,answers},null,2)],{type:'application/json'}));
 link.download='quellenprobe-'+(list?'B':'A')+'-'+answers.length+'.json';link.click();
 setTimeout(()=>URL.revokeObjectURL(link.href),2000)
};
</script></html>"""

def review():
    panel=read('panel')
    results=read('evaluation')['results']
    by_leaf=collections.defaultdict(dict)
    for d in panel['docs']:
        by_leaf[d['leaf']][d['fragment']]=d['text']
    pages={}
    def pack(i):
        d=panel['docs'][i]
        leaf=d['leaf']
        if leaf not in pages:
            is_page=d['unit']=='wf-sender'
            parts=by_leaf[leaf]
            pages[leaf]=dict(full=is_page,title=leaf if is_page else d['unit']+' · Textauszug',
                             parts=[parts[j] for j in range(len(parts))])
        assert pages[leaf]['parts'][d['fragment']]==d['text']
        return dict(page=leaf,pos=d['fragment'],idx=i)
    cases=[]
    frequency=collections.Counter(r['query'] for r in results)
    for group in ('extra','fresh'):
        subset=[r for r in results if r['cohort']==group and frequency[r['query']]==1]
        for i,r in enumerate(sorted(subset,key=lambda x:digest(x['inventory']+'blind'))):
            cases.append(dict(id=r['inventory'],query=r['query'],flip=i%2,
                              **{m:[pack(j) for j in r['first'][m][:3]] for m in ['fusion','winner']}))
    cases.sort(key=lambda c:digest('order'+c['id']))
    assert len({c['query'] for c in cases})==len(cases)==66
    assert all(len(c[m])==3 for c in cases for m in ('fusion','winner'))
    blob=json.dumps(dict(cases=cases,pages=pages),ensure_ascii=False).replace('<',r'\u003c')
    with Path(str(PREFIX)+'review.html').open('x') as out:
        out.write(REVIEW.replace('search-expansion-20261221','search-expansion-'+RUN).replace('__DATA__',blob))
    print(len(cases),'review tasks',len(pages),'sources')


def grams(text,n=5):
    whole=re.sub(r'(?<=\w)[¬-]\s+(?=\w)','',text.casefold())
    words=re.findall(r'\w+',whole)
    return set(zip(*(words[i:] for i in range(n))))

def audit(verify=False):
    panel=read('panel')
    docs=panel['docs']
    results=read('evaluation')['results']
    spans=read('queries')['spans']
    qs=panel['questions']
    # Decide passage relevance independently of any retrieval score.
    cluegrams={q['inventory']:grams(q['clue']) for q in qs if q['cohort']=='fresh'}
    universe=set().union(*cluegrams.values())
    occurs=collections.defaultdict(set)
    locations=collections.defaultdict(list)
    for i,d in enumerate(docs):
        for phrase in grams(d['text']) & universe:
            occurs[phrase].add(d['leaf'])
            locations[phrase].append(i)
    audit_rows=[]
    candidates=read('candidates')
    for pos,(q,r,s) in enumerate(zip(qs,results,spans,strict=True)):
        assert q['inventory']==r['inventory']
        item=dict(id=q['inventory'],eligible=sorted(names(s)),matched=bool(r['first']['sbb']))
        if q['cohort']=='fresh':
            # Report overlap after joining OCR word breaks without changing frozen questions.
            item['shared_four_words']=sorted(grams(q['query'],4)&grams(q['clue'],4))
            item['shared_five_words']=sorted(grams(q['query'])&grams(q['clue']))
            match=collections.Counter()
            for phrase in cluegrams[q['inventory']]:
                if occurs[phrase]=={q['target']}:
                    match.update(locations[phrase])
            good={i:n for i,n in match.items() if n>=2}
            item['matching']=good
            # Offline diagnostic only. Keep page ranks fixed and switch excerpts.
            by_page={h['leaf']:h['idx'] for h in candidates[pos]['e5']}
            item['dense_first']={m:next((j for j,i in enumerate(r['first'][m],1)
                                          if by_page.get(docs[i]['leaf'],i) in good),None)
                                 for m in ('fusion','winner')}
            item['passage_ranks']={m:next((j for j,i in enumerate(r['first'][m],1) if i in good),None)
                                   for m in METHODS}
        audit_rows.append(item)
    metrics={}
    for group in ('pilot','extra','fresh'):
        subset=[item for item,q in zip(audit_rows,qs) if q['cohort']==group]
        metrics[group]=dict(eligible=sum(bool(a['eligible']) for a in subset),
                            matched=sum(a['matched'] for a in subset))
        if group=='fresh':
            metrics[group].update(covered=sum(bool(a['matching']) for a in subset),
                passages={m:[sum((a['passage_ranks'][m] or 999)<=k for a in subset) for k in (1,3,5,10)]
                          for m in METHODS})
    report=dict(rows=audit_rows,metrics=metrics)
    if verify:
        assert json.loads(json.dumps(report))==read('audit')
        print('Passage audit replay verified')
    else:
        save('audit',report)
    print(metrics)


def scale(verify=False):
    pilot=P['read']('-panel.json')
    data=read('panel')
    docs=data['docs']
    old={(d['leaf'],d['text']) for d in pilot['docs']}
    leaves={k for k,_ in old}
    old_ids={i for i,d in enumerate(docs) if (d['leaf'],d['text']) in old}
    same_ids={i for i,d in enumerate(docs) if d['leaf'] in leaves}
    assert len(old_ids)==len(old)==len(pilot['docs'])
    lex=read('lexical')['scores']
    dense=read('e5')['scores']
    output={}
    for name,ids in [('original',old_ids),('same_pages',same_ids),('expanded',set(range(len(docs))))]:
        ranks=[]
        for n,q in enumerate(pilot['questions']):
            a=P['ranked'](docs,[(i,v) for i,v in lex[n] if i in ids])
            b=P['ranked'](docs,[(i,v) for i,v in enumerate(dense[n]) if i in ids])
            streams={'lexical':a,'e5':b,'fusion':P['fuse'](docs,a,b)}
            ranks.append({m:next((j for j,h in enumerate(seq[:100],1) if h['leaf']==q['target']),None)
                          for m,seq in streams.items()})
        counts={m:[sum((r[m] or 999)<=k for r in ranks) for k in KS] for m in ranks[0]}
        output[name]=dict(excerpts=len(ids),sources=len({docs[i]['leaf'] for i in ids}),counts=counts,ranks=ranks)
        print(name,len(ids),counts)
    if verify:
        assert output==read('scale')
    else:
        save('scale',output)


def verify():
    scale(verify=True)
    evaluate(verify=True)
    audit(verify=True)
    panel=read('panel')
    queries=read('queries')['spans']
    mentions=read('mentions')
    assert entity_ids(panel['docs'],queries)==mentions['ids']
    for text,spans in list(zip([q['query'] for q in panel['questions']],queries,strict=True))+list(
            zip([panel['docs'][i]['text'] for i in mentions['ids']],mentions['spans'],strict=True)):
        for span in spans:
            assert text[span['start']:span['end']]==span['text']
    prior=P['read']('-panel.json')
    old={issue(d['leaf']) for d in prior['docs'] if d['unit']=='wf-sender'}
    new={issue(q['target']) for q in panel['questions'][38:]}
    assert len(new)==60 and new.isdisjoint(old)
    assert all(all(a[k]==b[k] for k in ('inventory','source','target','query'))
               for a,b in zip(prior['questions'],panel['questions'][:30],strict=True))
    assert not panel['empty']
    print('Entity offsets and issue exclusions verified')

if __name__=='__main__':
    os.umask(0o077)
    if not __debug__:
        raise RuntimeError('Assertions required')
    if os.environ['PILOT_TASK'].startswith('recursive'):
        runpy.run_path(str(Path(__file__).with_name('workbench-recursive-search.py')),run_name='__main__')
        raise SystemExit(0)
    {'sample':sample,'freeze':freeze,'lexical':lexical,'infer':infer,'evaluate':evaluate,
     'review':review,'scale':scale,'audit':audit,'verify':verify}[os.environ['PILOT_TASK']]()
