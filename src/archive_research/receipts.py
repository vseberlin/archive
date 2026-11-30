"""Verify explicitly selected extraction receipts for downstream local research."""
import hashlib
import json
import math
import re

from .contracts import Region, Result, require
from .storage import target, stamp
from .result_records import checked_digest, identity, retained, content_page


def read_current(roots, work, key, _parents=(), *, verify_source=True, artifact_kinds=None):
    require(isinstance(key,str) and re.fullmatch('[0-9a-f]{64}',key), 'Invalid receipt key')
    require(key not in _parents and len(_parents)<8, 'Cyclic or excessive receipt dependencies')
    data=target(roots.root(work,'work'),key+'.json').read_bytes(); row=json.loads(data)
    result=Result.from_record(row['result'])
    require(result.recipe.key_matches(result.page,result.region,key), 'Receipt key differs')
    require(result.status in ('complete','partial'), 'Extraction unavailable')
    digest = identity(row, data)
    if verify_source:
        roots.source(result.page.source)
    if artifact_kinds is not None:
        require(artifact_kinds and artifact_kinds <= {a.kind for a in result.artifacts},
                'Requested receipt artifacts are missing')
    for artifact in result.artifacts:
        if artifact_kinds is not None and artifact.kind not in artifact_kinds:
            continue
        path=roots.artifact(artifact)
        require(stamp(path)==row['artifact_stamps'][artifact.path], 'Artifact stamp changed')
        require(hashlib.sha256(path.read_bytes()).hexdigest()==artifact.sha256, 'Artifact content changed')
    if verify_source:
        roots.source(result.page.source)
    settings=result.recipe.record()['parameters'].get('settings',{})
    if result.recipe.extractor=='spelling':
        _,parent,_=read_origin(roots,work,settings['ocr_origin'],result.page,(*_parents,key),verify_source=verify_source)
        require(parent.recipe.extractor in ('ocr','document-text') and parent.region==result.region,'Spelling parent binding differs')
    origin=(settings.get('ocr_origin') if result.recipe.extractor=='scan-layout' else
            settings.get('region_origin') if result.recipe.extractor in ('visual', 'dinov3') else
            (settings.get('caption_origin') or settings.get('layout_origin')) if result.recipe.extractor=='ocr' else None)
    if origin is not None:
        _,parent,parent_digest=read_origin(roots,work,origin,result.page,(*_parents,key), verify_source=verify_source)
        require(parent_digest==origin['receipt_sha256'] and content_page(parent.page)==content_page(result.page),
                'Parent extraction receipt changed')
    if result.recipe.extractor=='document-text':
        for parent_origin in [settings['layout_origin'], *settings['ocr_origins'],
                              *([settings['order_origin']] if 'order_origin' in settings else [])]:
            read_origin(roots,work,parent_origin,result.page,(*_parents,key),verify_source=verify_source)
    if result.recipe.extractor=='document-layout' and settings.get('refinement'):
        for parent_origin in (settings['layout_origin'],settings['ocr_origin']):
            read_origin(roots,work,parent_origin,result.page,(*_parents,key),verify_source=verify_source)
    if result.recipe.extractor=='handwriting':
        read_origin(roots,work,settings['layout_origin'],result.page,(*_parents,key),verify_source=verify_source)
    if result.recipe.extractor=='handwriting-decode':
        _,parent,_=read_origin(roots,work,settings['reading_origin'],result.page,(*_parents,key),verify_source=verify_source)
        require(parent.recipe.extractor=='handwriting' and
                parent.recipe.record()['parameters']['settings'].get('retain_scores') is True,
                'Decoding parent must retain original CTC scores')
    if result.recipe.extractor == 'object-outlines':
        validate_outline_origin(roots, work, result.page, settings, (*_parents, key),
                                verify_source=verify_source)
    return row,result,digest


