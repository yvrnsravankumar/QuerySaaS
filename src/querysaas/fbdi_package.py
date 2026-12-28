"""Validated Oracle Fusion FBDI CSV-only package generation.

The physical CSV definitions in the semantic catalog are authoritative. User
files are read-only inputs. Staged members always use the exact Oracle CSV
name from catalog metadata, and the resulting ZIP contains root-level CSV
members only.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import tempfile
import zipfile
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence


FUSION_RELEASE_SQL = """SELECT
  EXTERNAL_VERSION,
  NAME
FROM ASK_RELEASE_VERSIONS
WHERE CURRENT_RELEASE_FLAG = 'Y'"""

READY_FOR_UPLOAD = "READY_FOR_UPLOAD"
BLOCKED_BY_CATALOG = "BLOCKED_BY_CATALOG"
BLOCKED_BY_VARIANT_SELECTION = "BLOCKED_BY_VARIANT_SELECTION"
BLOCKED_BY_DATA_VALIDATION = "BLOCKED_BY_DATA_VALIDATION"
BLOCKED_BY_PACKAGE_VALIDATION = "BLOCKED_BY_PACKAGE_VALIDATION"
VALIDATION_NOT_REQUESTED = "NOT_REQUESTED"
VALIDATION_REQUESTED_NOT_IMPLEMENTED = "REQUESTED_NOT_IMPLEMENTED"


class FbdiPackageError(ValueError):
    """Base error for deterministic FBDI package validation failures."""


class FusionReleaseDetectionError(FbdiPackageError):
    """Raised when the connected Fusion release cannot be resolved safely."""


@dataclass(frozen=True)
class FusionReleaseInfo:
    name: str
    external_version: str | None
    detected_at: str
    source: str = "ASK_RELEASE_VERSIONS"


@dataclass(frozen=True)
class FbdiCsvInput:
    source_path: str
    target_csv_name: str | None = None
    interface_table: str | None = None
    rows_to_skip: int = 0
    encoding: str = "utf-8-sig"


@dataclass(frozen=True)
class FbdiPackageMember:
    source_path: str | None
    source_name: str | None
    oracle_csv_name: str
    interface_table: str | None
    original_rows: int
    skipped_rows: int
    packaged_rows: int
    expected_field_count: int
    source_sha256: str | None
    packaged_sha256: str


@dataclass(frozen=True)
class FbdiPackageResult:
    status: str
    package_path: str
    package_sha256: str
    process_file: str
    process_name: str | None
    catalog_release: str | None
    fusion_release: str | None
    release_compatibility: str
    members: tuple[FbdiPackageMember, ...]
    warnings: tuple[str, ...]
    audit_path: str | None
    validation_flag: str = "N"
    validation_status: str = VALIDATION_NOT_REQUESTED


def _sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _normalize_name(value: Any) -> str:
    return re.sub(r"[^A-Z0-9]+", "", str(value or "").upper())


def _catalog_release(document: Mapping[str, Any]) -> str | None:
    process = document.get("process") or {}
    value = process.get("release") or document.get("release")
    return str(value).strip().upper() if value else None


def _release_compatibility(catalog_release: str | None, fusion_release: str | None) -> str:
    if not catalog_release or not fusion_release:
        return "UNKNOWN"
    return "MATCH" if _normalize_name(catalog_release) == _normalize_name(fusion_release) else "MISMATCH"


def _normalize_validation_flag(value: str | bool | None) -> str:
    """Normalize the reserved solution-schema validation switch to Y or N.

    Business and solution-schema validation is intentionally not implemented
    in Patch 1.1. Package-integrity checks always remain active.
    """
    if value is None:
        return "N"
    if isinstance(value, bool):
        return "Y" if value else "N"
    normalized = str(value).strip().upper()
    if normalized not in {"Y", "N"}:
        raise FbdiPackageError("validate_data must be 'Y' or 'N'.")
    return normalized


def _validation_status(validate_data: str | bool | None) -> tuple[str, str]:
    flag = _normalize_validation_flag(validate_data)
    if flag == "Y":
        raise FbdiPackageError(
            "validate_data='Y' was requested, but solution-schema and business-data validation "
            "is reserved and not implemented yet. Use validate_data='N' to package without it."
        )
    return flag, VALIDATION_NOT_REQUESTED

def _coerce_query_rows(result: Any) -> list[Mapping[str, Any]]:
    if result is None:
        return []
    if hasattr(result, "to_dict"):
        try:
            rows = result.to_dict(orient="records")
            if isinstance(rows, list):
                return rows
        except TypeError:
            pass
    if isinstance(result, Mapping):
        for key in ("rows", "data", "items", "result"):
            value = result.get(key)
            if isinstance(value, list):
                result = value
                break
        else:
            return [result]
    if hasattr(result, "rows"):
        result = result.rows
    if isinstance(result, tuple) and result and isinstance(result[0], list):
        result = result[0]
    if not isinstance(result, Sequence) or isinstance(result, (str, bytes, bytearray)):
        raise FusionReleaseDetectionError("Fusion release query returned an unsupported result shape.")
    rows: list[Mapping[str, Any]] = []
    for row in result:
        if isinstance(row, Mapping):
            rows.append(row)
        elif hasattr(row, "_asdict"):
            rows.append(row._asdict())
        else:
            raise FusionReleaseDetectionError("Fusion release query returned a non-mapping row.")
    return rows


def detect_fusion_release(connection: Any, *, refresh: bool = False) -> FusionReleaseInfo:
    """Return the single current Oracle Fusion Applications release row."""
    cache_name = "_querysaas_fusion_release_info"
    if not refresh and getattr(connection, cache_name, None) is not None:
        return getattr(connection, cache_name)
    executor = None
    for name in ("execute_fusion_query", "executequery", "execute_query"):
        candidate = getattr(connection, name, None)
        if callable(candidate):
            executor = candidate
            break
    if executor is None:
        raise FusionReleaseDetectionError("FusionConnection has no supported query execution method.")
    rows = _coerce_query_rows(executor(FUSION_RELEASE_SQL))
    if len(rows) != 1:
        raise FusionReleaseDetectionError(f"Expected one current Fusion release row, received {len(rows)}.")
    upper = {str(key).upper(): value for key, value in rows[0].items()}
    name = str(upper.get("NAME") or "").strip().upper()
    if not name:
        raise FusionReleaseDetectionError("The current Fusion release row has a blank NAME value.")
    external = upper.get("EXTERNAL_VERSION")
    info = FusionReleaseInfo(
        name=name,
        external_version=None if external in (None, "") else str(external).strip(),
        detected_at=datetime.now(timezone.utc).isoformat(),
    )
    setattr(connection, cache_name, info)
    return info


def load_fbdi_catalog_process(catalog_path: str | os.PathLike[str]) -> dict[str, Any]:
    path = Path(catalog_path).expanduser().resolve()
    if not path.is_file():
        raise FbdiPackageError(f"FBDI process catalog file not found: {path}")
    document = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(document.get("files"), list):
        raise FbdiPackageError("FBDI process catalog does not contain files[].")
    return document


def _physical_files(document: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [dict(item) for item in document.get("files") or []]


def _resolve_physical_file(document: Mapping[str, Any], item: FbdiCsvInput) -> dict[str, Any]:
    files = _physical_files(document)
    target = _normalize_name(item.target_csv_name)
    table = _normalize_name(item.interface_table)
    matches = []
    for physical in files:
        if target and _normalize_name(physical.get("csv_file_name")) != target:
            continue
        if table and _normalize_name(physical.get("interface_table")) != table:
            continue
        matches.append(physical)
    if not target and not table:
        source_name = _normalize_name(Path(item.source_path).name)
        exact = [p for p in files if _normalize_name(p.get("csv_file_name")) == source_name]
        matches = exact
    if not matches:
        raise FbdiPackageError(
            f"No physical catalog file matched source '{item.source_path}'. "
            "Provide target_csv_name or interface_table."
        )
    if len(matches) != 1:
        names = ", ".join(str(p.get("csv_file_name")) for p in matches)
        raise FbdiPackageError(f"Physical layout selection is ambiguous: {names}")
    return matches[0]


def _exported_columns(physical: Mapping[str, Any]) -> list[dict[str, Any]]:
    columns = [dict(c) for c in physical.get("columns") or [] if c.get("csv_exported", True)]
    columns.sort(key=lambda c: (c.get("csv_position") is None, c.get("csv_position") or 10**9))
    positions = [c.get("csv_position") for c in columns]
    if not columns or any(value is None for value in positions) or len(positions) != len(set(positions)):
        raise FbdiPackageError(f"Invalid csv_position metadata for {physical.get('csv_file_name')}.")
    return columns


def _read_csv_records(path: Path, *, encoding: str, rows_to_skip: int) -> tuple[list[list[str]], int]:
    if not isinstance(rows_to_skip, int) or isinstance(rows_to_skip, bool) or rows_to_skip < 0:
        raise FbdiPackageError("rows_to_skip must be a non-negative integer.")
    if not path.is_file():
        raise FbdiPackageError(f"Source CSV file not found: {path}")
    with path.open("r", encoding=encoding, newline="") as handle:
        records = [list(row) for row in csv.reader(handle)]
    original = len(records)
    if rows_to_skip >= original:
        raise FbdiPackageError(
            f"rows_to_skip={rows_to_skip} leaves no data rows in {path.name}; source has {original} logical CSV rows."
        )
    return records[rows_to_skip:], original


def _validate_rows(rows: Sequence[Sequence[Any]], expected_fields: int, oracle_name: str) -> None:
    if not rows:
        raise FbdiPackageError(f"No rows remain for {oracle_name}.")
    allowed = {expected_fields, expected_fields + 1}
    for number, row in enumerate(rows, 1):
        if len(row) not in allowed:
            raise FbdiPackageError(
                f"{oracle_name} row {number} has {len(row)} fields; expected {expected_fields} data fields plus optional END."
            )
        if len(row) == expected_fields + 1 and str(row[-1]).strip().upper() != "END":
            raise FbdiPackageError(f"{oracle_name} row {number} has an invalid trailing field; expected END.")


def _serialize_rows(rows: Sequence[Sequence[Any]], expected_fields: int) -> bytes:
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, lineterminator="\r\n", quoting=csv.QUOTE_MINIMAL)
    for row in rows:
        data = ["" if value is None else value for value in row]
        if len(data) == expected_fields:
            data.append("END")
        writer.writerow(data)
    return stream.getvalue().encode("utf-8")


def _source_identity_tokens(value: Any) -> set[str]:
    """Return only stable source/workbook identities, never values or destinations.

    SOURCE_IDENTITY_PRECEDENCE_V2
    """
    tokens: set[str] = set()
    if not isinstance(value, Mapping):
        return tokens
    excluded_parts = ("VALUE", "POSITION", "INDEX", "CSV", "PHYSICAL", "INTERFACE")
    required_parts = ("SOURCE", "WORKBOOK", "WORKSHEET", "HEADER", "COLUMN", "FIELD")
    for key, item in value.items():
        normalized_key = _normalize_name(key)
        if not isinstance(item, (str, int, float)):
            continue
        if any(part in normalized_key for part in excluded_parts):
            continue
        if not any(part in normalized_key for part in required_parts):
            continue
        token = _normalize_name(item)
        if token:
            tokens.add(token)
    return tokens


def _physical_identity_tokens(value: Mapping[str, Any]) -> set[str]:
    tokens: set[str] = set()
    for key in ("interface_column", "physical_interface_column"):
        token = _normalize_name(value.get(key))
        if token:
            tokens.add(token)
    return tokens


def _source_position(value: Mapping[str, Any]) -> int | None:
    aliases = (
        "source_workbook_position", "workbook_position", "source_position",
        "worksheet_position", "source_column_position", "workbook_column_position",
        "source_index", "workbook_index",
    )
    folded = {_normalize_name(key): item for key, item in value.items()}
    for alias in aliases:
        raw = folded.get(_normalize_name(alias))
        if raw not in (None, ""):
            try:
                position = int(raw)
                return position if position > 0 else None
            except (TypeError, ValueError):
                continue
    return None


def _authoritative_position_indexes(columns: list[Mapping[str, Any]]):
    by_source_position: dict[int, set[int]] = {}
    by_source_identity: dict[str, set[int]] = {}
    by_physical_identity: dict[str, set[int]] = {}
    for column in columns:
        csv_position = int(column["csv_position"])
        source_position = _source_position(column)
        if source_position is not None:
            by_source_position.setdefault(source_position, set()).add(csv_position)
        for identity in _source_identity_tokens(column):
            by_source_identity.setdefault(identity, set()).add(csv_position)
        for identity in _physical_identity_tokens(column):
            by_physical_identity.setdefault(identity, set()).add(csv_position)
    return by_source_position, by_source_identity, by_physical_identity


def _unique_identity_match(
    tokens: set[str], index: Mapping[str, set[int]], label: str
) -> int | None:
    candidates: set[int] = set()
    matched_tokens: list[str] = []
    for token in tokens:
        matches = index.get(token, set())
        if matches:
            matched_tokens.append(token)
            candidates.update(matches)
    if len(candidates) == 1:
        return next(iter(candidates))
    if len(candidates) > 1:
        raise FbdiPackageError(
            f"{label}_AMBIGUOUS identities={sorted(matched_tokens)} matches={sorted(candidates)}"
        )
    return None


def _resolve_lineage_csv_position(
    item: Mapping[str, Any],
    by_source_position: Mapping[int, set[int]],
    by_source_identity: Mapping[str, set[int]],
    by_physical_identity: Mapping[str, set[int]],
) -> tuple[int | None, str]:
    source_position = _source_position(item)
    if source_position is not None:
        matches = by_source_position.get(source_position, set())
        if len(matches) == 1:
            return next(iter(matches)), "SOURCE_IDENTITY_PHYSICAL_POSITION"
        if len(matches) > 1:
            raise FbdiPackageError(
                f"SOURCE_POSITION_AMBIGUOUS source_position={source_position} matches={sorted(matches)}"
            )

    source_match = _unique_identity_match(
        _source_identity_tokens(item), by_source_identity, "SOURCE_IDENTITY"
    )
    if source_match is not None:
        return source_match, "SOURCE_IDENTITY_PHYSICAL_POSITION"

    physical_match = _unique_identity_match(
        _physical_identity_tokens(item), by_physical_identity, "PHYSICAL_IDENTITY"
    )
    if physical_match is not None:
        return physical_match, "PHYSICAL_INTERFACE_COLUMN"

    raw = item.get("csv_position")
    try:
        return (int(raw), "LEGACY_LINEAGE_POSITION") if raw not in (None, "") else (None, "UNRESOLVED")
    except (TypeError, ValueError):
        return None, "UNRESOLVED"


def _rows_from_ready_sample(physical: Mapping[str, Any]) -> list[list[Any]]:
    """Rebuild READY samples as fixed-width physical rows from V5.1 lineage.

    Sequential sample arrays are not authoritative because omitted worksheet
    positions can compact later values. Every populated value must instead be
    placed at its recorded physical csv_position, leaving all unpopulated
    physical positions blank.
    """
    projection = physical.get("sample_projection") or {}
    oracle_name = str(physical.get("csv_file_name") or "<unknown CSV>")
    if projection.get("status") != "READY":
        reasons = ", ".join(projection.get("reasons") or ["catalog sample is not READY"])
        raise FbdiPackageError(f"Catalog sample generation is blocked for {oracle_name}: {reasons}")

    columns = _exported_columns(physical)
    width = len(columns)
    position_to_name = {
        int(column["csv_position"]): str(column.get("interface_column") or "")
        for column in columns
    }
    name_to_position = {
        _normalize_name(column.get("interface_column")): int(column["csv_position"])
        for column in columns
    }
    by_source_position, by_source_identity, by_physical_identity = (
        _authoritative_position_indexes(columns)
    )
    source_rows = list(projection.get("rows") or [])
    audits = list(projection.get("row_audits") or [])
    if not source_rows:
        raise FbdiPackageError(f"READY sample has no rows for {oracle_name}.")
    if len(audits) != len(source_rows):
        raise FbdiPackageError(
            f"Catalog sample generation is blocked for {oracle_name}: "
            f"LINEAGE_ROW_COUNT_MISMATCH rows={len(source_rows)} audits={len(audits)}"
        )

    audits_by_workbook_row: dict[Any, list[Mapping[str, Any]]] = {}
    for audit in audits:
        audits_by_workbook_row.setdefault(audit.get("source_workbook_row"), []).append(audit)

    rebuilt: list[list[Any]] = []
    for row_index, source_row in enumerate(source_rows, 1):
        workbook_row = source_row.get("source_workbook_row")
        candidates = audits_by_workbook_row.get(workbook_row, [])
        if len(candidates) != 1:
            raise FbdiPackageError(
                f"Catalog sample generation is blocked for {oracle_name}: "
                f"LINEAGE_AUDIT_NOT_UNIQUE sample_row={row_index} workbook_row={workbook_row!r}"
            )
        audit = candidates[0]
        lineage = list(audit.get("lineage") or [])
        if not lineage:
            raise FbdiPackageError(
                f"Catalog sample generation is blocked for {oracle_name}: "
                f"LINEAGE_MISSING sample_row={row_index}"
            )
        if audit.get("discarded_source_positions"):
            raise FbdiPackageError(
                f"Catalog sample generation is blocked for {oracle_name}: "
                f"LINEAGE_DISCARDED_SOURCE_VALUES sample_row={row_index}"
            )
        if audit.get("collision_source_positions"):
            raise FbdiPackageError(
                f"Catalog sample generation is blocked for {oracle_name}: "
                f"LINEAGE_SOURCE_COLLISION sample_row={row_index}"
            )

        physical_row: list[Any] = [""] * width
        occupied: dict[int, Mapping[str, Any]] = {}
        populated_lineage = 0
        for item in lineage:
            value = item.get("projected_value")
            if value in (None, ""):
                continue
            populated_lineage += 1
            raw_position, position_source = _resolve_lineage_csv_position(
                item, by_source_position, by_source_identity, by_physical_identity
            )
            if raw_position in (None, ""):
                raw_position = name_to_position.get(
                    _normalize_name(item.get("physical_interface_column"))
                )
                position_source = "PHYSICAL_INTERFACE_COLUMN"
            try:
                position = int(raw_position)
            except (TypeError, ValueError) as exc:
                raise FbdiPackageError(
                    f"Catalog sample generation is blocked for {oracle_name}: "
                    f"LINEAGE_POSITION_MISSING sample_row={row_index} item={item!r}"
                ) from exc
            if position < 1 or position > width or position not in position_to_name:
                raise FbdiPackageError(
                    f"Catalog sample generation is blocked for {oracle_name}: "
                    f"LINEAGE_POSITION_OUT_OF_RANGE sample_row={row_index} csv_position={position} width={width}"
                )
            if position in occupied:
                raise FbdiPackageError(
                    f"Catalog sample generation is blocked for {oracle_name}: "
                    f"LINEAGE_POSITION_COLLISION sample_row={row_index} csv_position={position}"
                )
            expected_name = _normalize_name(position_to_name[position])
            lineage_name = _normalize_name(item.get("physical_interface_column"))
            if (
                lineage_name
                and lineage_name != expected_name
                and position_source != "SOURCE_IDENTITY_PHYSICAL_POSITION"
            ):
                raise FbdiPackageError(
                    f"Catalog sample generation is blocked for {oracle_name}: "
                    f"LINEAGE_COLUMN_POSITION_MISMATCH sample_row={row_index} "
                    f"csv_position={position} expected={position_to_name[position]!r} "
                    f"lineage={item.get('physical_interface_column')!r}"
                )
            physical_row[position - 1] = value
            occupied[position] = item

        populated_source = int(audit.get("populated_source_values") or 0)
        projected_nonblank = int(audit.get("projected_nonblank_values") or 0)
        preservation = float(audit.get("value_preservation_percent") or 0)
        if populated_lineage == 0 or populated_lineage != projected_nonblank:
            raise FbdiPackageError(
                f"Catalog sample generation is blocked for {oracle_name}: "
                f"LINEAGE_VALUE_COUNT_MISMATCH sample_row={row_index} "
                f"lineage={populated_lineage} projected={projected_nonblank}"
            )
        if populated_source != projected_nonblank or preservation != 100.0:
            raise FbdiPackageError(
                f"Catalog sample generation is blocked for {oracle_name}: "
                f"LINEAGE_VALUE_PRESERVATION_FAILED sample_row={row_index} "
                f"source={populated_source} projected={projected_nonblank} preservation={preservation}"
            )
        if sum(value not in (None, "") for value in physical_row) != projected_nonblank:
            raise FbdiPackageError(
                f"Catalog sample generation is blocked for {oracle_name}: "
                f"FIXED_ROW_VALUE_COUNT_MISMATCH sample_row={row_index}"
            )
        rebuilt.append(physical_row)
    return rebuilt


def _write_audit(path: Path, result: Mapping[str, Any]) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    json.loads(temporary.read_text(encoding="utf-8"))
    os.replace(temporary, path)


def inspect_fbdi_package(package_path: str | os.PathLike[str]) -> dict[str, Any]:
    path = Path(package_path).expanduser().resolve()
    if not path.is_file():
        raise FbdiPackageError(f"FBDI package not found: {path}")
    with zipfile.ZipFile(path, "r") as archive:
        bad = archive.testzip()
        if bad:
            raise FbdiPackageError(f"FBDI ZIP CRC failed for member: {bad}")
        infos = archive.infolist()
        names = [item.filename for item in infos]
        if not names:
            raise FbdiPackageError("FBDI ZIP contains no CSV files.")
        if len(names) != len({name.casefold() for name in names}):
            raise FbdiPackageError("FBDI ZIP contains duplicate member names.")
        for info in infos:
            name = info.filename
            if info.is_dir() or "/" in name or "\\" in name:
                raise FbdiPackageError(f"FBDI ZIP member must be a root-level file: {name}")
            if not name.lower().endswith(".csv"):
                raise FbdiPackageError(f"FBDI ZIP contains a non-CSV member: {name}")
            archive.read(name)
    return {"status": READY_FOR_UPLOAD, "package_path": str(path), "members": names, "sha256": _sha256_file(path)}


def build_fbdi_package_from_csvs(
    catalog_path: str | os.PathLike[str],
    inputs: Iterable[FbdiCsvInput | Mapping[str, Any]],
    output_path: str | os.PathLike[str],
    *,
    fusion_release: str | None = None,
    strict_release: bool = False,
    audit_path: str | os.PathLike[str] | None = None,
    validate_data: str | bool | None = "N",
) -> FbdiPackageResult:
    """Build a CSV-only FBDI ZIP from user files without modifying sources.

    rows_to_skip removes leading logical CSV records. Therefore comments,
    report titles, and a header row can all be skipped with one count.
    """
    validation_flag, validation_status = _validation_status(validate_data)
    document = load_fbdi_catalog_process(catalog_path)
    request_items = [item if isinstance(item, FbdiCsvInput) else FbdiCsvInput(**dict(item)) for item in inputs]
    if not request_items:
        raise FbdiPackageError("At least one CSV input is required.")
    catalog_release = _catalog_release(document)
    compatibility = _release_compatibility(catalog_release, fusion_release)
    if strict_release and compatibility != "MATCH":
        raise FbdiPackageError(f"Fusion/catalog release compatibility is {compatibility}.")
    output = Path(output_path).expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    members: list[FbdiPackageMember] = []
    payloads: dict[str, bytes] = {}
    warnings: list[str] = []
    if compatibility == "MISMATCH":
        warnings.append(f"Connected Fusion release {fusion_release} differs from catalog release {catalog_release}.")
    for request in request_items:
        physical = _resolve_physical_file(document, request)
        oracle_name = str(physical.get("csv_file_name") or "").strip()
        if not oracle_name.lower().endswith(".csv") or "/" in oracle_name or "\\" in oracle_name:
            raise FbdiPackageError(f"Invalid Oracle CSV filename in catalog: {oracle_name!r}")
        key = oracle_name.casefold()
        if key in payloads:
            raise FbdiPackageError(f"DUPLICATE_TARGET_CSV_NAME: {oracle_name}")
        columns = _exported_columns(physical)
        source = Path(request.source_path).expanduser().resolve()
        rows, original = _read_csv_records(source, encoding=request.encoding, rows_to_skip=request.rows_to_skip)
        _validate_rows(rows, len(columns), oracle_name)
        data = _serialize_rows(rows, len(columns))
        payloads[key] = data
        members.append(FbdiPackageMember(
            source_path=str(source), source_name=source.name, oracle_csv_name=oracle_name,
            interface_table=physical.get("interface_table"), original_rows=original,
            skipped_rows=request.rows_to_skip, packaged_rows=len(rows),
            expected_field_count=len(columns), source_sha256=_sha256_file(source),
            packaged_sha256=_sha256_bytes(data),
        ))
    with tempfile.NamedTemporaryFile(prefix=output.stem + "_", suffix=".zip", dir=str(output.parent), delete=False) as handle:
        temporary_path = Path(handle.name)
    try:
        with zipfile.ZipFile(temporary_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
            for member in members:
                archive.writestr(member.oracle_csv_name, payloads[member.oracle_csv_name.casefold()])
        inspect_fbdi_package(temporary_path)
        os.replace(temporary_path, output)
    finally:
        if temporary_path.exists():
            temporary_path.unlink()
    inspected = inspect_fbdi_package(output)
    process = document.get("process") or {}
    audit = Path(audit_path).expanduser().resolve() if audit_path else None
    result = FbdiPackageResult(
        status=READY_FOR_UPLOAD, package_path=str(output), package_sha256=inspected["sha256"],
        process_file=str(Path(catalog_path).resolve()), process_name=process.get("name"),
        catalog_release=catalog_release, fusion_release=fusion_release,
        release_compatibility=compatibility, members=tuple(members), warnings=tuple(warnings),
        audit_path=str(audit) if audit else None,
        validation_flag=validation_flag,
        validation_status=validation_status,
    )
    if audit:
        audit.parent.mkdir(parents=True, exist_ok=True)
        _write_audit(audit, asdict(result))
    return result


def build_fbdi_sample_package(
    catalog_path: str | os.PathLike[str],
    target_csv_names: Sequence[str],
    output_path: str | os.PathLike[str],
    *,
    fusion_release: str | None = None,
    strict_release: bool = False,
    audit_path: str | os.PathLike[str] | None = None,
    validate_data: str | bool | None = "N",
) -> FbdiPackageResult:
    """Build a CSV-only ZIP from V5.1 sample projections marked READY."""
    validation_flag, validation_status = _validation_status(validate_data)
    document = load_fbdi_catalog_process(catalog_path)
    files = _physical_files(document)
    selected: list[dict[str, Any]] = []
    for target in target_csv_names:
        matches = [item for item in files if _normalize_name(item.get("csv_file_name")) == _normalize_name(target)]
        if len(matches) != 1:
            raise FbdiPackageError(f"Expected one physical file for {target!r}, found {len(matches)}.")
        selected.append(matches[0])
    if not selected:
        raise FbdiPackageError("At least one target CSV name is required.")
    catalog_release = _catalog_release(document)
    compatibility = _release_compatibility(catalog_release, fusion_release)
    if strict_release and compatibility != "MATCH":
        raise FbdiPackageError(f"Fusion/catalog release compatibility is {compatibility}.")
    output = Path(output_path).expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    payloads: dict[str, bytes] = {}
    members: list[FbdiPackageMember] = []
    for physical in selected:
        oracle_name = str(physical.get("csv_file_name") or "")
        if oracle_name.casefold() in payloads:
            raise FbdiPackageError(f"DUPLICATE_TARGET_CSV_NAME: {oracle_name}")
        columns = _exported_columns(physical)
        rows = _rows_from_ready_sample(physical)
        _validate_rows(rows, len(columns), oracle_name)
        data = _serialize_rows(rows, len(columns))
        payloads[oracle_name.casefold()] = data
        members.append(FbdiPackageMember(
            source_path=None, source_name=None, oracle_csv_name=oracle_name,
            interface_table=physical.get("interface_table"), original_rows=len(rows),
            skipped_rows=0, packaged_rows=len(rows), expected_field_count=len(columns),
            source_sha256=None, packaged_sha256=_sha256_bytes(data),
        ))
    with tempfile.NamedTemporaryFile(prefix=output.stem + "_", suffix=".zip", dir=str(output.parent), delete=False) as handle:
        temporary_path = Path(handle.name)
    try:
        with zipfile.ZipFile(temporary_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
            for member in members:
                archive.writestr(member.oracle_csv_name, payloads[member.oracle_csv_name.casefold()])
        inspect_fbdi_package(temporary_path)
        os.replace(temporary_path, output)
    finally:
        if temporary_path.exists():
            temporary_path.unlink()
    inspected = inspect_fbdi_package(output)
    process = document.get("process") or {}
    warnings = () if compatibility != "MISMATCH" else (f"Connected Fusion release {fusion_release} differs from catalog release {catalog_release}.",)
    audit = Path(audit_path).expanduser().resolve() if audit_path else None
    result = FbdiPackageResult(
        status=READY_FOR_UPLOAD, package_path=str(output), package_sha256=inspected["sha256"],
        process_file=str(Path(catalog_path).resolve()), process_name=process.get("name"),
        catalog_release=catalog_release, fusion_release=fusion_release,
        release_compatibility=compatibility, members=tuple(members), warnings=warnings,
        audit_path=str(audit) if audit else None,
        validation_flag=validation_flag,
        validation_status=validation_status,
    )
    if audit:
        audit.parent.mkdir(parents=True, exist_ok=True)
        _write_audit(audit, asdict(result))
    return result


def _connection_detect_fusion_release(self: Any, **kwargs: Any) -> FusionReleaseInfo:
    return detect_fusion_release(self, **kwargs)


def install_fbdi_package_methods(connection_class: type) -> type:
    connection_class.detect_fusion_release = _connection_detect_fusion_release
    connection_class.build_fbdi_package_from_csvs = staticmethod(build_fbdi_package_from_csvs)
    connection_class.build_fbdi_sample_package = staticmethod(build_fbdi_sample_package)
    connection_class.inspect_fbdi_package = staticmethod(inspect_fbdi_package)
    return connection_class


__all__ = [
    "FUSION_RELEASE_SQL", "READY_FOR_UPLOAD", "BLOCKED_BY_CATALOG",
    "BLOCKED_BY_VARIANT_SELECTION", "BLOCKED_BY_DATA_VALIDATION",
    "BLOCKED_BY_PACKAGE_VALIDATION", "FbdiPackageError",
    "FusionReleaseDetectionError", "FusionReleaseInfo", "FbdiCsvInput",
    "FbdiPackageMember", "FbdiPackageResult", "detect_fusion_release",
    "load_fbdi_catalog_process", "inspect_fbdi_package",
    "build_fbdi_package_from_csvs", "build_fbdi_sample_package",
    "install_fbdi_package_methods",
]