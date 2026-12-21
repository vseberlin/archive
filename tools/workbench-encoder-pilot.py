"""Read-only, fixed-panel encoder pilot. Run with the guarded workbench manage shell."""
import collections
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import time

from django.db import connections, transaction
from archive_research.web import case_preparation as cp, archive_search as ar

ROOT = Path(__file__).resolve().parents[2] / 'retained'
RUN = os.environ.get('ENCODER_RUN','20261221')
if not re.fullmatch(r'[0-9A-Za-z_-]{1,48}',RUN):
    raise ValueError('Unsafe run name')
PREFIX = ROOT / ('encoder-pilot-'+RUN)
PREVIOUS = runpy.run_path(str(Path(__file__).with_name('workbench-search-benchmark.py')))
PROBE = PREVIOUS['PROBE']
GRAPH_CASES = (1, 2, 3, 4, 5, 6, 7, 8, 9, 10)
# First ten in the original panel, including ambiguous and missing citations.
CITATION = re.compile(r'\b[HW]F[- ]Sender\s+(?:Nr\.?\s*)?(\d{1,2})\b[^;\n]{0,40}?\b(19\d{2})\b'
                      r'[^;\n]{0,23}?(?:S\.\s*(\d{1,2})\b|(\d{1,2})\.\s*Seite|Titelseite)', re.I)


def digest(s):
    return hashlib.sha256(s.encode() if isinstance(s,str) else s).hexdigest()


def write(name, data):
    with open(str(PREFIX)+name, 'x', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, allow_nan=False)


def read(name):
    return json.loads(Path(str(PREFIX)+name).read_text())


def lexical(cur, passages, query):
    # Disjunctive German full text on the same strings as E5.
    words = list(dict.fromkeys(re.findall(r'[^\W_]{2,}',query.lower())))
    cur.execute("""SELECT n-1, ts_rank_cd(to_tsvector('german',x), websearch_to_tsquery('german',%s),32) s
                   FROM unnest(%s::text[]) WITH ORDINALITY AS p(x,n)
                   ORDER BY s DESC,n""",[' OR '.join(words),passages])
    return [[n,float(s)] for n,s in cur.fetchall() if s>0]


def graph(cur, queries):
    cur.execute("""SELECT record_key,payload->'metadata'->>'title',payload->'metadata'->>'description',
                   content_sha256 FROM workbench.record WHERE unit='tfa' AND kind='catalogue.objects'
                   ORDER BY record_key""")
    cats = cur.fetchall()
    # Do not use the target keys to choose a starting record or to resolve a citation.
    strings = [(t or '')+' '+re.split(r'(?i)Besteller:|(?:HF|WF)[- ]Sender|veröffentlicht',d or '')[0][:190]
               for _,t,d,_ in cats]
    paths = []
    for number in GRAPH_CASES:
        out, seen = [], {}
        for idx,score in lexical(cur,strings,queries[number-1]['query'])[:3]:
            key,_,desc,revision = cats[idx]
            edge = dict(key=key, revision=revision, score=score)
            out.append(edge)
            matches = list(CITATION.finditer(desc or ''))
            if len(matches)!=1:
                edge['stop']='absent or ambiguous explicit page'
                continue
            m = matches[0]
            edge['quote']=m[0]
            issue,year,p1,p2=m.groups()
            page = int(p1 or p2 or 1)
            stem = f'WFS-{year}-{int(issue):02}'
            target = f'{stem}-p{page:03}'
            if target in seen:
                edge.update(page=target,page_revision=seen[target],stop='reused checked page')
                continue
            row=ar.lookup('wf-sender:passage:["native","'+target+'"]')
            src=row['payload'].get('source',{}) if row else {}
            if (not row or row['payload']['page_key']!=target or src.get('page')!=page
                    or src.get('path')!=f'units/wf-sender/export/access/{stem}.pdf'):
                edge['stop']='unresolved PDF leaf'
                continue
            seen[target]=row['revision_hash']
            edge.update(page=target, page_revision=row['revision_hash'], stop='two hops')
        paths.append(dict(number=number, trails=out))
    return dict(catalogue_size=len(cats), paths=paths)


def windows(s):
    text = ' '.join(s.split())
    parts = []
    while text:
        cut = len(text) if len(text)<=640 else max(540,text.rfind(' ',540,641))
        parts.append(text[:cut])
        text = text[cut:].lstrip()
    if len(parts)>16:
        parts = [parts[round(i*(len(parts)-1)/15)] for i in range(16)]
    return [p for p in parts if len(p)>24]


