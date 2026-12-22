"""Generate suggestions from one displayed source at a time, without running a search."""
import re

from archive_research.unit_config import UNITS
from archive_research.vocabulary import key
from ..links import _media_url
from ..search import archive_neighbors, archive_search, workbench_records
from . import photo_suggestions, description_leads, lead_rules, page_readings, research_assistant

INPUTS = {'description':'Beschreibung','title':'Titel','caption':'Bildunterschrift',
          'ocr':'Lesung · ungeprüft'}


def _identity(value):
    normalized = key(value)
    return re.sub(r'^([a-zäöü]{1,8}) +(?=\d)',r'\1',normalized)


def extract(metadata, readings=(), *, rules=lead_rules.RULES):
    """Keep distinct roles and origins even if their normalized spelling agrees."""
    candidates = list(description_leads.metadata_candidates(metadata, {}, readings, rules=rules,
                                                            fields=('title', 'description', 'caption')))

    leads, seen = [], set()
    for priority,rule in enumerate(rules):
        labels = {key(v) for v in rule.get('labels',[]) + rule.get('roles',[])}
        matches = [clue for clue in candidates
                   if ((key(clue['role']) in labels or (clue['role'].startswith('Fabr.') and key('Fabr.-Nr.') in labels)) and clue['field'] in rule['inputs'])
                   or clue['field'] in rule.get('fields', [])]
        for clue in matches:
            field, value, ref = clue['field'], clue['phrase'], clue['ref']
            if not 2 <= len(value) <= 150:
                continue
            identity = (rule['name'],_identity(value))
            origin = (identity,field,ref,clue['uncertain'])
            if origin in seen:
                continue
            seen.add(origin)
            question = rule.get('question','{value}').replace('{value}',value)
            leads.append(dict(role=rule['name'], group=rule['group'], term=value, identity=identity,
                              unchecked=field=='ocr' or clue['uncertain'], uncertain=clue['uncertain'], asserted=clue['asserted'],
                              quote=clue['quote'], revision=clue['revision'],
                              priority=priority, field=INPUTS.get(field,field), ref=ref,
                              search=rule['search'],unit=rule['unit'],question=question))
    return leads


def _context(row, item):
    """Only keep text bound to the same image or page by the shared resolver."""
    for hit in archive_search.image_context(row):
        kind = hit['kind']
        if kind not in (*page_readings.KINDS,'extract.catalogue_record','extract.caption_candidate'):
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
        field = {'extract.catalogue_record':'title','extract.caption_candidate':'caption'}.get(kind,'ocr')
        yield dict(id=bound['key'],revision=bound['revision_hash'],input=field,text=bound['text'][:4000])


def annotate(items, *, photos=None):
    """Enrich GET results only. Saving a decision does not initiate lead discovery."""
    photos = photos or {}
    batch = workbench_records.photo_ocr_batch(
        photos[i['id']] for i in items if i.get('id') in photos and not i.get('stale')
        and photos[i['id']]['digest'] == i['revision'])
    for item in items:
        if item.get('stale'):
            continue
        kind = item.get('kind')
        readings = []
        if kind=='Foto':
            photo = photos.get(item['id']) or workbench_records.get_photo(item['id'])
            if not photo or photo['digest']!=item['revision']:
                continue
            meta = photo['payload']['metadata']
            rows = batch.get(item['id'], []) if item['id'] in photos else photo_suggestions._photo_ocr(photo)
            readings = [dict(id=r['key'],text=r['text'],revision=r['revision_hash'],input='ocr')
                        for r in rows]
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
            lines = item.get('captionLines', [dict(text=item.get('reviewed', ''), unchecked=False)])
            item.update(ocr=[], leads=[], brief='')
            for line in lines:
                for lead in extract({'caption': line['text']}):
                    if line['unchecked']:
                        lead.update(unchecked=True, asserted=False, field='Bildunterschrift · ungeprüft')
                    item['leads'].append(lead)
            continue
        else:
            continue
        item['ocr'] = readings
        item['leads'] = extract(meta,readings)
        item['brief'] = research_assistant.brief(item)
    return items