def read_origin(roots, work, origin, page, _parents=(), *, verify_source=True):
    """Inspect the selected immutable parent using the child's verified binding."""
    require(origin['key'] not in _parents and len(_parents) < 8, 'Cyclic or excessive receipt dependencies')
    if 'evidence_sha256' in origin:
        row, result, digest = retained(roots, work, origin['evidence_sha256'])
        if origin['evidence_sha256'] == origin['receipt_sha256']:
            digest = origin['receipt_sha256']
    else:
        # Legacy dependencies keep their exact full-receipt hash. Retention makes
        # them inspectable even after the current receipt is rebound or retried.
        root = roots.root(work, 'work')
        saved = target(root, 'evidence-' + origin['receipt_sha256'] + '.json')
        if saved.exists():
            row, result, digest = retained(roots, work, origin['receipt_sha256'])
            digest = origin['receipt_sha256']
        else:
            row, result, digest = read_current(roots, work, origin['key'], _parents, verify_source=verify_source)
    require(digest == origin['receipt_sha256'] and content_page(result.page) == content_page(page),
            'Parent extraction receipt changed or belongs to another page')
    if verify_source:
        roots.source(page.source, verify_hash=bool(page.source.sha256) and result.page.source != page.source)
    return row, result, digest


def outline_box(page, region):
    """Enclose a normalized proposal on the native pixel grid."""
    require(page.units == 'pixels' and page.kind in ('image', 'tiff'),
            'Object outlines need a native image or TIFF frame')
    try:
        selected = Region(**region)
    except TypeError as error:
        raise ValueError('Grounding DINO proposal needs a normalized source region') from error
    # Normalization can round an integer pixel edge by a fraction of an ulp.
    x = math.floor(selected.x * page.width + 1e-9)
    y = math.floor(selected.y * page.height + 1e-9)
    right = math.ceil((selected.x + selected.width) * page.width - 1e-9)
    bottom = math.ceil((selected.y + selected.height) * page.height - 1e-9)
    return {'x': x, 'y': y, 'width': right - x, 'height': bottom - y}


def validate_outline_provenance(settings):
    provenance = settings.get('box_provenance')
    require(isinstance(provenance, dict), 'Object outlines require explicit box provenance')
    if provenance.get('kind') == 'assistant':
        require(set(provenance) == {'kind', 'record'} and
                isinstance(provenance['record'], str) and provenance['record'].strip(),
                'Assistant box provenance needs a source-review record')
        return
    fields = {'kind', 'key', 'receipt_sha256', 'proposal_id'}
    require(provenance.get('kind') == 'grounding-dino' and
            set(provenance) in (fields, fields | {'evidence_sha256'}) and
            isinstance(provenance['proposal_id'], str) and provenance['proposal_id'].strip(),
            'Grounding DINO box provenance needs a receipt and proposal ID')
    for name in ('key', 'receipt_sha256', 'evidence_sha256'):
        if name in provenance:
            checked_digest(provenance[name])


def validate_outline_origin(roots, work, page, settings, _parents=(), *, verify_source=True):
    validate_outline_provenance(settings)
    provenance = settings['box_provenance']
    if provenance['kind'] == 'assistant':
        return
    row, parent, _ = read_origin(roots, work, provenance, page, _parents, verify_source=verify_source)
    require(parent.status in ('complete', 'partial') and parent.recipe.extractor == 'object-regions' and
            parent.recipe.record()['parameters'].get('detector') == 'transformers-grounding-dino' and
            parent.recipe.key_matches(parent.page, parent.region, provenance['key']) and
            any(artifact.kind == 'object-region-detections' for artifact in parent.artifacts),
            'Outline origin must be a Grounding DINO detection receipt')
    feature = row.get('feature', {})
    require(isinstance(feature, dict) and feature.get('kind') == 'object-regions' and
            isinstance(feature.get('regions'), list), 'Outline origin lacks object proposals')
    selected = next((proposal for proposal in feature['regions']
                     if isinstance(proposal, dict) and proposal.get('id') == provenance['proposal_id']), None)
    require(selected is not None, 'Outline origin does not contain the selected proposal')
    require(settings['box'] == outline_box(page, selected.get('region')),
            'Outline box differs from the selected Grounding DINO proposal')
