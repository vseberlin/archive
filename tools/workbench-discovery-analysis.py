"""Paired, descriptive diagnostics for the private archive discovery replay."""
import collections
import json
import runpy
import zipfile


def paired(comparison):
    # Credit at most once per question, even with multiple inventory targets.
    results=[r for r in comparison['results'] if r['kind']=='photo']
    out={}
    for metric in ('top1','top3','in_ten','previous_visible'):
        a,b=[{r['id'] for r in results if r[method][metric]} for method in ('lupe','astra')]
        out[metric]=dict(lupe=len(a),astra=len(b),lupe_only=len(a-b),astra_only=len(b-a))
    assert len({r['id'] for r in results})==35
    return out


def original(v,rows):
    """Check baseline bytes and measure label stability on identical control passages."""
    R=v['R']
    old=v['ROOT']/'search-discovery-20261221-evidence.zip'
    retained=v['read']('retained.json')
    assert R['sha'](old.read_bytes())==retained['archive']==v['B']['fixtures']()['historical_bundle']
    with zipfile.ZipFile(old) as z:
        for name,digest in retained['inputs'].items():
            frozen=z.read(name)
            content=v['path']('frozen-identities.json' if name=='identities.json' else name).read_bytes()
            if name=='models.jsonl':
                assert len(frozen.splitlines())==retained['cache_rows']
                content=b''.join(content.splitlines(True)[:retained['cache_rows']])
            assert R['sha'](frozen)==digest and frozen==content,name
        previous=[json.loads(line) for line in z.read('trace.jsonl').splitlines()]
        prior_cards={c['topic'] for c in json.loads(z.read('audit-key.json'))['cards'].values()}
    control={}
    exposed=[]
    collisions=[]
    used=[]
    transitions=collections.Counter()
    for before,after in zip(previous,rows,strict=True):
        assert before['topic']==after['topic'] and before['answer']==after['answer']
        ident=after['topic']['id']
        if 'P1' in before['contexts']:exposed.append(ident)
        for p in before['proposals']:
            for method,c in p['methods'].items():
                if v['source_id'](c['doc'])!=v['source_id'](p['doc']):collisions.append(ident)
                if p['assessed'] in 'NK':
                    if 'P1' in p['proposal']['refs']:used.append(ident)
                    assert v['cite'](c['doc'],p['proposal']['quote'])
        def assignments(row):
            return {v['source_id'](p['methods']['ordinary']['doc']):p['assessed']
                    for p in row['proposals'] if 'ordinary' in p['methods']}
        left,right=assignments(before),assignments(after)
        assert left.keys()==right.keys()
        transitions.update(left[k]+' to '+right[k] for k in left)
        control[ident]=('both' if 'N' in right.values() else 'old_only') if 'N' in left.values() else (
            'new_only' if 'N' in right.values() else 'neither')
    return dict(control=control,stability=collections.Counter(control.values()),labels=transitions,
                exposed=exposed,used=used,collisions=collisions,prior_cards=sorted(prior_cards))


def funnel(v,data,comparison):
    by_id={x['inventory']:x for x in comparison['results']}
    fetches=iter(v['read']('fetches.json'))
    rows=[]
    for t,d,b,f in data:
        raw=[]
        kept=[]
        errors=[]
        branches=b['paths']+([f['second']] if f['second'] else [])
        for branch in branches:
            rec,=branch['lookup']['searches']
            check=next(fetches)
            assert (t['id'],rec['q'],rec['error'])==(check['id'],check['query'],check['error'])
            assert len(check['hits'])==rec.get('raw',0)
            if rec['error']:errors.append(rec['error'])
            raw.extend(check['hits'])
            kept.extend(branch['kept'])
            assert all(any(h['key']==hit['key'] or h['leaf']==hit['leaf'] for hit in check['hits'])
                       for h in branch['kept'])
        for inv in t['cases']:
            case=by_id[inv]
            assert t['kind']==case['kind']
            target=case['target']
            def hit(docs):
                return target in v['page_ids'](docs)
            rows.append(dict(id=t['id'],inventory=inv,kind=t['kind'],target=target,
                direct=hit(d['hits'][:10]),ordinary=hit(d['hits'][10:13]),
                lead=bool(b['paths']),error=bool(errors),fetched=hit(raw),kept=hit(kept),
                ranked=hit([c['doc'] for c in f['ranked']]),
                direct_error=any(s['error'] for s in d['searches'])))
    assert next(fetches,None) is None and len(rows)==len(by_id)==98
    def totals(group):
        misses=[r for r in group if not r['direct']]
        return dict(total=len(group),missing=len(misses),**{k:sum(r[k] for r in misses)
                    for k in ('lead','fetched','kept','ranked','ordinary','error','direct_error')})
    groups={k:totals([r for r in rows if k=='all' or r['kind']==k]) for k in ('photo','newspaper','all')}
    # Earlier panel stored branch additions, not unfiltered search hits.
    panel=[]
    with zipfile.ZipFile(v['R']['checked']('recursive')[0]) as z,zipfile.ZipFile(v['R']['checked']('expansion')[0]) as p:
        docs=json.loads(p.read('panel.json'))['docs']
        for line in z.read('trace.jsonl').splitlines():
            r=json.loads(line)
            if by_id[r['inventory']]['lupe']['in_ten']:continue
            steps=r['arms']['glinerel']['steps']
            def found(indices):
                return any(docs[j]['leaf']==r['target'] for j in indices)
            panel.append(dict(inventory=r['inventory'],target=r['target'],lead=any('lead' in step for step in steps),
                         added=any(found(step['added']) for step in steps),
                         ranked=any(found(step['ranking']['order'][:3]) for step in steps)))
    assert len(panel)==22
    attrition(v,data,rows)
    return dict(groups=groups,records=rows,panel_misses=panel)