def freeze():
    source=ROOT/'archive-workbench-independent-labels-20261210.json'
    panel=json.loads(source.read_text())['cases'][:30]
    prior=[json.loads(line) for line in (ROOT/'search-benchmark-20261221-inputs.jsonl').read_text().splitlines()]
    subjects=PREVIOUS['fixtures']()['subjects'][:30]
    assert len(panel)==len(subjects)==len(prior)==30
    assert not {c['inventory'] for c in prior} & {c['inventory'] for c in panel}
    questions=[dict(query=q,inventory=r['inventory'],source=r['photo_postgres_key'],
                    target=r['issue']+'-p%03d'%r['crop_source']['page']) for r,q in zip(panel,subjects)]
    pages={q['target'] for q in questions}
    docs=[]
    with transaction.atomic(using='workbench'), connections['workbench'].cursor() as cur:
        snap=PREVIOUS['snapshot'](cur)
        cur.execute("SET LOCAL statement_timeout = '35s'")
        store=cp.caption_review.configured_store()
        assert store and store.backend
        cur.execute("""SELECT payload->>'page_key' FROM workbench.record
                 WHERE unit='wf-sender' AND kind='passage'
                 AND record_key>='wf-sender:passage:["native",'
                 AND record_key<'wf-sender:passage:["native"]'
                 ORDER BY record_key""")
        universe=[r[0] for r in cur.fetchall() if r[0]]
        for stem in sorted({p.rsplit('-p',1)[0] for p in pages}):
            choices=[p for p in universe if p.startswith(stem+'-p') and p not in pages]
            if choices:
                pages.add(min(choices,key=digest))
        for p in sorted(universe,key=digest):
            if len(pages)>=80:
                break
            pages.add(p)
        for p in sorted(pages):
            row=ar.lookup('wf-sender:passage:["native","'+p+'"]')
            assert row and row['payload']['page_key']==p
            for i,text in enumerate(windows(row['text'])):
                docs.append(dict(unit='wf-sender',key=row['key'],leaf=p,fragment=i,text=text,
                                 revision=row['revision_hash']))
        for unit,_,_ in snap['units']:
            if unit=='wf-sender':
                continue
            kind={'tfa':'catalogue.objects','brigadebuecher':'extract.draft_transcript',
                  'paragon':'extract.catalogue_paths'}.get(unit,'extract.ocr')
            cur.execute("""SELECT record_key FROM workbench.record WHERE unit=%s AND kind=%s
                        AND length(search_text)>30 ORDER BY md5(record_key || 'pilot-21') LIMIT 90""",
                        [unit,kind])
            keys=[v[0] for v in cur.fetchall()]
            picked=set()
            for k in keys:
                if len(picked)>=38:
                    break
                row=ar.lookup(k)
                if unit=='tfa':
                    if k in {q['source'] for q in questions}:
                        continue
                    text=(row['payload']['metadata'].get('description') or '')
                    if re.search(r'[HW]F[- ]Sender',text):
                        continue
                else:
                    row=cp._current(row,store)
                    if not row:
                        continue
                    text=row['text']
                parts=windows(text)
                if not parts or parts[0] in picked:
                    continue
                picked.add(parts[0])
                docs.append(dict(unit=unit,key=k,leaf=k,fragment=0,text=parts[0],
                                 revision=row['revision_hash'],correction=row.get('correction')))
        docs.sort(key=lambda d:digest(d['key']+str(d['fragment'])))
        for question in questions:
            assert any(d['leaf']==question['target'] for d in docs)
            question['lexical']=lexical(cur,[d['text'] for d in docs],question['query'])
        paths=graph(cur,questions)
        transaction.set_rollback(True,using='workbench')
    # 25 unfiltered newspaper passages plus 25 enriched for proper names, one per page.
    news=[d for d in docs if d['unit']=='wf-sender' and len(d['text'])>=300]
    chosen=[]
    for mode in ('cue','random'):
        for d in news:
            if len(chosen)>=(25 if mode=='cue' else 50):
                break
            if any(d['leaf']==e['page'] for e in chosen):
                continue
            mark=re.search(r'\b(?:Kolleg(?:in|e|en)|Genoss(?:in|e|en)|Frau|Herr|Dr\.|VEB|Berlin|Koll\.)\s+[A-ZÄÖÜ]',d['text'])
            if mode=='cue' and not mark:
                continue
            start=max(0,mark.start()-75) if mode=='cue' else 0
            text=d['text'][start:start+265]
            if start: text=text.partition(' ')[2]
            if start+265<len(d['text']): text=text.rpartition(' ')[0]
            if len(text)>=130:
                chosen.append(dict(page=d['leaf'],key=d['key'],fragment=d['fragment'],text=text,mode=mode))
    assert len(chosen)==50
    # Give both cue and unfiltered excerpts to the relation models.
    chosen=[x for pair in zip(chosen[:25],chosen[25:],strict=True) for x in pair]
    assert len(docs)+len(chosen)+len(prior)<=2000
    data=dict(snapshot=snap,source_hash=digest(source.read_bytes()),questions=questions,
              docs=docs,graph=paths,ocr=chosen,photos=prior)
    write('-panel.json',data)
    with open(str(PREFIX)+'-reference.txt','x') as out:
        for kind,sample in [('N',chosen),('T',prior)]:
            for n,d in enumerate(sample,1):
                print(f'{kind}{n:02} {d["text"]}',file=out)
    print('Panel',len(docs),collections.Counter(d['unit'] for d in docs),len(pages),len(chosen))

