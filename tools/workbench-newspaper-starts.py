"""Automatic WF photo-to-question pilot. Guarded Django shell, DISCOVERY_RUN=20261221e.

freeze(), extract(), media(), prepare(), collect(), search(), refine(),
hit_media(), review(), verify(). Only prepare(), search() and refine()
may use the existing bounded SSH worker. No adoption or database writes.
"""
from collections import Counter
import json
import os
from pathlib import Path
import re
import runpy
from statistics import median

from archive_research.web import article_reading, caption_review, workbench_search as w

TOOLS = Path(__file__).resolve().parent
if not __debug__ or os.environ.get('DISCOVERY_RUN') != '20261221e':
    raise ValueError('Use the private automatic trial with assertions enabled')
# Use the earlier trial's pure layout, lookup, candidate and scoring helpers.
# Its paths stay separate from this trial's snapshot and inference log.
try:
    os.environ['DISCOVERY_RUN'] = '20261221d'
    focus = runpy.run_path(str(TOOLS/'workbench-discovery-focus.py'))
finally:
    os.environ['DISCOVERY_RUN'] = '20261221e'
base = runpy.run_path(str(TOOLS/'workbench-discovery.py'))
path, read, save, lines, append, sha, dump = (base[k] for k in
    ('path','read','save','lines','append','sha','dump'))
vis = focus['vis']
clean = focus['clean']


def freeze():
    """Only original candidate pointers enter development. Never read trial D answers here."""
    starts = []
    issues = set()
    for t in json.loads(focus['previous']('topics.json').read_text()):
        if t['kind'] != 'newspaper':
            continue
        passage = w.get_passage(t['source'])
        assert passage['digest'] == t['revision'] and passage['page']['payload']['page_key'] == t['target']
        options = passage['payload']['metadata']['photo_options']
        keys = [w._key('wf-sender','region','wf-figure',opt['photo_block_id']) for opt in options]
        starts.append(dict(id=t['id'], page=t['target'], crops=keys, origin=t['source'],
                           revision=t['revision'], group='development'))
        issues.add(t['target'].rsplit('-p',1)[0])
    assert len(starts) == 30
    with base['snapshot']() as (cur,store):
        cur.execute("""SELECT record_key,payload->>'page_key' FROM workbench.record
                       WHERE unit='wf-sender' AND kind='region' AND payload->>'method'='wf-figure'
                       AND jsonb_array_length(payload->'caption_candidates')>0
                       ORDER BY md5(record_key || 'WF auto-start 1'), record_key LIMIT 100""")
        for key,page in cur.fetchall():
            issue = page.rsplit('-p',1)[0]
            if issue in issues:
                continue
            issues.add(issue)
            starts.append(dict(id='H%02d'%(len(starts)-29),page=page,crops=[key],group='holdout'))
            if len(starts) == 46:
                break
    assert len(starts) == 46
    save('inputs.json',starts)
    print('Locked',len(starts),'starting items')


def overlap(a,b):
    x,y,w1,h1 = a
    X,Y,w2,h2 = b
    common = max(0,min(x+w1,X+w2)-max(x,X))*max(0,min(y+h1,Y+h2)-max(y,Y))
    return common/(w1*h1+w2*h2-common)


def box_of(box,pg):
    return vis['rect'](w._box_percent(box,pg['pdf_dimensions_pt']))


def nearby(fig,box):
    x,y,a,b = fig
    X,Y,A,B = box
    horiz = max(0,min(x+a,X+A)-max(x,X))
    vert = max(0,min(y+b,Y+B)-max(y,Y))
    if horiz >= .73*A and A >= .24*a and -.006 <= Y-y-b <= .032:
        return 'below'
    if horiz >= .73*A and A >= .24*a and -.006 <= y-Y-B <= .032:
        return 'above'
    if vert >= .6*B and -.005 <= max(x-X-A,X-x-a) <= .028:
        return 'side'
    return ''


def page_material(pg):
    W,H = pg['pdf_dimensions_pt']
    page = pg['page_key']
    native = w.get_passage(w._key('wf-sender','passage','native',page))
    words = []
    if native:
        assert native['page']['payload']['source'] == pg['source']
        if native['payload']['method']=='native-pdf-text':
            words = article_reading.positioned_words(pg,focus['root'])
        else:
            words = article_reading.retained_words(native,focus['root'])
            for word in words:
                word['box_xyxy'] = [a*b for a,b in zip(word['box_xyxy'],[W,H,W,H])]
    regions = []
    for i,(label,box) in enumerate(focus['layout'](pg)):
        x,y,a,b = box
        assert 0<=x<x+a<=1.00001 and 0<=y<y+b<=1.00001
        if label not in ('figure_caption','plain text','title','figure'):
            continue
        row = dict(index=i,label=label,box=box)
        if label == 'figure_caption':
            ocr = w.get_passage(w._key('wf-sender','passage','ocr',page,'c-'+page+'-'+str(i)))
            if ocr:
                assert ocr['page']['payload']['source']==pg['source']
                m = ocr['payload']['metadata']
                assert m['page_sha256']==pg['raster_sha256'] and m['proposal_index']==i
                if m['status']=='ok' and overlap(box,vis['rect'](ocr['box_percent']))>.85:
                    row.update(ocr=clean(ocr['text']),ocr_key=ocr['key'],ocr_digest=ocr['digest'])
        regions.append(row)
    return regions,[(u['text'],u['box_xyxy']) for u in words if u['text'].strip()]


