"""Build sharded first-pass extraction plans from qualified unit catalogues.

This is the missing step between existing catalogue/manifest records and the
finite ``archive-research-plan-1`` contract. It performs no recognition and no
recursive filesystem discovery: every object comes from ``CATALOG.csv`` through
``units.selected_members``, which already refuses unresolved order, duplicate
witnesses and size disagreements. Records that cannot be planned are listed with
their reason instead of stopping the whole unit.

Page geometry is read with the existing ``preparation.inspect_page``. Kind is
taken from file signatures, not filename suffixes. Output is a set of new flat
plan shards plus one manifest in the configured work root; nothing is overwritten.
"""
from dataclasses import asdict
import os
from pathlib import Path
import re

from .contracts import Region, Source, encoded, require
from .storage import lock, target, write_json

FORMAT = 'archive-research-plan-spec-1'
MATERIALS = ('clean_print', 'historical_newspaper', 'rd_reports', 'photo')
ROLES = ('preservation_master', 'preservation_surrogate')
DEFAULT_EXTRACTORS = {
    'clean_print': ['pdf-text', 'ocr'],
    'historical_newspaper': ['pdf-text', 'ocr', 'document-layout'],
    'rd_reports': ['pdf-text', 'ocr', 'document-layout'],
    'photo': ['visual', 'faces'],
}
MODEL_FOR = {'document-layout': 'layout', 'visual': 'visual', 'dinov3': 'dinov3', 'faces': 'faces', 'object-regions': 'object-regions'}
SPEC_KEYS = {'format', 'metadata_adopted', 'root', 'unit', 'identity_namespace', 'material',
             'output_prefix'}
OPTIONAL_KEYS = {'record_keys', 'extractors', 'models', 'languages', 'roles',
                 'surrogate_fallback', 'shard_size', 'max_pages_per_member', 'visual_multiscale'}


def file_kind(path):
    """Classify by signature; filenames are not proof of format."""
    with Path(path).open('rb') as handle:
        head = handle.read(8)
    if head.startswith(b'%PDF'):
        return 'pdf'
    if head[:4] in (b'II*\x00', b'MM\x00*', b'II+\x00', b'MM\x00+'):
        return 'tiff'
    if head.startswith(b'\xff\xd8\xff') or head.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'image'
    return None


def load_spec(value):
    require(isinstance(value, dict) and value.get('format') == FORMAT and value.get('metadata_adopted') is False,
            'Plan specification needs format ' + FORMAT + ' and metadata_adopted=false')
    require(SPEC_KEYS <= set(value) <= SPEC_KEYS | OPTIONAL_KEYS, 'Unknown or missing plan specification fields')
    require(value['material'] in MATERIALS, 'Unknown material')
    spec = {'extractors': DEFAULT_EXTRACTORS[value['material']], 'models': {}, 'languages': 'deu+eng',
            'roles': ['preservation_master'], 'surrogate_fallback': True, 'shard_size': 1000,
            'max_pages_per_member': 2000, **value}
    allowed = set(DEFAULT_EXTRACTORS[spec['material']])
    if spec['material'] == 'photo':
        allowed.update(('object-regions', 'sift-features', 'dinov3'))
    require(spec['extractors'] and set(spec['extractors']) <= allowed and
            len(set(spec['extractors'])) == len(spec['extractors']),
            'Extractors must be a distinct subset of ' + ', '.join(sorted(allowed)))
    if 'visual_multiscale' in spec:
        require(type(spec['visual_multiscale']) is bool and {'visual', 'dinov3'}.intersection(spec['extractors']),
                'visual_multiscale requires a boolean and the visual or dinov3 extractor')
    require(set(spec['roles']) <= set(ROLES) and spec['roles'], 'Unknown source role')
    require(type(spec['shard_size']) is int and 1 <= spec['shard_size'] <= 5000, 'Shard size outside 1–5000')
    require(type(spec['max_pages_per_member']) is int and spec['max_pages_per_member'] >= 1, 'Invalid page bound')
    if 'record_keys' in spec:
        keys = spec['record_keys']
        require(isinstance(keys, list) and all(isinstance(k, str) and k for k in keys),
                'record_keys must be a list of keys')
        require(len(keys) == len(set(keys)), 'Duplicate record keys in plan specification')
    models = spec['models']
    require(isinstance(models, dict) and set(models) <= set(MODEL_FOR.values()), 'Unknown model binding')
    for name, model in models.items():
        if name == 'object-regions':
            from .extractors.object_regions import validate_model
            validate_model(model)
        else:
            require(len(Source(**model).sha256) == 64, f'Fingerprint the {name} model Source')
    for extractor in spec['extractors']:
        if extractor == 'visual':
            require('visual' in models, 'Visual extraction needs models.visual')
        if extractor == 'dinov3':
            require('dinov3' in models, 'DINOv3 extraction needs models.dinov3')
        if extractor == 'object-regions':
            require(extractor in models, 'Object detection needs models.object-regions')
    prefix = spec['output_prefix']
    require(isinstance(prefix, str) and prefix and '/' not in prefix and not prefix.startswith('.'),
            'Flat output prefix required')
    return spec


