"""Local historical discovery. Imported provenance and file locators remain intact.

SQL predicates refer to one workbench.record row. Apply them before grouping,
ranking and pagination. A file can illustrate a description without ever being
a search result in its own right. Local access never grants publication rights.
"""
from hashlib import sha256
import re

from archive_research.unit_config import UNIT_FOLDERS


READINGS = frozenset({
    'passage', 'extract.native_text', 'extract.ocr', 'extract.paddle', 'extract.prior_ocr',
    'extract.ocr_excerpt', 'extract.document_excerpt', 'extract.alternate_transcript',
    'extract.draft_transcript', 'extract.trial_ocr', 'extract.prior_language_correction',
    'extract.caption', 'extract.caption_candidate', 'extract.printed_caption',
})
DOCUMENTS = READINGS | {'catalogue.objects', 'extract.catalogue_record'}
# Proposed directory entries are labelled leads in the workbench, never baseline documents.
TEXT_KINDS = DOCUMENTS | {'extract.directory_candidate'}
MASTERS = ('preservation_master', 'selected_master', 'master', 'preservation_master_pdf')
ACCESS = ('access_derivative', 'access_preview', 'access_pdf')
BOOKS = ('publication_master', 'editorial_manuscript_master')
RESTRICTIONS = ('access_restriction', 'representation_access_restriction')
SHA = '^[0-9a-f]{64}$'


def file_allowed(unit, meta):
    """Check individual file metadata again before rendering even its name."""
    if unit not in UNIT_FOLDERS or meta.get('unit_key') != unit:
        return False
    if any((meta.get(field) or '') not in ('', 'publication blocked') for field in RESTRICTIONS):
        return False
    path = meta.get('source_path')
    if not isinstance(path, str) or not re.fullmatch(SHA, str(meta.get('sha256') or '')):
        return False
    if '\\' in path or any(part in ('', '.', '..') for part in path.split('/')):
        return False
    root = 'units/' + UNIT_FOLDERS[unit] + '/'
    role = meta.get('role')
    return ((role in MASTERS and path.startswith(root+'masters/'))
            or (role in ACCESS and path.startswith(root+'export/access/'))
            or (unit == 'baeckerhandwerk' and role in BOOKS and path.startswith(root+'documents/'))
            or (unit == 'objektsammlung' and role == 'access_derivative'
                and path.startswith(root+'export/') and path.endswith('__access.jpg'))
            or (unit == 'pressebildarchiv-wf' and role == 'full_resolution_tiff_derivative'
                and path.startswith(root+'export/') and path.endswith('__metadata.tif')))


def _values(names):
    return '(' + ','.join(f"'{name}'" for name in sorted(names)) + ')'


def _local(*objects):
    return ' AND '.join(f"coalesce({obj}->>'{field}','') IN ('','publication blocked')"
                        for obj in objects for field in RESTRICTIONS)


# Slugs and physical folder names are validated by unit_config.
_ROOT = "(CASE unit " + ' '.join(f"WHEN '{u}' THEN 'units/{folder}/'"
                                 for u, folder in UNIT_FOLDERS.items()) + " END)"


def _location(path, role, *, locator=False, unit='unit'):
    # Older OCR readers record source coordinates without a file_role. They
    # still need a digest and a canonical Master or access derivative path.
    optional = () if locator else ('',)
    root = _ROOT.replace('CASE unit ', f'CASE {unit} ')
    return f"""(strpos({path}, chr(92))=0 AND {path} !~ '/([.]{{0,2}}/|[.]{{0,2}}$)' AND (
        ({role} IN {_values(MASTERS+optional)} AND starts_with({path},{root}||'masters/'))
        OR ({role} IN {_values(ACCESS+optional)} AND starts_with({path},{root}||'export/access/'))
        OR ({unit}='baeckerhandwerk' AND {role} IN {_values(BOOKS)}
            AND starts_with({path},{root}||'documents/'))
        OR ({unit}='objektsammlung' AND {role}='access_derivative'
            AND starts_with({path},{root}||'export/') AND {path} ~ '__access[.]jpg$')
        OR ({unit}='pressebildarchiv-wf' AND {role}='full_resolution_tiff_derivative'
            AND starts_with({path},{root}||'export/') AND {path} ~ '__metadata[.]tif$')))"""


FILE_SQL = f"""(kind='extract.catalogue_paths'
    AND payload#>>'{{content,unit_key}}'=unit
    AND payload#>>'{{content,sha256}}' ~ '{SHA}'
    AND {_local('payload', "payload->'content'")}
    AND {_location("payload#>>'{content,source_path}'", "payload#>>'{content,role}'", locator=True)})"""


def object_sql(prefix=''):
    p = prefix+'payload'
    return f"""({prefix}kind='catalogue.objects' AND {_local(p, p+"->'metadata'")}
        AND ({prefix}unit='wf-sender' OR ({prefix}unit='tfa'
            AND starts_with({p}#>>'{{metadata,master_relative_path}}','masters/')
            AND coalesce({p}#>>'{{metadata,accession_hold_reason}}','')='')))"""


OBJECT_SQL = object_sql()


def _role(p):
    # AEB's representation is an inventory reference, not a file role.
    return f"""coalesce({p}->>'file_role',{p}#>>'{{content,file_role}}',
        {p}#>>'{{content,role}}',{p}#>>'{{source,role}}','')"""


def _representation(unit, p):
    value = p+"#>>'{source,representation}'"
    return f"""({value} IS NULL OR ({unit}='aeb' AND {value} ~ '^md-[0-9]+$')
        OR {value} IN {_values(MASTERS+ACCESS+BOOKS)})"""


