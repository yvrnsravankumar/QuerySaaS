"""Generic, same-host Oracle Fusion REST and SOAP transport."""
from __future__ import annotations
import re
from dataclasses import dataclass
from typing import Any, Mapping
from urllib.parse import urljoin, urlparse
import requests
try:
    from defusedxml import ElementTree as SafeET
except ImportError:  # pragma: no cover
    from xml.etree import ElementTree as SafeET

SOAP11_NS = "http://schemas.xmlsoap.org/soap/envelope/"
SOAP12_NS = "http://www.w3.org/2003/05/soap-envelope"
SENSITIVE_HEADERS = {"authorization", "cookie", "set-cookie", "x-api-key"}

class FusionTransportError(RuntimeError): pass
class FusionTransportAuthenticationError(FusionTransportError): pass
class FusionTransportAuthorizationError(FusionTransportError): pass
class FusionTransportTimeoutError(FusionTransportError): pass
class FusionTransportResponseError(FusionTransportError): pass
class FusionSoapFaultError(FusionTransportResponseError): pass

@dataclass(frozen=True)
class FusionTransportResponse:
    operation: str
    method: str
    url: str
    status_code: int
    headers: dict[str, str]
    data: Any
    content_type: str | None
    request_id: str | None

def _safe_headers(headers):
    return {str(k): ("[REDACTED]" if str(k).casefold() in SENSITIVE_HEADERS else str(v)) for k, v in dict(headers or {}).items()}

def _relative_url(connection, path):
    value = str(path or "").strip()
    if not value or not value.startswith("/") or value.startswith("//"):
        raise ValueError("Fusion API path must be a non-empty same-host relative path beginning with '/'.")
    if ".." in value.split("?")[0].split("/"):
        raise ValueError("Fusion API path traversal is not allowed.")
    base = str(connection.url).rstrip("/") + "/"
    parsed = urlparse(base)
    if parsed.scheme.casefold() != "https":
        raise ValueError("Fusion transport requires an HTTPS connection URL.")
    return urljoin(base, value.lstrip("/"))

def _session(connection):
    return getattr(connection, "session", None) or getattr(connection, "_session", None) or requests.Session()

def _request_id(headers):
    folded = {str(k).casefold(): str(v) for k, v in headers.items()}
    for name in ("opc-request-id", "x-oracle-dms-ecid", "x-request-id", "request-id"):
        if name in folded:
            return folded[name]
    return None

def _raise_http(response, operation):
    if response.status_code == 401:
        raise FusionTransportAuthenticationError(f"{operation} authentication failed (HTTP 401).")
    if response.status_code == 403:
        raise FusionTransportAuthorizationError(f"{operation} authorization failed (HTTP 403).")
    if not response.ok:
        preview = re.sub(r"(?is)(<reportBytes[^>]*>).*?(</reportBytes>)", r"\1[REDACTED]\2", response.text or "")[:1200]
        raise FusionTransportResponseError(f"{operation} failed (HTTP {response.status_code}): {preview}")

def call_rest_api(connection, method, path, *, query=None, json_body=None, text_body=None,
                  binary_body=None, headers=None, content_type=None, accept="application/json",
                  response_type="json", timeout=None, expected_statuses=None,
                  operation_name=None):
    method = str(method or "").strip().upper()
    if method not in {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}:
        raise ValueError("Unsupported REST method.")
    bodies = [json_body is not None, text_body is not None, binary_body is not None]
    if sum(bodies) > 1:
        raise ValueError("Supply only one REST request body type.")
    url = _relative_url(connection, path)
    request_headers = {"Authorization": connection.auth_header, "Accept": accept}
    if content_type:
        request_headers["Content-Type"] = content_type
    elif json_body is not None:
        request_headers["Content-Type"] = "application/json"
    request_headers.update(dict(headers or {}))
    kwargs = {"params": query, "headers": request_headers,
              "timeout": timeout or connection.timeout, "verify": connection.verify_ssl}
    if json_body is not None: kwargs["json"] = json_body
    elif text_body is not None: kwargs["data"] = text_body.encode("utf-8") if isinstance(text_body, str) else text_body
    elif binary_body is not None: kwargs["data"] = binary_body
    operation = operation_name or f"REST {method} {path}"
    try:
        response = _session(connection).request(method, url, **kwargs)
    except requests.Timeout as exc:
        raise FusionTransportTimeoutError(f"{operation} timed out.") from exc
    except requests.RequestException as exc:
        raise FusionTransportError(f"{operation} connection failed: {exc}") from exc
    if expected_statuses is not None and response.status_code not in set(expected_statuses):
        _raise_http(response, operation)
        raise FusionTransportResponseError(f"{operation} returned unexpected HTTP {response.status_code}.")
    _raise_http(response, operation)
    kind = str(response_type or "json").casefold()
    if kind == "json":
        if not response.content: data = {}
        else:
            try: data = response.json()
            except ValueError as exc: raise FusionTransportResponseError(f"{operation} returned invalid JSON.") from exc
    elif kind == "text": data = response.text
    elif kind == "bytes": data = response.content
    elif kind == "response": data = response
    else: raise ValueError("response_type must be json, text, bytes, or response.")
    return FusionTransportResponse(operation, method, response.url, response.status_code,
        _safe_headers(response.headers), data, response.headers.get("Content-Type"), _request_id(response.headers))

def _local(tag): return str(tag).rsplit("}", 1)[-1]

def _parse_soap(content, operation):
    try: root = SafeET.fromstring(content)
    except Exception as exc: raise FusionTransportResponseError(f"{operation} returned invalid SOAP XML.") from exc
    for node in root.iter():
        if _local(node.tag) == "Fault":
            code = reason = None
            for item in node.iter():
                local = _local(item.tag)
                value = (item.text or "").strip()
                if local in {"Value", "faultcode"} and not code: code = value
                if local in {"Text", "faultstring"} and not reason: reason = value
            error = FusionSoapFaultError(f"{operation} SOAP fault: {reason or 'Unknown fault'}")
            error.soap_fault_code = code
            error.soap_fault_reason = reason
            raise error
    return root

def call_soap_api(connection, service_path, envelope, *, soap_action=None, soap_version="1.2",
                  headers=None, response_type="xml", timeout=None, operation_name="SOAP request"):
    version = str(soap_version).strip()
    if version not in {"1.1", "1.2"}: raise ValueError("soap_version must be '1.1' or '1.2'.")
    content_type = "application/soap+xml; charset=UTF-8" if version == "1.2" else "text/xml; charset=UTF-8"
    request_headers = dict(headers or {})
    if soap_action:
        if version == "1.1": request_headers["SOAPAction"] = str(soap_action)
        else: content_type += f'; action="{soap_action}"'
    response = call_rest_api(connection, "POST", service_path, text_body=envelope,
        headers=request_headers, content_type=content_type,
        accept="application/soap+xml, text/xml", response_type="bytes",
        timeout=timeout, operation_name=operation_name)
    root = _parse_soap(response.data, operation_name)
    kind = str(response_type or "xml").casefold()
    if kind == "xml": data = root
    elif kind == "bytes": data = response.data
    elif kind == "text": data = response.data.decode("utf-8-sig")
    else: raise ValueError("SOAP response_type must be xml, text, or bytes.")
    return FusionTransportResponse(response.operation, response.method, response.url,
        response.status_code, response.headers, data, response.content_type, response.request_id)

def install_fusion_transport_methods(cls):
    cls.call_rest_api = call_rest_api
    cls.call_soap_api = call_soap_api
    return cls
