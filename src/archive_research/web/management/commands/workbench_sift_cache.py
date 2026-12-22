"""Capture the gallery rows for already built SIFT signature indices."""
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError
from zipfile import BadZipFile

from archive_research.web.search.sift_bindings import build_cache


class Command(BaseCommand):
    help = 'Cache the gallery bindings for existing SIFT indices from a read-only projection snapshot.'

    def handle(self, *args, **options):
        try:
            path, counts = build_cache()
        except (ValueError, KeyError, OSError, EOFError, BadZipFile, DatabaseError) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(str(path))
        for group, count in counts.items():
            self.stdout.write(f'{group}: {count} views')
