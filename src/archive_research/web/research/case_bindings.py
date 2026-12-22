"""Optional source bindings owned by the private pilot runtime."""
import json
from pathlib import Path

from django.conf import settings

from archive_research.common import plain_file


def load_case_binding(section):
    root = getattr(settings, 'RUNTIME_ROOT', None)
    if root is None:
        return None
    try:
        path = plain_file(Path(root) / 'case-bindings.json')
        if path.stat().st_mode & 0o077:
            return None
        data = json.loads(path.read_bytes())
        if type(data.get('version')) is int and data['version'] == 1:
            binding = data.get(section)
            if isinstance(binding, dict):
                return binding
    except (OSError, ValueError, AttributeError):
        pass
    return None


def box(values):
    if len(values) != 4 or any(type(value) not in (int, float) for value in values):
        raise ValueError('Expected four numeric coordinates')
    return tuple(values)