def catalogue_keys(roots, root_name, unit, roles):
    """Distinct record keys in catalogue order; no keys are invented."""
    from .units import table
    rows = table(roots.root(root_name, 'read'), f'{unit}/CATALOG.csv')
    seen, keys = set(), []
    for row in rows:
        key = row.get('record_key', '')
        if key and row.get('file_role') in roles and key not in seen:
            seen.add(key); keys.append(key)
    return keys


def choose_members(members, roles, surrogate_fallback):
    chosen = [m for m in members if m.source.role in roles]
    if not chosen and surrogate_fallback:
        chosen = [m for m in members if m.source.role == 'preservation_surrogate']
    return chosen


def member_pages(roots, member, limit):
    from .preparation import inspect_page, pdf_info
    path = roots.source(member.source)
    kind = file_kind(path)
    require(kind is not None, 'Unsupported file signature')
    if kind == 'pdf':
        count = pdf_info(path, 1)[3]
        indices = range(1, count + 1)
    elif kind == 'tiff':
        from PIL import Image
        with Image.open(path) as image:
            count = getattr(image, 'n_frames', 1)
        indices = range(count)
    else:
        count, indices = 1, range(1)
    require(count <= limit, f'{count} pages exceed max_pages_per_member; plan this member separately')
    return [inspect_page(roots, member.source, member.position, kind, i) for i in indices]


def visual_tiles(page):
    """Half-frame tiles with a quarter-frame stride, including both outer edges."""
    import math
    seen = {(0, 0, page.width, page.height)}
    for row, y in enumerate((0., .25, .5)):
        for column, x in enumerate((0., .25, .5)):
            region = Region(x, y, .5, .5)
            # For tiny raster pages, outward rounding may produce the same crop twice.
            if page.units == 'pixels':
                box = (math.floor(x * page.width), math.floor(y * page.height),
                       math.ceil((x + .5) * page.width), math.ceil((y + .5) * page.height))
                if box in seen:
                    continue
                seen.add(box)
            yield f'tile-{row + 1}-{column + 1}', region


def page_tasks(spec, record_key, page):
    material, models = spec['material'], spec['models']
    base = f'{record_key}/m{page.member}/{page.kind}{page.index}'
    profile = None if material == 'photo' else {'name': material, 'version': 1}
    tasks, skipped = [], []
    for extractor in spec['extractors']:
        if extractor == 'pdf-text' and page.kind != 'pdf':
            continue
        model_name = MODEL_FOR.get(extractor)
        if model_name and model_name not in models:
            skipped.append(extractor); continue
        task = {'id': f'{base}/{extractor}', 'extractor': extractor, 'page': asdict(page)}
        settings = {}
        if extractor == 'ocr':
            settings['languages'] = spec['languages']
        if model_name:
            settings['model'] = models[model_name]
        if settings:
            task['settings'] = settings
        if profile and extractor in ('pdf-text', 'ocr', 'document-layout'):
            task['ocr_profile'] = profile
        if extractor in ('visual','dinov3') and spec.get('visual_multiscale'):
            settings['view_geometry'] = True
            tasks.append(task)
            for label, region in visual_tiles(page):
                tasks.append({**task, 'id': f"{task['id']}/{label}", 'region': asdict(region)})
        else:
            tasks.append(task)
    return tasks, skipped


def validate_recipes(tasks):
    """Build one recipe per distinct extractor/kind/settings signature.

    Recipes probe tool versions and hash language models, so checking every page
    would cost a subprocess per task. Settings are identical across pages of one
    signature; a failure here is an environment problem, not a record exclusion.
    """
    from .runner import recipe_for
    seen = set()
    for task in tasks:
        signature = (task['extractor'], task['page']['kind'], encoded(task.get('settings', {})),
                     encoded(task.get('ocr_profile')))
        if signature not in seen:
            seen.add(signature)
            recipe_for(task)
    return len(seen)


