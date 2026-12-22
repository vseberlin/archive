"""Read-only projection of descriptive metadata in accessioned catalogues."""

import csv
import io
from pathlib import Path
import re

from .unit_config import CORE, UNIT_FOLDERS
from .workbench_inputs import (
    OFFLINE_ERRNOS, InputIntegrityError, InputOfflineError, _digest, _json,
    _locator, _relative, _require_same, _row, _sha, _stamp,
)

_KIND = "extract.catalogue_record"
_SELECTED_ROLES = {"preservation_master", "preservation_surrogate"}
_DOCUMENT_MASTERS = {"publication_master", "editorial_manuscript_master"}
_DESCRIPTIVE = (
    "title", "description", "date_text", "creator", "object_type", "material",
    "dimensions", "places", "tags", "album_key", "md_subdivisions",
    "object_subdivisions", "object_scan_signature", "object_bag_label",
    "object_additional_alias_inventories", "object_batch_alias_inventories",
) + tuple(
    f"object_{authority}_{field}"
    for authority in ("current", "historical")
    for field in ("inventory", "title", "description", "date_text", "material",
                  "dimensions", "places", "tags")
)
_ATTRIBUTION = (
    "rights", "rights_holder", "metadata_authority", "md_object_id", "md_url",
    "object_md_object_id", "access_restriction", "representation_access_restriction",
)
_PRIVATE_PATH = re.compile(r"(?:/(?:media|mnt|home|tmp|Users)/|[A-Za-z]:[\\/]|\\\\)")


def _read_catalogue(holdings_root, location):
    root = Path(holdings_root).resolve(strict=True)
    path = root / location
    if path.resolve(strict=True) != path or not path.is_file():
        raise InputIntegrityError(f"Catalogue must be an existing real file: {location}")
    stamp = _stamp(path)
    data = path.read_bytes()
    _require_same(_stamp(path), stamp, location)
    return data


def _searchable(values):
    # Descriptions can contain legacy file references. Exclude affected fields
    # from text search instead of indexing the original storage location.
    return "\n".join(dict.fromkeys(
        value.strip() for value in values if value.strip() and not _PRIVATE_PATH.search(value)
    ))


def _project(unit, data, catalogue_path):
    reader = csv.DictReader(io.StringIO(data.decode("utf-8-sig"), newline=""), strict=True)
    fields = reader.fieldnames or []
    legacy = unit == "objektsammlung"
    identity_field = "archival_object_id" if legacy else "record_key"
    path_field = "selected_master_path" if legacy else "final_relative_path"
    required = {identity_field, path_field, "inventory", "title"}
    if not legacy:
        required.update(("file_role", "final_sha256"))
    if not required.issubset(fields) or len(set(fields)) != len(fields):
        raise InputIntegrityError(f"Unexpected catalogue columns: {unit}")

    catalogue_sha256 = _digest(data)
    paths = set()
    for number, row in enumerate(reader, 1):
        if None in row or None in row.values():
            raise InputIntegrityError(f"Malformed catalogue record: {unit}:{number}")
        role = "preservation_master" if legacy else row["file_role"]
        if role not in _SELECTED_ROLES and not (
            unit == "baeckerhandwerk" and role in _DOCUMENT_MASTERS
        ):
            continue
        identity = row[identity_field]
        if not identity.strip():
            raise InputIntegrityError(f"Missing catalogue record identity: {unit}:{number}")
        location = _relative(row[path_field])
        if location in paths:
            raise InputIntegrityError(f"Duplicate selected path: {unit}:{location}")
        paths.add(location)
        digest = _sha(row.get("final_sha256"))
        if not legacy and not (digest and re.fullmatch(r"[0-9a-f]{64}", digest)):
            raise InputIntegrityError(f"Missing or invalid selected digest: {unit}:{location}")

        # Paragon explicitly blocks publication. Local catalogue descriptions
        # remain evidence, carrying that restriction. Unknown restrictions
        # suppress all descriptive search text.
        restrictions = {row.get("access_restriction", ""), row.get("representation_access_restriction", "")}
        descriptive = restrictions <= {"", "publication blocked"}
        fields_to_copy = _ATTRIBUTION + (_DESCRIPTIVE if descriptive else ())
        metadata = {k: row[k] for k in fields_to_copy if row.get(k)}
        inventory = row["inventory"]
        title = metadata.get("title") or inventory or identity
        metadata.update(record_key=identity, inventory=inventory, title=title,
                        file_role=role, role=role)
        if legacy:
            metadata[identity_field] = identity
        source = _locator("holdings", f"units/{UNIT_FOLDERS[unit]}/{location}", digest)
        catalogue = _locator("holdings", catalogue_path, catalogue_sha256, row=number)
        row_sha256 = _digest(_json(row).encode("utf-8"))
        search_text = _searchable([inventory, identity, *(
            metadata.get(field, "") for field in _DESCRIPTIVE
        )])
        yield _row(unit, _KIND, (identity, location), {
            **metadata,
            "metadata": metadata,
            "content": metadata,
            "method": "catalogue_record",
            "source": source,
            "result": catalogue,
            "catalogue": catalogue,
            "row_sha256": row_sha256,
            "metadata_adopted": False,
            "text": search_text,
        }, search_text)


def iter_catalogue_supplement(unit, holdings_root):
    """Emit one source-bound row per accessioned selected file, preserving identities."""
    if unit in CORE:
        return
    catalogue_path = f"units/{UNIT_FOLDERS[unit]}/CATALOG.csv"
    try:
        data = _read_catalogue(holdings_root, catalogue_path)
        yield from _project(unit, data, catalogue_path)
    except OSError as error:
        if error.errno in OFFLINE_ERRNOS:
            raise InputOfflineError(f"{unit} catalogue unavailable: {error}") from error
        raise
    except (UnicodeError, csv.Error) as error:
        raise InputIntegrityError(f"Unreadable catalogue: {unit}") from error
