"""Private 30-photo benchmark. Run via guarded Django manage shell and runpy.
Only the optional inference subprocess receives text, over an operator-approved
SSH connection. Nothing is adopted. Inputs and outputs are never Git artifacts.
"""
import contextlib
import hashlib
import json
import math
import os
from pathlib import Path
import re
import resource
import runpy
import shlex
import subprocess
import time
import zipfile

from django.db import connections, transaction
from archive_research.web import case_preparation as cp, description_leads as dl

GOAL = 'Welche Vergleichsfotos oder Quellen zeigen dasselbe technische Motiv, eine zugehörige Baugruppe oder dieselbe Produktionsserie?'
METHODS = ('local', 'lupe', 'entities', 'recursive')
VERSIONS = ['34c024bb2ea85326526f6c5d150b9afe8bbe4808', 'b61c95d623db5627c7839911f91b2c9542871de7']
PROBE = runpy.run_path(str(Path(__file__).with_name('workbench-extraction-probe.py')))
ROLES = {'requester': 'Besteller', 'photographer': 'Fotograf', 'department': 'Abteilung',
         'equipment type code': 'Kennung im Text', 'serial number': 'Fabriknummer',
         'manufacturing process': 'Tätigkeit', 'manufacturer': 'Hersteller'}

# In-memory, single-client process. Inputs are never part of command lines or logs.
WORKER = r'''
import sys, json, time, resource
from pathlib import Path
import numpy as np
import onnxruntime as rt
from glinerel_fast import GLiNERel
from tokenizers import Tokenizer
def send(**values):
    print(json.dumps(dict(values, peak_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)), flush=True)
opt=rt.SessionOptions()
opt.intra_op_num_threads=2
opt.inter_op_num_threads=1
session=rt.InferenceSession('lupe/onnx/model_qint8_avx512_vnni.onnx',sess_options=opt,providers=['CPUExecutionProvider'])
tokenizer=Tokenizer.from_file('lupe/tokenizer.json')
tokenizer.enable_truncation(max_length=512)
tokenizer.enable_padding(pad_id=0,pad_token='<pad>')
ner=GLiNERel.from_pretrained('ner',device='cpu')
send(versions=[Path(folder,'revision').read_text().strip() for folder in ('ner','lupe')],
     packages=Path('versions.txt').read_text().splitlines())
for line in sys.stdin:
    msg=json.loads(line)
    start=time.monotonic()
    if msg['kind']=='rank':
        scores=[]
        count=0
        passages=msg['passages']
        for i in range(0,len(passages),8):
            encoded=tokenizer.encode_batch([(msg['query'],p) for p in passages[i:i+8]])
            count+=sum(bool(x.overflowing) for x in encoded)
            inputs={k:np.asarray([getattr(e,attr) for e in encoded],dtype=np.int64)
                    for k,attr in [('input_ids','ids'),('attention_mask','attention_mask')]}
            scores.extend(session.run(['logits'],inputs)[0].reshape(-1).tolist())
        send(value=scores, truncated=count, seconds=time.monotonic()-start)
    elif msg['kind']=='ner':
        send(value=[ner.extract(s,entities=msg['labels'],relations=msg['relations']) for s in msg['texts']],
             seconds=time.monotonic()-start)
    else:
        break
'''


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, allow_nan=False)


def digest(s):
    return hashlib.sha256(s.encode() if isinstance(s, str) else s).hexdigest()


def read_reply(proc):
    import select
    if not select.select([proc.stdout], [], [], 180)[0]:
        raise TimeoutError('No inference response within 180 seconds')
    raw = proc.stdout.readline()
    if not raw:
        raise RuntimeError('Model subprocess stopped')
    return json.loads(raw)


def fixtures():
    """Private benchmark subjects and cases live alongside the frozen inputs."""
    path = Path(__file__).resolve().parents[2] / 'retained' / 'search-fixtures-20261221.json'
    return json.loads(path.read_text(encoding='utf-8'))


