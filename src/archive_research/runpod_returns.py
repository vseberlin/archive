"""Source-bound return packets, independent of the upload area and private source maps."""
import csv
from collections import Counter
import io
import json
from pathlib import Path
from statistics import mean
from zipfile import ZipFile

from .research_supplement import _check, _file_hash
from .unit_config import UNIT_FOLDERS
from .workbench_inputs import _clip_space, _digest, _key, _locator, _row, _sha, _stamp

NAME = 'runpod-returns-20261222.zip'
INPUTS = 'runpod-inputs-20261222.zip'
COUNTS = {'paragon': (82, 208), 'aeb': (0, 1), 'bibliothek': (0, 1),
          'kurt-schwarz': (0, 1), 'trafo': (0, 8)}


def _source(unit, catalogue, image):
    src = image['source']
    path = src['path']
    item = catalogue[path]
    role = item['file_role']
    _check(src['root'] == 'holdings' and src['sha256'] == _sha(item['final_sha256'])
           and image['source_role'] == role and image['record_key'] == item['record_key']
           and image['restriction'] == item['representation_access_restriction' if unit == 'kurt-schwarz'
                                           else 'access_restriction'], path)
    if unit == 'paragon':
        _check(role in ('preservation_master', 'preservation_surrogate')
               and image['restriction'] == 'publication blocked', path)
    else:
        _check(role == ('access_derivative' if unit == 'kurt-schwarz' else 'preservation_master')
               and image['prior_record'].startswith(unit + ':extract.ocr:'), path)
        if unit == 'aeb':
            parts = json.loads(image['prior_record'].split(':', 2)[2])
            _check(parts[1:3] == [path, src['page']] and path.endswith('.pdf'), path)
    return dict(source=src, record_key=item['record_key'], file_role=role,
                access_restriction=image['restriction'], metadata_adopted=False)


def _project(unit, packet, lane, loc, image, mode, record, doc, package):
    member = mode + '.json'
    key = image['key']
    _check(record['key'] == key and record['status'] == 'ok'
           and record['raster_sha256'] == image['sha256']
           and all(record[k] == image[k] for k in ('width', 'height')), key)
    result = dict(loc, member=packet + '-result.zip', archive_member=member, key=key)
    _check(all(image['geometry'][k] == image[k] for k in ('width', 'height', 'sha256')), key)
    payload = dict(image['binding'], method=mode, result=result, transport=image['geometry'])
    if mode == 'ocr':
        words = record['words']
        _check(lane == 'ocr' and words and all(
            0 <= x < u <= image['width'] and 0 <= y < v <= image['height']
            for x, y, u, v in (w['page_box_xyxy'] for w in words)), key)
        text = ' '.join(w['text'] for w in words).strip()
        payload.update(content=dict(record=record, recipe=doc['recipe']), text=text,
                       coordinate_space='OCR raster pixels, xyxy, top left, exclusive ends',
                       status='unreviewed', review=image['review'])
        kind = 'extract.ocr'
        if unit != 'paragon':
            kind = 'extract.trial_ocr'
            payload.update(prior_record=image['prior_record'], status='alternative reading',
                           variants=[dict(text=text, receipts=[result['member']])])
        return _row(unit, kind, (NAME, packet, key), payload, text)

    view = image['view_key']
    _check(unit == 'paragon' and lane == 'visual' and payload['file_role'] == 'preservation_surrogate'
           and view == _key(unit, 'catalogue-image', payload['record_key'],
                            payload['source']['path'].removeprefix('units/paragon/')), key)
    payload.update(view_key=view, content=record)
    vector = space = None
    if mode == 'clip':
        vector, model = record['embedding'], record['model']
        space = _clip_space(len(vector), model['sha256'], model['frame'])
        _check(space and model['name'] == 'OpenCLIP ViT-B-32', key)
    elif mode == 'sift':
        # The gallery can read NPZ directly from a unit package.
        name = record['member']
        _check(name == key + '.npz' and _digest(package.read(name)) == record['sha256'], name)
        payload['content'] = dict(record, result=dict(loc, archive_member=name,
                                                      member_sha256=record['sha256']))
    return _row(unit, 'extract.' + mode, (NAME, member, view), payload, '', vector, space)


