"""Read a retained draft handwriting transcript at its cited views."""
from hashlib import sha256
import json
from pathlib import PurePosixPath

from django.conf import settings
from django.db import DatabaseError, connections

from archive_research.workbench_inputs import _key

from .case_bindings import box, load_case_binding
from archive_research.evidence_files import open_evidence


def _document(root, binding, document):
    with open_evidence(root, binding['stem'] + f'-{document}.json', binding['unit']) as handle:
        data = handle.read(64 * 1024 + 1)
    if sha256(data).hexdigest() != binding[f'{document}_sha256']:
        raise ValueError('Handwriting transcript evidence changed')
    return json.loads(data)


def _projected_transcript(binding):
    if 'workbench' not in settings.DATABASES:
        return None
    kind = 'extract.draft_transcript'
    key = _key(binding['unit'], kind, binding['stem'] + '-response.json', None, binding['page'])
    try:
        with connections['workbench'].cursor() as cursor:
            cursor.execute('''SELECT payload::text FROM workbench.record
                              WHERE unit=%s AND kind=%s AND record_key=%s''',
                           [binding['unit'], kind, key])
            row = cursor.fetchone()
    except DatabaseError:
        return None
    if not row:
        return None
    payload = json.loads(row[0])
    content = payload['content']
    if (payload['record_key'] != binding['item'] or payload['source']['path'] != binding['path']
            or payload['source']['member'] != binding['member']
            or payload['result']['sha256'] != binding['response_sha256']
            or content['preparation']['sha256'] != binding['prepared_sha256']):
        raise ValueError('Projected handwriting transcript evidence changed')
    return content['prepared_view'], {'model': content['model'], 'assessment': content['assessment']}


def add_handwriting(case_key, views, research_root):
    binding = load_case_binding('handwriting')
    if binding is None or binding.get('case') != case_key:
        return
    try:
        if _add_handwriting(binding, views, research_root):
            prefix = binding.get('superseded_limit_prefix')
            return prefix if isinstance(prefix, str) else None
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        # Older case evidence remains accessible when installed research is offline.
        return


def _add_handwriting(binding, views, research_root):
    selected = []
    for view in views:
        selection = binding['selections'].get(view['key'])
        if not selection or not view.get('available'):
            continue
        start, end = selection['start'], selection['end']
        if type(start) is not int or type(end) is not int or not 1 <= start <= end <= binding['line_count']:
            continue
        source = view['source']
        if (source.get('root') == 'archive' and source.get('path') == binding['path']
                and view.get('item_key') == binding['item'] and view.get('page_sequence') == binding['page_sequence']
                and view.get('preview_crop') is selection['cropped']
                and tuple(view.get('region_xywh', ())) == box(selection['box'])
                and view.get('rotation') == 0):
            view['expects_handwriting'] = True
            selected.append((view, start, end))
    if not selected:
        return
    projection = _projected_transcript(binding)
    if projection is None:
        prepared = _document(research_root, binding, 'prepared')
        response = _document(research_root, binding, 'response')
        if (prepared['transport']['request_sha256'] != response['request_sha256']
                or prepared['transport']['model'] != response['model']):
            return
    else:
        prepared, response = projection
    assessment = response['assessment']
    if (assessment['page_id'] != binding['page'] or prepared['kind'] != 'tiff'
            or prepared['index'] != binding['index'] or prepared['member'] != binding['member']):
        return
    lines = assessment['lines']
    if [line['line_number'] for line in lines] != list(range(1, binding['line_count'] + 1)):
        return
    attached = False
    for view, start, end in selected:
        if any(view['source'].get(k) != prepared['source'][k] for k in ('root', 'path', 'size_bytes', 'mtime_ns')):
            continue
        excerpt = lines[start - 1:end]
        view['handwriting_reading'] = {
            'model': response['model'], 'page': binding['page'], 'start': start, 'end': end,
            'source_name': PurePosixPath(binding['path']).name,
            'text': '\n'.join(line['text'] for line in excerpt),
            'uncertain': [line for line in excerpt if line['uncertainty']],
        }
        attached = True
    return attached
