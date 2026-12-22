"""Refresh a rebuildable workbench projection from the guarded archive roots."""
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from archive_research.extract_import import iter_extract_rows
from archive_research.unit_config import CORE, UNIT_FOLDERS
from archive_research.workbench_dinov3 import PILOT_UNITS, iter_dinov3_rows
from archive_research.workbench_dinov3_batch import BATCH_PROJECTION, BATCH_UNITS, iter_dinov3_batch_rows
from archive_research.web.ingest.postgres_projection import encode, refresh


class Command(BaseCommand):
    help = 'Import the primary catalogues or refresh retained research extracts for every installed unit.'
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument('--unit', choices=sorted(UNIT_FOLDERS), action='append')
        modes = parser.add_mutually_exclusive_group()
        modes.add_argument('--all', action='store_true', help='Rebuild the catalogue and installed extract projections.')
        modes.add_argument('--extracts', action='store_true',
                            help='Refresh installed extract records, committing each complete unit separately.')
        modes.add_argument('--dinov3-batch', action='store_true', help='Refresh only the installed Runpod DINOv3 packages.')
        modes.add_argument('--dinov3', action='store_true', help='Refresh only retained DINOv3 embeddings.')

    def handle(self, *args, **options):
        machine = settings.MACHINE
        if 'workbench' not in machine:
            raise CommandError('Configure the private workbench PostgreSQL connection first.')
        core_units = list(CORE)
        extracts = options['extracts'] or options['all']
        batch_embeddings = options['dinov3_batch'] or options['dinov3'] or options['all']
        supported = core_units
        if extracts:
            supported = sorted(UNIT_FOLDERS)
        elif batch_embeddings:
            supported = sorted(set(BATCH_UNITS).union(PILOT_UNITS if options['dinov3'] else ()))
        units = list(dict.fromkeys(options['unit'] or supported))
        if not set(units) <= set(supported):
            raise CommandError('The requested units are outside this import scope.')
        roots = (Path(machine['source_roots']['archive']), Path(machine['workbench']['research_root']))
        incomplete = []
        batches = []
        if options['all'] or not (extracts or batch_embeddings):
            selected = [unit for unit in units if unit in core_units]
            if selected:
                batches.append((selected, {}))
        if extracts:
            batches.extend(([unit], {'extracts': True, 'reader': iter_extract_rows}) for unit in units)
        if options['all'] or options['dinov3']:
            selected = [unit for unit in units if unit in PILOT_UNITS]
            if selected:
                batches.append((selected, {'dinov3': True, 'reader': iter_dinov3_rows}))
        if batch_embeddings:
            batches.extend(([unit], {'embedding_projection': BATCH_PROJECTION,
                                     'reader': iter_dinov3_batch_rows}) for unit in units if unit in BATCH_UNITS)
        for batch, kwargs in batches:
            report = refresh(batch, *roots, progress=self.stderr.write, **kwargs)
            self.stdout.write(encode(report))
            incomplete.extend(unit for unit in batch if report[unit]['status'] == 'offline')
        if incomplete:
            raise CommandError('Offline inputs; retained preceding records for: ' + ', '.join(incomplete))