def build(roots, spec, *, validate=True):
    """Return (tasks, manifest) without writing."""
    from .units import selected_members
    keys = spec.get('record_keys')
    if keys is None:
        keys = catalogue_keys(roots, spec['root'], spec['unit'], ROLES)
    tasks, excluded, skipped, pages = [], [], set(), 0
    for key in keys:
        try:
            members = selected_members(roots, spec['root'], spec['unit'], key,
                                       identity_namespace=spec['identity_namespace'])
            chosen = choose_members(members, spec['roles'], spec['surrogate_fallback'])
            require(chosen, 'No member with a selected role')
            planned = []
            record_pages = 0
            missing_models = set()
            for member in chosen:
                for page in member_pages(roots, member, spec['max_pages_per_member']):
                    found, missing = page_tasks(spec, key, page)
                    missing_models.update(missing)
                    if found:
                        planned.extend(found)
                        record_pages += 1
            skipped.update(missing_models)
            if not planned:
                reason = 'No selected extractor applies to these pages'
                if missing_models:
                    reason += ' with the supplied models (missing: ' + ', '.join(sorted(missing_models)) + ')'
                raise ValueError(reason)
            tasks.extend(planned)
            pages += record_pages
        except (ValueError, OSError) as error:
            excluded.append({'record_key': key, 'reason': str(error)[:500]})
    signatures = validate_recipes(tasks) if validate else 0
    manifest = {'format': 'archive-research-plan-manifest-1', 'metadata_adopted': False,
                'specification': spec, 'records_considered': len(keys),
                'records_planned': len(keys) - len(excluded), 'pages': pages, 'tasks': len(tasks),
                'excluded': excluded, 'extractors_skipped_without_model': sorted(skipped),
                'recipe_signatures_validated': signatures,
                'limitations': ['Coverage is limited to catalogue records with resolved members.',
                                'Planned tasks are not extraction results and certify no accuracy.']}
    return tasks, manifest


def existing_shards(root, prefix):
    """Use native path lookup to detect aliases even for unexpected shard numbers."""
    existing = set()
    for entry in root.iterdir():
        suffix = re.search(r'-([0-9]{4,})\.json\Z', entry.name, re.ASCII | re.IGNORECASE)
        if suffix is None:
            continue
        name = f'{prefix}-{suffix[1]}.json'
        if entry.name == name:
            existing.add(name)
            continue
        try:
            canonical = (root / name).lstat()
        except FileNotFoundError:
            continue
        require(not os.path.samestat(canonical, entry.lstat()),
                'Plan shard name conflicts with another spelling: ' + entry.name)
    return existing


def write_plans(roots, spec, *, work='artifacts', validate=True):
    spec = load_spec(spec)
    root = roots.root(work, 'work')
    tasks, manifest = build(roots, spec, validate=validate)
    size = spec['shard_size']
    prefix = spec['output_prefix']
    shards = {
        f'{prefix}-{number:04d}.json': {'format': 'archive-research-plan-1', 'metadata_adopted': False,
                                      'tasks': tasks[start:start+size]}
        for number, start in enumerate(range(0, len(tasks), size), 1)
    }
    manifest_name = prefix + '-manifest.json'
    with lock(root):
        require(not target(root, manifest_name).exists(), 'Plan output already exists: ' + manifest_name)
        existing = existing_shards(root, prefix)
        unexpected = existing.difference(shards)
        require(not unexpected, 'Unexpected plan shards: ' + ', '.join(sorted(unexpected)))
        # Check the entire partial set before filling any gap. A changed source
        # stamp or extractor setting changes the serialized task and stops retry.
        missing = []
        for name, shard in shards.items():
            path = target(root, name)
            if not path.exists():
                missing.append(name)
                continue
            require(name in existing, 'Plan shard name conflicts with another spelling: ' + name)
            expected = (encoded(shard) + '\n').encode()
            require(path.stat().st_size == len(expected) and path.read_bytes() == expected,
                    'Existing plan shard differs: ' + name)
        for name in missing:
            write_json(root, name, shards[name])
        manifest['shards'] = [{'name': name, 'tasks': len(shard['tasks'])} for name, shard in shards.items()]
        write_json(root, manifest_name, manifest)
    return manifest
