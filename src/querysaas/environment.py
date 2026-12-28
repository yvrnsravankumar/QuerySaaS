"""Connection-derived Oracle Fusion environment identification."""
from __future__ import annotations

import base64
import inspect
import re
from dataclasses import asdict, dataclass
from typing import Any
from xml.etree import ElementTree as ET


RELEASE_SQL = """
SELECT
    external_version,
    name AS release_name
FROM ask_release_versions
WHERE current_release_flag = 'Y'
  AND ROWNUM = 1
"""

DOMAIN_SQL = """
SELECT
    SUBSTR(
        external_virtual_host,
        1,
        INSTR(external_virtual_host, '.') - 1
    ) AS pod_name,
    external_virtual_host
FROM fusion.ask_deployed_domains
WHERE deployed_domain_name = 'FADomain'
  AND ROWNUM = 1
"""


@dataclass(frozen=True)
class FusionEnvironment:
    release_name: str | None
    external_version: str | None
    pod_name: str | None
    external_virtual_host: str | None
    detection_status: str
    detection_method: str
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _mapping_key(mapping: dict[str, Any], *names: str) -> Any:
    normalized = {str(key).strip().casefold(): value for key, value in mapping.items()}
    for name in names:
        if name.casefold() in normalized:
            return normalized[name.casefold()]
    return None


def _first_row(result: Any) -> dict[str, Any]:
    """Normalize QuerySaaS result variants without coupling to one result class."""
    if result is None:
        return {}
    if isinstance(result, dict):
        report_base64 = result.get("report_base64")
        if report_base64:
            try:
                payload = base64.b64decode(
                    "".join(str(report_base64).split()),
                    validate=True,
                )
                root = ET.fromstring(payload)
                row = next(
                    (
                        element
                        for element in root.iter()
                        if element.tag.rsplit("}", 1)[-1].upper() == "ROW"
                    ),
                    None,
                )
                if row is not None:
                    parsed = {}
                    for child in list(row):
                        key = child.tag.rsplit("}", 1)[-1]
                        parsed[key] = (child.text or "").strip() or None
                    if parsed:
                        return parsed
            except (ValueError, ET.ParseError):
                pass
        for key in ("rows", "data", "items", "records", "result"):
            value = result.get(key)
            if isinstance(value, list) and value:
                return _first_row(value[0])
        return result
    if isinstance(result, (list, tuple)):
        if not result:
            return {}
        return _first_row(result[0])
    if hasattr(result, "to_dict"):
        try:
            value = result.to_dict(orient="records")
        except TypeError:
            value = result.to_dict()
        return _first_row(value)
    for attribute in ("rows", "data", "records", "items", "result"):
        value = getattr(result, attribute, None)
        if isinstance(value, list) and value:
            return _first_row(value[0])
    if hasattr(result, "_asdict"):
        return dict(result._asdict())
    if hasattr(result, "__dict__"):
        return {
            key: value
            for key, value in vars(result).items()
            if not key.startswith("_")
        }
    return {}


def _connection_value(connection: Any, *names: str, default: Any = None) -> Any:
    for name in names:
        value = getattr(connection, name, None)
        if value is not None:
            return value
    return default


def _execute(connection: Any, sql: str) -> Any:
    """Execute SQL using the active FusionConnection's real execution contract."""
    method = getattr(connection, "execute_query", None)
    if callable(method):
        try:
            return method(sql)
        except TypeError as exc:
            # Some QuerySaaS versions expose the standalone function as an
            # unbound attribute. Fall through only for argument-binding errors.
            if "required positional argument" not in str(exc):
                raise

    from .oracle_fusion import execute_query

    signature = inspect.signature(execute_query)
    fusion_url = _connection_value(connection, "url", "fusion_url", "base_url")
    username = _connection_value(connection, "username", "user", "userid", "user_id")
    available = {
        "fusion_url": fusion_url,
        "url": fusion_url,
        "host": fusion_url,
        "username": username,
        "user": username,
        "report_path": _connection_value(
            connection,
            "report_path",
            default="/~{username}/DataSyncTool/v1/csv.xdo",
        ),
        "report_absolute_path": _connection_value(
            connection,
            "report_path",
            default="/~{username}/DataSyncTool/v1/csv.xdo",
        ),
        "auth_header": _connection_value(connection, "auth_header"),
        "raw_sql": sql,
        "sql": sql,
        "query": sql,
        "timeout": _connection_value(connection, "timeout", default=300),
        "verify_ssl": _connection_value(connection, "verify_ssl", default=True),
        "verify": _connection_value(connection, "verify_ssl", default=True),
    }
    kwargs = {}
    missing = []
    for name, parameter in signature.parameters.items():
        if name in available and available[name] is not None:
            kwargs[name] = available[name]
        elif parameter.default is inspect.Parameter.empty and parameter.kind in {
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.KEYWORD_ONLY,
        }:
            missing.append(name)
    if missing:
        raise TypeError(
            "Unsupported QuerySaaS execute_query signature; missing connection "
            f"values for: {', '.join(missing)}; signature={signature}"
        )
    return execute_query(**kwargs)


