"""Private focused search pilot. Run via guarded Django shell, DISCOVERY_RUN=20261221d.
Phases: collect(), rank(), review(), verify(). Only rank() opens the approved CPU worker.
The prior sample and visual readings are local, frozen inputs. Never edit the catalogue.
"""
import base64
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import zipfile

from django.conf import settings
from django.db import DatabaseError, transaction
from archive_research.web import workbench_search as w, article_reading as aa, caption_review

tools = Path(__file__).resolve().parent
vis = runpy.run_path(str(tools/'workbench-discovery-visual.py'))
v = vis['base']
ar = v['ar']
root = settings.MACHINE['workbench']['research_root']
path, read, save, lines, append, sha, dump = (v[k] for k in ('path','read','save','lines','append','sha','dump'))
if v['RUN'] != '20261221d' or not __debug__:
    raise ValueError('Only the private focused trial with assertions is supported')


def previous(name):
    return v['ROOT']/('search-discovery-20261221c-'+name)


def inputs():
    topics = json.loads(previous('topics.json').read_text())
    old = [json.loads(s) for s in previous('follow.jsonl').read_text().splitlines()]
    used = sorted([t for t,r in zip(topics,old,strict=True) if r['ranked']],key=lambda t:sha(dump(t)))
    result = []
    for t,line in zip(topics,path('focus.txt').read_text().splitlines(),strict=True):
        locator,subject,probes,rules = line.split('|')
        result.append(dict(t,previous=used.index(t)+1 if t in used else None,locator=locator,
                           subject=subject or t['query'],probes=probes.split(';') if probes else [],
                           rules=[s.split('+') for s in rules.split(';') if s]))
    assert len(result)==50 and result[20]['previous']==3
    return sorted(result,key=lambda t:(t['previous']!=3,t['id']))


def layout(pg):
    """Match saved layout to the exact raster and normalize proposal coordinates."""
    with vis['media']._open(root,'wf-sender/'+pg['metadata']['result_archive'],'wf-sender') as fp:
        with zipfile.ZipFile(fp) as z:
            data=json.loads(z.read('doclayout.json'))
    row, = [r for r in data['rows'] if r['key']==pg['page_key']]
    assert row['raster_sha256']==pg['raster_sha256'] and row['status']=='ok'
    return [(p['label'],[x/row['width'],y/row['height'],a/row['width'],b/row['height']])
            for p in row['proposals'] for x,y,a,b in [p['box']]]


def seed(t,store):
    if t['kind']=='photo':
        photo=w.get_photo(t['source'])
        assert photo['digest']==t['revision']
        m=photo['payload']['metadata']
        assert m['inventory']==t['target'] and m.get('description','')==t['caption']
        return dict(text=t['caption'],image=m['access_sha256'],source=t['source'])
    h=w.get_passage(t['source'])
    pg=h['page']['payload']
    assert pg['page_key']==t['target'] and h['digest']==t['revision']
    figure,region=t['locator'].split('/')
    block='g-'+t['target']+'-'+figure
    assert block in {o['photo_block_id'] for o in h['payload']['metadata']['photo_options']}
    crop=w.get_crop(w._key('wf-sender','region','wf-figure',block))
    assert crop['page']['key']==h['page']['key'] and h['key'] in {p['key'] for p in crop['captions']}
    lay=layout(pg)
    role,fig=lay[int(figure)]
    assert role=='figure' and max(abs(x-y) for x,y in zip(fig,vis['rect'](crop['box_percent'])))<.003
    mark=None if region=='-' else list(map(float,region.split(','))) if ',' in region else lay[int(region)][1]
    result=dict(source=h['key'],crop=crop['key'],photo=fig,box=mark,image=pg['source']['sha256'],
                text=t['subject'],leaf=pg['source']['page'],reading='visual summary')
    for line in crop['captions']:
        state=store.line(crop,dict(line,page=crop['page']))
        rel=caption_review.current(state['relationship'])
        tr=caption_review.current(state['transcription'])
        if rel or tr or state['transcription'].get('stale') or state['relationship'].get('stale'):
            raise ValueError('Resolve authored evidence before freezing '+t['id'])
    return result