def analyze(v,data,rows,key):
    comp=runpy.run_path(str(v['TOOLS']/'workbench-shortlist-comparison.py'))
    comparison=comp['run'](True)
    assert comparison==v['read']('comparison.json')
    previous=original(v,rows)
    cards=list(key['cards'].values())
    return dict(previous=previous,metrics=comparison['metrics'],paired=paired(comparison),
                funnel=funnel(v,data,comparison),sample=collections.Counter(c['group'] for c in cards),
                repeats=sum(c['topic'] in previous['prior_cards'] for c in cards))


def attrition(v,data,records):
    """Repeat only branches for known pages that disappeared before ranking."""
    ids=v['read']('frozen-identities.json')
    fetches=v['read']('fetches.json')
    with v['snapshot']() as (cur,store):
        for t,d,b,f in data:
            cases=[r for r in records if r['id']==t['id'] and not r['direct'] and r['fetched'] and not r['kept']]
            if not cases:continue
            raw=[x for x in fetches if x['id']==t['id']]
            db=v['Retrieval'](cur,store)
            visited={u for h in d['hits'][:10] for u in (h['leaf'],ids[h['key']])}
            prior=[v['excerpt'](h) for h in d['hits'][:10]]
            for branch,x in zip(b['paths']+([f['second']] if f['second'] else []),raw,strict=True):
                if x['error']:continue
                diagnostic={}
                check=v['candidates'](db,t,d,branch['lead'],visited,prior,diagnostic)
                assert check['kept']==branch['kept']
                for hit in x['hits']:
                    for case in cases:
                        if case['target'] in v['page_ids']([hit]):
                            case.setdefault('loss',[]).append(diagnostic.get(hit['leaf'],'pre-filter'))