REVISIONS = ["614241f622f53c4eeff9890bdc4f31cfecc418b3","275b15bb082a443701a3752311849988d8880034","5b8448f983c2bc4058ea6359ec67589cd41422b9","9424e1eb432625b356ec73ea701c5d2b31cbc162"]

# Inference sees only short text strings, query subjects, and extractor labels.
# The targets, index, weights of the ranking rule and judgments remain local.
WORKER = r'''
import gc,sys,json,time,resource
from pathlib import Path
import numpy as np
from tokenizers import Tokenizer
import onnxruntime as rt
def send(data):
    print(json.dumps(data,ensure_ascii=False,allow_nan=False),flush=True)
def receive():
    return json.loads(sys.stdin.readline())
def rss():
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
def load(folder):
    opt=rt.SessionOptions()
    opt.intra_op_num_threads=2
    opt.inter_op_num_threads=1
    model=rt.InferenceSession(folder+'/onnx/model_qint8_avx512_vnni.onnx',sess_options=opt,providers=['CPUExecutionProvider'])
    tok=Tokenizer.from_file(folder+'/tokenizer.json')
    tok.enable_truncation(max_length=512)
    tok.enable_padding(pad_id=1 if folder=='e5' else 0, pad_token='<pad>')
    return model,tok
def batches(values,size=8):
    for i in range(0,len(values),size):
        yield values[i:i+size]
def encode(values,folder):
    model,tok=load(folder)
    order=sorted(range(len(values)),key=lambda i:len(str(values[i])))
    outputs=[None]*len(values)
    clipped=0
    for ids in batches(order):
        batch=tok.encode_batch([values[i] for i in ids])
        clipped+=sum(bool(x.overflowing) for x in batch)
        inputs={k:np.asarray([getattr(e,v) for e in batch],dtype=np.int64)
                for k,v in [('input_ids','ids'),('attention_mask','attention_mask')]}
        if folder=='e5':
            inputs['token_type_ids']=np.zeros_like(inputs['input_ids'])
        result=model.run(None,inputs)[0]
        if folder=='e5':
            mask=inputs['attention_mask'][:,:,None]
            result=(result*mask).sum(axis=1)/mask.sum(axis=1)
            result=result/np.linalg.norm(result,axis=1,keepdims=True)
        for i,v in zip(ids,result,strict=True):
            outputs[i]=v
    return np.array(outputs),clipped
versions={f:Path(f,'revision').read_text().strip() for f in ('e5','sbb','ner','ner128','ner314','lupe')}
send(dict(versions=versions,packages=Path('pilot-versions.txt').read_text().splitlines()))
a=receive()
queries,docs=a['queries'],a['docs']
t=time.monotonic()
vec,tr=encode(['query: '+q for q in queries]+['passage: '+d for d in docs],'e5')
assert vec.shape==(len(queries)+len(docs),384)
scores=vec[:len(queries)]@vec[len(queries):].T
send(dict(model='e5',seconds=time.monotonic()-t,peak=rss(),clipped=tr,scores=scores.tolist()))
del vec,scores
pool=receive()
t=time.monotonic()
lupe,tr=encode([(queries[i],docs[d]) for i,ls in enumerate(pool) for d in ls],'lupe')
send(dict(model='lupe',seconds=time.monotonic()-t,peak=rss(),clipped=tr,scores=lupe.reshape(-1).tolist()))
del lupe,docs,queries,a
gc.collect()
import torch
from transformers import BertConfig,BertForTokenClassification,BertTokenizerFast
torch.set_num_threads(2)
torch.set_num_interop_threads(1)
torch.set_grad_enabled(False)
def berlin(texts):
    cfg=BertConfig.from_json_file('sbb/config.json')
    cfg.num_labels=11
    model=BertForTokenClassification(cfg)
    weights=torch.load('sbb/pytorch_model_ep7.bin',map_location='cpu',weights_only=True)
    missing,extra=model.load_state_dict(weights,strict=False)
    assert not missing and set(extra)=={'bert.pooler.dense.weight','bert.pooler.dense.bias'}
    del weights
    model.eval()
    tok=BertTokenizerFast(vocab_file='sbb/vocab.txt',do_lower_case=False)
    # Legacy SBB label map uses sorted BIO labels after UNK. First subword only.
    tags=['UNK','B-LOC','B-ORG','B-PER','I-LOC','I-ORG','I-PER','O','X','CLS','SEP']
    result=[]
    for group in batches(texts):
        inp=tok(group,padding=True,return_offsets_mapping=True,return_tensors='pt')
        offsets=inp.pop('offset_mapping')
        predictions=model(**inp).logits.argmax(-1)
        for j,text in enumerate(group):
            spans=[]
            current=None
            for token,tag,(start,end) in zip(inp.tokens(j),predictions[j].tolist(),offsets[j].tolist()):
                if end<=start: continue
                if token.startswith('##'):
                    if current: current[2]=end
                    continue
                label=tags[tag]
                if '-' not in label:
                    current=None
                elif label.startswith('I-') and current and current[0]==label[2:]:
                    current[2]=end
                else:
                    current=[label[2:],start,end]
                    spans.append(current)
            result.append([dict(label=k,start=s,end=e,text=text[s:e]) for k,s,e in spans])
    return result
a=receive()
t=time.monotonic()
sbb=berlin(['Angela Merkel besuchte die Deutsche Bank in Berlin.']+a['ocr'])
assert [x['text'] for x in sbb[0]]==['Angela Merkel','Deutsche Bank','Berlin']
assert [x['label'] for x in sbb[0]]==['PER','ORG','LOC']
send(dict(model='sbb',seconds=time.monotonic()-t,peak=rss(),predictions=sbb[1:]))
del sbb
gc.collect()
from glinerel_fast import GLiNERel
for name in ['ner','ner128','ner314']:
    t=time.monotonic()
    model=GLiNERel.from_pretrained(name,device='cpu')
    tech=[model.extract(s,entities=a['labels'],relations=a['relations']) for s in a['technical']]
    names=[model.extract(s,entities=['person','location','organization'])['entities'] for s in a['ocr']]
    send(dict(model=name,seconds=time.monotonic()-t,peak=rss(),technical=tech,predictions=names))
    del model,tech,names
    gc.collect()
'''