def lookup(cur,q):
    # Search all collections. Resolve only bounded hits and keep support limits visible.
    try:
        with transaction.atomic(using='workbench'):
            cur.execute("""WITH query AS (SELECT plainto_tsquery('german',%s) q)
                SELECT record_key,unit,kind FROM workbench.record,query
                WHERE (starts_with(kind,'extract.') OR kind IN ('passage','catalogue.objects'))
                 AND search_text<>'' AND to_tsvector('german',search_text) @@ q
                ORDER BY ts_rank_cd(to_tsvector('german',search_text),q,32) DESC,record_key
                LIMIT 45""",[q])
            rows=cur.fetchall()
        return dict(q=q,hits=rows,error=None)
    except DatabaseError as ex:
        return dict(q=q,hits=[],error=type(ex).__name__)


def collect():
    todo=inputs()
    done=lines('direct.jsonl')
    with v['snapshot']() as (cur,store):
        assert read('snapshot.json')['fingerprint']==json.loads(previous('snapshot.json').read_text())['fingerprint']
        for t in todo:
            base=seed(t,store)
            if not path('topics.json').exists():
                t['seed']=base
            else:
                assert next(x for x in read('topics.json') if x['id']==t['id'])==dict(t,seed=base)
        if not path('topics.json').exists():
            save('topics.json',todo)
    assert [r['id'] for r in done]==[t['id'] for t in todo[:len(done)]]
    for t in todo[len(done):]:
        with v['snapshot']() as (cur,store):
            rows=[lookup(cur,q) for q in t['probes']]
        append('direct.jsonl',dict(id=t['id'],queries=rows))
        print(t['id'],[len(r['hits']) if not r['error'] else r['error'] for r in rows],flush=True)


def clean(text):
    text=re.sub(r'(?<=\w)[¬\u00ad]\s*(?=\w)','',text)
    text=re.sub(r'(?<=\w)-\s+(?=[a-zäöüß])','',text)
    return ' '.join(text.split())


def contains(text,term):
    return re.search(r'(?<!\w)'+r'\W+'.join(map(re.escape,re.findall(r'\w+',term)))+r'(?!\w)',text,re.I) is not None


def anchors(t,text):
    return next((rule for rule in t['rules'] if all(contains(text,a) for a in rule)),[])


def blocks(pg):
    """Use a single detected text rectangle. Never join separate regions."""
    W,H=pg['pdf_dimensions_pt']
    key=w._key('wf-sender','passage','native',pg['page_key'])
    native=w.get_passage(key)
    if not native:
        return
    if native['payload']['method']=='native-pdf-text':
        words=aa.positioned_words(pg,root)
    else:
        words=aa.retained_words(native,root)
        for word in words:
            word['box_xyxy']=[a*b for a,b in zip(word['box_xyxy'],[W,H,W,H])]
    for i,(role,box) in enumerate(layout(pg)):
        if role not in ('plain text','figure_caption','title'):
            continue
        x,y,a,b=box
        if a>.58 or b>.55:
            continue
        rect=[x*W,y*H,(x+a)*W,(y+b)*H]
        selected=[u for u in words if rect[0]<=(u['box_xyxy'][0]+u['box_xyxy'][2])/2<rect[2]
                  and rect[1]<=(u['box_xyxy'][1]+u['box_xyxy'][3])/2<rect[3]]
        if not selected:
            continue
        # Reject lines with a wide interior gutter between text runs.
        rows={}
        for u in selected:
            left,top,right,bottom=u['box_xyxy']
            rows.setdefault((u['flow'],u['block'],u['line']),[]).append((left,right,bottom-top))
        if any(q[0]-p[1]>max(20,3*max(p[2],q[2])) for row in rows.values()
               for p,q in zip(sorted(row),sorted(row)[1:])):
            continue
        text=clean(' '.join(aa.article_lines(selected,rect)))
        if len(text)>=25:
            yield i,box,text


