"""Read-only archival directory pilot. Run under iss-archive-job-guard launch.
Inputs are the private, frozen 20261221 Archiv WF OCR inspection + matching PDFs.
python3 -B tools/workbench-wf-directory.py {geometry,previews,build,verify,workbench}
No new OCR or catalogue edits. Rebuild derived files in a fresh output prefix.
"""
import base64
from collections import Counter, defaultdict
from hashlib import sha256
import html
import json
import os
from pathlib import Path
import re
from statistics import median
import subprocess
import sys
import xml.etree.ElementTree as ET
import zipfile

if not __debug__:
    raise RuntimeError('Assertions required')
os.umask(0o077)
ROOT=Path('/mnt/volume/iss-archive')
LOCAL=Path(__file__).resolve().parents[2]/'retained'
PREFIX='archiv-wf-index-20261221-'
def out(name):
    return LOCAL/(PREFIX+name)


def load(name):
    return json.loads((LOCAL/('archiv-wf-ocr-20261221-'+name+'.json')).read_text())


def dump(obj):
    return json.dumps(obj,ensure_ascii=False,separators=(',',':'))


def run(*cmd):
    return subprocess.run(cmd,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=100,check=True).stdout


inv=load('inventory')
pages=load('viewer-data')['p']
files=sorted({v['i'] for v in pages.values()})
assert len(files)==34 and len(pages)==792
def source(i):
    c=inv[i]
    p=(ROOT/c['source']).resolve(strict=True)
    assert p.is_relative_to(ROOT/'units/archiv-wf/masters') and p.suffix.lower()=='.pdf'
    return p


def check(i):
    p=source(i)
    assert sha256(p.read_bytes()).hexdigest()==inv[i]['sha256']
    for n in range(1,inv[i]['pages']+1):
        pg=pages[f'{i}/{n}']
        assert pg['sha']==inv[i]['sha256'] and pg['url']==p.as_uri()+f'#page={n}'
    return p


def geometry():
    with out('words.jsonl').open('x') as stream:
        for i in files:
            pdf=check(i)
            tree=ET.fromstring(run('pdftotext','-bbox',pdf,'-'))
            leaves=tree.findall('.//{*}page')
            assert len(leaves)==inv[i]['pages']
            for n,leaf in enumerate(leaves,1):
                k=f'{i}/{n}'
                w,h=float(leaf.get('width')),float(leaf.get('height'))
                if pages[k]['rot'] in (90,270):
                    w,h=h,w
                words=[]
                for u in leaf.findall('.//{*}word'):
                    if u.text and u.text.strip():
                        coords=[round(float(u.get(a))/s,6) for a,s in zip(('xMin','yMin','xMax','yMax'),(w,h,w,h))]
                        words.append([u.text,*coords])
                print(dump([k,w,h,words]),file=stream)
            print(i,len(leaves),flush=True)