def evidence(start,store):
    pg = w.get_page(w._key('wf-sender','page',start['page']))['payload']
    regions,words = page_material(pg)
    W,H = pg['pdf_dimensions_pt']
    figures = []
    for key in start['crops']:
        crop = w.get_crop(key)
        assert crop['page']['payload']==pg
        if start.get('origin'):
            assert any(line['key']==start['origin'] and line['digest']==start['revision']
                       for line in crop['captions'])
        n = crop['payload']['proposal_index']
        fig, = [r for r in regions if r['index']==n and r['label']=='figure']
        assert overlap(fig['box'],vis['rect'](crop['box_percent']))>.94
        authored = []
        for line in crop['captions']:
            state = store.line(crop,dict(line,page=crop['page']))
            role = caption_review.current(state['relationship'])
            text = caption_review.current(state['transcription'])
            stale = any(s.get('stale') for s in (state['relationship'],state['transcription']))
            if stale or role or text:
                authored.append(dict(stale=stale,role=role.get('role'),key=line['key'],
                    box=box_of(line['payload']['box_pdf_pt_xyxy'],pg),revision=text.get('revision'),
                    relation=role.get('revision'),text=text.get('text') or line['text']))
        near = [r for r in regions if r['label']!='figure' and nearby(fig['box'],r['box'])]
        x,y,a,b = fig['box']
        # Retain geometry only for adjacent text and a narrow strip under the photo.
        boxes = [r['box'] for r in near]+[[x,y+b,a,.055]]
        def wanted(rect):
            l,t,r,d = rect
            return any(X<=(l+r)/2/W<X+A and Y<=(t+d)/2/H<Y+B for X,Y,A,B in boxes)
        figures.append(dict(key=key,index=n,digest=crop['digest'],box=fig['box'],authored=authored,
                            regions=near,words=[u for u in words if wanted(u[1])]))
    return dict(id=start['id'],page=start['page'],source=pg['source'],raster=pg['raster_sha256'],
                map_digest=pg['result']['sha256'],size=[W,H],figures=figures)


def extract():
    done = lines('geometry.jsonl')
    starts = read('inputs.json')
    assert [r['id'] for r in done]==[s['id'] for s in starts[:len(done)]]
    for s in starts[len(done):]:
        with base['snapshot']() as (cur,store):
            item = evidence(s,store)
        append('geometry.jsonl',item)
        print(s['id'],len(item['figures']),flush=True)


def media():
    """Only images are reused for display. Selection never reads old annotations."""
    import base64
    import hashlib
    for item in lines('geometry.jsonl'):
        dest='image-'+item['id']+'.json'
        if path(dest).exists():
            continue
        if item['id'].startswith('F'):
            cached = focus['read']('source-'+item['id']+'.json')
            view = cached['view']
            assert view['source_hash']==item['source']['sha256'] and view['leaf']==item['source']['page']
            encoded=cached['images'][view['asset']]
            assert hashlib.sha256(base64.b64decode(encoded)).hexdigest()==view['asset']
            size=[view['width'],view['height']]
        else:
            raw,size=vis['jpeg'](item['source'],'wf-sender',compact=True)
            encoded=base64.b64encode(raw).decode('ascii')
        assert abs(size[0]*item['size'][1]/item['size'][0]-size[1])<4
        save(dest,dict(source=item['source'],jpeg=encoded,size=size))
        print(item['id'],flush=True)