def reading(t,key,store,stats,seen,lead=''):
    unit,kind=key.split(':',2)[:2]
    if (unit,kind)==('tfa','catalogue.objects'):
        photo=w.get_photo(key)
        if not photo:
            stats['no_photo']+=1
            return
        m=photo['payload']['metadata']
        title=m['inventory']
        picture=m.get('access_sha256')
        if not picture or not m.get('access_relative_path'):
            stats['no_photo']+=1
            return
        text=clean((m.get('title') or '')+' · '+(m.get('description') or ''))
        parts=[(None,None,text)]
        identity=picture
        revision=photo['digest']
    elif (unit,kind)==('wf-sender','passage'):
        h=w.get_passage(key)
        pg=h['page']['payload']
        title=pg['page_key']
        identity=pg['source']['sha256']+'@'+str(pg['source']['page'])
        key=w._key('wf-sender','passage','native',title)
        if title==t['target'] or identity in seen:
            stats['same_page']+=1
            return
        revision=pg['result']['sha256']
        parts=blocks(pg)
    else:
        stats['unsupported_view']+=1
        return
    if title==t['target'] or identity in seen or identity==t['seed']['image']:
        stats['duplicate_or_seed']+=1
        return
    seen.add(identity)
    for n,box,text in parts:
        if not anchors(t,text) or (lead and not contains(text,lead)):
            continue
        spans=v['make_spans'](text,' '.join(sum(t['rules'],[]))+' '+lead,425)
        for s in spans:
            a=anchors(t,s['text'])
            if a and (not lead or contains(s['text'],lead)):
                yield dict(key=key,unit=unit,identity=identity,title=title,revision=revision,
                           block=n,box=box,text=s['text'],offset=s['start'],anchors=a)
                break


def pool(t,queries,store,initial=(),lead=''):
    seen={h['identity'] for h in initial}
    texts=[h['text'] for h in initial]
    kept=[]
    stats=Counter()
    for q in queries:
        for key,unit,kind in q['hits']:
            if unit=='wf-sender' and kind=='passage':
                page=json.loads(key.split(':',2)[2])[1]
                if page==t['target'] or page in seen:
                    stats['same_page']+=1
                    continue
                seen.add(page)
            candidates=list(reading(t,key,store,stats,seen,lead))
            if not candidates:
                continue
            doc=max(candidates,key=lambda d:len(v['significant'](t['subject']) & set(v['tokens'](d['text']))))
            if any(v['near_copy'](doc['text'],txt) for txt in texts):
                stats['near_copy']+=1
                continue
            texts.append(doc['text'])
            kept.append(doc)
            if len(kept)==18:
                return dict(kept=kept,stats=dict(stats))
    return dict(kept=kept,stats=dict(stats))


def prepare():
    todo=read('topics.json')
    done=lines('pool.jsonl')
    assert [r['id'] for r in done]==[t['id'] for t in todo[:len(done)]]
    for t,d in list(zip(todo,lines('direct.jsonl'),strict=True))[len(done):]:
        assert d['id']==t['id']
        with v['snapshot']() as (cur,store):
            p=pool(t,d['queries'],store)
        append('pool.jsonl',dict(id=t['id'],**p))
        print(t['id'],len(p['kept']),flush=True)


def prompt(t):
    return t['subject']+('\n'+clean(t['caption'])[:175] if t['kind']=='photo' else '')


def tight(text,terms):
    # All parts must occur within one short passage, including both parts of names.
    return any(all(contains(text[i:i+135],term) for term in terms)
               for i in range(0,len(text),25))