def ranked(documents, pairs):
    seen=set()
    out=[]
    for idx,score in sorted(pairs,key=lambda p:-p[1]):
        d=documents[idx]
        if d['leaf'] in seen:
            continue
        out.append(dict(leaf=d['leaf'],idx=idx,score=score))
        seen.add(d['leaf'])
    return out


def fuse(documents, lex, dense):
    scores=collections.Counter()
    first={}
    for stream in (lex,dense):
        for rank,hit in enumerate(stream[:100],1):
            leaf=hit['leaf']
            scores[leaf]+=1/(60+rank)
            first.setdefault(leaf,hit['idx'])
    return ranked(documents,[(first[k],v) for k,v in scores.items()])


def remote_command(worker):
    return PREVIOUS['remote_command'](os.environ['BENCH_HOST'], worker)


DE = {'requester':'Besteller des Fotos','department':'Abteilung','equipment type code':'Typenbezeichnung',
      'serial number':'Fabriknummer','manufacturer':'Hersteller','manufacturing process':'Fertigungsverfahren',
      'photographer':'Fotograf','works in':'arbeitet in','manufactured by':'hergestellt von','part of':'Teil von'}
GERMAN_WORKER = r'''
import sys,json,time,resource,gc
from pathlib import Path
from glinerel_fast import GLiNERel
import torch
torch.set_num_threads(2)
torch.set_num_interop_threads(1)
torch.set_grad_enabled(False)
print(json.dumps([Path(f,'revision').read_text().strip() for f in ('ner','ner128','ner314')]),flush=True)
a=json.loads(sys.stdin.readline())
for name in ['ner','ner128','ner314']:
    start=time.monotonic()
    model=GLiNERel.from_pretrained(name,device='cpu')
    tech=[model.extract(s,entities=a['labels'],relations=a['relations']) for s in a['technical']]
    print(json.dumps(dict(model=name,seconds=time.monotonic()-start,technical=tech)),flush=True)
    del model,tech
    gc.collect()
'''