def sheets(rows,stem):
    """Check the selected regions against the actual scan, including the margin."""
    import base64
    import subprocess
    for start in range(0,len(rows),6):
        parts=[]
        for item,fig,mark in rows[start:start+6]:
            image=read('image-'+item['id']+'.json')
            assert image['source']==item['source']
            W,H=image['size']
            boxes=[fig]+([mark] if mark else [])
            x,y,a,b=focus['frame'](boxes)
            l,t=max(0,x-.06),max(0,y-.065)
            r,d=min(1,x+a+.06),min(1,y+b+.095)
            cmd=['convert','-limit','disk','0','jpeg:-','-fill','none','-strokewidth','2']
            for color,(X,Y,A,B) in zip(['cyan','red'],boxes):
                cmd+=['-stroke',color,'-draw',f'rectangle {X*W},{Y*H} {(X+A)*W},{(Y+B)*H}']
            cmd+=['-crop',f'{int((r-l)*W)}x{int((d-t)*H)}+{int(l*W)}+{int(t*H)}','+repage',
                  '-resize','630x520','-background','#eee','-gravity','center','-extent','638x536',
                  '-gravity','NorthWest','-font','DejaVu-Sans','-pointsize','19','-fill','black',
                  '-stroke','none','-undercolor','white','-annotate','+0+0',item['id'],'ppm:-']
            parts.append(subprocess.run(cmd,input=base64.b64decode(image['jpeg']),capture_output=True,
                                        timeout=20,check=True).stdout)
        with path(stem+'-%02d.jpg'%start).open('xb') as fp:
            subprocess.run(['montage','-limit','disk','0','ppm:-','-tile','2x','-geometry','+2+2',
                            '-quality','90','jpg:-'],input=b''.join(parts),stdout=fp,timeout=30,check=True)


PHOTO = re.compile(r'\b(?:Fotos?|Bilder|Bild(?:mitte)?|Abbildung|abgebildet|unserem Foto)\b',re.I)
CREDIT = re.compile(r'\b(?:Fotos?|Aufnahme|Bild)\s*[:·]',re.I)
NAME = r'[A-ZÄÖÜ][a-zäöüß]{2,}(?:-[A-ZÄÖÜ][a-zäöüß]+)?'
ROLE = re.compile(r'\b(?:Kolleg(?:in|e|en)|Genoss(?:in|e|en)|Koll\.|[A-Za-zäöüÄÖÜß-]*(?:leiterin|leiter|brigadier|sekretär|sekretärin)|Ing\.)\s+('+NAME+r'(?:\s+'+NAME+r')?)')


def physical_rows(words,box,size):
    """Regroup by actual baselines, independent of PDF stream/flow order."""
    W,H=size
    x,y,a,b=box
    selected=[]
    for token,(l,t,r,d) in words:
        if x<=(l+r)/2/W<x+a and y<=(t+d)/2/H<y+b and d>t and r>l:
            selected.append(((t+d)/2,l,r,d-t,token))
    rows=[]
    for entry in sorted(selected):
        if not rows or entry[0]-rows[-1][0][0]>.53*min(entry[3],rows[-1][0][3]):
            rows.append([])
        rows[-1].append(entry)
    return [sorted(row,key=lambda u:u[1]) for row in rows]


def divide(rows,box,size):
    """Split only at a persistent internal gutter with aligned starts on successive lines."""
    if len(rows)<3:
        return None
    W,H=size
    X,Y,A,B=box
    height=median(u[3] for row in rows for u in row)
    for row in rows[:2]:
        for before,after in zip(row,row[1:]):
            edge=after[1]
            if not .27<(edge/W-X)/A<.73 or edge-before[2]<height*.5:
                continue
            cut=edge-.3*height
            starts=sum(any(abs(u[1]-edge)<height*.21 for u in line) for line in rows)
            if starts<max(3,len(rows)*.8) or any(u[1]<cut<u[2] for line in rows for u in line):
                continue
            return [[X,Y,cut/W-X,B],[cut/W,Y,X+A-cut/W,B]]
    return None


def assembled(rows):
    return clean(' '.join(u[-1] for row in rows for u in row))


def damage(text):
    """Penalize visibly broken tokens, not spelling differences between editions."""
    tokens=text.split()
    bad=sum(bool(re.search(r'[|^■~{}]|[a-z][,.;][^\s»“"]|[a-z][0-9][a-z]|[a-z]…',w)) or
            len(w)==1 and (w.islower() or w in '±_~') or len(w)>5 and w.isupper() for w in tokens)
    return (bad+int(bool(text and not text[0].isalnum() and text[0] not in '"„»')))/max(1,len(tokens))


PORTRAIT=re.compile(r'^('+NAME+' '+NAME+r'),\s*([A-Z]{1,5}\s*\d{1,3})[.]?$')