def discoveries(t,parents,engine):
    facts=[]
    tagged=engine.evaluate('ner',[h['text'] for h in parents],stage='accepted')
    for h,record in zip(parents,tagged,strict=True):
        text=h['text']
        for entity,label in v['candidate_spans'](text,record):
            term=entity['term'].strip()
            if not (4<=len(term)<=48 and contains(text,term) and not contains(prompt(t),term)):
                continue
            if label=='quoted' and re.search(r'(?:Jugend)?[Bb]rigade\s*„'+re.escape(term),text):
                role='Brigade'
            elif label in ('equipment type code','code') and re.search('[A-Za-z]',term) and re.search('[0-9]',term):
                role='Kennung'
            elif label=='person' and len(term.split())==2 and all(u.istitle() for u in term.split()):
                role='Person'
            else:
                continue
            if not tight(text,h['anchors']+[term]):
                continue
            if any(k['term'].casefold()==term.casefold() for k in facts):
                continue
            facts.append(dict(term=term,role=role,parent=h['title'],source=h['key'],text=text))
    return sorted(facts,key=lambda h:['Brigade','Kennung','Person'].index(h['role']))[:2]


def passes(t,h):
    return h['global_score']>=0 and tight(h['text'],h['anchors'])


def branch_queries(t,lead):
    # An exact named group plus the original production area can link a new page
    # without repeating the person's name. Keep the two requirements independent.
    term=lead['term']
    if lead['role']=='Brigade':
        context=[k for rule in t['rules'] for k in rule if len(k)>=10 and ' ' not in k
                 and k.casefold() in t['subject'].casefold() and k.lower().endswith(('fertigung','produktion'))]
        more=[[term,context[0],'Brigade'],[term,context[0],'Jugendbrigade']] if context else []
        return [term+' Brigade',term+' Jugendbrigade'],more
    return [term],[]


def focused_queries(t,lead):
    """Keep the original constraints in the database lookup as well as both scores."""
    term=lead['term']
    if lead['role']=='Brigade':
        extra=branch_queries(t,lead)[1]
        # A nearby group name must have a role or membership link to the subject.
        if not re.search(r'(?:[Ll]eiterin|[Ll]eiter|[Mm]itglied)\b.{0,45}?[Bb]rigade\s*„'+re.escape(term),lead['text']):
            return [],[]
        return [term+' '+word for word in dict.fromkeys([t['rules'][0][0]]+[x[1] for x in extra])],extra
    if lead['role']=='Person':
        surname=term.split()[-1]
        if not contains(t['subject'],surname) or contains(t['subject'],term):
            return [],[]
        groups=[g for g in t['rules'] if surname in g and len(g)>1]
        return [term+' '+' '.join(w for w in g if w!=surname) for g in groups][:2],[]
    if t['kind']=='photo' and re.fullmatch(r'[A-Z]{2,6}\d+[a-zA-Z]?',term):
        return [term+' '+t['probes'][0]],[]
    return [],[]


def evaluate(t,p,engine,fetch,*,focused=False):
    docs=[dict(h) for h in p['kept']]
    scores=engine.evaluate('rank',[h['text'] for h in docs],prompt(t),stage='root')
    for h,score in zip(docs,scores,strict=True):
        h['global_score']=score
    docs.sort(key=lambda h:-h['global_score'])
    direct=[h for h in docs if passes(t,h)][:2]
    selected=discoveries(t,direct,engine)
    paths=[]
    visited=list(docs)
    additional=[]
    for lead in selected:
        queries,extra=focused_queries(t,lead) if focused else branch_queries(t,lead)
        if not queries:
            continue
        effective=dict(t,rules=t['rules']+extra)
        result=fetch(effective,queries,visited,lead)
        candidates=result['pool']['kept']
        visited.extend(candidates)
        texts=[h['text'] for h in candidates]
        global_scores=engine.evaluate('rank',texts,prompt(t),stage='root-follow')
        local=prompt(t)+'\n'+lead['role']+' · '+lead['term']+'\n'+lead['text'][:200]
        local_scores=engine.evaluate('rank',texts,local,stage='evidence-follow')
        for h,g,s in zip(candidates,global_scores,local_scores,strict=True):
            hit=dict(h,global_score=g,local_score=s,lead=lead)
            if passes(t,hit) and s>=0 and tight(h['text'],h['anchors']+[lead['term']]):
                additional.append(hit)
        paths.append(dict(lead=lead,root_prompt=prompt(t),combined_prompt=local,
                          global_scores=global_scores,local_scores=local_scores,**result))
    follow=sorted(additional,key=lambda h:(-h['global_score'],-h['local_score']))[:1]
    return dict(id=t['id'],direct=direct,scored=docs,paths=paths,follow=follow)


