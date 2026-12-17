"""Readable staff review history for exact workbench evidence bindings."""
from datetime import datetime, timezone
from functools import cached_property
import json
from math import isfinite
from pathlib import Path
import re

from archive_research.common import (
    ReviewError, atomic_write, content_revision, file_lock, plain_file, read_bytes, require, work_root,
)
from archive_research.contracts import encoded, relative_path
from archive_research.workbench_inputs import _key


MATCH_STATUSES = ('accepted', 'rejected', 'unsure')
BASELINE_STATUSES = ('bearbeitet', 'offen', 'zurückgestellt')
COMPARISON_VERDICTS = ('yes', 'partial', 'no', 'unsure')
BULK_DISMISS_LIMIT = 20
BULK_DISMISS_REASON = 'Weitere Vorschläge gemeinsam verworfen.'
LINE_ROLES = ('caption', 'heading', 'context', 'unrelated', 'unsure')
HISTORY_NAME = 'workbench-reviews.jsonl'


class ReviewConflict(ReviewError):
    """The submitted comparison or its review changed since it was opened."""


def _private_root(value):
    require(isinstance(value, (str, Path)) and Path(value).is_absolute(),
            'Review owner must be an absolute path')
    root = work_root(value)
    require(root.stat().st_mode & 0o077 == 0, 'Review owner must be private')
    return root


def review_root(machine):
    """Read the explicit, existing archive-wide review owner from the private configuration."""
    value = machine.get('workbench', {}).get('review_root')
    return None if value is None else _private_root(value)


def _text(value, label, maximum, *, nonempty=False):
    require(isinstance(value, str) and len(value) <= maximum and '\x00' not in value
            and (not nonempty or value.strip()), f'Invalid {label}')
    try:
        value.encode('utf-8')
    except UnicodeError as error:
        raise ReviewError(f'Invalid {label}') from error
    return _line_endings(value)


def _line_endings(value):
    return value.replace('\r\n', '\n').replace('\r', '\n')


def _sha256(value):
    if isinstance(value, str):
        value = value.removeprefix('sha256:').lower()
        if re.fullmatch('[a-f0-9]{64}', value):
            return value
    raise ReviewError('Missing or invalid evidence SHA-256')


def _relative(path):
    try:
        relative_path(path)
    except ValueError as error:
        raise ReviewError('Invalid evidence locator') from error
    return path


def _locator(value, root, prefix):
    require(isinstance(value, dict) and value.get('root') == root, 'Invalid evidence root')
    path = _relative(value.get('path'))
    require(path.startswith(prefix + '/'), 'Evidence outside its archive unit')
    locator = {'root': root, 'path': path, 'sha256': _sha256(value.get('sha256'))}
    if 'member' in value:
        locator['member'] = _relative(value['member'])
    if 'member_sha256' in value:
        locator['member_sha256'] = _sha256(value['member_sha256'])
    if 'selector' in value:
        selector = _text(value['selector'], 'result selector', 1024, nonempty=True)
        require(selector.startswith('/'), 'Invalid result selector')
        locator['selector'] = selector
    if root == 'holdings' and prefix == 'units/wf-sender':
        page = value.get('page')
        require(type(page) is int and page >= 1 and path.lower().endswith('.pdf'), 'Invalid source PDF leaf')
        locator.update(page=page, representation=value.get('representation'))
    return locator


def _record(record):
    require(isinstance(record, dict) and isinstance(record.get('payload'), dict), 'Missing evidence record')
    return _text(record.get('key'), 'evidence key', 1024, nonempty=True), record['payload']


def _photo_evidence(photo):
    key, payload = _record(photo)
    metadata = payload.get('metadata')
    require(isinstance(metadata, dict) and key.startswith('tfa:catalogue.objects:'), 'Invalid photograph')
    evidence = {'key': key}
    for role, field in (('source', 'master'), ('display', 'access')):
        path = _relative(metadata.get(f'{field}_relative_path'))
        if not path.startswith('units/'):
            path = f'units/tfa/{path}'
        evidence[role] = _locator({'root': 'holdings', 'path': path, 'sha256': metadata.get(f'{field}_sha256')},
                                  'holdings', 'units/tfa')
    return evidence