def iter_runpod_rows(unit, *, holdings_root, research_root):
    if unit not in COUNTS:
        return
    folder = UNIT_FOLDERS[unit]
    path = Path(research_root).resolve(strict=True) / folder / 'evidence' / NAME
    flagged = {}
    return_digest = None
    for row in _read(unit, holdings_root, path):
        if row.kind == 'extract.runpod_return':
            return_digest = row.payload['result']['sha256']
        if row.kind in ('extract.ocr', 'extract.trial_ocr'):
            words = row.payload['content']['record']['words']
            if round(mean(w['confidence'] for w in words), 2) < 50:
                flagged[row.key] = row
        yield row
    yield from _inputs(unit, path, flagged, return_digest)


def _excerpt(prior, item, loc):
    p = prior.payload
    raster = p['transport']
    text, reason = item['text'], item['reason']
    x, y, u, v = box = item['box_xyxy']
    _check(item['source'] == p['source'] and item['raster_sha256'] == raster['sha256']
           and item['prior_record'] == prior.key and all(type(n) is int for n in box)
           and 0 <= x < u <= raster['width'] and 0 <= y < v <= raster['height']
           and isinstance(text, str) and text == text.strip()
           and (reason == 'excerpt' if text else reason in ('faded', 'clipped', 'no caption')),
           prior.key)
    payload = {k: p[k] for k in ('source', 'record_key', 'file_role', 'access_restriction',
                                 'transport', 'coordinate_space')}
    payload.update(result=dict(loc, member='readings.json', key=prior.key), prior_record=prior.key,
                   original=p['text'], text=text, box_xyxy=box, reason=reason,
                   status='AI visual proposal, partial, unreviewed', metadata_adopted=False)
    return _row(prior.unit, 'extract.ocr_excerpt', (prior.key,), payload, text)


def _inputs(unit, returns, flagged, return_digest):
    """Keep the original pixel grids and partial readings separate from producer output."""
    path = returns.with_name(INPUTS)
    checksum = path.with_suffix('.zip.sha256')
    if not any(f.exists() or f.is_symlink() for f in (path, checksum)):
        return
    stamps = {}
    for f in (returns, path, checksum):
        _check(f.resolve(strict=True) == f and f.is_file(), f)
        stamps[f] = _stamp(f)
    digest = _file_hash(path)
    _check(checksum.read_text() == f'{digest}  {INPUTS}\n', checksum)
    loc = _locator('research', f'{UNIT_FOLDERS[unit]}/evidence/{INPUTS}', digest)
    with ZipFile(returns) as results, ZipFile(path) as package:
        packets = json.loads(results.read('index.json'))['packets']
        doc = json.loads(package.read('readings.json'))
        rows = doc['readings']
        _check(doc['unit'] == unit and doc['metadata_adopted'] is False
               and doc['returns_sha256'] == return_digest == _file_hash(returns)
               and len(rows) == len(flagged) and {r['prior_record'] for r in rows} == flagged.keys()
               and sorted(package.namelist()) == sorted(['readings.json'] + [k+'-input.zip' for k in packets]), path)
        for key, spec in packets.items():
            data = package.read(key + '-input.zip')
            _check(_digest(data) == spec['verified']['input_sha256'], key)
            with ZipFile(io.BytesIO(data)) as images:
                expected = {i['path']: i['sha256'] for i in spec['images']}
                _check(len(expected) == len(spec['images'])
                       and sorted(images.namelist()) == sorted([*expected, 'manifest.json'])
                       and images.read('manifest.json') == results.read(key+'-manifest.json'), key)
                for name, sha in expected.items():
                    _check(_digest(images.read(name)) == sha, name)
        yield _row(unit, 'extract.runpod_inputs', (INPUTS,), dict(
            result=loc, returns_sha256=doc['returns_sha256'], metadata_adopted=False,
            packets=sorted(packets), readings=len(rows)))
        for item in rows:
            yield _excerpt(flagged[item['prior_record']], item, loc)
    for f, stamp in stamps.items():
        _check(_stamp(f) == stamp, f)