def search_branch(t,queries,visited,lead):
    with v['snapshot']() as (cur,store):
        rows=[lookup(cur,q) for q in queries]
        p=pool(t,rows,store,visited,lead['term'])
    return dict(queries=rows,pool=p)


class Bounded(v['Offline']):
    def evaluate(self,op,texts,prompt='',stage=''):
        if self.payloads+len(texts)+(len(texts)+11)//12>1800:
            raise ValueError('Private trial cap reached')
        return super().evaluate(op,texts,prompt,stage)


def rank(*,focused=True):
    engine=Bounded()
    filename='targeted.jsonl' if focused else 'follow.jsonl'
    try:
        done=lines(filename)
        todo=read('topics.json')
        assert [r['id'] for r in done]==[t['id'] for t in todo[:len(done)]]
        for t,p in list(zip(todo,lines('pool.jsonl')))[len(done):]:
            assert t['id']==p['id']
            result=evaluate(t,p,engine,search_branch,focused=focused)
            append(filename,result)
            print(t['id'],len(result['direct']),len(result['paths']),len(result['follow']),engine.payloads,flush=True)
    finally:
        engine.close()
    print('Worker stopped',engine.payloads)


def frame(boxes):
    x=min(u[0] for u in boxes)
    y=min(u[1] for u in boxes)
    return [x,y,max(u[0]+u[2] for u in boxes)-x,max(u[1]+u[3] for u in boxes)-y]


def newspaper(views,pg,marks,focus,note):
    return views.add(pg['source'],'wf-sender',pg['page_key'],marks=marks,focus=focus,
                     size=pg['pdf_dimensions_pt'],note=note)


def original(t,views):
    s=t['seed']
    if t['kind']=='photo':
        return views.photo(t['source'])
    pg=w.get_passage(t['source'])['page']['payload']
    marks=[s['box']] if s['box'] else []
    return newspaper(views,pg,marks,frame([s['photo']]+marks),
                     'Markierter Bezug zum Bild · anhand des Scans geprüft' if marks else 'Zuordnung offen')


def source_media():
    for t in read('topics.json'):
        name='source-'+t['id']+'.json'
        if path(name).exists():
            continue
        views=vis['Views'](compact=True)
        if previous('view-'+t['id']+'.json').exists():
            prior=json.loads(previous('view-'+t['id']+'.json').read_text())
            for img in prior['card']['views']:
                if img['source_hash']==t['seed']['image']:
                    asset=img['asset']
                    views.images[asset]=prior['images'][asset]
                    views.files[(img['source_hash'],img['leaf'],img['frame'])]=(asset,(img['width'],img['height']))
        obj=original(t,views)
        assert obj['source_hash']==t['seed']['image'].removeprefix('sha256:')
        save(name,dict(view=obj,images=views.images))
        print(t['id'],flush=True)


def evidence_media():
    for r in lines('targeted.jsonl'):
        for h in r['direct']+r['follow']:
            name='hit-'+sha(dump(h))+'.json'
            if path(name).exists():
                continue
            views=vis['Views'](compact=True)
            if h['unit']=='tfa':
                obj=views.photo(h['key'])
                assert obj['source_hash']==h['identity'].removeprefix('sha256:')
            else:
                pg=w.get_passage(h['key'])['page']['payload']
                box=h['box']
                x,y,a,b=box
                bounds=[max(0,x-.022),max(0,y-.045),min(1,x+a+.022),min(1,y+b+.045)]
                obj=newspaper(views,pg,[box],[bounds[0],bounds[1],bounds[2]-bounds[0],bounds[3]-bounds[1]],
                              'Markierter Textblock · Lesung am Scan prüfen')
            save(name,dict(view=obj,images=views.images))
            print(r['id'],h['title'],flush=True)