def _page_evidence(payload, page):
    page_key, parent = _record(page)
    require(page_key == _key('wf-sender', 'page', payload.get('page_key'))
            and parent.get('source') == payload.get('source')
            and parent.get('coordinate_space') == payload.get('coordinate_space'), 'Mismatched PDF leaf')
    box = payload.get('box_pdf_pt_xyxy')
    size = parent.get('pdf_dimensions_pt')
    require(isinstance(box, list) and len(box) == 4 and isinstance(size, list) and len(size) == 2
            and all(type(value) in (int, float) and isfinite(value) for value in [*box, *size]), 'Invalid PDF box')
    left, top, right, bottom = box
    width, height = size
    require(0 <= left < right <= width and 0 <= top < bottom <= height, 'Invalid PDF box')
    return {'page_key': page_key, 'source': _locator(payload.get('source'), 'holdings', 'units/wf-sender'),
            'box_pdf_pt_xyxy': box.copy(), 'pdf_dimensions_pt': size.copy(),
            'coordinate_space': _text(payload.get('coordinate_space'), 'coordinate space', 1024, nonempty=True)}


def _crop_evidence(crop):
    key, payload = _record(crop)
    require(payload.get('method') == 'wf-figure'
            and key == _key('wf-sender', 'region', 'wf-figure', payload.get('crop_key')), 'Invalid clipping')
    result = _locator(payload.get('result'), 'research', 'wf-sender')
    image = _locator(payload.get('crop'), 'research', 'wf-sender')
    require('member' in result and 'selector' in result and 'member' in image and 'member_sha256' in image,
            'Incomplete clipping locator')
    return {'key': key, **_page_evidence(payload, crop.get('page')), 'result': result, 'image': image}


def _line_evidence(passage, page):
    key, payload = _record(passage)
    require(payload.get('method') == 'caption'
            and key == _key('wf-sender', 'passage', 'caption', payload.get('page_key'), payload.get('caption_id')),
            'Invalid newspaper line')
    result = _locator(payload.get('result'), 'research', 'wf-sender')
    require('selector' in result, 'Incomplete line locator')
    raw = passage.get('text')
    _text(raw, 'raw OCR', 100_000)
    return {'key': key, **_page_evidence(payload, page), 'result': result, 'raw_ocr': raw}


def _line_bindings(crop, passage):
    clipping = _crop_evidence(crop)
    page = crop.get('page')
    line = _line_evidence(passage, page)
    if 'page' in passage:
        require(_line_evidence(passage, passage['page']) == line, 'Mismatched PDF leaf')
    candidates = crop.get('captions', [])
    matching = [candidate for candidate in candidates if candidate.get('key') == line['key']]
    require(len(matching) == 1 and _line_evidence(matching[0], page) == line,
            'Newspaper line is not bound to this clipping')
    association = _locator(crop['payload'].get('caption_result'), 'research', 'wf-sender')
    require('selector' in association, 'Incomplete clipping and line association')
    return {'crop': clipping, 'line': line, 'association': association}, {'line': line}


def _baseline_evidence(evidence):
    require(isinstance(evidence, dict) and type(evidence.get('id')) is int and evidence['id'] >= 0,
            'Invalid test case number')
    return {'id': evidence['id'],
            'title': _text(evidence.get('title'), 'test case title', 2000, nonempty=True),
            'question': _text(evidence.get('question'), 'test case question', 20_000, nonempty=True),
            'locator': _text(evidence.get('locator'), 'test case locator', 4000, nonempty=True),
            'source': _relative(_text(evidence.get('source'), 'test case source', 4096, nonempty=True))}


def _baseline_metrics(metrics):
    counts = ('decisions', 'corrections', 'reopens')
    require(isinstance(metrics, dict) and metrics.keys() <= {'known', 'minutes', *counts},
            'Invalid test case metrics')
    if 'known' in metrics:
        require(metrics['known'] in ('ja', 'nein'), 'Invalid prior knowledge')
    if 'minutes' in metrics:
        minutes = _text(metrics['minutes'], 'elapsed minutes', 24)
        require(re.fullmatch(r'[0-9]+(?:\.[0-9]+)?', minutes), 'Invalid elapsed minutes')
    require(all(type(metrics[key]) is int and metrics[key] >= 0 for key in counts if key in metrics),
            'Invalid test case count')
    return metrics.copy()


def _baseline_decision(status, finding, citation, metrics):
    require(status in BASELINE_STATUSES, 'Invalid test case status')
    return {'status': status, 'finding': _text(finding, 'test case finding', 20_000, nonempty=True).strip(),
            'citation': _text(citation, 'test case citation', 4000, nonempty=status == 'bearbeitet').strip(),
            'metrics': _baseline_metrics(metrics)}