def german():
    data=read('-panel.json')
    texts=[r['text'] for r in data['photos']]+[r['text'] for r in data['ocr'][:30]]+[r[1] for r in PROBE['CASES']]
    assert len(texts)==70
    args=remote_command(GERMAN_WORKER)
    with subprocess.Popen(args,stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True,encoding='utf-8') as p:
        if json.loads(p.stdout.readline())!=[PREVIOUS['VERSIONS'][0],REVISIONS[2],REVISIONS[3]]:
            raise ValueError('Wrong model revisions')
        print(json.dumps(dict(technical=texts,labels=[DE[v] for v in PROBE['LABELS']],
                              relations=[DE[v] for v in PROBE['RELATIONS']])),file=p.stdin,flush=True)
        p.stdin.close()
        result={}
        for name in ('ner','ner128','ner314'):
            reply=json.loads(p.stdout.readline())
            assert reply['model']==name
            result[name]=reply
            print('German',name,round(reply['seconds'],2),flush=True)
        if p.wait(timeout=20):
            raise RuntimeError('Model subprocess did not exit cleanly')
    write('-de.json',result)


def infer():
    data=read('-panel.json')
    docs=data['docs']
    if len(docs)+len(data['ocr'])+len(data['photos'])>2000 or len(data['questions'])>30:
        raise ValueError('Pilot text budget exceeded')
    results={}
    with subprocess.Popen(remote_command(WORKER),stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True,encoding='utf-8') as p:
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
            expected=PREVIOUS['VERSIONS'] + REVISIONS
            if [hello['versions'][m] for m in ['ner','lupe','e5','sbb','ner128','ner314']]!=expected:
                raise ValueError('Unexpected model revisions')
            results['environment']=hello
            send(dict(queries=[q['query'] for q in data['questions']],docs=[d['text'] for d in docs]))
            e5=get('e5')
            pool=[]
            ranking=[]
            for q,v in zip(data['questions'],e5.pop('scores'),strict=True):
                assert len(v)==len(docs)
                dense=ranked(docs,enumerate(v))
                lexical_rank=ranked(docs,q['lexical'])
                fused=fuse(docs,lexical_rank,dense)
                pool.append([r['idx'] for r in fused[:40]])
                ranking.append(dict(lexical=lexical_rank[:100],e5=dense[:100],fusion=fused[:100]))
            send(pool)
            results['e5']=e5
            lupe=get('lupe')
            vals=iter(lupe.pop('scores'))
            for out,ids in zip(ranking,pool,strict=True):
                out['lupe']=ranked(docs,[(i,next(vals)) for i in ids])
                d={}
                for hit in out['fusion'][:1]+out['lupe']:
                    d.setdefault(hit['leaf'],hit)
                out['hybrid']=list(d.values())
            assert next(vals,None) is None
            results.update(lupe=lupe,ranking=ranking)
            write('-ranking.json',results)
            ocr=[s['text'] for s in data['ocr']]
            send(dict(ocr=ocr,technical=[r['text'] for r in data['photos']]+ocr[:30]+[r[1] for r in PROBE['CASES']],
                      labels=PROBE['LABELS'],relations=PROBE['RELATIONS']))
            for model in ['sbb','ner','ner128','ner314']:
                write('-'+model+'.json',get(model))
        finally:
            p.stdin.close()
            try:
                p.wait(timeout=12)
            except subprocess.TimeoutExpired:
                p.terminate()
                p.wait(timeout=8)
    if p.returncode:
        raise RuntimeError('Model subprocess did not exit cleanly')



