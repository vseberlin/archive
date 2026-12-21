"""Blinded reranking of the frozen search expansion. No network or database access."""
import hashlib
import json
import runpy
import os
from pathlib import Path
import random
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[2] / 'retained'
SOURCE = ROOT / 'search-expansion-20261221-evidence.zip'
PREFIX = 'search-astra-20261221-'
LETTERS = 'ABCDEFGHIJ'
SEED = 122198
METHODS = ('lexical','e5','fusion','winner','reranked','astra_pick','astra')
KS = (1,3,5,10)

def filename(name):
    return ROOT / (PREFIX + name)

def inputs():
    with zipfile.ZipFile(SOURCE) as z:
        hashes=json.loads(z.read('manifest.json'))['sha256']
        def load(name):
            raw=z.read(name+'.json')
            if hashlib.sha256(raw).hexdigest()!=hashes[name+'.json']:
                raise ValueError('Input hash mismatch')
            return json.loads(raw)
        return load('panel'),load('evaluation')['results'],load('audit')['rows']

def packets(panel,rows):
    rng=random.Random(SEED)
    by_query={}
    for i,(q,r) in enumerate(zip(panel['questions'],rows,strict=True)):
        ids=r['first']['fusion']
        assert q['query']==r['query'] and q['target']==r['target']
        assert len(set(ids))==10 and sorted(ids)==sorted(r['first']['reranked'])
        if r['query'] in by_query:
            assert ids==by_query[r['query']]['ids']
        else:
            by_query[r['query']]=dict(ids=ids,cases=[])
        by_query[r['query']]['cases'].append(i)
    order=list(by_query)
    rng.shuffle(order)
    assert len(order)==95 and len(rows)==98
    mapping={}
    packets=[]
    for n,query in enumerate(order,1):
        info=by_query[query]
        ids=rng.sample(info['ids'],10)
        label=f'Q{n:02}'
        mapping[label]=dict(cases=info['cases'],docs=ids)
        packets.append('\n'.join([label+' | '+query]+[
            letter+' | '+json.dumps(panel['docs'][i]['text'],ensure_ascii=False)
            for letter,i in zip(LETTERS,ids,strict=True)])+'\n')
    return mapping,packets

def prepare():
    panel,rows,_=inputs()
    _,texts=packets(panel,rows)
    with filename('blind.txt').open('x') as out:
        out.writelines(texts)
    print(len(texts),'blind queries',sum(len(t) for t in texts),'characters')


def read_orders(text,mapping):
    orders={}
    for line in text.splitlines():
        if not line.strip():
            continue
        key,order=line.split()
        if key not in mapping or key in orders or sorted(order)!=list(LETTERS):
            raise ValueError(f'Invalid response for {key}')
        orders[key]=order
    if set(mapping)!=set(orders):
        raise ValueError(f'Missing cases {sorted(set(mapping)-set(orders))}')
    return orders

def paired(group,field,left,right,k):
    plus=[]
    minus=[]
    for r in group:
        a=(r[field][left] or 999)<=k
        b=(r[field][right] or 999)<=k
        if a!=b:
            (plus if b else minus).append(r['inventory'])
    return dict(gained=plus,lost=minus,tied=len(group)-len(plus)-len(minus))

def metrics(group,field):
    counts={m:[sum((r[field][m] or 999)<=k for r in group) for k in KS] for m in METHODS}
    comparisons={}
    for left,right in [('fusion','astra'),('reranked','astra'),('winner','astra_pick'),('fusion','astra_pick')]:
        comparisons[left+'->'+right]={str(k):paired(group,field,left,right,k) for k in KS[:3]}
    return dict(size=len(group),counts=counts,paired=comparisons)