def readings(fig,size,extended=False):
    regions=list(fig['regions'])
    x,y,a,b=fig['box']
    # Under a photo, the layout model can miss a short isolated line entirely.
    if not any(nearby(fig['box'],row['box'])=='below' for row in regions):
        strip=[x,y+b,a,min(.042,1-y-b)]
        rows=physical_rows(fig['words'],strip,size)
        if rows and (rows[0][0][0]/size[1]-y-b)<.019:
            lines=[rows[0]]
            for row in rows[1:]:
                if row[0][0]-lines[-1][0][0]>1.8*lines[-1][0][3]:
                    break
                lines.append(row)
            if len(lines)<=4 and CREDIT.search(assembled(lines)):
                t=min(u[0]-u[3]/2 for u in lines[0])/size[1]
                end=max(u[0]+u[3]/2 for u in lines[-1])/size[1]
                regions.append(dict(index=None,label='isolated',box=[x,t,a,end-t]))
    for reg in regions:
        box=reg['box']
        side=nearby(fig['box'],box)
        if not side or box[3]>.165:
            continue
        rows=physical_rows(fig['words'],box,size)
        split=divide(rows,box,size)
        noisy=any(len(row)>=5 and sum(len(u[-1])<=2 for u in row)>.6*len(row) for row in rows)
        if split and reg.get('ocr') and (noisy or damage(assembled(rows))>damage(reg['ocr'])+.08):
            split=None
        for part in split or [box]:
            group=physical_rows(fig['words'],part,size)
            native=assembled(group)
            ocr=reg.get('ocr','') if not split else ''
            use_ocr=len(ocr)>=max(24,.55*len(native)) and (noisy or not native or damage(ocr)+.035<damage(native))
            text=ocr if use_ocr else native
            short=extended and side=='below' and PORTRAIT.fullmatch(text)
            aligned=(extended and side=='below' and reg['label']=='figure_caption' and
                     .70*a<=part[2]<=1.15*a and abs(part[0]-x)<.19*a and part[1]-y-b<.016 and
                     part[3]<.07 and len(group)<=7)
            if len(text)<(12 if aligned or short else 24) or damage(text)>.24:
                continue
            if not use_ocr and any(v[1]-u[2]>max(25,4*u[3]) and not CREDIT.match(v[-1])
                                   for line in group for u,v in zip(line,line[1:])):
                continue
            caption=reg['label']=='figure_caption'
            signal=bool(PHOTO.search(text))
            if not signal and not (caption and (ROLE.search(text) or CREDIT.search(text))) and not (aligned or short):
                continue
            if (not signal and text[:1].islower() and not (aligned and len(group)==1)) or re.search(r'^\(?Fortsetzung\b',text,re.I):
                continue
            if side=='side' and not (CREDIT.search(text) or re.search(r'unser Bild',text,re.I)):
                continue
            if not caption and len(text)>750:
                continue
            gap={'below':part[1]-y-b,'above':y-part[1]-part[3],
                 'side':max(x-part[0]-part[2],part[0]-x-a)}[side]
            score=(4*caption+3*bool(CREDIT.search(text))+2*signal+2*bool(ROLE.search(text))+
                   (side=='below')+(part[2]>.7*a)-35*max(gap,0)-2*damage(text)
                   +3*bool(re.search(r'\bunser Bild\b',text,re.I))+5*bool(short))
            yield dict(text=text,box=part,block=reg['index'],side=side,split=bool(split),
                       method='regional OCR' if use_ocr else 'positioned words',score=round(score,3),
                       alternate=native if use_ocr else ocr,ocr_key=reg.get('ocr_key') if ocr else None)


def select(item,extended=False):
    options=[]
    for fig in item['figures']:
        actions=fig['authored']
        if any(s['stale'] for s in actions):
            return None,'Veraltete Bearbeitung'
        saved=[s for s in actions if s['role']=='caption']
        if len(saved)>1:
            return None,'Mehrere bestätigte Bildzeilen'
        if saved:
            s=saved[0]
            options.append(dict(crop=fig['key'],photo=fig['box'],text=s['text'],box=s['box'],
                                method='reviewed',score=100,revision=s['revision'],line=s['key']))
            continue
        if actions:
            return None,'Bearbeitete Zuordnung prüfen'
        if fig['box'][3]<.07 or fig['box'][2]*fig['box'][3]<.009:
            continue
        for candidate in readings(fig,item['size'],extended):
            options.append(dict(candidate,crop=fig['key'],photo=fig['box']))
    options.sort(key=lambda c:-c['score'])
    if not options or options[0]['score']<3.0:
        return None,'Keine ausreichend belegte Bildzeile'
    best=options[0]
    for other in options[1:]:
        if other['crop']==best['crop'] and overlap(other['box'],best['box'])>.65:
            continue
        if best['score']-other['score']<1.6:
            return None,'Mehrere mögliche Zuordnungen'
    return best,''


class Worker(base['Offline']):
    def evaluate(self,op,texts,prompt='',stage=''):
        if self.payloads+len(texts)*(2 if prompt else 1)>1200:
            raise ValueError('Trial limit reached')
        return super().evaluate(op,texts,prompt,stage)


class Replay(Worker):
    def open(self):
        raise AssertionError('Missing cached inference')


def body(text):
    return CREDIT.split(text,maxsplit=1)[0].strip()[:510]


def candidates(engine,extended=False):
    items=lines('geometry.jsonl')
    assert len(items)==46
    pairs=[(item,*select(item,extended)) for item in items]
    texts=[body(a['text']) for item,a,_ in pairs if a and body(a['text'])]
    tagged=iter(engine.evaluate('ner',texts,stage='caption'))
    for item,a,why in pairs:
        parts=[]
        if a and body(a['text']):
            parts=[(obj['term'],label) for obj,label in base['candidate_spans'](body(a['text']),next(tagged))]
        yield item,a,why,parts