def previews():
    """Private, page-sized review images. Keep colour annotations and original orientation."""
    with zipfile.ZipFile(out('scans.zip'),'x') as z:
        for i in files:
            pdf=check(i)
            for n in range(1,inv[i]['pages']+1):
                k=f'{i}/{n}'
                if pages[k].get('img'):
                    raw=base64.b64decode(pages[k]['img'],validate=True)
                else:
                    raw=run('pdftoppm','-scale-to','1720','-singlefile','-f',str(n),'-l',str(n),
                            '-jpeg','-jpegopt','quality=78,optimize=y',pdf)
                assert raw.startswith(b'\xff\xd8') and raw.endswith(b'\xff\xd9')
                z.writestr(k.replace('/','-')+'.jpg',raw)
            print(i,n,z.fp.tell()//1000000,flush=True)


def read_words():
    with out('words.jsonl').open() as stream:
        return {k:(w,h,words) for k,w,h,words in map(json.loads,stream)}


def center(u):
    return (u[2]+u[4])/2


def physical(words):
    """Use printed baselines. Ignore off-page boxes and tiny marginal fragments."""
    ordered=sorted((u for u in words if 0<=(u[1]+u[3])/2<=1 and 0<=center(u)<=1 and u[4]>u[2]),
                   key=center)
    if not ordered:
        return []
    height=median(u[4]-u[2] for u in ordered)
    rows=[]
    for u in ordered:
        if not rows or center(u)-center(rows[-1][0])>height*.58:
            rows.append([])
        rows[-1].append(u)
    return [sorted(row,key=lambda u:u[1]) for row in rows]


# Printed column starts in percent of full page width. Fit the horizontal
# translation jointly, including the alternating margins of bound books.
DIRECTORY={3,4,5,8,9,11,22,23,24,25}
SPREAD={26,28,32}
FIRST={3:4,4:1,5:1,8:5,9:2,11:5,12:1,14:1,15:1,17:1,18:1,19:1,
       20:3,21:5,22:4,23:5,24:5,25:5,26:1,28:1,30:3,31:4,32:1,33:1}
FIELDS='dept unit person kst building floor phone'.split()
DIGITS=re.compile(r'[0-9]{3,7}')
PERSON=re.compile(r"(?:(?:Frau|Herr|Fr|Dr|Ing|Dipl|Prof|Kol|Gen|Koll|komm?|[A-ZÄÖÜ])\.?[- ]*){0,3}[A-ZÄÖÜ][a-zäöüß]{2,}(?:-[A-ZÄÖÜ][a-zäöüß]+)?")
UNIT=re.compile(r'[A-ZÄÖÜ]{1,6}(?:[ -]?\d{1,4}[a-zA-Z]?)?')


def trim(s):
    return s.strip(" \t|!.,;:()[]„”_'‘»«~*°=+“\"—-")


def shape(i):
    if i in DIRECTORY:
        return dict(dept=10,unit=38,kst=47,loc=54,person=65,phone=81)
    if i==28:
        return dict(dept=7,unit=21,kst=25,person=29,phone=39)
    if i in (26,32):
        return dict(dept=9,unit=30,kst=35,phone=40)
    if i in (30,31):
        return dict(oldunit=10,newunit=19,dept=27,old=71,new=80,aux=89)
    if i==33:
        return dict(kst=11,unit=21,rank=30,person=38,dept=56)
    if i==21:
        return dict(old=13,new=20,other=26,loc=32,dept=41,unit=63,person=72,phone=87)
    if i==20:
        return dict(dept=9,loc=48,old=57,new=65,person=73,phone=89)
    if i==19:
        return dict(dept=9,former=52,aux=63,kst=72,person=80)
    if i==18:
        return dict(dept=7,old=54,aux=64,new=75,person=85)
    if i==12:
        return dict(dept=15,kst=62,aux=71,person=82)
    if i in (14,15,17):
        return dict(dept=14,kst=65,person=76)
    return {}


def fit(i,half,words):
    nominal=shape(i)
    offset=(48 if i==28 else 46 if i==32 else 44) if half else 0
    votes=Counter()
    for word,x,y,_,_ in words:
        if y<.085 or y>.973:
            continue
        token=trim(word)
        for col,loc in nominal.items():
            delta=round(100*x-loc-offset)
            if abs(delta)>(4 if i in SPREAD else 6 if i in (20,21,30,31,33,18,19) else 14):
                continue
            if col=='person' and PERSON.fullmatch(token):
                weight=4
            elif col in ('phone','kst','old','new') and DIGITS.fullmatch(token):
                weight=4
            elif col in ('unit','oldunit','newunit') and UNIT.fullmatch(token):
                weight=2
            elif col=='dept' and re.search('[a-zäöüß]{3}',token):
                weight=1
            else:
                continue
            for j,mult in [(0,3),(-1,2),(1,2),(-2,1),(2,1)]:
                votes[delta+j]+=weight*mult
    if not votes:
        return {}
    shift=max(votes,key=lambda d:(votes[d],-abs(d)))
    if votes[shift]<24:
        return {}
    edge=1.6 if i in SPREAD else 2.45
    return {k:(v+shift+offset-edge)/100 for k,v in nominal.items()}


def column_words(row,edges):
    cells=defaultdict(list)
    for word in row:
        col=next((k for k in reversed(edges) if word[1]>=edges[k]),None)
        if col:
            cells[col].append(word)
    return {k:trim(' '.join(t[0] for t in values)) for k,values in cells.items()}


def phone(value):
    v=re.sub(r'^(?:I{1,2}/)','',value)
    if not re.fullmatch(r'[\d /.-]{3,26}',v):
        return ''
    return value if re.search(r'\d{3,}',v.replace(' ','').replace('.','')) else ''


def location(value):
    match=re.fullmatch(r'([A-HVL]|[NSH]\s?[1-6])(?:[ /]*([IVX]{1,4}|0|O))?',value)
    return (match[1].replace(' ',''),match[2] or '') if match else ('','')


def rectangle(row):
    x=max(0,min(v[1] for v in row)-.003)
    y=max(0,min(v[2] for v in row)-.002)
    end=min(1,max(v[3] for v in row)+.003)
    bottom=min(1,max(v[4] for v in row)+.002)
    return [round(v,5) for v in (x,y,end-x,bottom-y)]


def cost_number(i,value):
    # Keep dubious digit counts in the OCR evidence. A table border often
    # becomes an extra leading 1, but we cannot assume which digit to remove.
    widths={4:{5},5:{5},11:{4,5},25:{4,5},26:{5},28:{6},30:{5},31:{5},32:{5},33:{7}}
    return bool(DIGITS.fullmatch(value)) and len(value) in widths.get(i,{3,4})


def fields(i,c):
    dept=trim(c.get('dept',''))
    if len(dept)>78 or not re.search(r'[a-zäöüß]{3}',dept) or re.search(
            'Bezeichnung|Organisationseinheit|Struktureinheit|[|~@{}]|[0-9]{4}',dept):
        dept=''
    person=trim(c.get('person',''))
    if not PERSON.fullmatch(person) or person.lower() in ('telefon','verantwortlich','verant','wortlich','leiter','name','nummer','gebäude','abteilung'):
        person=''
    unit=c.get('unit','')
    if not UNIT.fullmatch(unit):
        unit=''
    kst=c.get('kst','')
    if not cost_number(i,kst):
        kst=''
    building,floor=location(c.get('loc',''))
    tel=phone(c.get('phone',''))
    return dict(dept=dept,unit=unit,person=person,kst=kst,building=building,floor=floor,phone=tel)


def proposed(i,year,c):
    f=fields(i,c)
    if i in (30,31,18,20,21):
        if i in (30,31) and not f['dept']:
            return []
        sides=[]
        for side in ('old','new'):
            kst=c.get(side,'')
            unit=c.get(side+'unit','')
            if not cost_number(i,kst):
                continue
            if i in (30,31):
                unit=unit if UNIT.fullmatch(unit) else ''
            else:
                unit=f['unit'] if side=='new' else ''
                if not any((f['dept'],f['person'],f['phone'],unit)):
                    continue
            change=side=='new' and i in (30,31)
            values=dict(f,kst=kst,unit=unit,year=year+int(change),side='neu' if side=='new' else 'alt')
            if side=='old' and i in (18,20,21):
                # No date of effect or earlier staff is given on this side.
                values.update(person='',building='',floor='',phone='')
            sides.append(values)
        if sides:
            return sides
        if i in (30,31):
            return []
    if i==33 and len(f['kst'])!=7:
        return []
    if i in (12,14,15,17,19) and not f['kst']:
        return []
    if not any((f['kst'],f['phone'],f['person'])) or sum(bool(f[k]) for k in ('dept','unit','person','kst','building','phone'))<2:
        return []
    if i in DIRECTORY and not any((f['phone'],f['kst'],f['unit'])):
        return []
    return [dict(f,year=year,side='')]


def layouts(k,ws):
    p=pages[k]
    i=p['i']
    if i not in FIRST or p['n']<FIRST[i] or not shape(i):
        return
    for half in range(2 if i in SPREAD else 1):
        split=.49 if i==28 else .50
        part=[v for v in ws if i not in SPREAD or (v[1]>=split)==bool(half)]
        edges=fit(i,half,part)
        if not edges:
            continue
        for line in physical(part):
            if not .045<center(line[0])<.98 or len(line)<2:
                continue
            line=[u for u in line if u[1]>=min(edges.values())-.025 and u[3]<=(split+.015 if i in SPREAD and not half else 1.01)]
            if len(line)<2:
                continue
            cells=column_words(line,edges)
            result=proposed(i,p['year'],cells)
            if result:
                yield line,result


def inside(u,b):
    x,y,a,h=b
    return x<=(u[1]+u[3])/2<x+a and y<=center(u)<y+h


def compile_index():
    d=read_words()
    assert set(d)==set(pages)
    source_data=json.loads(out('readings.json').read_text())
    plans=source_data['plans']
    per_file={}
    for plan in plans:
        k=plan['page']
        pg=pages[k]
        assert pg['sha']==plan['sha']
        pg['planNote']=plan['legend']
        if pg['kind']!='map':
            per_file[pg['i']]=k
    checked=defaultdict(list)
    for r in source_data['readings']:
        assert pages[r['page']]['sha']==r['sha']
        checked[r['page']].append(r)

    rows=[]
    for k,(w,h,words) in d.items():
        pg=pages[k]
        i=pg['i']
        plan=per_file.get(i,'')
        # The second part of Archiv-70007 uses the legend in the first part.
        if i==9:
            plan=per_file[8]
        if plan:
            pg['planNote']=pages[plan]['planNote']
        def emit(box,entries,raw,reviewed,note):
            pair=(k+'@'+','.join(map(str,box))) if len(entries)==2 else ''
            for entry in entries:
                context=note
                if entry['side']=='alt' and i not in (30,31):
                    context='Frühere Nummer laut dieser Ausgabe. Das Jahr bezeichnet die Quelle. '+note
                rows.append(dict(entry,page=k,doc=pg['doc'],leaf=pg['n'],sha=pg['sha'],plan=plan,
                                 box=box,checked=reviewed,note=context.strip(),raw=raw,pair=pair))
        for r in checked[k]:
            block=[v for v in words if inside(v,r['box'])]
            raw='\n'.join(' '.join(t[0] for t in line) for line in physical(block))
            emit(r['box'],r['entries'],raw,True,r['note'])
        for line,entries in layouts(k,words):
            if any(any(inside(u,r['box']) for u in line) for r in checked[k]):
                continue
            emit(rectangle(line),entries,' '.join(u[0] for u in line),False,
                 'Zeilen und Spalten am Scan prüfen. Keine automatische Übernahme von Wiederholungszeichen.')
    rows.sort(key=lambda r:(r['year'],r['doc'],r['leaf'],r['box'][1],r['box'][0],r['side']))
    return dict(pages={k:dict(p,img='inline') for k,p in pages.items()},rows=rows,plans=plans)


def test_packet(packet):
    rows=packet['rows']
    assert len(packet['pages'])==792
    assert len(packet['plans'])==14
    pairs=defaultdict(list)
    for row in rows:
        k=row['page']
        pg=packet['pages'][k]
        x,y,a,b=row['box']
        assert 0<=x<x+a<=1.00001 and 0<=y<y+b<=1.00001
        assert row['leaf']==pg['n'] and row['sha']==pg['sha']
        assert row['year']==pg['year']+int(pg['kind']=='bridge' and row['side']=='neu')
        assert all(isinstance(row[f],str) for f in FIELDS)
        if row['plan']:
            assert any(r['page']==row['plan'] and r['year']==row['year'] for r in packet['plans'])
        if row['pair']:
            pairs[row['pair']].append(row)
        if not row['checked']:
            assert row['raw'] and all(row[f] in row['raw'] for f in ('person','unit','kst','phone'))
            if pg['i'] in SPREAD:
                assert not (x<.44 and x+a>.56)
    for group in pairs.values():
        assert sorted(r['side'] for r in group)==['alt','neu']
        assert group[0]['page']==group[1]['page'] and group[0]['box']==group[1]['box']
    fixed=[r for r in rows if r['checked']]
    # Compare every checked entry with its private transcription, including duplicates.
    def key(source,entry):
        return (source['page'],tuple(source['box']),entry['year'],entry['side'],
                *(entry[f] for f in FIELDS))
    readings=json.loads(out('readings.json').read_text())['readings']
    assert Counter(key(r,r) for r in fixed)==Counter(
        key(r,entry) for r in readings for entry in r['entries'])
    assert any(all(r[f] for f in ('person','building','floor','phone','plan')) for r in fixed)
    assert all(packet['pages'][r['plan']]['kind']!='map' for r in rows if r['plan'])
    print(len(rows),'entries',len(fixed),'checked',len(pairs),'pairs',len(set(r['page'] for r in rows)),'pages')
    print(Counter(f for r in rows for f in FIELDS if r[f]))


def parts(packet):
    template=Path(__file__).with_suffix('.html').read_text()
    assert template.count('__DATA__')==template.count('<!--SCANS-->')==1
    head,tail=template.split('<!--SCANS-->')
    initial=next(r['person'] for r in packet['rows'] if r['checked'] and r['person'])
    head=head.replace('__INITIAL_QUERY__',html.escape(initial))
    yield head.replace('__DATA__',dump(packet).replace('<',r'\u003c')).encode()
    with zipfile.ZipFile(out('scans.zip')) as z:
        assert len(z.namelist())==len(pages)
        for k in pages:
            assert re.fullmatch(r'\d+/\d+',k)
            b=z.read(k.replace('/','-')+'.jpg')
            assert b.startswith(b'\xff\xd8') and b.endswith(b'\xff\xd9')
            yield f'<script type="application/octet-stream" id="scan-{k}">'.encode()+base64.b64encode(b)+b'</script>\n'
    yield tail.encode()


def build():
    for i in files:
        check(i)
    packet=compile_index()
    test_packet(packet)
    with out('entries.jsonl').open('x') as stream:
        for r in packet['rows']:
            print(dump(r),file=stream)
    with out('viewer.html').open('xb') as stream:
        for chunk in parts(packet):
            stream.write(chunk)


def verify():
    for i in files:
        check(i)
    packet=compile_index()
    test_packet(packet)
    with out('entries.jsonl').open() as stream:
        for left,right in zip(packet['rows'],stream,strict=True):
            assert left==json.loads(right)
    with out('viewer.html').open('rb') as stream:
        for chunk in parts(packet):
            assert stream.read(len(chunk))==chunk
        assert not stream.read(1)
    print('Reproduction, source hashes and embedded scans verified')


def workbench():
    """Export the person rows and their exact edition references for local search."""
    packet=compile_index()
    test_packet(packet)
    with out('entries.jsonl').open() as stream:
        for row,line in zip(packet['rows'],stream,strict=True):
            assert row==json.loads(line)
    rows=[row for row in packet['rows'] if row['person']]
    used={row[field] for row in rows for field in ('page','plan') if row[field]}
    docs={pages[k]['i'] for k in used}
    for i in docs:
        check(i)
    sizes={k:[w,h] for k,(w,h,_) in read_words().items() if k in used}
    books={str(i):{field:inv[i][field] for field in ('key','title','source','sha256','pages')}
           for i in sorted(docs)}
    plans={p['page']:p for p in packet['plans'] if p['page'] in used}
    data=dump(dict(books=books,sizes=sizes,plans=plans,rows=rows)).encode()
    from archive_research.config import Configuration
    runtime = LOCAL.parent / 'runtime'
    selected = Configuration.load(str(runtime/'project.toml'), str(runtime/'machine.toml'))
    path = selected.runtime_root / 'sample' / (PREFIX+'people.json')
    with path.open('xb') as stream:
        stream.write(data)
    print(path,len(rows),len(books),len(plans),len(data),sha256(data).hexdigest())


if __name__=='__main__':
    commands=dict(geometry=geometry,previews=previews,build=build,verify=verify,workbench=workbench)
    commands[sys.argv[1]]()
