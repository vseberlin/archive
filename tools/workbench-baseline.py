"""Run the pre-graph rehearsal on a local archive copy. No network or live workbench writes."""
import argparse
import json
import runpy
import os
import sys
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runtime', type=Path, required=True)
    parser.add_argument('--dump', type=Path, required=True)
    parser.add_argument('--sha256', required=True)
    parser.add_argument('--panel', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--run', action='store_true', help='Also collect unscored A traces for every question')
    parser.add_argument('--reference', type=Path, help='Require identical ordered evidence to this complete replay')
    parser.add_argument('--reference-sha256', help='Independently checked canonical receipt checksum')
    parser.add_argument('--requests-output', type=Path, help='Also exercise staff GETs against the disposable copy')
    parser.add_argument('--case-snapshot', type=Path, help='Private read-only SQLite case snapshot for staff GETs')
    args = parser.parse_args()
    if args.reference_sha256 and not args.reference:
        parser.error('A checksum needs a reference')
    if args.reference and (not args.run or args.reference == args.output):
        parser.error('Comparison needs --run and a separate reference')
    if args.requests_output and (not args.reference or args.requests_output in
                                 (args.output, args.reference, args.dump, args.panel)):
        parser.error('Request tests need --reference and a separate output')
    if bool(args.requests_output) != bool(args.case_snapshot):
        parser.error('Use --case-snapshot and --requests-output together')
    if args.case_snapshot and (args.case_snapshot.parent != args.dump.parent or
                               args.case_snapshot in (args.output, args.requests_output, args.reference,
                                                      args.dump, args.panel)):
        parser.error('Choose a distinct case snapshot alongside the index dump')
    os.umask(0o077)
    if args.output.parent != args.dump.parent or args.output == args.dump or args.output.is_symlink():
        parser.error('Choose a separate private output alongside the input dump')
    # External tools and benchmarks are separate from the installed application.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from archive_research.config import Configuration
    Configuration.load(str(args.runtime/'project.toml'), str(args.runtime/'machine.toml')).activate()
    os.environ['DJANGO_SETTINGS_MODULE'] = 'archive_research.web.settings'
    import django
    django.setup()
    from workbench_offline import restored_index
    print('Restoring verified index to an isolated PostgreSQL 17 socket', flush=True)
    with restored_index(args.dump, args.sha256, request_transactions=True) as info:
        from benchmarks.baseline_checks import compare, verify
        from workbench_offline import read_snapshot
        with read_snapshot():
            verify(args.panel, args.output, info, run=args.run)
        if args.reference:
            reference = json.loads(args.reference.read_bytes())
            if args.reference_sha256 and reference['checksum'] != args.reference_sha256:
                raise ValueError('Selected reference checksum differs')
            compare(reference, json.loads(args.output.read_bytes()))
        if args.requests_output:
            probe = runpy.run_path(str(Path(__file__).with_name('workbench-search-requests.py')))
            result = probe['run'](args.runtime, args.reference, args.requests_output, args.case_snapshot,
                                  reference_checksum=args.reference_sha256 or probe['REFERENCE'],
                                  dump_checksum=info['dump_sha256'])
            print('Staff GET coverage', result['coverage'], flush=True)
    print('Disposable instance removed', flush=True)


if __name__ == '__main__':
    main()