def clues(text,entities,extended=False):
    """Return one subject with alternative evidence rules, never a union of unrelated names."""
    terms=[(s,k) for s,k in entities if s and s in text and len(s)<=60]
    if extended:
        title=PORTRAIT.fullmatch(text)
        if title:
            return list(title.groups()),[[title[1]],[title[1].split()[-1],title[2]]]
        terms=[(s,k) for s,k in terms if not re.match(r'^(?:Genossen|Kollegen|Genossinnen|Kolleginnen)\b',s)]
    people=[]
    if extended:
        # A surname preceded by a title needs corroborating context within the same sentence.
        official=re.search(r'\b([A-ZÄÖÜ][a-zäöüß]{5,}(?:meisters|direktors|leiters)),\s+(?:Genossen|Kollegen)\s+('+NAME+r')\b',text)
        if official:
            return [official[2],official[1]],[[official[2],official[1]]]
        for s,k in terms:
            if k=='quoted' and ' ' not in s and len(s)>=6:
                loc=next((v for v,label in terms if label=='location' and '-' in v and
                          0<text.index(v)-text.index(s)<35),None)
                if loc:
                    return [s,loc],[[s,loc]]
    for s,k in terms:
        if k!='person':
            continue
        name=re.sub(r'^(?:Kollegin|Kollege|Genossin|Genosse|Dr\.|Ing\.)\s+','',s)
        if re.fullmatch(NAME+' '+NAME,name) and not re.search(
                r'^(?:Minister|Hauptmann|Genosse|Kollege|Frau|Herr|Abteilung|Unser\w*|\w+es)\b',name):
            people.append((text.index(name),name))
    for m in ROLE.finditer(text):
        name=m[1]
        if re.search(r'^(?:Hauptmann|Minister|Leiter|Genosse|Kollege)\b',name):
            continue
        if not re.match(r"[,.'’]+\w",text[m.end():]):
            people.append((m.start(1),name))
    for pos,name in sorted(set(people)):
        near=text[pos+len(name):pos+len(name)+115]
        code=re.match(r'\s*\(([A-Z]{2,5}(?:\s*\d{1,3})?)\)',near)
        dep=re.search(r'\bin ([A-Z]{2,5})\b',near.split('Kolleg',1)[0])
        context=code[1] if code else dep[1] if dep else next(
            (v for v,k in terms if v in near and v.endswith(('fertigung','produktion'))),None)
        rules=[[name]] if ' ' in name else []
        if context:
            rules.append([name.split()[-1],context])
        if rules:
            if extended:
                context_terms=[context] if context else []
                if dep:
                    role=re.search(r'\b('+NAME+r'leiter(?:in)?)\s+in\b',near[:dep.end()])
                    if role:
                        context_terms.insert(0,role[1])
                for v,k in terms:
                    if k=='manufacturing process' and v in near and v not in context_terms:
                        context_terms.append(v)
                if re.search(r'\b(?:oberen|unteren|linken|rechten) (?:Bild|Foto)\b',text[:pos],re.I):
                    linked=re.search(r'\b(?:Hauptmann|Minister|Professor|Direktor)\s+('+NAME+r')\b',text[:pos])
                    if not linked:
                        return [],[]
                    return [name,linked[1]],[[name,linked[1]]]
                return [name]+context_terms,rules
            return [name]+([context] if context else []),rules
    for s,k in terms:
        if k=='quoted' and len(s.split())>=2 and not re.search('[|{}]',s):
            return [s],[[s]]
    event=re.search(r'\b(?:[A-ZÄÖÜ]{2,6}-(?:[A-ZÄÖÜ][a-zäöüß]{5,})|'+NAME+r'-[A-ZÄÖÜ]{3,6})\b',text)
    if event and not (extended and re.search(r'\bBild (?:oben|unten)\b',text[:event.start()],re.I)):
        if extended:
            number=re.search(r'\b([IVXLCDM]+|\d+)\.\s*$',text[:event.start()])
            place=next((v for v,k in terms if k=='location' and len(v)>=6 and v in text[event.end():event.end()+40]),None)
            activity=re.search(r'\b('+NAME+r'(?:innen|lauf|ball|zuges))\b',text)
            linked=[v for v in (number[1] if number else None,place,activity[1] if activity else None) if v]
            if linked:
                return [event[0]]+linked[:2],[[event[0].split('-')[-1],v] for v in linked[:2]]
        return [event[0]],[[event[0]]]
    # Require two co-occurring cues. A general place or occupation alone is insufficient.
    words=list(dict.fromkeys(re.findall(r'\b[A-ZÄÖÜ][a-zäöüß]{7,}\b',text)))
    precise=[v for v in words if v.endswith(('festspiele','festival','schau','schule','ausstellung',
                                             'bibliothek','programm','wettbewerb','meisterschaft'))]
    if len(precise)>=2:
        return precise[:2],[precise[:2]]
    if extended:
        for s,k in terms:
            if k=='organization' and len(s.split())==2 and re.fullmatch(NAME+' '+NAME+'-'+NAME,s):
                return [s],[[s]]
    return [],[]