def normalize_release_name(release_name: Any, external_version: Any = None) -> str | None:
    value = str(release_name or "").strip().upper()
    if re.fullmatch(r"\d{2}[A-D]", value):
        return value
    version = str(external_version or "").strip()
    match = re.search(r"(?:^|\.)(\d{2})\.(0[1-4])(?:\.|$)", version)
    if match:
        quarter = {"01": "A", "02": "B", "03": "C", "04": "D"}[match.group(2)]
        return match.group(1) + quarter
    return value or None


def detect_fusion_environment(
    connection: Any,
    *,
    strict: bool = False,
    refresh: bool = False,
) -> dict[str, Any]:
    """Detect and cache release and pod from the authenticated connection."""
    if not refresh:
        cached = getattr(connection, "_fusion_environment_cache", None)
        if isinstance(cached, dict) and cached.get("detection_status") == "DETECTED":
            return dict(cached)
    """Detect release and pod from the active authenticated Fusion connection."""
    errors = []
    release_row: dict[str, Any] = {}
    domain_row: dict[str, Any] = {}
    try:
        release_row = _first_row(_execute(connection, RELEASE_SQL))
    except Exception as exc:  # preserve provider-specific exception externally
        errors.append(f"release query failed: {type(exc).__name__}: {exc}")
    try:
        domain_row = _first_row(_execute(connection, DOMAIN_SQL))
    except Exception as exc:
        errors.append(f"domain query failed: {type(exc).__name__}: {exc}")

    external_version = _mapping_key(release_row, "external_version", "EXTERNAL_VERSION")
    release_name = normalize_release_name(
        _mapping_key(release_row, "release_name", "name", "NAME"),
        external_version,
    )
    external_host = _mapping_key(
        domain_row,
        "external_virtual_host",
        "EXTERNAL_VIRTUAL_HOST",
    )
    pod_name = _mapping_key(domain_row, "pod_name", "pod", "POD")
    if not pod_name and external_host:
        pod_name = str(external_host).split(".", 1)[0]

    detected = bool(release_name)
    environment = FusionEnvironment(
        release_name=release_name,
        external_version=str(external_version).strip() if external_version else None,
        pod_name=str(pod_name).strip() if pod_name else None,
        external_virtual_host=str(external_host).strip() if external_host else None,
        detection_status="DETECTED" if detected else "UNAVAILABLE",
        detection_method="QUERYSAAS_CONNECTION_SQL",
        error=" | ".join(errors) if errors else None,
    )
    if strict and not detected:
        raise RuntimeError(environment.error or "Fusion environment could not be detected")
    result = environment.to_dict()
    if detected:
        connection._fusion_environment_cache = dict(result)
    return result


def _environment_property(name: str):
    def getter(connection: Any):
        environment = detect_fusion_environment(connection)
        return environment.get(name)
    return property(getter)


def clear_fusion_environment_cache(connection: Any) -> None:
    if hasattr(connection, "_fusion_environment_cache"):
        delattr(connection, "_fusion_environment_cache")


def install_environment_methods(cls: type) -> type:
    cls.detect_fusion_environment = detect_fusion_environment
    cls.clear_fusion_environment_cache = clear_fusion_environment_cache
    cls.fusion_release = _environment_property("release_name")
    cls.fusion_external_version = _environment_property("external_version")
    cls.fusion_pod = _environment_property("pod_name")
    cls.fusion_external_host = _environment_property("external_virtual_host")
    return cls
