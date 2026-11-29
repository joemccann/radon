"""Shared pure-stdlib Hrana HTTP transport for FastAPI (api.db_http) and daemons (db.hrana_http).

No libsql_experimental imports here — safe for both the FastAPI event loop
(test_no_sync_libsql_in_api.py) and oneshot daemons.
"""

from __future__ import annotations

import base64
import http.client
import io
import json
import re
import ssl
import threading
import time
import urllib.request
from typing import Any, Sequence
from urllib.parse import urlsplit

try:
    from health_service.turso_http import _cell_value
except ImportError:
    from scripts.health_service.turso_http import _cell_value

_STDLIB_URLOPEN = urllib.request.urlopen


class HttpStatusError(OSError):
    """Non-200 HTTP status from the Hrana pipeline. ``.status`` is the code."""

    def __init__(self, status: int):
        self.status = int(status)
        super().__init__(f"HTTP {self.status}")


class _PooledResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _retry_safe_read(req: urllib.request.Request) -> bool:
    """Only explicit SELECT pipelines may be resent after an unknown outcome."""
    try:
        operations = json.loads(req.data or b"")["requests"]
        if not isinstance(operations, list) or not operations:
            return False
        reads = 0
        for operation in operations:
            if operation.get("type") == "close":
                continue
            if operation.get("type") != "execute":
                return False
            sql = operation["stmt"]["sql"]
            if not isinstance(sql, str):
                return False
            sql = sql.strip().removesuffix(";").strip()
            if not re.match(r"SELECT\b", sql, re.IGNORECASE) or ";" in sql:
                return False
            reads += 1
        return reads > 0
    except (ValueError, KeyError, TypeError, AttributeError):
        return False


def encode_arg(value: Any) -> dict[str, Any]:
    if value is None:
        return {"type": "null"}
    if isinstance(value, bool):
        return {"type": "integer", "value": str(int(value))}
    if isinstance(value, int):
        # hrana carries integers as strings to survive 64-bit values in JSON.
        return {"type": "integer", "value": str(value)}
    if isinstance(value, float):
        return {"type": "float", "value": value}
    if isinstance(value, (bytes, bytearray, memoryview)):
        return {"type": "blob", "base64": base64.b64encode(bytes(value)).decode("ascii")}
    return {"type": "text", "value": str(value)}


def execute_result(body: dict, error_cls: type[Exception], index: int = 0) -> dict:
    results = body.get("results") or []
    if len(results) <= index:
        raise error_cls("empty pipeline response")
    first = results[index]
    if first.get("type") != "ok":
        error = first.get("error") or {}
        raise error_cls(str(error.get("message") or "statement failed"))
    response = first.get("response") or {}
    if response.get("type") != "execute":
        raise error_cls("unexpected pipeline response type")
    return response.get("result") or {}


def check_statement_ok(body: dict, error_cls: type[Exception]) -> None:
    results = body.get("results") or []
    if not results:
        raise error_cls("empty pipeline response")
    first = results[0]
    if first.get("type") != "ok":
        error = first.get("error") or {}
        raise error_cls(str(error.get("message") or "statement failed"))


def rows_as_tuples(result: dict, *, cell_value=_cell_value) -> list[tuple]:
    return [
        tuple(cell_value(cell) for cell in raw_row)
        for raw_row in (result.get("rows") or [])
    ]


