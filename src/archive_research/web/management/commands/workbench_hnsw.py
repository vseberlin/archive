"""Install the optional visual indexes after a projection rebuild."""
from django.core.management.base import BaseCommand, CommandError
from django.db import connections, transaction

from archive_research.web.search.vector_index import SPACES, create_sql


class Command(BaseCommand):
    help = 'Build the two archive-wide pgvector cosine indexes. Run between imports.'

    def handle(self, *args, **options):
        # A regular build permits searches, serializes with a projection refresh
        # and leaves no invalid index behind if cancelled. Bound memory per build.
        for space, (name, dim) in SPACES.items():
            self.stdout.write(f'Checking {name}')
            with transaction.atomic(using='workbench'), connections['workbench'].cursor() as cur:
                cur.execute("SET LOCAL lock_timeout = '5s'")
                cur.execute("SET LOCAL statement_timeout = '20min'")
                cur.execute("SET LOCAL maintenance_work_mem = '512MB'")
                cur.execute("SET LOCAL max_parallel_maintenance_workers = 0")
                cur.execute(create_sql(space))
                cur.execute("""
                    SELECT i.indisvalid AND i.indisready, pg_get_indexdef(i.indexrelid),
                           pg_size_pretty(pg_relation_size(i.indexrelid))
                    FROM pg_index i WHERE i.indrelid='workbench.record'::regclass
                      AND i.indexrelid=to_regclass(%s)
                """, ['workbench.' + name])
                row = cur.fetchone()
                if not row or not row[0] or not all(token in row[1] for token in
                        ('USING hnsw', f'vector({dim})', 'vector_cosine_ops', space)):
                    raise CommandError(f'Unexpected index definition or status for {name}')
                self.stdout.write(f'{name} ready, {row[2]}')
        # A projection refresh can add an entire space between autovacuum runs.
        # Stale selectivity estimates make the planner sort a B-tree scan instead.
        with connections['workbench'].cursor() as cur:
            cur.execute('ANALYZE workbench.record (vector_space, kind, unit)')
