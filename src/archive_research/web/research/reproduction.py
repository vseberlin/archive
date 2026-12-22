"""One bounded figure-to-photograph comparison and its documentary leads."""
from hashlib import sha256
import json
from pathlib import Path
import re

from django.conf import settings

from archive_research.common import plain_file
from archive_research.workbench_inputs import _key
from ..search.archive_search import FIELDS, describe, lookup, source_of, text_hits
from ..search.inventory import photo_number
from ..links import _url
from ..search.workbench_records import _rows


def receipt(config):
    raw = plain_file(Path(config['receipt'])).read_bytes()
    if sha256(raw).hexdigest() != config['sha256']:
        raise ValueError('Comparison receipt changed')
    return json.loads(raw)['feb_tfa_reproduction_proposal']


def applicable(proof, query, row):
    visual = proof['visual_query']
    number = photo_number(proof.get('visible_photo_number') or '')
    document = proof['feb_page_geometry']['record_key']
    if query:
        return bool(number and photo_number(query) == number) or query.casefold() in (
            document.casefold(), proof['printed_caption'].split()[0].casefold())
    if not row:
        return False
    keys = {visual['feb_figure'], visual['tfa_ranks'][0]['key']}
    if row['key'] in keys or row['payload'].get('view_key') in keys:
        return True
    if row['unit'] == 'tfa':
        return row['payload'].get('object_key') in keys
    return row['unit'] == 'feb' and (source_of(row) == visual['source'] or
                                    (row['kind'] == 'extract.catalogue_record' and row['title'] == document))


def _number_reading(text, number):
    # A complete number must occupy its own line. Prefixes and suffixes
    # matter, and a competing reading anywhere on the page blocks the trail.
    candidates = [line.strip() for line in text.splitlines()
                  if re.search(r'(?:[0-9][ \u00a0\t-]*){7}', line)]
    if not candidates:
        return 'uncertain'
    if number and all(photo_number(line) == number for line in candidates):
        return 'agrees'
    return 'conflict'


def _number_agrees(text, number):
    return _number_reading(text, number) == 'agrees'


def _source_ocr(source):
    rows = _rows('workbench', f"""
        SELECT {FIELDS} FROM workbench.record
        WHERE unit = 'feb' AND kind = 'extract.ocr'
          AND payload->'source'->>'path' = %s
          AND payload->'source'->>'page' = %s
          AND payload->'source'->>'sha256' = %s
        LIMIT 2
    """, [source['path'], str(source['page']), source['sha256']])
    return rows[0] if len(rows) == 1 else None


def _verified(proof, figure, photo, ocr, crop, image):
    v, g = proof['visual_query'], proof['feb_page_geometry']
    if not all((figure, photo, ocr, crop, image)):
        return False
    f, m = figure['payload'], photo['payload']['metadata']
    c, t = crop['payload'], image['payload']
    locator, access = c['input'], t['input']
    result = v['result']
    inventory = [r['excerpt'].splitlines()[0] for r in proof['documentary_search']['matched_records']
                 if (r['unit'], r['kind'], r['record_key']) == ('tfa', 'catalogue.objects', photo['key'])]
    return all((
        proof['source_pdf_hash_verified'] is True, proof['figure_crop_hash_verified'] is True,
        proof['tfa_access_hash_verified'] is True,
        figure['unit'] == 'feb' and figure['kind'] == 'extract.figure',
        ocr['unit'] == 'feb' and ocr['kind'] == 'extract.ocr',
        photo['unit'] == 'tfa' and photo['kind'] == 'catalogue.objects',
        f['source'] == ocr['payload']['source'] == c['source'] == v['source'],
        f['result'] == result, g['record_key'] == f['record_key'], g['result_key'] == result['key'],
        g['source_path'] == v['source']['path'], g['source_sha256'] == v['source']['sha256'],
        g['source_root'] == v['source']['root'], g['page'] == v['source']['page'],
        g['result_member'] == result['archive_member'],
        f['content']['features']['sift']['sha256'] == proof['sift']['source_npz_sha256'],
        c['view_key'] == figure['key'] == v['feb_figure'], locator['path'] == result['path'],
        locator['member'] == result['archive_member'], locator['sha256'] == result['sha256'],
        locator['member_sha256'] == result['member_sha256'],
        inventory == [m['inventory']],
        t['view_key'] == t['object_key'] == photo['key'] == v['tfa_ranks'][0]['key'],
        m['access_sha256'] == proof['tfa_access_sha256'] == 'sha256:' + access['sha256'],
        m['access_relative_path'] == proof['tfa_access_relative_path'],
        access['path'] == 'units/tfa/' + m['access_relative_path'],
        m['master_sha256'].removeprefix('sha256:') == t['source']['sha256'],
        any(line.get('text') == proof['printed_caption'] and result['key'] in line.get('proposed_figure_ids', [])
            for line in ocr['payload']['content']['captions']),
    ))