def _comparison_result(value):
    require(isinstance(value, dict) and value.get('verdict') in COMPARISON_VERDICTS,
            'Invalid comparison verdict')
    return {'binding': _sha256(value.get('binding')), 'verdict': value['verdict'],
            'origin': _text(value.get('origin'), 'proposal origin', 2000, nonempty=True),
            'original': _text(value.get('original'), 'original proposal', 8000, nonempty=True),
            'reading': _text(value.get('reading'), 'reviewed proposal', 8000, nonempty=True)}


def _page_reading_evidence(evidence):
    """Keep imports immutable. Bind the edited reading to its complete displayed inputs."""
    from archive_research.extract_import import UNIT_FOLDERS

    unit = evidence['unit']
    folder = UNIT_FOLDERS[unit]
    src = evidence['source']
    path = _relative(src['path'])
    require(src['root'] == 'holdings' and (
            path.startswith((f'units/{folder}/masters/', f'units/{folder}/export/'))
            or (unit == 'aeb' and path.startswith('units/aeb/documents/') and path.lower().endswith('.pdf')
                and evidence['key'].startswith('aeb:extract.native_text:'))),
            'Invalid page source')
    _sha256(src['sha256'])
    if path.lower().endswith('.pdf'):
        require(type(src.get('page')) is int and src['page'] > 0, 'Invalid physical page')
    inputs = evidence['inputs']
    require(isinstance(inputs, list) and 1 <= len(inputs) <= 8 and inputs[0]['key'] == evidence['key'],
            'Missing reading sources')
    for item in inputs:
        key = _text(item['key'], 'reading key', 1024, nonempty=True)
        require(key.startswith(unit + ':extract.'), 'Foreign reading')
        _sha256(item['digest'])
    _text(evidence['original'], 'raw reading', 50000)
    _text(evidence['prepared'], 'prepared reading', 50000)
    return evidence


def _reading_keys(evidence):
    # A new extraction can change the preferred reading. It must not hide an
    # earlier reviewer revision for this physical page.
    src = evidence['source']
    return [evidence['unit'], src['path'], str(src.get('page', '')), str(src.get('frame', 0)),
            str(src.get('member', ''))]


def _fingerprint(evidence):
    return content_revision(encoded(evidence).encode('utf-8'))


def _state(index, kind, keys, evidence):
    history = index.get((kind, tuple(keys)), [])
    latest = history[-1] if history else None
    stale = bool(latest and latest['binding'] != _fingerprint(evidence))
    return {'revision': latest['revision'] if latest else 0,
            'current': None if stale else latest, 'history': tuple(history), 'stale': stale}


def _load_history(data):
    index = {}
    try:
        require(not data or data.endswith(b'\n'), 'Incomplete review history')
        for row in data.splitlines():
            operation = json.loads(row)
            require(operation['schema'] == 1 and operation['metadata_adopted'] is False,
                    'Invalid review operation')
            author = _text(operation['author'], 'review author', 150, nonempty=True)
            created_at = operation['created_at']
            require(datetime.fromisoformat(created_at).utcoffset() is not None, 'Invalid review timestamp')
            records = operation['records']
            require(isinstance(records, list) and 1 <= len(records) <= 2, 'Invalid review operation size')
            if len(records) == 2:
                relationship, transcription = records
                require(relationship['kind'] == 'relationship' and transcription['kind'] == 'transcription'
                        and relationship['evidence']['line'] == transcription['evidence']['line'],
                        'Invalid combined line adjudication')
            for record in records:
                kind, keys = record['kind'], record['keys']
                evidence = record['evidence']
                if kind == 'page_reading':
                    expected_keys = _reading_keys(_page_reading_evidence(evidence))
                    _text(record['text'], 'reviewed page reading', 50000, nonempty=True)
                elif kind == 'baseline':
                    require(_baseline_evidence(evidence) == evidence, 'Invalid test case evidence')
                    expected_keys = [str(evidence['id'])]
                    decision = _baseline_decision(record['status'], record['finding'], record['citation'],
                                                  record['metrics'])
                    require(all(record[key] == value for key, value in decision.items()), 'Invalid test case decision')
                    if 'comparison' in record:
                        require('caption' not in record and _comparison_result(record['comparison']) == record['comparison'],
                                'Invalid saved comparison')
                    if 'caption' in record:
                        snapshot = record['caption']
                        require(isinstance(snapshot, dict) and snapshot['role'] in LINE_ROLES
                                and _sha256(snapshot['binding']) == snapshot['binding']
                                and _sha256(snapshot['reading_revision']) == snapshot['reading_revision'],
                                'Invalid caption review')
                else:
                    expected = {'match': ('photo', 'crop'), 'relationship': ('crop', 'line'),
                                'transcription': ('line',)}[kind]
                    expected_keys = [evidence[item]['key'] for item in expected]
                require(keys == expected_keys and record['binding'] == _fingerprint(evidence),
                        'Invalid review evidence binding')
                if kind == 'match':
                    require(record['status'] in MATCH_STATUSES, 'Invalid match decision')
                    _text(record['reason'], 'review reason', 2000)
                elif kind == 'relationship':
                    require(record['role'] in LINE_ROLES, 'Invalid line role')
                elif kind == 'transcription':
                    _text(record['text'], 'corrected transcription', 8000)
                history = index.setdefault((kind, tuple(keys)), [])
                revision = record['revision']
                require(type(revision) is int and revision == len(history) + 1
                        and record['supersedes'] == (revision - 1 or None), 'Invalid review revision sequence')
                history.append({**record, 'author': author, 'created_at': created_at})
    except (ValueError, KeyError, TypeError) as error:
        raise ReviewError('Unreadable workbench review history') from error
    return index