def topics(engine,extended=False):
    result=[]
    for item,a,why,entities in candidates(engine,extended):
        caption=a['text'] if a else ''
        terms,rules=clues(body(caption),entities,extended) if a else ([],[])
        if a and not rules:
            why='Kein eindeutiger Suchbegriff in der Bildzeile'
        probes=[' '.join(row) for row in rules][:2]
        assert all(term in body(caption) for row in rules for term in row)
        fig=a['photo'] if a else item['figures'][0]['box']
        seed=dict(image=item['source']['sha256'],photo=fig,box=a['box'] if a else None,
                  crop=a['crop'] if a else None)
        result.append(dict(id=item['id'],target=item['page'],kind='newspaper',seed=seed,
                           selection=a,reason=why,caption=caption,entities=entities,
                           subject=' · '.join(terms),rules=rules,probes=probes))
    return json.loads(dump(result))


def prepare():
    engine=Worker()
    try:
        todo=topics(engine)
        save('topics.json',todo)
        print('Locked automatic questions',sum(bool(t['rules']) for t in todo))
    finally:
        engine.close()


def selftest():
    from copy import deepcopy
    words=[(s,[l,t,l+22,t+8]) for t in (10,20,30) for s,l in [('links',8),('rechts',55)]]
    size=[100,100]
    box=[0,0,1,1]
    normal=physical_rows(words,box,size)
    assert normal==physical_rows(reversed(words),box,size)
    left,right=divide(normal,box,size)
    assert assembled(physical_rows(words,left,size))=='links links links'
    assert assembled(physical_rows(words,right,size))=='rechts rechts rechts'
    assert body('Im Werk. Foto: Max Beispiel')=='Im Werk.'
    assert not clues('Aufnahme als Kandidat',[],True)[0]
    assert not clues('Genossen Meyer',[('Genossen Meyer','person')],True)[0]
    assert clues('Erika Müller, AB 1',[],True)[1]==[['Erika Müller'],['Müller','AB 1']]
    fig=dict(key='one',box=[.1,.1,.3,.2],regions=[],words=[],authored=[
        dict(role='caption',revision='rev',text='Gesicherte Lesung',key='test',box=box,stale=False)])
    it=dict(figures=[fig],size=size)
    assert select(it,True)[0]['text']=='Gesicherte Lesung'
    ambiguous=deepcopy(it)
    ambiguous['figures'].append(dict(fig,key='two'))
    assert select(ambiguous,True)[0] is None
    fig['authored'][0]['role']='unrelated'
    assert select(it,True)[0] is None
    fig['authored'][0].update(stale=True,role='caption')
    assert select(it,True)[0] is None


def verify():
    selftest()
    inputs=read('inputs.json')
    assert len(inputs)==len(set(t['id'] for t in inputs))==46
    issues=[x['page'].rsplit('-p',1)[0] for x in inputs]
    assert len(set(issues[30:]))==16 and not set(issues[:30])&set(issues[30:])
    with base['snapshot']() as (cur,store):
        for start,row in zip(inputs,lines('geometry.jsonl'),strict=True):
            assert json.loads(dump(evidence(start,store)))==row
    print('Reconstructed all page evidence and checked authored heads',flush=True)
    engine=Replay()
    for extended in [False,True]:
        todo=read('revised.json' if extended else 'topics.json')
        assert topics(engine,extended)==todo
        if extended:
            initial=[r['initial'] for r in lines('revised.jsonl')]
            ranked=[r['result'] for r in lines('revised.jsonl')]
        else:
            initial=lines('direct.jsonl')
            ranked=lines('targeted.jsonl')
        for t,d,r in zip(todo,initial,ranked,strict=True):
            assert r['id']==t['id'] and t['probes']==[q['q'] for q in d['queries']]
            assert not any(q['error'] for q in d['queries'])
            def cached(target,queries,visited,lead):
                p,=[u for u in r['paths'] if u['lead']==lead]
                assert p['root_prompt']==t['subject'] and queries==[q['q'] for q in p['queries']]
                assert not any(q['error'] for q in p['queries'])
                return dict(queries=p['queries'],pool=p['pool'])
            again=focus['evaluate'](t,d['pool'],engine,cached,focused=True)
            assert again==r and len(r['direct'])<=2 and len(r['follow'])<=1
            for hit in r['direct']:
                assert hit['title']!=t['target'] and focus['anchors'](t,hit['text'])==hit['anchors']
        print('Replayed',len(todo),'questions, extended',extended,flush=True)
    data=packet()
    with base['snapshot']() as (cur,store):
        for card,r in zip(data['cards'],ranked,strict=True):
            for offer,hit in zip(card['offers'],r['direct']+r['follow'],strict=True):
                if hit['unit']!='wf-sender':
                    assert offer['view']['source_hash']==hit['identity'].removeprefix('sha256:')
                    continue
                pg=w.get_passage(hit['key'])['page']['payload']
                view=offer['view']
                assert pg['result']['sha256']==hit['revision']
                assert view['source_hash']==pg['source']['sha256'] and view['leaf']==pg['source']['page']
                assert view['marks']==[hit['box']]
                assert any(n==hit['block'] and box==hit['box'] and hit['text'] in text
                           for n,box,text in focus['blocks'](pg))
    ids=[o['id'] for c in data['cards'] for o in c['offers']]
    assert len(ids)==len(set(ids))
    assert render(data)==path('review.html').read_text()
    print('Offline OK',len(ids),'unrated offers',len(data['images']),'images',engine.payloads,'transmitted text units')