def score():
    panel,rows,audit=inputs()
    mapping,texts=packets(panel,rows)
    if ''.join(texts)!=filename('blind.txt').read_text():
        raise ValueError('Blind packet drift')
    orders=read_orders(filename('responses.txt').read_text(),mapping)
    assignments={}
    for label,info in mapping.items():
        ranked=[info['docs'][LETTERS.index(c)] for c in orders[label]]
        for i in info['cases']:
            assignments[i]=(label,ranked)
    docs=panel['docs']
    out=[]
    for i,(r,a) in enumerate(zip(rows,audit,strict=True)):
        label,ranked=assignments[i]
        assert a['id']==r['inventory']
        first=r['first']['fusion']
        assert sorted(first)==sorted(ranked)
        assert len({docs[j]['leaf'] for j in first})==10
        streams={m:r['first'][m] for m in METHODS if m in r['first']}
        streams['astra']=ranked
        streams['astra_pick']=ranked[:1]+[j for j in first if j!=ranked[0]]
        page={}
        passage={}
        for m,ids in streams.items():
            page[m]=next((n for n,j in enumerate(ids,1) if docs[j]['leaf']==r['target']),None)
            if r['cohort']=='fresh':
                passage[m]=next((n for n,j in enumerate(ids,1) if str(j) in a['matching']),None)
                if passage[m] is not None:
                    assert passage[m]==page[m]
            if m in r['first']:
                expected=r['ranks'][m]
                assert page[m]==(expected if expected and expected<=10 else None)
                if passage:
                    assert passage[m]==a['passage_ranks'][m]
        assert all(bool(page[m])==bool(page['fusion']) for m in METHODS[2:])
        assert (page['astra_pick']==1)==(page['astra']==1)
        out.append(dict(inventory=r['inventory'],cohort=r['cohort'],query=r['query'],label=label,
                        target=r['target'],page=page,passage=passage,order=streams))
    groups={k:[r for r in out if r['cohort']==k] for k in ('pilot','extra','fresh')}
    groups['photo'] = out[:38]
    groups['photo_single'] = [r for r in out[:38] if len(mapping[r['label']]['cases'])==1]
    assert [len(g) for g in groups.values()]==[30,8,60,38,34]
    scores={g:metrics(group,'page') for g,group in groups.items()}
    scores['passage']=metrics(groups['fresh'],'passage')
    return dict(source_sha256=hashlib.sha256(SOURCE.read_bytes()).hexdigest(),
                model='gpt-6-astra',effort='high',depths=KS,methods=METHODS,
                mapping=mapping,results=out,scores=scores)

def evaluate(verify=False):
    data=score()
    if verify:
        assert json.loads(filename('evaluation.json').read_text())==json.loads(json.dumps(data))
        print('Replayed all cases and verified ratings against frozen data')
    else:
        with filename('evaluation.json').open('x') as out:
            json.dump(data,out,ensure_ascii=False)
    for k,s in data['scores'].items():
        print(k,s['size'],s['counts'])
        for pair in ('fusion->astra','reranked->astra','winner->astra_pick'):
            print(pair,[(len(v['gained']),len(v['lost']),v['tied']) for v in s['paired'][pair].values()])


def leads(verify=False):
    panel,rows,audit=inputs()
    mapping,texts=packets(panel,rows)
    topics=''.join(t.splitlines()[0]+'\n' for t in texts)
    if not verify and not filename('topics.txt').exists():
        with filename('topics.txt').open('x') as out:
            out.write(topics)
        return
    assert topics==filename('topics.txt').read_text()
    pairs=[s.split(' ',1) for s in filename('terms.txt').read_text().splitlines()]
    assert [k for k,_ in pairs]==list(mapping)
    terms=dict(pairs)
    assert all(2<=len(t.split())<=9 for t in terms.values())
    docs=panel['docs']
    # The standalone replay also runs without an installed archive package.
    module=Path(__file__).resolve().parents[1]/'src/archive_research/web/search_shortlist.py'
    bm25=runpy.run_path(str(module))['BM25'](docs)
    def search(text):
        return [list(hit) for hit in bm25.search(text)]
    output=[None]*len(rows)
    for label,info in mapping.items():
        subjects=info['cases']
        lists={'original':search(rows[subjects[0]]['query']),'astra_terms':search(terms[label])}
        for n in subjects:
            page={}
            passage={}
            for name,ids in lists.items():
                page[name]=next((j for j,(idx,_) in enumerate(ids,1) if docs[idx]['leaf']==rows[n]['target']),None)
                if rows[n]['cohort']=='fresh':
                    passage[name]=next((j for j,(idx,_) in enumerate(ids,1) if str(idx) in audit[n]['matching']),None)
            output[n]=dict(label=label,inventory=rows[n]['inventory'],cohort=rows[n]['cohort'],
                           page=page,passage=passage,terms=terms[label],rankings=lists)
    groups={k:[r for r in output if r['cohort']==k] for k in ('pilot','extra','fresh')}
    groups['photo']=output[:38]
    groups['passage']=groups['fresh']
    summary={}
    for group,items in groups.items():
        field='passage' if group=='passage' else 'page'
        counts={m:[sum((r[field][m] or 999)<=k for r in items) for k in KS] for m in ('original','astra_terms')}
        changes={str(k):paired(items,field,'original','astra_terms',k) for k in KS}
        summary[group]=dict(counts=counts,changes=changes)
        print(group,counts,'@3 gains/losses',len(changes['3']['gained']),len(changes['3']['lost']))
    result=dict(scores=summary,results=output)
    if verify:
        assert json.loads(filename('retrieval.json').read_text())==result
    else:
        with filename('retrieval.json').open('x') as out:
            json.dump(result,out,ensure_ascii=False)

def verify():
    evaluate(True)
    leads(True)

if __name__=='__main__':
    os.umask(0o077)
    if not __debug__:
        raise RuntimeError('Assertions required')
    {'prepare':prepare,'evaluate':evaluate,'leads':leads,'verify':verify}[sys.argv[1]]()