def investigate(proof, term):
    visual = proof['visual_query']
    figure = lookup(visual['feb_figure'])
    photo = lookup(visual['tfa_ranks'][0]['key'])
    if not figure or not photo:
        return None
    ocr = _source_ocr(visual['source'])
    crop = lookup(_key('feb', 'embedding', 'dinov3-batch', figure['key']))
    image = lookup(_key('tfa', 'embedding', 'dinov3-batch', photo['key']))
    if not _verified(proof, figure, photo, ocr, crop, image):
        return None
    meta = photo['payload']['metadata']
    number_hint = proof.get('visible_photo_number') or ''
    number = photo_number(meta['inventory'])
    reading = _number_reading(ocr['payload']['text'], number)
    if (reading == 'conflict'
            or _number_reading(number_hint, number) == 'conflict'):
        return None
    if not term or term.casefold() not in meta['title'].casefold().split():
        return None
    # Follow the catalogue term once. Do not follow the original page or launch
    # a second image search from a technical reference.
    documents, seen = [], {(visual['source']['path'], visual['source']['page'])}
    for hit in text_hits(term):
        if hit['unit'] == 'tfa' or hit['kind'] not in ('extract.ocr', 'extract.native_text', 'extract.draft_transcript'):
            continue
        identity = hit['path'], hit['page']
        if identity not in seen and hit['path']:
            documents.append(hit)
            seen.add(identity)
        if len(documents) == 5:
            break
    other = lookup(visual['tfa_ranks'][1]['key'])
    return dict(figure=describe(crop), photograph=describe(image), photo=describe(photo), meta=meta,
                ocr=describe(ocr), number=number_hint, reading_agrees=bool(photo_number(number_hint))
                and reading == 'agrees', caption=proof['printed_caption'],
                term=term, documents=documents, sift=proof['sift'], rank=visual['tfa_ranks'][0],
                alternative=describe(other) if other else None, term_url=_url('archive_research', q=term))


def trail(query, row, hits=()):
    """Reopen the original pair only from its endpoints or a direct query.

    A second photograph or technical leaf can retrieve the equipment context
    without becoming another endpoint of the reviewed reproduction.
    """
    config = settings.PROJECT.get('reproduction_example')
    if not config:
        return {}
    try:
        proof = receipt(config)
        direct = applicable(proof, query, row)
        term = config['catalogue_term']
        selected = row
        if not direct and config.get('entity_key'):
            # Inventory is a lookup hint. Require an actual catalogue row.
            if query and photo_number(query):
                matches = [h for h in hits if h['kind'] == 'catalogue.objects' and h['unit'] == 'tfa'
                           and photo_number(h['title']) == photo_number(query)]
                selected = matches[0] if len(matches) == 1 else None
            if selected and selected['unit'] == 'tfa' and selected['kind'] == 'embedding':
                selected = lookup(selected['payload'].get('object_key') or '')
            if query.casefold() in {term.casefold(), config['entity_key'].casefold(),
                                   *(name.casefold() for name in config.get('aliases', []))}:
                direct = True
            elif not selected or not mentions(selected, term):
                return {}
        elif not direct:
            return {}
        result = investigate(proof, term)
        if result:
            if direct:
                return {'trail': result}
            return {'related_equipment': result, 'mention': selected}
    except (OSError, ValueError, TypeError, KeyError, IndexError):
        pass
    return {'unresolved': True}


def mentions(row, term):
    """Literal mentions can retrieve a lead, never establish a match."""
    if row['kind'] == 'catalogue.objects':
        text = row['payload']['metadata'].get('title', '')
    elif row['kind'] in ('extract.ocr', 'extract.native_text', 'extract.draft_transcript', 'passage'):
        text = row['text']
    else:
        return False
    return bool(term and re.search(r'(?<!\w)' + re.escape(term) + r'(?!\w)', text or '', re.I))