def packet():
    import base64
    import hashlib
    images={}
    cards=[]
    for t,row,item in zip(read('revised.json'),lines('revised.jsonl'),lines('geometry.jsonl'),strict=True):
        r=row['result']
        assert t['id']==r['id']==item['id']
        a=t['selection']
        image=read('image-'+t['id']+'.json')
        assert image['source']==item['source']
        asset=hashlib.sha256(base64.b64decode(image['jpeg'],validate=True)).hexdigest()
        images[asset]=image['jpeg']
        fig=t['seed']['photo']
        marks=[a['box']] if a else []
        x,y,b,d=focus['frame']([fig]+marks)
        l,top=max(0,x-.022),max(0,y-.025)
        bounds=[l,top,min(1,x+b+.022)-l,min(1,y+d+(.025 if a else .08))-top]
        method={'regional OCR':'Bereichs-OCR','positioned words':'Wörter nach Position',
                'reviewed':'Bestätigte Bildzeile'}.get(a['method'] if a else '', 'Zuordnung offen')
        source=dict(asset=asset,width=image['size'][0],height=image['size'][1],title=t['target'],
                    marks=marks,focus=bounds,note=method+(' · Spalten getrennt' if a and a.get('split') else ''))
        offers=[]
        for h in r['direct']+r['follow']:
            view=focus['checked_image'](read('hit-'+evidence_key(h)+'.json'),images)
            desc=base['ar'].describe(base['ar'].lookup(h['key']))
            lead=h.get('lead')
            shared=' · '.join(h['anchors'])
            connection='Gemeinsame Angaben · '+shared
            if lead:
                connection+=' · über '+lead['parent']
            if t['rules'] and h['anchors']!=t['rules'][0]:
                connection+='\nNur ein Teil der Angaben stimmt überein. Namen und Anlass am Scan vergleichen.'
            offers.append(dict(id=sha(dump([t['id'],h]))[:12],title=h['title'],view=view,
                connection=connection,bridge=lead['text'] if lead else '',stage='follow' if lead else 'direct',
                text=h['text'],url='http://127.0.0.1:8785'+(desc.get('original') or desc['url'])))
        status=t['reason'] or 'Kein zusätzlicher Beleg hat die Auswahlkriterien erfüllt.'
        subject='Welche weiteren Belege gibt es zu '+t['subject']+'?' if t['subject'] else 'Zuordnung prüfen' if not a else 'Suchfrage offen'
        caption=t['caption'] or 'Kein Text für die Suche übernommen.'
        if t['probes']:
            caption+='\n\nSuchbegriffe · '+'  /  '.join(t['probes'])
        cards.append(dict(id=t['id'],subject=subject,previous=3 if t['id']=='F21' else None,caption=caption,
                          view=source,offers=offers,status=status,alternate=a.get('alternate','') if a else ''))
    return dict(binding=sha(dump(cards)),cards=cards,images=images)