def report(run,s,rows):
    g=s['groups']
    a=g['all']
    o,d=a['ordinary'],a['discovery']
    sec=s['seconds']
    p=s['previous']
    repeat=p['stability']
    sample=s['sample']
    panel=s['funnel']['panel_misses']
    m=s['metrics']
    pairs=s['paired']
    scores=['| Reference | Lupe | Astra | Lupe only | Astra only |','|---|---:|---:|---:|---:|']
    for kind,metric,title in [('photo','in_ten','Photo page available in ten / 38'),
            ('photo','top1','Photo page first / 38'),('photo','previous_visible','Photo page in previous previews / 38'),
            ('photo','visible','Photo page in revised previews / 38'),
            ('newspaper','in_ten','Newspaper page available in ten / 60'),
            ('newspaper','top1','Newspaper page first / 60'),('newspaper','top3','Newspaper page ranked in three / 60'),
            ('newspaper','visible','Newspaper page visible in three previews / 60'),
            ('newspaper','passage','Matching newspaper passage visible / 60')]:
        v=m[kind][metric]
        scores.append(f"| {title} | {v['lupe']} | {v['astra']} | {len(v['lupe_only'])} | {len(v['astra_only'])} |")
    table=['| Questions | Total | Ranks 11–13 only | Leads only | Both | Neither | Empty 11–13 | Empty leads |',
           '|---|---:|---:|---:|---:|---:|---:|---:|']
    for kind,title in [('photo','Photo'),('newspaper','Newspaper'),('all','All'),('three_each','Three offered by each method')]:
        v=g[kind]
        table.append(f"| {title} | {v['questions']} | {v['ordinary']['wins']} | {v['discovery']['wins']} | {v['both']} | {v['neither']} | {v['ordinary']['empty']} | {v['discovery']['empty']} |")
    funnel=['| Reference | Records | Missing from direct ten | Lead searched | Page fetched | Passed filters | In final three | In ranks 11–13 | Lead query error |',
            '|---|---:|---:|---:|---:|---:|---:|---:|---:|']
    for kind,v in s['funnel']['groups'].items():
        funnel.append(f"| {kind.title()} | {v['total']} | {v['missing']} | {v['lead']} | {v['fetched']} | {v['kept']} | {v['ranked']} | {v['ordinary']} | {v['error']} |")
    second=[x for r in rows for x in r['proposals'] if 'previous' in x['methods'].get('discovery',{}).get('lead',{})]
    losses=', '.join(r['id']+' ('+', '.join(r['loss']).replace('_',' ')+')' for r in s['funnel']['records'] if r.get('loss'))
    units=['| Collection | Searchable records | Hit inspections | Retained before lead filters |',
           '|---|---:|---:|---:|']
    for name,u in s['units'].items():
        units.append(f"| {name} | {u['searchable']:,} | {u['streams'].get('returned',0)} | {u['streams'].get('kept',0)} |")
    return f"""# Archive search · {run}

**Keep the improved shortlist and give photos one preview per page.** Astra led on first place. With three previews, the gain was one photo record and one newspaper passage. Use Lupe as the local baseline and Astra as a comparison for first-place quality. Try one optional follow-up search after direct results. The second step produced no supported addition here.

## Same ten candidates, two rerankers

The frozen panel contained 9,978 excerpts from 14 collections. The improved shortlist combined lexical and multilingual E5 retrieval. Each of the 95 questions had ten distinct pages. Four fresh Codex GPT-6.2 Astra high sessions ranked 950 shuffled excerpts, with scores, targets and catalogue keys withheld. Lupe Multilingual Small used its saved scores. Both received the same candidates. The last two columns count records on which only that reranker succeeded.

{chr(10).join(scores)}

Four photo records shared a question. Counting any target once per photo question, Lupe and Astra placed {pairs['top1']['lupe']} and {pairs['top1']['astra']} first and {pairs['top3']['lupe']} and {pairs['top3']['astra']} in three, out of 35. Only {pairs['in_ten']['lupe']} of 35 had a target in the ten. These are descriptive results from one run. The sample was already used to develop the shortlist.

For photos the three highest distinct pages each get one preview. Newspaper previews retain up to two excerpts from the first page. A matching newspaper excerpt contains at least two five-word sequences from the reference clue that are unique to its page in this panel. That tests passage retrieval. Historical claims require separate evidence.

The previous GLiNEREL run on this panel launched searches for {sum(x['lead'] for x in panel)} of {len(panel)} records missing from the ten. It added {sum(x['added'] for x in panel)} missing target pages before ranking and placed {sum(x['ranked'] for x in panel)} in three. That run retained additions only. Raw search coverage there is unknown.

## Archive-wide follow-up on the same questions

The full index has {sum(u['searchable'] for u in s['units'].values()):,} searchable records in {len(s['units'])} collections. This comparison uses full-text search across collections with the original rare-word fallback for {s['direct_fallback']} questions. It uses a different candidate set from the panel above. The original direct results, answers, and source bindings were frozen. Two questions, Q44 and Q63, had seven usable results apiece. All other questions supplied the first ten plus three ordinary additions.

{chr(10).join(table)}

Ranks 11–13 supplied a provisional new detail for {o['new']}/95 questions from {o['offered']} excerpts. Following leads supplied one for {d['new']}/95 from {d['offered']} excerpts. Reading both lists would cover {o['new']+d['wins']}/95 at up to six additions. The fully populated subset selects for successful retrieval. Keep empty attempts in the main comparison.

- Independent corroboration appeared on {o['corroborated']} ordinary and {d['corroborated']} discovery questions. Useful context appeared on {o['context']} and {d['context']}. These categories can overlap at question level.
- New details from outside the subject collection appeared on {o['cross']} and {d['cross']} questions respectively. The reference collection was TFA for photos and WF-Sender for newspaper clues.
- GLiNEREL-72m and deterministic checks examined up to three passages on each of the top three sources. There were {s['paths']} first searches and {s['second']} second searches. Lupe ranked up to six eligible sources per branch against the lead and its sentence. The best three scores across branches formed the discovery list. Scores from different leads may be poorly calibrated.
- {len(second)} second-hop proposals reached {s['second_offered']} shortlists and added a supported detail on {d['second']} questions. {sum(x['assessed']=='U' for x in second)} were judged unrelated.

### Where known pages disappeared

All columns after the missing count refer to those missing records. The 98 records share 95 questions. Counts use explicit WF page identifiers. Some extraction keys lack a page identifier, so these are lower bounds on identified matches. Errors leave coverage unknown for the affected calls.

{chr(10).join(funnel)}

Raw hits were reconstructed after ranking, with matching counts and retained sources. Replaying the affected branches reproduced the retained lists. The losses before Lupe were {losses or 'none'}. The branch limit was six. The phrase check requires an exact lead in a passage with at least eight tokens. Copy detection also rejects near-duplicates. Test passage selection and deduplication before spending more on reranking.

The 38 photo records yielded {s['recovered']['independent']['pages']} distinct question–page pairs. The direct list identified {s['recovered']['independent']['direct']}, ordinary additions found {s['recovered']['independent']['ordinary']} more and discovery found {s['recovered']['independent']['discovery']} more. Page matches alone cannot identify people in an image.

## How much to trust the judgments

The earlier trace exposed an intermediate passage on {len(p['exposed'])} questions. {len(p['used'])} accepted new-detail or corroboration judgments explicitly cited that passage. We found {len(p['collisions'])} mismatched source assignments. The earlier totals replayed. A latent attribution fault alone cannot explain the change in scores.

Six fresh Codex GPT-6.2 Sol medium sessions judged the shuffled proposals against the frozen answer and direct passages. A separate session reviewed the second-hop proposals with their own intermediate references. Each credited path requires its specific direct anchor and any necessary intermediate. Source, revision, correction, offset and verbatim text determine shared passages. Each method is checked independently. {s['shared']} passages were shared. Validation withheld {len(s['withheld'])} offers, including {sum(label=='N' for _,_,label,_ in s['withheld'])} proposed new details. The conservative reprint rule can also suppress distinct photos with similar descriptions.

**The control changed with the judging protocol.** All {o['offered']} ordinary passages were identical. Of 95 questions, {repeat['both']} received new-detail credit both times, {repeat['old_only']} only previously, {repeat['new_only']} only now and {repeat['neither']} neither time. Of the original positive ordinary excerpts, {p['labels']['N to C']} were now context. The screen, instructions and surrounding evidence changed together. The score change cannot be attributed to retrieval. OCR errors, similar names and related events still require human judgment.

### Blind review

Open the accompanying audit HTML locally. The seeded review has {sample['discovery']} discovery-only wins, {sample['ordinary']} ordinary-only wins and {sample['neither']+sample['both']} ties, drawn from questions with proposals on both sides. {s['repeats']} subjects also appeared in the previous audit. Every card has a fresh assignment. A separate blind pass supplied neutral summaries for excerpts lacking a proposal. It changed no judgments.

Save preference and factual classification are independent and optional. Export the JSON before closing or reloading. The export is bound to this run, the card contents and their side assignments. No earlier votes were applied. This selected sample can expose mistakes but cannot estimate archive-wide precision. Original links require the local workbench.

## Checks and costs

Replay validated {s['validation']['documents']} document windows and {s['validation']['spans']} spans against the read-only workbench, including revisions, corrections, quotations and paths. The four regression cases checked final lead choices including abstention. Technical identifiers preserve suffixes and accept spacing variants. Technical terms qualify at 1–100 matches globally or in the originating collection. Frequency failures are recorded and cause abstention.

| Stage | Accumulated seconds | Errors |
|---|---:|---:|
| Original direct queries, reused | {sec['direct']:.1f} | {s['errors']['direct']} |
| First follow-up | {sec['first']:.1f} | {s['errors']['first']} |
| Second follow-up | {sec['second']:.1f} | {s['errors']['second']} |
| {s['frequency_checks']} frequency checks | {sec['frequency']:.1f} | {s['errors']['frequency']} |

The query limit was ten seconds. Failed queries stayed in the sample. Summed service times exclude review and replay. The isolated CPX32 used {s['new_inputs']} additional text inputs including prompts and repeats, {s['new_unique']} previously unseen. New model calls took {sum(x for k,x in sec.items() if k.startswith('CPX')):.1f} seconds including SSH waits. The index, images, full files and results stayed local. No external model API or catalogue write was used. Codex token and cost telemetry was unavailable.

{chr(10).join(units)}

Hit inspections include repeated results across queries. The private summary contains per-record losses, paired comparisons, errors and label transitions. The evidence ZIP includes the blind packets, frozen scores, judgments, key and scripts. Keep the key and trace away from reviewers.

## Local replay

On the original workstation, with the matching index, authored revisions and retained fixtures, run

    DISCOVERY_RUN={run} bash /home/vladimir/archive-local/source/tools/workbench-discovery.sh verify

To score a new local review export, run

    DISCOVERY_RUN={run} bash /home/vladimir/archive-local/source/tools/workbench-discovery.sh audit /absolute/path/to/archiv-entdeckungen-bewertungen.json

The original run remains available with DISCOVERY_RUN=20261221. Verification uses saved model outputs and makes no SSH calls.
"""