def remote_command(host, worker):
    expected = fixtures()['worker_hostname']
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]*', expected):
        raise ValueError('Invalid approved worker hostname')
    if not re.fullmatch(r'[\w.-]+@[\w.-]+', host):
        raise ValueError('Specify user@host for the approved CPX32')
    args = ['ssh', '-T', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes',
            '-o', 'UpdateHostKeys=no', '-o', 'ClearAllForwardings=yes', '-o', 'ForwardAgent=no',
            '-o', 'ForwardX11=no', '-o', 'ConnectTimeout=10', '-o', 'ServerAliveInterval=10',
            '-o', 'ServerAliveCountMax=2', host]
    cmd = ('set -eu; test "$(hostname -s)" = ' + shlex.quote(expected) + '; cd ~/archive-benchmark-20261221; '
           'ulimit -c 0; export OMP_NUM_THREADS=2 OPENBLAS_NUM_THREADS=1 HF_HUB_OFFLINE=1 '
           'HF_HUB_DISABLE_TELEMETRY=1 TOKENIZERS_PARALLELISM=false XDG_CACHE_HOME="$PWD/cache"; '
           'exec nice -n 10 venv/bin/python -B -u -c ' + shlex.quote(worker))
    return args + [cmd]


@contextlib.contextmanager
def engine(host):
    with subprocess.Popen(remote_command(host, WORKER), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          text=True, encoding='utf-8') as proc:
        try:
            hello = read_reply(proc)
            if hello['versions'] != VERSIONS:
                raise ValueError('Unexpected model revisions')

            def call(kind, **data):
                print(encode(dict(kind=kind, **data)), file=proc.stdin, flush=True)
                return read_reply(proc)

            test = call('rank', query='Was misst ein Thermometer?',
                        passages=['Das Thermometer misst die Temperatur.', 'Die Brücke führt über die Spree.'])
            if not test['value'][0] > test['value'][1]:
                raise ValueError('Synthetic ranking control failed')
            check = call('ner', texts=[x[1] for x in PROBE['CASES']], labels=PROBE['LABELS'],
                         relations=PROBE['RELATIONS'])
            hello['synthetic'] = check['value']
            yield call, hello
        finally:
            proc.stdin.close()
            try:
                proc.wait(timeout=12)
            except subprocess.TimeoutExpired:
                proc.terminate()
                proc.wait(timeout=5)


def sample(archive):
    with zipfile.ZipFile(archive) as z:
        cases = json.loads(z.read('ollama-public-cases-20261217.json'))
        rows = json.loads(z.read('qwen-retrieval-20261218.json'))['rows']
    by_id = {r['id']: r for r in rows}
    if not len(cases) == len(rows) == len(by_id) == len({c['id'] for c in cases}) == 30:
        raise ValueError('Unexpected sample')
    for case in cases:
        row = by_id[case['id']]
        record = 'tfa:catalogue.objects:["md:'+case['id']+'"]'
        source = cp.search.lookup(record)
        meta = source['payload']['metadata']
        if (row['revision'] != source['revision_hash'] or row['inventory'] != meta['inventory']
                or meta['description'].replace(' ', '') != case['text'].replace(' ', '')):
            raise ValueError('Source mismatch '+case['id'])
        yield dict(id=case['id'], inventory=row['inventory'], source=record, goal=GOAL,
                   text=case['text'], input_sha256=digest(case['text']), revision=row['revision'],
                   spacing_changed=meta['description'] != case['text'], max_searches=4, max_results=3)


def snapshot(cur):
    cur.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
    cur.execute("SET LOCAL statement_timeout = '6s'")
    cur.execute("SELECT pg_current_snapshot()::text, current_database(), transaction_timestamp()::text")
    snap, db, at = cur.fetchone()
    cur.execute('SELECT unit, imported_at::text, source_counts::text FROM workbench.unit_import ORDER BY unit')
    units = cur.fetchall()
    cur.execute('SELECT stream, head, head_sha256 FROM workbench.authored_stream ORDER BY stream')
    heads = cur.fetchall()
    return dict(snapshot=snap, database=db, at=at, units=units, heads=heads,
                fingerprint=digest(encode([units, heads])))


def leaf(h):
    return encode(cp._leaf(h))


def evidence(h):
    return dict(leaf=leaf(h), record=h['key'], title=h['title'], excerpt=h['excerpt'],
                text_sha256=digest(h['text']), correction=h.get('correction'), matched=h['matched'],
                local_rank=h['rank'], reasons=h['reasons'])


