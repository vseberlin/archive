"""Refresh the shared search vocabulary without touching the imported catalogue."""
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from archive_research.vocabulary import build, directory


class Command(BaseCommand):
    help = 'Build the offline search index from verified archives in research_root/vocabularies.'
    requires_system_checks = []

    def handle(self, *args, **options):
        try:
            result = build(directory(settings.MACHINE))
        except (OSError, KeyError, ValueError, TypeError, BadZipFile, ParseError) as error:
            raise CommandError(f'Cannot refresh vocabulary: {error}') from error
        self.stdout.write(f"{result['terms']} lookup terms, {result['bytes']} bytes")
        for source, count in sorted(result['counts'].items()):
            self.stdout.write(f'{source}: {count} entries')