def inspect_hits(rows,start=0):
    """Render a private QA contact sheet from the actual embedded assets."""
    import subprocess
    data=[]
    for r,h in rows:
        rec=read('hit-'+sha(dump(h))+'.json')
        im=rec['view']
        W,H=im['width'],im['height']
        args=['convert','-limit','disk','0','jpeg:-']
        if im['focus']:
            x,y,a,b=im['marks'][0]
            args+=['-stroke','red','-fill','none','-strokewidth','2','-draw',
                   f'rectangle {x*W},{y*H} {(x+a)*W},{(y+b)*H}']
            x,y,a,b=im['focus']
            args+=['-crop',f'{int(a*W)}x{int(b*H)}+{int(x*W)}+{int(y*H)}','+repage']
        args+=['-resize','660x410','-background','#eee','-gravity','center','-extent','672x444',
               '-gravity','NorthWest','-font','DejaVu-Sans','-pointsize','19','-fill','black',
               '-stroke','none','-undercolor','white','-annotate','+0+0',r['id']+' '+h['title'],'ppm:-']
        data.append(subprocess.run(args,input=base64.b64decode(rec['images'][im['asset']]),
                                   capture_output=True,check=True).stdout)
    sheet=subprocess.run(['montage','-limit','disk','0','ppm:-','-tile','2x','-geometry','+2+2',
                          '-quality','90','jpg:-'],input=b''.join(data),capture_output=True,check=True)
    with path('hitcheck-%02d.jpg'%start).open('xb') as fp:
        fp.write(sheet.stdout)


def checked_image(item,images):
    im=item['view']
    asset=im['asset']
    encoded=item['images'][asset]
    assert hashlib.sha256(base64.b64decode(encoded,validate=True)).hexdigest()==asset
    images[asset]=encoded
    return im


def packet():
    images,cards={},[]
    for t,r in zip(read('topics.json'),lines('targeted.jsonl'),strict=True):
        assert t['id']==r['id']
        source=checked_image(read('source-'+t['id']+'.json'),images)
        offers=[]
        for h in r['direct']+r['follow']:
            ident=sha(dump(h))
            im=checked_image(read('hit-'+ident+'.json'),images)
            desc=ar.describe(ar.lookup(h['key']))
            lead=h.get('lead')
            shared=' · '.join(h['anchors'])
            connection='Gemeinsame Angaben prüfen – '+shared
            if lead:
                connection='Über '+lead['parent']+' zum Folgefund – '+shared
                if lead['role']=='Brigade':
                    connection+=' · Der Bezug gilt der Brigade. Eine persönliche Beteiligung bleibt offen.'
            elif t['kind']=='photo':
                connection='Vergleichsmerkmal – '+shared+' · Ausführung und Bilddetails prüfen.'
            elif h['unit']=='tfa':
                connection+=' · Rolle im Katalog prüfen. Besteller und abgebildete Person können verschieden sein.'
            offers.append(dict(id=ident[:9],title=h['title'],view=im,connection=connection,
                               bridge=lead['text'] if lead else '',stage='follow' if lead else 'direct',
                               text=h['text'],url='http://127.0.0.1:8785'+(desc.get('original') or desc['url'])))
        status=('Kein gesicherter Bildbezug. Die Suche wurde für diesen Fall ausgesetzt.' if not t['rules']
                else 'Kein weiterer Bildbeleg erfüllte die Auswahlkriterien dieser Stichprobe.')
        caption=('Katalog · '+t['caption'] if t['kind']=='photo'
                 else 'Ausgangspunkt · '+t['target']+' · Die Frage oben fasst den Scan zusammen. Die Markierung zeigt die Textstelle.'
                 if t['rules'] else t['target']+' · Bildzuordnung offen')
        cards.append(dict(id=t['id'],previous=t['previous'],subject=t['subject'],view=source,
                          caption=caption,offers=offers,status=status))
    return dict(binding=sha(dump(cards)),cards=cards,images=images)