def unique(hits):
    seen = set()
    for hit in hits:
        k = leaf(hit)
        if k not in seen:
            seen.add(k)
            yield hit


def sentence(hit):
    text = hit['excerpt']
    pos = len(hit['before'])
    end = pos+len(hit['matched'])
    stops = [m.end() for m in re.finditer(r'[.!?]\s+', text)
             if not re.search(r'(?:Abt|Nr|Dr|bzw|Fa|ca|Prof)\.\s+$', text[:m.end()], re.I)]
    start = max([0]+[s for s in stops if s <= pos])
    finish = min([len(text)]+[s for s in stops if s >= end])
    return text[start:finish].strip()


def uncertain(s):
    return bool(dl.UNCERTAIN.search(s) or re.search(
        r'\?|\b(?:unbekannt|unleserlich|unklar|nicht|kein\w*|vermutlich|wahrscheinlich|möglicherweise|dürfte)\b', s, re.I))


def accepted(text, result):
    for item in result['entities']:
        label = item['label']
        if label not in ROLES or not PROBE['bound'](text, item):
            continue
        value = item['text'].strip()
        if not cp._usable(value, set()) or uncertain(text[max(0,item['start']-40):item['end']]):
            continue
        if label == 'equipment type code':
            match = dl.CODE.fullmatch(value)
            if not match or not cp._eligible_code(match):
                continue
        if label == 'serial number' and value.isdigit():
            continue
        yield ROLES[label], value


def follow(hits, used, ner):
    pairs = [(h, sentence(h)) for h in hits]
    pairs = [(h, s) for h, s in pairs if h['matched'] in s and not uncertain(s)]
    options = []
    for (hit, quote), output in zip(pairs, ner([s for _,s in pairs]), strict=True):
        match = cp._identity(hit['matched'])
        relations = {}
        for rel in output['relations']:
            if rel['label'] not in PROBE['RELATIONS'] or not all(
                    PROBE['bound'](quote, rel[k]) for k in ('head', 'tail')):
                continue
            for a,b in [('head','tail'), ('tail','head')]:
                if cp._identity(rel[a]['text']) == match:
                    relations[cp._identity(rel[b]['text'])] = rel['label']
        proposals = list(accepted(quote, output))
        proposals.extend(('Kennung im Text', m[0]) for m in dl.CODE.finditer(quote) if cp._eligible_code(m))
        proposals.extend((item['role'],item['phrase']) for item in dl.detailed_candidates(
            quote, cp.vocabulary.terms()) if item['role'] in ('Motiv vor Kennung','Tätigkeit','Berichtstitel')
            and item.get('asserted', True) and not item.get('uncertain'))
        for role, term in proposals:
            ident = cp._identity(term)
            if not cp._usable(term, used) or term not in quote or ident == match or term == hit['title']:
                continue
            link = relations.get(ident)
            # Without an extracted relation require explicit adjacent designation,
            # a labelled assignment, or a connecting phrase between the two spans.
            left,right = sorted((quote.index(term), quote.index(hit['matched'])))
            bridge = quote[left:right]
            if not link:
                earlier = term if left == quote.index(term) else hit['matched']
                gap = bridge[len(earlier):]
                if (left == right or len(bridge) < len(earlier) or len(gap)>90 or
                    not (re.fullmatch(r'[\s,:()/\-]*', gap) or
                         re.search(r'\b(?:Typ|Teil|von|für|mit|zum|zur|in|aus|Besteller|Abteilung|Abt|Hersteller|hergestellt|gehört)\b', gap, re.I))):
                    continue
            options.append(((not link, cp._priority(role,term,'compare'), hits.index(hit)),
                            role, term, dict(parent=hit['key'], quote=quote, matched=hit['matched'],
                                             reason=link or 'literal context')))
    if options:
        return min(options, key=lambda x:x[0])[1:]


def stop_before(term, parent, previous):
    """Reject variants of the same search and unbound sentence co-occurrences."""
    def compact(s):
        return ''.join(s.casefold().split())
    if compact(term) in {compact(q['term']) for q in previous} | {compact(parent['matched'])}:
        return 'spacing-only repeat'
    if parent['reason'] == 'literal context':
        quote = parent['quote']
        left, right = sorted([term, parent['matched']], key=quote.index)
        gap = quote[quote.index(left)+len(left):quote.index(right)]
        if not re.fullmatch(r'\s*(?:(?:Typ|Teil von|von|für|mit|zum|zur|in|aus|hergestellt von)'
                            r'(?:\s+(?:dem|der|den|die|das))?\s+|[:()/\-]\s*)?', gap, re.I):
            return 'weak context'
    return None


