"""Run the pre-graph rehearsal on a local archive copy. No network or live workbench writes."""
import argparse
import os
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runtime', type=Path, required=True)
    parser.add_argument('--dump', type=Path, required=True)
    parser.add_argument('--sha256', required=True)
    parser.add_argument('--panel', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--run', action='store_true', help='Also collect unscored A traces for every question')
    args = parser.parse_args()
    os.umask(0o077)
    if args.output.parent != args.dump.parent or args.output == args.dump or args.output.is_symlink():
        parser.error('Choose a separate private output alongside the input dump')
    from archive_research.config import Configuration
    Configuration.load(str(args.runtime/'project.toml'), str(args.runtime/'machine.toml')).activate()
    os.environ['DJANGO_SETTINGS_MODULE'] = 'archive_research.web.settings'
    import django
    django.setup()
    from workbench_offline import restored_index
    print('Restoring verified index to an isolated PostgreSQL 17 socket', flush=True)
    with restored_index(args.dump, args.sha256) as info:
        from archive_research.web.research.baseline_checks import verify
        verify(args.panel, args.output, info, run=args.run)
    print('Disposable instance removed', flush=True)


if __name__ == '__main__':
    main()
