"""Refresh a rebuildable workbench projection from the guarded archive roots."""
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from archive_research.extract_import import UNIT_FOLDERS, iter_extract_rows
from archive_research.web.postgres_projection import encode, refresh


class Command(BaseCommand):
    help = 'Import the pilot catalogues or refresh retained research extracts for every installed unit.'
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument('--unit', choices=sorted(UNIT_FOLDERS), action='append')
        modes = parser.add_mutually_exclusive_group()
        modes.add_argument('--all', action='store_true', help='Rebuild the catalogue and installed extract projections.')
        modes.add_argument('--extracts', action='store_true',
                            help='Refresh installed extract records, committing each complete unit separately.')

    def handle(self, *args, **options):
        machine = settings.MACHINE
        if 'workbench' not in machine:
            raise CommandError('Configure the private workbench PostgreSQL connection first.')
        core_units = ['tfa', 'wf-sender']
        extracts = options['extracts'] or options['all']
        supported = sorted(UNIT_FOLDERS) if extracts else core_units
        units = list(dict.fromkeys(options['unit'] or supported))
        if not set(units) <= set(supported):
            raise CommandError('Use --extracts to import retained research for these units.')
        roots = (Path(machine['source_roots']['archive']), Path(machine['workbench']['research_root']))
        incomplete = []
        batches = []
        if options['all'] or not extracts:
            selected = [unit for unit in units if unit in core_units]
            if selected:
                batches.append((selected, {}))
        if extracts:
            batches.extend(([unit], {'extracts': True, 'reader': iter_extract_rows}) for unit in units)
        for batch, kwargs in batches:
            report = refresh(batch, *roots, progress=self.stderr.write, **kwargs)
            self.stdout.write(encode(report))
            incomplete.extend(unit for unit in batch if report[unit]['status'] == 'offline')
        if incomplete:
            raise CommandError('Offline inputs; retained preceding records for: ' + ', '.join(incomplete))