def review():
    template=(tools/'workbench-discovery-focus.html').read_text()
    assert template.count('__PACKET__')==1
    data=packet()
    with path('review.html').open('x') as out:
        out.write(template.replace('__PACKET__',dump(data).replace('<',r'\u003c')))
    print('Review',len(data['cards']),len(data['images']),sum(len(c['offers']) for c in data['cards']))


class Replay(Bounded):
    def open(self):
        raise AssertionError('Incomplete model cache')


def verify():
    engine=Replay()
    todo=read('topics.json')
    cards=packet()
    html=path('review.html').read_text()
    assert html==(tools/'workbench-discovery-focus.html').read_text().replace('__PACKET__',dump(cards).replace('<',r'\u003c'))
    assert len(cards['cards'])==50
    labels=read('screen.json')
    blind=[]
    n_checked=0
    with v['snapshot']() as (cur,store):
        for t,raw,p,r,first,card in zip(todo,inputs(),lines('pool.jsonl'),lines('targeted.jsonl'),
                                        lines('follow.jsonl'),cards['cards'],strict=True):
            assert t==dict(raw,seed=seed(raw,store))
            assert t['id']==p['id']==r['id']==card['id']
            assert r['direct']==first['direct'] and r['follow']==first['follow']
            def cached(target,queries,visited,lead):
                case,=[x for x in r['paths'] if x['lead']==lead]
                assert [q['q'] for q in case['queries']]==queries
                assert not any(q['error'] for q in case['queries'])
                assert all(contains(q,lead['term']) and clean(q)!=clean(lead['term']) for q in queries)
                return dict(queries=case['queries'],pool=pool(target,case['queries'],store,visited,lead['term']))
            assert evaluate(t,p,engine,cached,focused=True)==r
            seen=set()
            for h,offer in zip(r['direct']+r['follow'],card['offers'],strict=True):
                lead=h.get('lead',{})
                if not lead:
                    rows=list(reading(t,h['key'],store,Counter(),set()))
                    assert {k:val for k,val in h.items() if k!='global_score'} in rows
                else:
                    assert any(d['key']==lead['source'] and d['text']==lead['text'] for d in r['direct'])
                    assert contains(h['text'],lead['term']) and h['local_score']>=0
                assert h['global_score']>=0 and h['identity'] not in seen and h['title']!=t['target']
                seen.add(h['identity'])
                im=offer['view']
                if h['unit']=='wf-sender':
                    assert im['marks']==[h['box']] and im['source_hash']+'@'+str(im['leaf'])==h['identity']
                else:
                    assert im['source_hash']==h['identity'].removeprefix('sha256:')
                blind.append(dict(id=offer['id'],subject=t['subject'],description=prompt(t)[len(t['subject']):].strip(),
                                  evidence=h['text'],link=lead.get('text','')))
                n_checked+=1
    assert sorted(blind,key=lambda x:x['id'])==read('blind.json')
    assert set(labels)=={x['id'] for x in blind} and len(labels)==n_checked
    assert not any(q['error'] for d in lines('direct.jsonl') for q in d['queries'])
    assert not any(row.get('truncated') for row in lines('models.jsonl'))
    print('Replay OK',n_checked,'offers',len(cards['images']),'images',engine.payloads,'model inputs')


def score(filename):
    """Read an exported assessment without changing the model screen or saved review."""
    obj=json.loads(Path(filename).read_text())
    data=packet()
    assert set(obj)=={'binding','answers'} and obj['binding']==data['binding']
    answers=obj['answers']
    offers={h['id']:h['stage'] for c in data['cards'] for h in c['offers']}
    assert isinstance(answers,dict) and set(answers)<=set(offers)
    assert all(value in {'C','K','N','D','U','I'} for value in answers.values())
    for stage in ('direct','follow'):
        ids=[i for i in offers if offers[i]==stage]
        print(stage,len(ids),dict(Counter(answers.get(i,'open') for i in ids)))
    print('Questions with a useful lead',sum(any(answers.get(h['id']) in {'C','K','N'}
          for h in c['offers']) for c in data['cards']))