def render(data):
    template=(TOOLS/'workbench-discovery-focus.html').read_text()
    changes=[
        ('Suchhinweise · Erneute Prüfung','WF-Sender · Automatische Bildzuordnung'),
        ('Suchhinweise prüfen','WF-Sender · Bildzuordnung'),
        ('id="showAll" type="checkbox"','id="showAll" type="checkbox" checked'),
        ('archiv-suchhinweise-erneute-pruefung.json','archiv-bildzuordnung-e.json'),
        ('D:\'Wiederholung\'',"D:'Schwacher Hinweis oder Wiederholung'"),
        ('<blockquote id="caption" class="passage" hidden></blockquote>',
         '<blockquote id="caption" class="passage" hidden></blockquote>'
         '<details id="other" hidden><summary>Zweite Textlesung vergleichen</summary>'
         '<blockquote id="alternative" class="passage"></blockquote></details>'),
        ("showLead(0);window.scrollTo(0,0);",
         "$('other').open=false;$('other').hidden=!card?.alternate;"
         "showText($('alternative'),card?.alternate);showLead(0);window.scrollTo(0,0);"),
        ("return c.id+(c.previous", "return c.id+' · '+(c.subject.replace('Welche weiteren Belege gibt es zu ','').slice(0,29))+(c.previous"),
        ('filter(null);',"filter(cards.find(c=>c.id==='H16'));"),
        ('__PACKET__',dump(data).replace('<',r'\u003c'))]
    for needle,value in changes:
        assert template.count(needle)==1,needle
        template=template.replace(needle,value)
    return template


def review():
    data=packet()
    html=render(data)
    with path('review.html').open('x') as out:
        out.write(html)
    print('Viewer',len(data['cards']),len(data['images']),sum(len(c['offers']) for c in data['cards']))


def evidence_key(h):
    return sha(dump([h[k] for k in ('key','revision','identity','box')]))


def hit_media():
    old={evidence_key(h):h for r in focus['lines']('targeted.jsonl') for h in r['direct']+r['follow']}
    rows=lines('revised.jsonl')
    assert len(rows)==46
    for case in rows:
        r=case['result']
        for h in r['direct']+r['follow']:
            key=evidence_key(h)
            name='hit-'+key+'.json'
            if path(name).exists():
                continue
            if key in old:
                obj=focus['read']('hit-'+sha(dump(old[key]))+'.json')
            else:
                views=vis['Views'](compact=True)
                if h['unit']=='tfa':
                    view=views.photo(h['key'])
                    assert view['source_hash']==h['identity'].removeprefix('sha256:')
                else:
                    pg=w.get_passage(h['key'])['page']['payload']
                    assert pg['result']['sha256']==h['revision']
                    x,y,a,b=h['box']
                    l,t=max(0,x-.022),max(0,y-.045)
                    bounds=[l,t,min(1,x+a+.022)-l,min(1,y+b+.045)-t]
                    view=focus['newspaper'](views,pg,[h['box']],bounds,'Textblock am Scan prüfen')
                obj=dict(view=view,images=views.images)
            save(name,obj)
            print(r['id'],h['title'],flush=True)


def refine():
    """Post-inspection experiment. Preserve and reuse the complete first pass."""
    engine=Worker()
    try:
        todo=topics(engine,True)
        if path('revised.json').exists():
            assert read('revised.json')==todo
        else:
            save('revised.json',todo)
        done=lines('revised.jsonl')
        assert [x['id'] for x in done]==[x['id'] for x in todo[:len(done)]]
        for t,old,d,r in list(zip(todo,read('topics.json'),lines('direct.jsonl'),
                                   lines('targeted.jsonl'),strict=True))[len(done):]:
            assert t['id']==old['id']==d['id']==r['id']
            if t!=old:
                d=lookup(t,t['probes']) if t['probes'] else dict(queries=[],pool=dict(kept=[],stats={}))
                r=focus['evaluate'](t,d['pool'],engine,lookup,focused=True)
                print(t['id'],t['subject'],len(r['direct']),len(r['follow']),flush=True)
            append('revised.jsonl',dict(id=t['id'],initial=d,result=r))
    finally:
        engine.close()


def lookup(t,queries,visited=(),lead=None):
    with base['snapshot']() as (cur,store):
        rows=[focus['lookup'](cur,q) for q in queries]
        if any(q['error'] for q in rows):
            raise ValueError('Lookup failed for '+t['id'])
        p=focus['pool'](t,rows,store,visited,lead['term'] if lead else '')
    return dict(queries=rows,pool=p)


def collect():
    todo=read('topics.json')
    done=lines('direct.jsonl')
    assert [r['id'] for r in done]==[t['id'] for t in todo[:len(done)]]
    for t in todo[len(done):]:
        result=lookup(t,t['probes']) if t['probes'] else dict(queries=[],pool=dict(kept=[],stats={}))
        append('direct.jsonl',dict(id=t['id'],**result))
        print(t['id'],len(result['pool']['kept']),flush=True)


def search():
    engine=Worker()
    try:
        done=lines('targeted.jsonl')
        todo=read('topics.json')
        assert [r['id'] for r in done]==[t['id'] for t in todo[:len(done)]]
        for t,d in list(zip(todo,lines('direct.jsonl'),strict=True))[len(done):]:
            assert t['id']==d['id']
            result=focus['evaluate'](t,d['pool'],engine,lookup,focused=True)
            append('targeted.jsonl',result)
            print(t['id'],len(result['direct']),len(result['follow']),flush=True)
    finally:
        engine.close()
