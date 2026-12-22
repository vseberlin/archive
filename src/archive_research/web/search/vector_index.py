"""Partial cosine indexes on the two archive-wide spaces, never on local descriptors."""
from archive_research.workbench_dinov3_batch import BATCH_SPACE
from archive_research.workbench_inputs import CLIP_SPACE


# Only these pinned model constants enter SQL. The literal predicates also
# allow a prepared query's generic plan to prove the partial index condition.
SPACES = {
    BATCH_SPACE: ('record_hnsw_dinov3_384', 384),
    CLIP_SPACE: ('record_hnsw_openclip_512', 512),
}


def predicate(space):
    _, dim = SPACES[space]
    return f"vector_space = '{space}' AND vector_dims(embedding) = {dim}"


def create_sql(space):
    name, dim = SPACES[space]
    return f"""CREATE INDEX IF NOT EXISTS {name} ON workbench.record
               USING hnsw ((embedding::vector({dim})) vector_cosine_ops)
               WITH (m = 16, ef_construction = 128)
               WHERE {predicate(space)}"""



def shortlist(space):
    """Use a bare distance operator for KNN. Break ties after the index scan."""
    _, dim = SPACES[space]
    return f"""
        SELECT unit, kind, record_key,
               embedding::vector({dim}) <=> (SELECT vector FROM seed)::vector({dim}) AS distance
        FROM workbench.record
        WHERE {predicate(space)} AND record_key <> (SELECT key FROM seed)
        ORDER BY distance LIMIT %s
    """


def ranked(alias, sql, params, *, space):
    """Scope the graph search breadth to this read transaction."""
    from django.db import connections, transaction
    from .workbench_records import _rows
    with transaction.atomic(using=alias), connections[alias].cursor() as cur:
        # CLIP needed a broader search to recover a missed top-five result.
        cur.execute('SET LOCAL hnsw.ef_search = 600' if space == CLIP_SPACE
                    else 'SET LOCAL hnsw.ef_search = 400')
        return _rows(alias, sql, params)