TECH={'requester':'R','department':'D','equipment type code':'C','serial number':'S',
      'manufacturer':'M','manufacturing process':'P','photographer':'F'}
LINK={'works in':'W','manufactured by':'B','part of':'A'}
NER={'person':'PER','location':'LOC','organization':'ORG'}
RULE={'Besteller':'R','Auftraggeber':'R','Bestellerin':'R','Fotograf':'F',
      'Abteilung':'D','Abteilung (Text)':'D','Hersteller':'M','Tätigkeit':'P',
      'Fabr.-Nr':'S','Fabriknummer':'S','Seriennummer':'S'}


def compare(truth, proposed):
    tp=len(truth & proposed)
    return dict(correct=tp, extra=len(proposed-truth), missed=len(truth-proposed),
                precision=round(tp/max(1,len(proposed)),4), recall=round(tp/max(1,len(truth)),4),
                f1=round(2*tp/max(1,len(truth)+len(proposed)),4))


def sets(ref):
    return {(k,v) for k,values in ref.items() for v in values}


def breakdown(truth,found,classes):
    metrics={'all':compare(truth,found)}
    for group in classes:
        def scope(items):
            return {(k,v) for k,v in items if v.partition(':')[0] in group.split('/')}
        metrics[group]=compare(scope(truth),scope(found))
    for sample in ['N','T']:
        if any(k.startswith(sample) for k,v in truth):
            metrics[sample]=compare({x for x in truth if x[0].startswith(sample)},
                                    {x for x in found if x[0].startswith(sample)})
    return metrics


