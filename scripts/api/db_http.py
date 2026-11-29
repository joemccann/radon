"""Bounded Turso access for the FastAPI process — libSQL HTTP pipeline only.

Delegates wire transport and thread-local keep-alive pooling to
``scripts/db/hrana_transport.py`` (pure stdlib, no libsql_experimental).
Enforced by ``scripts/tests/test_no_sync_libsql_in_api.py``.
"""

from __future__ import annotations

import http.client
import json
import time
import urllib.request
from typing import Any, Sequence

try:
    from db.hrana_transport import (
        HranaPool,
        _retry_safe_read,
        encode_arg as _encode_arg,
        execute_result as _transport_execute_result,
        rows_as_tuples as _rows_as_tuples,
    )
except ImportError:
    from scripts.db.hrana_transport import (
        HranaPool,
        _retry_safe_read,
        encode_arg as _encode_arg,
        execute_result as _transport_execute_result,
        rows_as_tuples as _rows_as_tuples,
    )
from health_service.turso_http import http_url_from_libsql, read_env
from utils.outcome_metrics import measure_operation

HRANA_TIMEOUT_S = 4.0
# /health/lite polls every 5s; 30s covers six probes with margin while retiring
# before typical HTTP/1.1 server idle closes (~60s) (PERF-033).
_KEEPALIVE_IDLE_S = 30.0
_MAX_RESPONSE_BYTES = 8_388_608

_pool = HranaPool(
    idle_s=lambda: _KEEPALIVE_IDLE_S,
    max_response_bytes=lambda: _MAX_RESPONSE_BYTES,
    reuse_for_writes=False,
    monotonic=lambda: time.monotonic(),
)
_local = _pool._local
_close_keepalive = _pool.close
_pooled_open = _pool._pooled_open
_open_request = _pool.open_request


def _post_statements(
    http_origin: str,
    token: str,
    statements: Sequence[tuple[str, Sequence[Any]]],
    timeout: float,
) -> dict:
    return _pool.post_statements(
        http_origin, token, statements, timeout, open_request=lambda req, t: _open_request(req, t)
    )


def _post_pipeline(
    http_origin: str, token: str, sql: str, args: Sequence[Any], timeout: float
) -> dict:
    return _post_statements(http_origin, token, [(sql, args)], timeout)


class DbHttpError(RuntimeError):
    """Raised on ANY hrana failure: missing creds, HTTP/socket error,
    timeout, malformed response, or a statement-level error."""


def _execute_result(body: dict, index: int = 0) -> dict:
    return _transport_execute_result(body, DbHttpError, index=index)


def _refuse_developer_host() -> None:
    """REL-330 / R-741. The VPS is Linux and passes. A laptop process must not write."""
    try:
        from utils.production_writer_guard import refuse_developer_host_in_cloud_mode
    except ImportError:
        from scripts.utils.production_writer_guard import (
            refuse_developer_host_in_cloud_mode,
        )
    refuse_developer_host_in_cloud_mode()


@measure_operation("database")
def hrana_execute(
    sql: str, args: Sequence[Any] = (), timeout: float = HRANA_TIMEOUT_S
) -> list[tuple]:
    """Execute one bounded statement against Turso over HTTP."""
    _refuse_developer_host()
    db_url, token = read_env()
    http_origin = http_url_from_libsql(db_url)
    if not http_origin or not token:
        raise DbHttpError("TURSO_DB_URL / TURSO_AUTH_TOKEN not configured")
    try:
        body = _post_pipeline(http_origin, token, sql, tuple(args), timeout)
        return _rows_as_tuples(_execute_result(body))
    except DbHttpError:
        raise
    except Exception as exc:
        raise DbHttpError(f"{type(exc).__name__}: {exc}") from exc


@measure_operation("database")
def hrana_execute_many(
    statements: Sequence[tuple[str, Sequence[Any]]],
    timeout: float = HRANA_TIMEOUT_S,
) -> list[list[tuple] | DbHttpError]:
    """Run independent statements in ONE /v2/pipeline round-trip."""
    if not statements or len(statements) > 100:
        raise ValueError("hrana_execute_many requires 1..100 statements")
    _refuse_developer_host()
    db_url, token = read_env()
    http_origin = http_url_from_libsql(db_url)
    if not http_origin or not token:
        raise DbHttpError("TURSO_DB_URL / TURSO_AUTH_TOKEN not configured")
    try:
        body = _post_statements(
            http_origin, token, [(sql, tuple(args)) for sql, args in statements], timeout
        )
    except Exception as exc:
        raise DbHttpError(f"{type(exc).__name__}: {exc}") from exc
    out: list[list[tuple] | DbHttpError] = []
    for index in range(len(statements)):
        try:
            out.append(_rows_as_tuples(_execute_result(body, index)))
        except DbHttpError as exc:
            out.append(exc)
        except Exception as exc:
            out.append(DbHttpError(f"{type(exc).__name__}: {exc}"))
    return out


@measure_operation("database")
def hrana_transaction(statements: Sequence[tuple[str, Sequence[Any]]], timeout: float = HRANA_TIMEOUT_S) -> None:
    """Commit a bounded batch atomically, rolling back after any failed step."""
    if not statements or len(statements) > 100:
        raise ValueError("transaction requires 1..100 statements")
    _refuse_developer_host()
    db_url, token = read_env()
    origin = http_url_from_libsql(db_url)
    if not origin or not token:
        raise DbHttpError("TURSO_DB_URL / TURSO_AUTH_TOKEN not configured")
    steps = [{"stmt": {"sql": "BEGIN IMMEDIATE", "args": [], "want_rows": False}}]
    for sql, args in [*statements, ("COMMIT", ())]:
        steps.append({"condition": {"type": "ok", "step": len(steps) - 1},
                      "stmt": {"sql": sql, "args": [_encode_arg(a) for a in args], "want_rows": False}})
    commit_index = len(steps) - 1
    steps.append({"condition": {"type": "not", "cond": {"type": "ok", "step": commit_index}},
                  "stmt": {"sql": "ROLLBACK", "args": [], "want_rows": False}})
    payload = json.dumps({"requests": [{"type": "batch", "batch": {"steps": steps}}, {"type": "close"}]}).encode()
    if len(payload) > 2_097_152:
        raise ValueError("transaction payload exceeds 2 MiB")
    req = urllib.request.Request(
        origin.rstrip("/") + "/v2/pipeline",
        data=payload,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + token,
            "Connection": "keep-alive",
        },
    )
    try:
        with _open_request(req, timeout) as response:
            raw = response.read(_MAX_RESPONSE_BYTES + 1)
        if len(raw) > _MAX_RESPONSE_BYTES:
            raise DbHttpError("transaction response exceeds limit")
        body = json.loads(raw)
        first = (body.get("results") or [{}])[0]
        result = (first.get("response") or {}).get("result") or {}
        if first.get("type") != "ok" or (first.get("response") or {}).get("type") != "batch":
            raise DbHttpError("transaction pipeline failed")
        errors = result.get("step_errors", [])
        results = result.get("step_results", [])
        if any(errors[:commit_index + 1]) or len(results) <= commit_index or results[commit_index] is None:
            raise DbHttpError("transaction failed or commit was skipped")
    except DbHttpError:
        raise
    except Exception as exc:
        raise DbHttpError(f"research transaction transport failed: {type(exc).__name__}") from exc
