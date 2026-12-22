"""Open and verify projected evidence for search, research and display."""
from hashlib import file_digest
import os
from pathlib import Path, PurePosixPath
import stat

from .contracts import digest, relative_path, require
from .sources import Root, VOLUME
from .workbench_inputs import _stat_stamp


def expected_sha256(value):
    require(isinstance(value, str) and value, 'Expected a bound SHA-256 digest')
    value = value.removeprefix('sha256:')
    digest(value)
    require(value, 'Expected a bound SHA-256 digest')
    return value


def verify_evidence(handle, expected):
    """Verify the bytes from the same descriptor that the consumer will use."""
    expected = expected_sha256(expected)
    before = _stat_stamp(os.fstat(handle.fileno()))
    require(file_digest(handle, 'sha256').hexdigest() == expected, 'Evidence digest mismatch')
    require(_stat_stamp(os.fstat(handle.fileno())) == before, 'Evidence changed while verifying')
    handle.seek(0)
    return before


def open_evidence(root_path, name, prefix):
    relative_path(name)
    require(name.startswith(prefix + '/'), 'Evidence outside its bound archive unit')
    base = Path(root_path)
    mount = str(VOLUME) if base.is_relative_to(VOLUME) else ''
    root = Root(base, 'read', mount_target=mount).checked()
    flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW
    parts = PurePosixPath(name).parts
    # Walk from the declared root using directory descriptors. The path cannot
    # be redirected between its containment check and opening the file.
    directory = os.open(root, flags | os.O_DIRECTORY)
    try:
        for part in parts[:-1]:
            child = os.open(part, flags | os.O_DIRECTORY, dir_fd=directory)
            os.close(directory)
            directory = child
        descriptor = os.open(parts[-1], flags | os.O_NONBLOCK, dir_fd=directory)
        try:
            require(stat.S_ISREG(os.fstat(descriptor).st_mode), 'Expected a regular evidence file')
            return os.fdopen(descriptor, 'rb')
        except BaseException:
            os.close(descriptor)
            raise
    finally:
        os.close(directory)
