"""Reconstruct the December 25 offline search builds from their published base."""
import argparse
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import subprocess
import tarfile

ROOT = Path(__file__).resolve().parents[1]
BASE = '1e4ec6ee90d8b35e98ffa775d4383e39d4b8812e'
PARTS = ('src/archive_research', 'benchmarks', 'experiments', 'tests', 'tools')
# Hash each relative path, a NUL and its binary content digest in sorted order.
# These cover the Python sources of the measured builds, including their tests.
EXPECTED = {
    'A': '0d6ac4657e82ba47dc117d37706aa3be5c10c6fa20a1b0df56f5d1620b901169',
    'B': 'e2da0d9f6bec68656f12cf180bc42fc4900ccdad96f9370139e2a25c94e85706',
    'V': '93a3cb7208a23c091b98642e8f3e6a823151e5bc8193954de8a237b226053cef',
    'C': '350001638b71fe2d7b7112869131871272a9710d8ffdbc40b17e4e1803f46eec',
    'D': '427c34dbbbcb64420dedf23b3e253681fda8f8acc00cfafd4b0d5ac1f763091c',
    'E': '4383b83075487dd20620210f4b9700c9fb9e668ea9496e59a377f35a77d16b29',
    'F': 'a0592d04217121b4a372a2f2545555396bb7e90bc66d084d493a53e153e33bb9',
    'T': '241ee25f09696bdfcb15fc0d8b0e760313ecc0493d3c1fd46871cb70985fdb39',
}


def changes(build, tree):
    experiments = tree / 'experiments'
    patches = ROOT / 'experiments/search-matrix'
    if build in ('V', 'C', 'D', 'E'):
        yield (tree / 'docs/stored-search-vector.patch').read_bytes()
    if build in ('C', 'D', 'E'):
        yield (experiments / 'local-predicates.patch').read_bytes()
        restrictions = (experiments / 'search-restrictions.patch').read_bytes()
        if build == 'C':
            # Leave out the first file, which changes only ranked result ordering.
            marker = b'--- a/src/archive_research/web/search/historical.py\n'
            restrictions = restrictions[restrictions.index(marker):]
        yield restrictions
        if build == 'E':
            yield (patches / 'wf-eligibility.patch').read_bytes()
    else:
        yield (patches / 'crop-regression.patch').read_bytes()
        if build != 'A':
            yield (patches / 'access-only.patch').read_bytes()
        if build in ('F', 'T'):
            extra = 'rank-first' if build == 'F' else 'graph-and-retries'
            yield (patches / (extra + '.patch')).read_bytes()


def fingerprint(tree):
    files = {path.relative_to(tree).as_posix(): path
             for part in PARTS for path in (tree / part).rglob('*.py')}
    result = sha256()
    for name in sorted(files):
        result.update(name.encode() + b'\0' + sha256(files[name].read_bytes()).digest())
    return result.hexdigest()


def prepare(build, destination):
    """Export a new, isolated tree. Leave the working copy and databases alone."""
    if build not in EXPECTED or destination.resolve().is_relative_to(ROOT):
        raise ValueError('Choose a known build and a fresh destination outside the checkout')
    archive = subprocess.check_output(
        ['git', 'archive', '--format=tar', BASE, '--', *PARTS, 'pyproject.toml',
         'docs/stored-search-vector.patch'], cwd=ROOT)
    destination.mkdir(mode=0o700)
    with tarfile.open(fileobj=BytesIO(archive)) as source:
        source.extractall(destination, filter='data')
    for delta in changes(build, destination):
        subprocess.run(['patch', '--batch', '--forward', '--fuzz=0', '--no-backup-if-mismatch', '-p1'],
                       cwd=destination, input=delta, check=True)
    if fingerprint(destination) != EXPECTED[build]:
        raise RuntimeError(f'{build} differs from the measured Python sources')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('build', choices=EXPECTED)
    parser.add_argument('destination', type=Path)
    args = parser.parse_args()
    prepare(args.build, args.destination)
    print(f'Verified {args.build} in {args.destination}')
