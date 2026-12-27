"""Match retained TFA photo and WF crop embeddings to the current catalogue."""
from archive_research.workbench_dinov3_batch import BATCH_PROJECTION

from . import historical


def _digest(expression):
    return f"NULLIF(lower(regexp_replace({expression}, '^sha256:', '')), '')"


def _role(record):
    return f"{record}.payload->>'image_role'"


def vector_target_join(record='record'):
    """Join the current target by its primary key and expose its bound revision."""
    payload = f'{record}.payload'
    current = 'current_target.payload'
    role = _role(record)
    photo = f"({record}.unit = 'tfa' AND {role} = 'photo')"
    crop = f"({record}.unit = 'wf-sender' AND {role} = 'newspaper-crop')"
    source = _digest(f"{payload}#>>'{{source,sha256}}'")
    master = _digest(f"{current}#>>'{{metadata,master_sha256}}'")
    access = _digest(f"{current}#>>'{{metadata,access_sha256}}'")
    image_input = _digest(f"{payload}#>>'{{input,sha256}}'")
    member = _digest(f"{payload}#>>'{{crop,member_sha256}}'")
    current_member = _digest(f"{current}#>>'{{crop,member_sha256}}'")
    page_source = _digest(f"{current}#>>'{{source,sha256}}'")
    return f"""
        LEFT JOIN LATERAL (
            SELECT current_target.content_sha256 AS target_revision
            FROM workbench.record current_target
            WHERE current_target.unit = {record}.unit
              AND current_target.kind = CASE WHEN {photo} THEN 'catalogue.objects'
                                             WHEN {crop} THEN 'region' END
              AND current_target.record_key = CASE WHEN {photo} THEN {payload}->>'object_key'
                                                   WHEN {crop} THEN {payload}->>'region_key' END
              AND CASE current_target.kind
                WHEN 'catalogue.objects' THEN {historical.object_sql('current_target.')} AND CASE
                    WHEN {payload}->>'projection' = '{BATCH_PROJECTION}'
                        THEN {source} = {master} AND {image_input} = {access}
                    WHEN {payload}->>'method' = 'dinov3' THEN {source} IN ({master}, {access})
                    ELSE {source} = {master}
                END
                WHEN 'region' THEN {historical.wf_region_sql('current_target')}
                    AND {member} = {current_member} AND {source} = {page_source}
                    AND ({payload}#>>'{{source,page}}') IS NOT DISTINCT FROM
                        ({current}#>>'{{source,page}}')
              END
        ) vector_target ON TRUE
    """


def vector_is_current(record='record'):
    """Require a current target for the two catalogue-bound image roles."""
    return f"""({historical.visual_sql(record)} AND (target_revision IS NOT NULL OR ({record}.unit, COALESCE({_role(record)}, ''))
                NOT IN (('tfa', 'photo'), ('wf-sender', 'newspaper-crop'))))"""