class HranaPool:
    """Thread-local HTTP/1.1 keep-alive pool for Hrana /v2/pipeline requests."""

    def __init__(
        self,
        *,
        idle_s,
        max_response_bytes,
        reuse_for_writes: bool = False,
        monotonic=None,
    ) -> None:
        self._idle_s = idle_s if callable(idle_s) else (lambda: idle_s)
        self._max_response_bytes = (
            max_response_bytes if callable(max_response_bytes) else (lambda: max_response_bytes)
        )
        self.reuse_for_writes = reuse_for_writes
        self._monotonic = monotonic or time.monotonic
        self._local = threading.local()

    def close(self) -> None:
        conn = getattr(self._local, "conn", None)
        self._local.conn = None
        self._local.key = None
        self._local.last_success = None
        if conn is None:
            return
        try:
            conn.close()
        except OSError:
            pass

    def _pooled_open(self, req: urllib.request.Request, timeout: float) -> _PooledResponse:
        parts = urlsplit(req.full_url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise OSError("unsupported Turso origin")
        port = parts.port or (443 if parts.scheme == "https" else 80)
        key = (parts.scheme, parts.hostname, port)
        path = parts.path or "/"
        if parts.query:
            path = f"{path}?{parts.query}"
        headers = {k: v for k, v in req.header_items()}
        headers.setdefault("Connection", "keep-alive")
        body = req.data or b""
        method = req.get_method() or "POST"
        safe_read = _retry_safe_read(req)

        def connect() -> http.client.HTTPConnection:
            if parts.scheme == "https":
                conn = http.client.HTTPSConnection(
                    parts.hostname,
                    port,
                    timeout=timeout,
                    context=ssl.create_default_context(),
                )
            else:
                conn = http.client.HTTPConnection(parts.hostname, port, timeout=timeout)
            self._local.conn = conn
            self._local.key = key
            self._local.last_success = None
            return conn

        last_success = getattr(self._local, "last_success", None)
        if getattr(self._local, "conn", None) is not None and (
            (not self.reuse_for_writes and not safe_read)
            or getattr(self._local, "key", None) != key
            or last_success is None
            or self._monotonic() - last_success >= self._idle_s()
        ):
            self.close()
        reused = getattr(self._local, "key", None) == key and getattr(self._local, "conn", None) is not None
        conn = getattr(self._local, "conn", None) if reused else None
        if conn is None:
            conn = connect()
        else:
            conn.timeout = timeout

        try:
            conn.request(method, path, body, headers)
            resp = conn.getresponse()
        except (OSError, http.client.HTTPException):
            self.close()
            if not reused or not safe_read:
                raise
            conn = connect()
            try:
                conn.request(method, path, body, headers)
                resp = conn.getresponse()
            except Exception:
                self.close()
                raise
        except Exception:
            self.close()
            raise

        try:
            max_bytes = self._max_response_bytes()
            raw = resp.read(max_bytes + 1)
            over_cap = len(raw) > max_bytes or not resp.isclosed()
            if over_cap or resp.status != 200:
                self.close()
                if resp.status != 200:
                    raise HttpStatusError(resp.status)
                raise OSError("response exceeds limit")
            self._local.last_success = self._monotonic()
            return _PooledResponse(raw)
        except Exception:
            self.close()
            raise

    def open_request(self, req: urllib.request.Request, timeout: float):
        """POST the pipeline. Honor a patched urlopen so tests stay on the wire fake."""
        current = urllib.request.urlopen
        if current is not _STDLIB_URLOPEN:
            return current(req, timeout=timeout)
        return self._pooled_open(req, timeout)

    def post_statements(
        self,
        http_origin: str,
        token: str,
        statements: Sequence[tuple[str, Sequence[Any]]],
        timeout: float,
        *,
        open_request=None,
    ) -> dict:
        requests: list[dict[str, Any]] = [
            {
                "type": "execute",
                "stmt": {"sql": sql, "args": [encode_arg(a) for a in args]},
            }
            for sql, args in statements
        ]
        requests.append({"type": "close"})
        payload = json.dumps({"requests": requests}).encode("utf-8")
        req = urllib.request.Request(
            http_origin.rstrip("/") + "/v2/pipeline",
            data=payload,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Authorization": "Bearer " + token,
                "Connection": "keep-alive",
            },
        )
        opener = open_request or self.open_request
        with opener(req, timeout) as resp:
            raw = resp.read(self._max_response_bytes())
        return json.loads(raw.decode("utf-8"))