class ReviewStore:
    """One snapshot per view. Recheck the authoritative history for each save."""

    def __init__(self, root, *, backend=None, check_legacy=None):
        self.root = _private_root(root)
        self.backend = backend
        self.check_legacy = check_legacy
        self.path = self.root / HISTORY_NAME

    def _read(self):
        if self.backend is not None:
            return self.backend.read()
        if self.check_legacy:
            self.check_legacy()
        plain_file(self.path)
        if self.path.exists():
            info = self.path.stat()
            require(info.st_mode & 0o077 == 0 and info.st_nlink == 1, 'Unsafe review history file')
        return read_bytes(self.path, optional=True)

    @cached_property
    def _index(self):
        return _load_history(self._read())

    def match(self, photo, crop):
        evidence = {'photo': _photo_evidence(photo), 'crop': _crop_evidence(crop)}
        return {'binding': _fingerprint(evidence),
                **_state(self._index, 'match', [photo['key'], crop['key']], evidence)}

    def baseline(self, evidence):
        evidence = _baseline_evidence(evidence)
        return {'binding': _fingerprint(evidence), **_state(self._index, 'baseline', [str(evidence['id'])], evidence)}

    def line(self, crop, passage):
        relationship, transcription = _line_bindings(crop, passage)
        return {'binding': _fingerprint(relationship),
                'relationship': _state(self._index, 'relationship', [crop['key'], passage['key']], relationship),
                'transcription': _state(self._index, 'transcription', [passage['key']], transcription)}

    def transcription(self, passage):
        _record(passage)
        evidence = {'line': _line_evidence(passage, passage.get('page'))}
        return _state(self._index, 'transcription', [passage['key']], evidence)

    def reviewed_pairs(self):
        """Candidates only. Callers must recheck the photo, clipping and each line."""
        captions = {}
        for (kind, keys), history in self._index.items():
            if kind != 'relationship' or history[-1]['role'] != 'caption':
                continue
            crop, passage = keys
            versions = self._index.get(('transcription', (passage,)))
            text = versions[-1]['text'] if versions else history[-1]['evidence']['line']['raw_ocr']
            captions.setdefault(crop, {})[passage] = text
        for (kind, keys), history in self._index.items():
            if kind == 'match' and history[-1]['status'] in ('accepted', 'unsure'):
                yield history[-1], captions.get(keys[1], {})

    def find_transcriptions(self, query, limit=10):
        """Find retained readings whose bindings callers can verify against current passages."""
        query = query.strip().casefold()
        if not query:
            return []
        require(type(limit) is int and 0 <= limit <= 50, 'Invalid transcription search limit')
        return sorted(({'passage_key': keys[0], 'text': latest['text'], 'revision': latest['revision']}
                       for (kind, keys), history in self._index.items() if kind == 'transcription'
                       for latest in history[-1:] if query in latest['text'].casefold()
                       and latest['text'] != _line_endings(latest['evidence']['line']['raw_ocr'])),
                      key=lambda result: result['passage_key'])[:limit]

    def page_reading(self, evidence):
        _page_reading_evidence(evidence)
        return {'binding': _fingerprint(evidence),
                **_state(self._index, 'page_reading', _reading_keys(evidence), evidence)}

    def save_page_reading(self, evidence, *, binding, revision, text, author):
        _page_reading_evidence(evidence)
        text = _text(text, 'reviewed page reading', 50000, nonempty=True)
        self._save(binding, evidence, author, [
            ('page_reading', _reading_keys(evidence), evidence, revision, {'text': text}),
        ])
        return self.page_reading(evidence)

    def page_hits(self, query, unit=''):
        term = query.strip().casefold()
        if not term:
            return []
        return [history[-1] for (kind, _), history in self._index.items()
                if kind == 'page_reading' and (not unit or history[-1]['evidence']['unit'] == unit)
                and term in history[-1]['text'].casefold()][:20]

    def save_match(self, photo, crop, *, binding, revision, status, reason='', author):
        require(status in MATCH_STATUSES, 'Invalid match decision')
        reason = _text(reason, 'review reason', 2000).strip()
        evidence = {'photo': _photo_evidence(photo), 'crop': _crop_evidence(crop)}
        self._save(binding, evidence, author, [
            ('match', [photo['key'], crop['key']], evidence, revision, {'status': status, 'reason': reason}),
        ])
        return self.match(photo, crop)

    def save_baseline(self, evidence, *, binding, revision, status, finding, citation, author, metrics=None,
                      caption=None, comparison=None):
        evidence = _baseline_evidence(evidence)
        decision = _baseline_decision(status, finding, citation, {} if metrics is None else metrics)
        updates = [('baseline', [str(evidence['id'])], evidence, revision, decision)]
        if comparison is not None:
            require(caption is None, 'Ambiguous comparison')
            decision['comparison'] = _comparison_result(comparison)
        if caption is not None:
            relationship, line_updates = self._line_updates(**caption)
            require(relationship['crop']['source']['path'] == evidence['source'], 'Wrong assignment source')
            reading = _text(caption['text'], 'caption reading', 8000, nonempty=True)
            decision['caption'] = {'binding': _fingerprint(relationship), 'role': caption['role'],
                                   'reading_revision': content_revision(reading.encode('utf-8'))}
            updates.extend(line_updates)
        self._save(binding, evidence, author, updates)
        return self.baseline(evidence)

    def dismiss_matches(self, photo, crops, *, expected_bindings, author, confirmed):
        """Reject a group of unreviewed matches in a single history replacement."""
        require(isinstance(crops, list) and 1 <= len(crops) <= BULK_DISMISS_LIMIT, 'Invalid number of clippings')
        author = _text(author, 'review author', 150, nonempty=True).strip()
        photograph = _photo_evidence(photo)
        targets = {}
        for crop in crops:
            clipping = _crop_evidence(crop)
            targets[clipping['key']] = {'photo': photograph, 'crop': clipping}
        require(len(targets) == len(crops), 'Duplicate clipping')
        require(isinstance(expected_bindings, dict) and targets.keys() == expected_bindings.keys(),
                'Missing or unexpected clipping bindings')
        if any(expected_bindings[key] != _fingerprint(evidence) for key, evidence in targets.items()):
            raise ReviewConflict('Comparison evidence changed. Reopen the comparison.')

        with file_lock(self.root / (HISTORY_NAME + '.lock')):
            data = self._read()
            index = _load_history(data)
            confirmed_crop, binding, revision = confirmed
            clipping = _crop_evidence(confirmed_crop)
            require(clipping['key'] not in targets, 'Cannot dismiss the confirmed clipping')
            require(type(revision) is int and revision >= 0, 'Invalid confirmed revision')
            evidence = {'photo': photograph, 'crop': clipping}
            anchor = _state(index, 'match', [photograph['key'], clipping['key']], evidence)
            # Revision zero means the caller verified acceptance in the legacy case.
            if (binding != _fingerprint(evidence) or anchor['revision'] != revision
                    or (revision and (not anchor['current'] or anchor['current']['status'] != 'accepted'))):
                raise ReviewConflict('The confirmed match changed. Reopen the comparison.')

            states = [_state(index, 'match', [photograph['key'], key], evidence)
                      for key, evidence in targets.items()]
            proposed = {'status': 'rejected', 'reason': BULK_DISMISS_REASON}
            if all(state['revision'] == 0 for state in states):
                groups = [[{'kind': 'match', 'keys': [photograph['key'], key], 'revision': 1,
                            'supersedes': None, 'binding': expected_bindings[key],
                            'evidence': evidence, **proposed}]
                          for key, evidence in targets.items()]
                index = self._append_operations(data, author, groups)
            else:
                decisions = [state['current'] for state in states if state['revision'] == 1 and state['current']]
                if (len(decisions) != len(states) or len({decision['created_at'] for decision in decisions}) != 1
                        or any(decision['author'] != author or decision['status'] != proposed['status']
                               or decision['reason'] != proposed['reason'] for decision in decisions)):
                    raise ReviewConflict('A clipping was already reviewed. Reopen the comparison.')
            self._index = index
        return {crop['key']: self.match(photo, crop) for crop in crops}

    def save_line(self, crop, passage, *, binding, relationship_revision, transcription_revision, role, text=None,
                  author):
        relationship, updates = self._line_updates(crop, passage, binding=binding,
            relationship_revision=relationship_revision, transcription_revision=transcription_revision,
            role=role, text=text)
        self._save(binding, relationship, author, updates)
        return self.line(crop, passage)

    @staticmethod
    def _line_updates(crop, passage, *, binding, relationship_revision, transcription_revision, role, text):
        require(role in LINE_ROLES, 'Invalid line role')
        relationship, transcription = _line_bindings(crop, passage)
        if binding != _fingerprint(relationship):
            raise ReviewConflict('Caption evidence changed. Reopen the comparison.')
        if text is not None:
            text = _text(text, 'corrected transcription', 8000)
        return relationship, [
            ('relationship', [crop['key'], passage['key']], relationship, relationship_revision, {'role': role}),
            ('transcription', [passage['key']], transcription, transcription_revision,
             None if text is None else {'text': text}),
        ]

    def _save(self, binding, primary_evidence, author, updates):
        author = _text(author, 'review author', 150, nonempty=True).strip()
        if binding != _fingerprint(primary_evidence):
            raise ReviewConflict('Comparison evidence changed. Reopen the comparison.')
        with file_lock(self.root / (HISTORY_NAME + '.lock')):
            data = self._read()
            index = _load_history(data)
            changes = []
            revisions_match = True
            exact_retry = True
            for kind, keys, evidence, expected, proposed in updates:
                require(type(expected) is int and expected >= 0, 'Invalid expected revision')
                state = _state(index, kind, keys, evidence)
                if state['stale']:
                    raise ReviewConflict('A saved judgment cites earlier evidence. Reopen its history.')
                current = state['current']
                if kind == 'baseline' and current and ('comparison' in current or 'comparison' in proposed):
                    if current.get('comparison', {}).get('binding') != proposed.get('comparison', {}).get('binding'):
                        raise ReviewConflict('This test now refers to a different proposal.')
                if kind == 'transcription' and current is None and proposed is not None:
                    if proposed['text'] == _line_endings(evidence['line']['raw_ocr']):
                        proposed = None
                revision = state['revision']
                unchanged = proposed is None or bool(current and all(current.get(k) == v for k, v in proposed.items()))
                if expected != revision:
                    revisions_match = False
                    exact_retry &= bool(unchanged and proposed is not None and current and
                                        current['author'] == author and expected == revision - 1)
                if not unchanged:
                    changes.append({'kind': kind, 'keys': keys, 'revision': revision + 1,
                                    'supersedes': revision or None, 'binding': _fingerprint(evidence),
                                    'evidence': evidence, **proposed})
            if not revisions_match and (changes or not exact_retry):
                raise ReviewConflict('A newer judgment was saved. Reopen the comparison.')
            if changes:
                # Keep the existing operation format. The case and the line share
                # one lock, one revision check and one atomic append.
                groups = [changes]
                if len(changes) > 1 and changes[0]['kind'] == 'baseline':
                    groups = [[changes[0]], changes[1:]]
                index = self._append_operations(data, author, groups)
            self._index = index

    def _append_operations(self, data, author, record_groups):
        created_at = datetime.now(timezone.utc).isoformat()
        operations = ({'schema': 1, 'author': author, 'created_at': created_at,
                       'metadata_adopted': False, 'records': records} for records in record_groups)
        replacement = data + b''.join(encoded(operation).encode('utf-8') + b'\n' for operation in operations)
        # Validate the resulting history before replacing the sole authority.
        index = _load_history(replacement)
        if self.backend is not None:
            self.backend.append(data, replacement[len(data):])
        else:
            if self.check_legacy:
                self.check_legacy()
            atomic_write(self.path, replacement)
        return index