_ROLE = _role('payload')
# The ten legacy Objektsammlung descriptions identify a selected Master by
# path and a hashed catalogue row. Never use that row hash as a media digest.
_SOURCE = f"""(payload#>>'{{source,root}}'='holdings'
    AND (payload#>>'{{source,sha256}}' ~ '{SHA}' OR
        (unit='objektsammlung' AND kind='extract.catalogue_record'
         AND payload#>>'{{source,sha256}}' IS NULL AND payload->>'row_sha256' ~ '{SHA}'))
    AND {_local('payload', "payload->'content'", "payload->'source'", "payload->'metadata'")}
    AND {_representation('unit', 'payload')}
    AND {_location("payload#>>'{source,path}'", _ROLE)}
    AND (kind<>'extract.catalogue_record' OR
         ({_ROLE}<>'' AND payload#>>'{{content,role}}'={_ROLE})))"""
# Only selected descriptions and native objects become cards.
CATALOGUE_SQL = f"""({OBJECT_SQL} OR (kind='extract.catalogue_record' AND {_SOURCE}))"""


def _paragon(unit, path, digest):
    # Vectors can omit the role. Require the exact selected Master even
    # when a surrogate shares an object identifier with an eligible file.
    return f"""({unit}<>'paragon' OR ({path}, {digest}) IN (
            SELECT payload#>>'{{source,path}}',payload#>>'{{source,sha256}}'
            FROM workbench.record WHERE unit='paragon' AND kind='extract.catalogue_record'
              AND {_SOURCE}))"""


# Only passages bound to a selected photo can contribute TFA text.
_OWNER = f"""(unit<>'tfa' OR (kind='passage' AND
    (payload->>'object_key', payload#>>'{{source,path}}', payload#>>'{{source,sha256}}') IN (
        SELECT record_key,'units/tfa/'||(payload#>>'{{metadata,master_relative_path}}'),
               regexp_replace(payload#>>'{{metadata,master_sha256}}','^sha256:', '')
        FROM (SELECT record_key,kind,unit,payload || '{{}}'::jsonb AS payload
              FROM workbench.record WHERE unit='tfa' AND kind='catalogue.objects' OFFSET 0) photos
        WHERE {OBJECT_SQL})))"""
# Freeze only predicates on the same row. Current owners and selected
# Paragon masters can change without rewriting the candidate.
TEXT_LOCAL = f"""({OBJECT_SQL} OR
    (kind IN {_values(TEXT_KINDS-{'catalogue.objects'})} AND {_SOURCE}))"""
TEXT_LINKS = f"""(kind='catalogue.objects' OR ({_OWNER}
    AND {_paragon('unit', "payload#>>'{source,path}'", "payload#>>'{source,sha256}'")}))"""
TEXT_SQL = f"({TEXT_LOCAL} AND {TEXT_LINKS})"


def _visual_local(unit, p):
    path = p+"#>>'{source,path}'"
    digest = p+"#>>'{source,sha256}'"
    return f"""({p}#>>'{{source,root}}'='holdings' AND {digest} ~ '{SHA}'
        AND {_local(p, p+"->'source'", p+"->'metadata'")}
        AND {_representation(unit, p)} AND {_location(path, _role(p), unit=unit)})"""


def visual_sql(record):
    """Check media and image sources, including views without a native target."""
    p = record+'.payload'
    unit = record+'.unit'
    path = p+"#>>'{source,path}'"
    digest = p+"#>>'{source,sha256}'"
    return f"({_visual_local(unit, p)} AND {_paragon(unit, path, digest)})"


def wf_page_sql(record):
    return _visual_local(record+'.unit', record+'.payload')


def wf_source_identity(source):
    return {k: v for k, v in source.items() if k not in RESTRICTIONS}


def wf_parent_sql(region, page):
    """Bind a region to its own page: same key, same file, same leaf, and unrestricted."""
    fields = ",".join(f"'{name}'" for name in sorted(RESTRICTIONS))
    same = f"""(({page}.payload->'source') - ARRAY[{fields}]::text[]) =
              (({region}.payload->'source') - ARRAY[{fields}]::text[])
              AND {page}.payload#>>'{{source,page}}' ~ '^[1-9][0-9]*$'"""
    return f"""({page}.unit='wf-sender' AND {page}.kind='page'
        AND {page}.record_key='wf-sender:page:[' || to_json({region}.payload->>'page_key')::text || ']'
        AND {same} AND {wf_page_sql(page)})"""


def wf_region_sql(record):
    """Check the current region and its separately stored parent page."""
    p = record+'.payload'
    return f"""({p}->>'method'='wf-figure' AND {_visual_local(record+'.unit', p)}
        AND {_local(p+"->'content'", p+"->'crop'")}
        AND EXISTS (SELECT 1 FROM workbench.record wf_page WHERE {wf_parent_sql(record, 'wf_page')}))"""


# A rule or unit-folder change must fail closed on an older projection.
# WF is never subject to Paragon selection. Still bind the current region at read time.
TEXT_RULE = f"CASE WHEN search_text<>'' THEN {TEXT_LOCAL} ELSE false END"
CROP_RULE = f"""CASE WHEN unit='wf-sender' AND kind='embedding'
    AND payload->>'image_role'='newspaper-crop' AND payload->>'compatibility'='compatible'
    THEN {_visual_local('unit', 'payload')} ELSE false END"""
TEXT_FLAG = 'text_local_' + sha256(TEXT_RULE.encode()).hexdigest()[:20]
CROP_FLAG = 'crop_local_' + sha256(CROP_RULE.encode()).hexdigest()[:20]
LOCAL_COLUMNS = (f"{TEXT_FLAG} boolean GENERATED ALWAYS AS ({TEXT_RULE}) STORED",
                 f"{CROP_FLAG} boolean GENERATED ALWAYS AS ({CROP_RULE}) STORED")