def _read(unit, holdings_root, path):
    folder = UNIT_FOLDERS[unit]
    checksum = path.with_suffix('.zip.sha256')
    if not any(f.exists() or f.is_symlink() for f in (path, checksum)):
        return
    catalogue = Path(holdings_root).resolve(strict=True) / 'units' / folder / 'CATALOG.csv'
    stamps = {}
    for f in (path, checksum, catalogue):
        _check(f.resolve(strict=True) == f and f.is_file(), f)
        stamps[f] = _stamp(f)
    digest = _file_hash(path)
    _check(checksum.read_text() == f'{digest}  {NAME}\n', checksum)
    loc = _locator('research', f'{folder}/evidence/{NAME}', digest)
    with ZipFile(path) as package:
        index = json.loads(package.read('index.json'))
        members = index['members']
        _check(index['unit'] == unit and index['catalogue_sha256'] == _file_hash(catalogue)
               and sorted(package.namelist()) == sorted([*members, 'index.json']), path)
        for name, expected in members.items():
            _check(Path(name).name == name and _digest(package.read(name)) == expected, name)
        yield _row(unit, 'extract.runpod_return', (NAME,), dict(
            result=loc, catalogue_sha256=index['catalogue_sha256'], metadata_adopted=False,
            packets=sorted(index['packets'])))
        selected = {i['source']['path'] for p in index['packets'].values() for i in p['images']}
        sources = {}
        with catalogue.open(encoding='utf-8-sig', newline='') as handle:
            for item in csv.DictReader(handle):
                name = f"units/{folder}/" + item['final_relative_path']
                if name in selected:
                    _check(name not in sources, name)
                    sources[name] = item
        _check(sources.keys() == selected, unit)
        seen = set()
        counts = Counter()
        for packet, spec in sorted(index['packets'].items()):
            lane, images = spec['lane'], spec['images']
            receipt = spec['verified']
            raw = package.read(packet + '-manifest.json')
            name = packet + '-result.zip'
            _check(lane in ('ocr', 'visual') and receipt['lane'] == lane
                   and receipt['complete'] and receipt['metadata_adopted'] is False
                   and receipt['inputs'] == len(images) and receipt['manifest_sha256'] == _digest(raw)
                   and receipt['result_sha256'] == members[name]
                   and spec['marker'] == {k: receipt[k] for k in ('result_sha256', 'result_bytes', 'input_sha256')},
                   packet)
            public = json.loads(raw)['images']
            _check(public == [{k: i[k] for k in ('key', 'role', 'path', 'width', 'height', 'sha256')}
                              for i in images], packet)
            for image in images:
                image['binding'] = _source(unit, sources, image)
                src = image['source']
                identity = (lane, src['path'], src.get('page'))
                _check(identity not in seen, identity)
                seen.add(identity)
                counts[lane] += 1
            with ZipFile(io.BytesIO(package.read(name))) as result:
                for mode in (('ocr',) if lane == 'ocr' else ('clip', 'sift', 'dino')):
                    doc = json.loads(result.read(mode + '.json'))
                    records = {r['key']: r for r in doc['rows']}
                    _check(doc['mode'] == mode and doc['lane'] == lane and not doc['metadata_adopted']
                           and doc['input_sha256'] == receipt['input_sha256']
                           and doc['manifest_sha256'] == receipt['manifest_sha256']
                           and len(records) == len(doc['rows']) == len(images)
                           and set(records) == {i['key'] for i in images}, packet)
                    for image in images:
                        yield _project(unit, packet, lane, dict(loc, member_sha256=members[name]),
                                       image, mode, records[image['key']], doc, package)
        _check((counts['visual'], counts['ocr']) == COUNTS[unit], unit)
    for f, stamp in stamps.items():
        _check(_stamp(f) == stamp, f)