def combined(methods):
    """Exploratory ranking using only already selected, independently judged hits."""
    outcome = {}
    for hit in methods['local']['top'][:1] + methods['lupe']['top']:
        outcome.setdefault(hit['leaf'], hit)
    return list(outcome.values())[:3]


def trial(case, store, call):
    begin = time.monotonic()
    text = case['text']
    metadata = {'description': text}
    panel = dl.panel(dict(key=case['source'], unit='tfa',kind='catalogue.objects',
                          revision_hash=case['revision'],payload={'metadata':metadata}))
    leads = list(cp._phrases(panel, []))
    if panel and panel.get('page'):
        leads.insert(0, ('Seitenverweis', panel['page']['phrase']))
    seed = cp.photo_ranking.subject(metadata)
    seen = {case['source']}
    prep = time.monotonic()-begin
    searches, steps, calls = [], {}, []

    def search(role, term, excluded, parent=None):
        start = time.monotonic()
        group = cp._search(term, role, excluded, store, [], seed)
        if role == 'Seitenverweis':
            group['hits'] = [h for h in group['hits'] if h['photo'] and h['kind']=='catalogue.objects'
                and cp._literal(term).search(' '.join((h['payload']['metadata'].get('description') or '').split()))]
        seconds = time.monotonic()-start
        searches.append(dict(role=role, term=term, parent=parent, incomplete=group['incomplete'],
                             seconds=seconds, hits=[evidence(h) for h in group['hits']]))
        return group

    def infer(kind, **kwargs):
        start = time.monotonic()
        reply = call(kind, **kwargs)
        calls.append(dict(kind=kind, wall=time.monotonic()-start, **{k:v for k,v in reply.items() if k!='value'}))
        return reply['value']

    def ner(strings):
        if not strings:
            return []
        return infer('ner', texts=strings, labels=PROBE['LABELS'], relations=PROBE['RELATIONS'])

    def rerank(pool):
        if not pool:
            return [], []
        scores = infer('rank', query=GOAL+'\n'+text,
                       passages=[h['title']+'\n'+h['excerpt'] for h in pool])
        if len(scores)!=len(pool) or not all(map(math.isfinite, scores)):
            raise ValueError('Invalid score vector')
        ordered = sorted(zip(pool, scores), key=lambda x:-x[1])
        return [h for h,_ in ordered[:3]], [dict(record=h['key'], score=s) for h,s in ordered]

    def save(name, top, queries, elapsed, **extra):
        steps[name] = dict(top=[evidence(h) for h in top[:3]], searches=queries,
                           incomplete=sum(searches[q]['incomplete'] for q in queries),
                           seconds=elapsed, **extra)

    groups = [search(role, term, seen) for role,term in cp._select(leads, 'compare')]
    pool = list(unique(h for group in groups for h in group['hits']))
    cp._choose(groups, seen, 'compare')
    shown = [h for g in groups for h in g['hits']]
    branch = cp._branch(groups, {cp._identity(t) for _,t in leads})
    if branch:
        term, origin = branch
        followup = search('Kennung im Texttreffer', term, seen,
                          dict(parent=origin['key'],quote=sentence(origin),matched=origin['matched']))
        pool = list(unique(pool+followup['hits']))
        cp._choose([followup], seen, 'compare')
        shown.extend(followup['hits'])
    local_queries = list(range(len(searches)))
    local_time = time.monotonic()-begin
    save('local',shown,local_queries,local_time)
    start = time.monotonic()
    best, scores = rerank(pool)
    save('lupe',best,local_queries,local_time+time.monotonic()-start,scores=scores)
    start = time.monotonic()
    extracted = ner([text])[0]
    extra = list(accepted(text,extracted))
    opening = list(cp._select(leads+extra,'compare'))[:2]
    used = {cp._identity(t) for _,t in leads+extra}
    first = len(searches)
    groups = [search(role,term,{case['source']}) for role,term in opening]
    pool = list(unique(h for g in groups for h in g['hits']))
    best,scores = rerank(pool)
    save('entities',best,list(range(first,len(searches))),prep+time.monotonic()-start,scores=scores)
    rounds = []
    frontier = best
    stop = 'budget'
    for _ in range(2):
        candidate = follow(frontier, used, ner)
        if not candidate:
            stop = 'no fresh supported phrase'
            break
        role,term,parent = candidate
        reason = stop_before(term, parent, searches[first:])
        if reason:
            stop = reason
            break
        used.add(cp._identity(term))
        group = search(role,term,{case['source'],*(cp._leaf(h) for h in pool)},parent)
        if not group['hits']:
            stop = 'no fresh result'
            break
        pool.extend(group['hits'])
        best,scores = rerank(pool)
        new = {leaf(h) for h in group['hits']}
        frontier = [h for h in best if leaf(h) in new]
        rounds.append(dict(top=[evidence(h) for h in best], scores=scores))
        if not frontier:
            stop = 'no fresh top-three result'
            break
    save('recursive',best,list(range(first,len(searches))),prep+time.monotonic()-start,
         rounds=rounds,stop=stop)
    return dict(case=case, searches=searches, methods=steps, combined=combined(steps),
                calls=calls, extracted=extracted,
                extra=extra, local_peak_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)