def evaluate():
    data=read('-panel.json')
    labels=read('-reviewed.json')
    rank=read('-ranking.json')
    methods=('lexical','e5','fusion','lupe','hybrid','lexical_first')
    positions=[]
    for q,out in zip(data['questions'],rank['ranking'],strict=True):
        ranks={}
        by_page={h['leaf']:h for h in out['lupe']}
        top=out['lexical'][:1]
        if top and top[0]['leaf'] in by_page:
            out['lexical_first']=[by_page.pop(top[0]['leaf'])]+list(by_page.values())
        else:
            out['lexical_first']=list(by_page.values())
        for name in methods:
            leaves=[h['leaf'] for h in out[name]]
            assert len(set(leaves))==len(leaves)
            assert all(data['docs'][h['idx']]['leaf']==h['leaf'] for h in out[name])
            ranks[name]=leaves.index(q['target'])+1 if q['target'] in leaves else None
        assert {x['idx'] for x in out['fusion'][:40]}=={x['idx'] for x in out['lupe']}
        assert {x['idx'] for x in out['hybrid']}=={x['idx'] for x in out['lupe']}
        positions.append(dict(inventory=q['inventory'],target=q['target'],ranks=ranks))
    recall={}
    for name in methods:
        recall[name]={}
        for depth in (1,3,5,20,40):
            recall[name][depth]=[i for i,p in enumerate(positions,1) if (p['ranks'][name] or 999)<=depth]
    trails=[]
    with transaction.atomic(using='workbench'), connections['workbench'].cursor() as cur:
        current=PREVIOUS['snapshot'](cur)
        assert current['fingerprint']==data['snapshot']['fingerprint']
        cur.execute("SET LOCAL statement_timeout = '35s'")
        corrected=graph(cur,data['questions'])
        transaction.set_rollback(True,using='workbench')
    for now,before in zip(corrected['paths'],data['graph']['paths'],strict=True):
        assert [x['key'] for x in now['trails']]==[x['key'] for x in before['trails']]
    for path in corrected['paths']:
        i=path['number']
        q=data['questions'][i-1]
        hits=[e for e in path['trails'] if e.get('page')]
        trails.append(dict(number=i,found_source=any(e['key']==q['source'] for e in path['trails']),
                           found_page=any(e['page']==q['target'] for e in hits),
                           path=any(e['page']==q['target'] and e['key']==q['source'] for e in hits),
                           other_pages=[e['page'] for e in hits if e['page']!=q['target']]))
    ntext={f'N{i:02}':s['text'] for i,s in enumerate(data['ocr'],1)}
    ttext={f'T{i:02}':s['text'] for i,s in enumerate(data['photos'],1)}
    texts={**ntext,**ttext}
    assert set(labels['N'])==set(ntext)
    assert set(labels['T'])==set(ttext)|set(list(ntext)[:30])
    truth=sets(labels['N'])
    technical=sets(labels['T'])
    links={x for x in technical if x[1][0] in LINK.values()}
    entities=technical-links
    for k,item in truth|technical:
        assert all(v in texts[k] for v in item.split(':',1)[1].split('|'))
    assert len(positions)==30 and len(trails)==10 and len(ntext)==50 and len(ttext)==30
    named,features,relations,synthetic,performance={},{},{},{},{}
    for model in ('e5','lupe','sbb','ner','ner128','ner314'):
        r=rank[model] if model in ('e5','lupe') else read('-'+model+'.json')
        performance[model]={k:r[k] for k in ('seconds','peak','clipped') if k in r}
        if 'predictions' not in r:
            continue
        found=set()
        for (k,text),pred in zip(ntext.items(),r['predictions'],strict=True):
            for e in pred:
                assert PROBE['bound'](text,e)
                tag=NER.get(e['label'],e['label'])
                found.add((k,tag+':'+e['text']))
        named[model]=breakdown(truth,found,['PER','LOC','ORG'])
        for mode in ('cue','random'):
            ids={k for k in ntext if data['ocr'][int(k[1:])-1]['mode']==mode}
            named[model][mode]=compare({x for x in truth if x[0] in ids},{x for x in found if x[0] in ids})
        if model=='sbb':
            continue
        features[model]=set()
        relations[model]=set()
        for k,pred in zip(list(ttext)+list(ntext)[:30],r['technical'][:60],strict=True):
            for e in pred['entities']:
                assert PROBE['bound'](texts[k],e)
                features[model].add((k,TECH[e['label']]+':'+e['text']))
            for rel in pred['relations']:
                assert all(PROBE['bound'](texts[k],rel[z]) for z in ('head','tail'))
                relations[model].add((k,LINK[rel['label']]+':'+rel['head']['text']+'|'+rel['tail']['text']))
        wanted,got=set(),set()
        for (name,t,expected),pred in zip(PROBE['CASES'],r['technical'][60:],strict=True):
            wanted.update((name,v,s) for v,s in expected)
            got.update((name,e['label'],e['text']) for e in pred['entities'] if PROBE['bound'](t,e))
        synthetic[model]=compare(wanted,got)
    local=set()
    for k in list(ttext)+list(ntext)[:30]:
        for e in cp.description_leads.detailed_candidates(texts[k],cp.vocabulary.terms()):
            label='C' if e['role'].startswith('Kennung') else RULE.get(e['role'])
            if label and e['asserted'] and not e['uncertain'] and e['phrase'] in texts[k]:
                local.add((k,label+':'+e['phrase']))
    features['rules']=local
    detail={m:breakdown(entities,p,['R','D','C','M','S','P','F','R/C']) for m,p in features.items()}
    for m,p in features.items():
        detail[m]['extra_over_rules']=compare(entities-local,p-local)
    de=read('-de.json')
    german_scores={}
    inverse={v:k for k,v in DE.items()}
    for name,r in de.items():
        e_set,link_set=set(),set()
        for k,pred in zip(list(ttext)+list(ntext)[:30],r['technical'][:60],strict=True):
            for e in pred['entities']:
                assert PROBE['bound'](texts[k],e)
                e_set.add((k,TECH[inverse[e['label']]]+':'+e['text']))
            for rel in pred['relations']:
                assert all(PROBE['bound'](texts[k],rel[z]) for z in ('head','tail'))
                link_set.add((k,LINK[inverse[rel['label']]]+':'+rel['head']['text']+'|'+rel['tail']['text']))
        german_scores[name]=dict(entities=breakdown(entities,e_set,['R','D','C','F','M','S','P']),
                                 relations=breakdown(links,link_set,['W','B','A']),
                                 additionally=compare(entities-local,e_set-local))
    output=dict(positions=positions,checked_graph=corrected,german=german_scores,recall=recall,graph=trails,named=named,technical=detail,
                relations={m:breakdown(links,p,['W','B','A']) for m,p in relations.items()},
                synthetic=synthetic,performance=performance,local_predictions=sorted(local),
                script_hash=digest(Path(__file__).read_bytes()))
    write('-evaluation.json',output)
    print('Scored',len(positions),len(trails),len(truth),len(entities),len(links))


if __name__=='__main__':
    os.umask(0o077)
    {'freeze':freeze,'infer':infer,'score':evaluate,'german':german}[os.environ['PILOT_TASK']]()
