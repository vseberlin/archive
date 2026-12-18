"""Generate suggestions from one displayed source at a time, without running a search."""
import re

from archive_research.unit_config import UNITS
from archive_research.vocabulary import key
from .workbench import _media_url
from . import (archive_neighbors, archive_search, case_preparation, description_leads,
               lead_rules, page_readings, research_assistant, workbench_search)

INPUTS = {'description':'Beschreibung','title':'Titel','caption':'Bildunterschrift',
          'ocr':'Lesung · ungeprüft'}


def _identity(value):
    normalized = key(value)
    return re.sub(r'^([a-zäöü]{1,8}) +(?=\d)',r'\1',normalized)


def extract(metadata, readings=(), *, rules=lead_rules.RULES):
    """Keep distinct roles and origins even if their normalized spelling agrees."""
    inputs = [(k,metadata.get(k),'') for k in ('title','description','caption')]
    inputs.extend((r['input'],r['text'],r['id']) for r in readings)
    candidates = []
    for field,text,ref in inputs:
        if not isinstance(text,str) or not text.strip():
            continue
        text = text[:12000]
        # A draft reading is only a lead. Avoid promoting arbitrary prose or
        # strings of noisy OCR tokens to names, places or equipment codes.
        if field=='ocr':
            found = list(description_leads._fields(text))
            found.extend(('Kennung im Text',m[0]) for m in description_leads.CODE.finditer(text)
                         if re.fullmatch(r'[A-ZÄÖÜ]{2,6} ?\d{2,5}',m[0]))
        else:
            found = list(description_leads.candidates(text,{}))
            # A device name can occur in publications without the type number.
            # Only split an already accepted opening phrase, never arbitrary OCR.
            for role,phrase in tuple(found):
                if role != 'Textanfang':
                    continue
                code = description_leads.CODE.search(phrase)
                if not code or ('Kennung im Text',code[0]) not in found:
                    continue
                noun = phrase[:code.start()].strip()
                if re.fullmatch(r'[A-ZÄÖÜ][a-zäöüß-]{4,60}',noun) and key(noun) not in description_leads.GENERIC:
                    found.append(('Motiv vor Kennung',noun))
        for role,value in found:
            if role.startswith('Fabr.'):
                role = 'Fabr.-Nr.'
            candidates.append((field,key(role),value,ref))

    leads, seen = [], set()
    for priority,rule in enumerate(rules):
        labels = {key(v) for v in rule.get('labels',[]) + rule.get('roles',[])}
        matches = [(field,value,ref) for field,label,value,ref in candidates
                   if label in labels and field in rule['inputs']]
        for field in rule.get('fields',[]):
            raw = metadata.get(field)
            if isinstance(raw,str):
                matches.extend((field,v.strip(),'') for v in raw.split(';'))
        for field,value,ref in matches:
            if not (2 <= len(value) <= 150) or description_leads.UNCERTAIN.search(value):
                continue
            identity = (rule['name'],_identity(value))
            origin = (identity,field,ref)
            if origin in seen:
                continue
            seen.add(origin)
            question = rule.get('question','{value}').replace('{value}',value)
            leads.append(dict(role=rule['name'], group=rule['group'], term=value, identity=identity,
                              unchecked=field=='ocr',
                              priority=priority, field=INPUTS.get(field,field), ref=ref,
                              search=rule['search'],unit=rule['unit'],question=question))
    return leads


def _context(row, item):
    """Only keep text bound to the same image or page by the shared resolver."""
    for hit in archive_search.image_context(row):
        kind = hit['kind']
        if kind not in (*page_readings.KINDS,'extract.catalogue_paths','extract.caption_candidate'):
            continue
        bound = archive_search.lookup(hit['key'])
        if not bound:
            continue
        if item.get('newspaper') and kind in page_readings.KINDS:
            try:
                src = page_readings.source(bound)
            except (KeyError, TypeError, ValueError):
                continue
            original = archive_search.source_of(row)
            if bound['unit'] != row['unit'] or any(src.get(k)!=original.get(k)
                    for k in ('root','path','sha256','page','frame','member')):
                continue
            if not item.get('page'):
                item['page'] = _media_url('reading-page',bound['key'],bound['revision_hash'])
        if not bound['text']:
            continue
        field = {'extract.catalogue_paths':'title','extract.caption_candidate':'caption'}.get(kind,'ocr')
        yield dict(id=bound['key'],revision=bound['revision_hash'],input=field,text=bound['text'][:4000])


def annotate(items):
    """Enrich GET results only. Saving a decision does not initiate lead discovery."""
    for item in items:
        if item.get('stale'):
            continue
        kind = item.get('kind')
        readings = []
        if kind=='Foto':
            photo = workbench_search.get_photo(item['id'])
            if not photo or photo['digest']!=item['revision']:
                continue
            meta = photo['payload']['metadata']
            readings = [dict(id=r['key'],text=r['text'],revision=r['revision_hash'],input='ocr')
                        for r in case_preparation._photo_ocr(photo)]
        elif kind=='Bild':
            row = archive_neighbors.get_vector(item['id'])
            if not row or row['vector_revision']!=item['revision']:
                continue
            meta = row['payload'].get('metadata') or {}
            spec = UNITS.get(row.get('unit'))
            if spec and spec.type=='newspaper':
                item['newspaper'] = True
            readings = list(_context(row,item))
        elif kind=='Zeitung' and item.get('crop'):
            meta = {'caption':item.get('reviewed') or item['text']}
        else:
            continue
        item['ocr'] = readings
        item['leads'] = extract(meta,readings)
        item['brief'] = research_assistant.brief(item)
    return items
