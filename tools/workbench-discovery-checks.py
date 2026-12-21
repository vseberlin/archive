"""Synthetic audit regressions, invoked from the guarded workbench shell."""
from unittest.mock import patch

def check(v):
    assert v['REVISED']
    def doc(key,text,unit='wf-sender'):
        return dict(key=key,leaf=key,unit=unit,kind='passage',revision='rev',correction=None,
                    title=key,url='',spans=[dict(start=0,text=text)])
    a=doc('p','Eine Messung ergab +15 Volt im Labor des Betriebs.')
    b=doc('q','Eine Messung ergab -15 Volt im Labor des Betriebs.','tfa')
    base=doc('base','Die Arbeitsgruppe entwarf das Messgerät für das Labor.')
    parent=doc('parent','Das Messgerät wurde auch in der neuen Baugruppe verwendet.')
    direct=dict(hits=[base]*10+[a])
    topic=dict(id='T',query='Prüfung der Baugruppe')
    origin=dict(source='base',offset=0,context=v['excerpt'](base),revision='rev',correction=None)
    def pooled(h):
        return v['pool'](topic,direct,dict(ranked=[dict(doc=h,lead=origin)]))
    assert len(pooled(a))==1 and len(pooled(b))==2
    for changes in (dict(key='other'),dict(revision='other'),dict(correction='new'),
                    dict(spans=[dict(start=1,text=v['excerpt'](a))]),dict(spans=b['spans'])):
        assert len(pooled(dict(a,**changes)))==2
    ids={h['key']:h['key'] for h in (a,b,base,parent)}
    first=dict(paths=[dict(kept=[parent])])
    lead=dict(origin,source='parent',context=v['excerpt'](parent),previous=origin)
    second=dict(doc=b,lead=lead)
    follow=dict(ranked=[second])
    common=v['contexts'](direct,first,follow)
    assert 'P1' not in common
    assert lead['context'] not in v['stimulus'](topic,direct,follow,dict(text='Test'))
    assert lead['context'] in v['stimulus'](topic,direct,follow,dict(text='Test'),True)
    def score(offer,refs,quote=None):
        answer=dict(refs=refs,quote=quote or v['excerpt'](offer['doc']))
        return v['assessed_source']('B',offer,'N',answer,direct,first,common,ids)['assessed']
    assert score(dict(doc=a),[])=='N'
    assert score(dict(doc=a),['P1'])==score(dict(doc=a),['XB'])=='?'
    assert score(second,[])==score(second,['D1'])==score(second,['D1','XA'])=='?'
    assert score(second,['D1','XB'])=='N'
    assert score(second,['D1','XB'],v['excerpt'](a))=='?'
    assert score(dict(doc=b,lead=origin),['D2a'])=='?'
    assert not v['linked']('Marta Klein','Marta Meier')
    for code in ('FSTK 1','SRS 461','TT 9','Z 573 S','Z 573 C'):
        assert v['linked']('Typ '+code.replace(' ',''),code)
        assert v['linked']('Typ '+code,code.replace(' ',''))
        text='Der Prüfstand enthält den Typ '+code+' im Labor.'
        results=v['options']('Prüfstand',base,dict(start=0,text=text),dict(entities=[],relations=[]))
        assert code in [c['term'] for c in results],code
    assert not v['linked']('Z 573 C','Z 573 S')
    assert not v['linked']('Z 573 S','Z 573')
    assert not v['linked']('SRS 4610','SRS 461')
    assert not v['grounded']('Genosse Max Berg','person','Max Stern',
                              'Genosse Max Berg',{'max'},None,False)
    with v['snapshot']() as (cur,store):
        db=v['Retrieval'](cur,store)
        with patch.object(db,'freq',side_effect=v['DatabaseError']('synthetic')):
            result=db.technical('synthetic','test')
        assert result['error']=='DatabaseError' and not result['accepted']
        assert result['seconds']>=0 and db.gates==[result]
    print('Passed source, bridge, name, technical code and frequency failure checks')