def blind(rows):
    pairs = {}
    for row in rows:
        case = row['case']
        for result in row['methods'].values():
            for stage in [result]+result.get('rounds', []):
                for h in stage['top']:
                    token = digest(encode([case['id'],h['leaf']]))[:16]
                    item = pairs.setdefault(token,dict(token=token, id=case['id'], goal=case['goal'],
                                                       description=case['text'], sources=[]))
                    source = {k:h[k] for k in ('record','title','excerpt')}
                    if source not in item['sources']:
                        item['sources'].append(source)
    for token in sorted(pairs):
        item = pairs[token]
        item['sources'].sort(key=encode)
        yield item


def run():
    base = Path(os.environ['BENCH_PREFIX'])
    if not base.is_absolute() or base.parent.resolve() != Path('/home/vladimir/archive-local/retained'):
        raise ValueError('Expected existing private retained directory')
    archive = Path('/mnt/volume/iss-archive-work/tfa/qwen-evidence-20261218.zip')
    os.umask(0o077)
    source = Path(__file__).resolve().parents[1]
    files = [Path(__file__),Path(__file__).with_name('workbench-extraction-probe.py')]
    files += [Path(cp.__file__).with_name(n) for n in ('case_preparation.py','description_leads.py',
              'photo_ranking.py','lead_rules.toml','archive_search.py','caption_review.py','text_evidence.py')]
    manifest = dict(commit=os.environ['BENCH_COMMIT'], code={str(p.relative_to(source)):digest(p.read_bytes()) for p in files},
                    zip_sha256=digest(archive.read_bytes()), statement_timeout_s=6, max_tokens=512,
                    lupe='syntriq/lupe-multilingual-reranker-small ONNX int8', ner='VAGOsolutions/SauerkrautLM-GLiNEREL-72m')
    with engine(os.environ['BENCH_HOST']) as (call, hello), transaction.atomic(using='workbench'), \
            connections['workbench'].cursor() as cur, open(str(base)+'-trace.jsonl','x') as out:
        manifest.update(model_info=hello, index=snapshot(cur))
        store = cp.caption_review.configured_store()
        if not store or not store.backend:
            raise ValueError('Missing correction store')
        cases = list(sample(archive))
        print(encode(manifest),file=out,flush=True)
        with open(str(base)+'-inputs.jsonl','x') as f:
            for case in cases:
                print(encode(case),file=f)
        rows = []
        for n, case in enumerate(cases,1):
            result = trial(case,store,call)
            print(encode(result),file=out,flush=True)
            rows.append(result)
            print('Completed',n,'of',len(cases),flush=True)
        transaction.set_rollback(True,using='workbench')
    with open(str(base)+'-blind.jsonl','x') as f:
        for item in blind(rows):
            print(encode(item),file=f)
    print('Finished',len(rows),'photos',len(list(blind(rows))),'blind pairs')


if __name__ == '__main__':
    run()
