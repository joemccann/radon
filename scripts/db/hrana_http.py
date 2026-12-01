"""Bounded stdlib Turso access for non-API daemons — libSQL HTTP pipeline.

Delegates wire transport and thread-local keep-alive pooling to
``scripts/db/hrana_transport.py``.
"""

from __future__ import annotations

import http.client
import os
import ssl
import time
import urllib.error
from typing import Any, Optional, Sequence

try:
    from ..utils.outcome_metrics import measure_operation
except ImportError:
    from utils.outcome_metrics import measure_operation

try:
    from .hrana_transport import (
        HranaPool,
        HttpStatusError,
        _retry_safe_read,
        check_statement_ok as _transport_check_ok,
        encode_arg as _encode_arg,
        execute_result as _transport_execute_result,
        rows_as_tuples as _transport_rows_as_tuples,
    )
except ImportError:
    from db.hrana_transport import (
        HranaPool,
        HttpStatusError,
        _retry_safe_read,
        check_statement_ok as _transport_check_ok,
        encode_arg as _encode_arg,
        execute_result as _transport_execute_result,
        rows_as_tuples as _transport_rows_as_tuples,
    )

try:
    from health_service.turso_http import http_url_from_libsql, read_env
except ImportError:
    from scripts.health_service.turso_http import http_url_from_libsql, read_env
try:
    from utils.production_writer_guard import refuse_developer_host_in_cloud_mode
except ImportError:
    from scripts.utils.production_writer_guard import refuse_developer_host_in_cloud_mode

HRANA_TIMEOUT_S = 4.0
_KEEPALIVE_IDLE_S = 5.0
_MAX_RESPONSE_BYTES = 1_048_576  # writes return tiny bodies

_pool = HranaPool(
    idle_s=lambda: _KEEPALIVE_IDLE_S,
    max_response_bytes=lambda: _MAX_RESPONSE_BYTES,
    reuse_for_writes=True,
    monotonic=lambda: time.monotonic(),
)
_local = _pool._local
_close_keepalive = _pool.close
_pooled_open = _pool._pooled_open


def _raw_cell_value(cell: Any) -> Any:
    if not isinstance(cell, dict):
        return cell
    if cell.get("type") == "null":
        return None
    return cell.get("value")


def _post_pipeline(
    http_origin: str, token: str, sql: str, args: Sequence[Any], timeout: float
) -> dict:
    return _pool.post_statements(http_origin, token, [(sql, args)], timeout)


class HranaHttpError(RuntimeError):
    """Raised on ANY hrana failure: missing creds, HTTP/socket error,
    timeout, malformed response, or a statement-level error."""


_TRANSIENT_HTTP = frozenset({502, 503, 504})
_TRANSPORT_CAUSES = (
    TimeoutError,
    ConnectionResetError,
    BrokenPipeError,
    ssl.SSLEOFError,
)


def is_transport_error(exc: BaseException) -> bool:
    """True for a Turso wire blip. Inspects types, never message text."""
    if isinstance(exc, HranaHttpError):
        if exc.__cause__ is None:
            return False
        return is_transport_error(exc.__cause__)
    if isinstance(exc, HttpStatusError):
        return exc.status in _TRANSIENT_HTTP
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code in _TRANSIENT_HTTP
    if isinstance(exc, urllib.error.URLError):
        return True
    if isinstance(exc, http.client.RemoteDisconnected):
        return True
    return isinstance(exc, _TRANSPORT_CAUSES)


def _refuse_pytest_pollution() -> None:
    """Same guard as ``db.client``: a test that forgets to mock this
    transport must never reach production Turso."""
    if (
        os.environ.get("PYTEST_CURRENT_TEST")
        and os.environ.get("RADON_DB_TEST_WRITE_OK") != "1"
    ):
        raise HranaHttpError(
            "refusing a real Turso connection under pytest — mock "
            "db.hrana_http or set RADON_DB_TEST_WRITE_OK=1 for explicit "
            "integration tests"
        )


def _check_statement_ok(body: dict) -> None:
    _transport_check_ok(body, HranaHttpError)


def _execute_result(body: dict) -> dict:
    return _transport_execute_result(body, HranaHttpError)


def _rows_as_tuples(result: dict) -> list[tuple]:
    return _transport_rows_as_tuples(result, cell_value=_raw_cell_value)


@measure_operation("database")
def hrana_execute(
    sql: str, args: Sequence[Any] = (), timeout: float = HRANA_TIMEOUT_S
) -> None:
    """Execute one bounded statement against Turso over HTTP."""
    _refuse_pytest_pollution()
    refuse_developer_host_in_cloud_mode()
    db_url, token = read_env()
    http_origin = http_url_from_libsql(db_url)
    if not http_origin or not token:
        raise HranaHttpError("TURSO_DB_URL / TURSO_AUTH_TOKEN not configured")
    try:
        body = _post_pipeline(http_origin, token, sql, tuple(args), timeout)
        _check_statement_ok(body)
    except HranaHttpError:
        raise
    except Exception as exc:
        raise HranaHttpError(f"{type(exc).__name__}: {exc}") from exc


@measure_operation("database")
def hrana_query(
    sql: str, args: Sequence[Any] = (), timeout: float = HRANA_TIMEOUT_S
) -> list[tuple]:
    """Bounded SELECT (or any row-returning statement) over Hrana HTTP."""
    _refuse_pytest_pollution()
    db_url, token = read_env()
    http_origin = http_url_from_libsql(db_url)
    if not http_origin or not token:
        raise HranaHttpError("TURSO_DB_URL / TURSO_AUTH_TOKEN not configured")
    try:
        body = _post_pipeline(http_origin, token, sql, tuple(args), timeout)
        return _rows_as_tuples(_execute_result(body))
    except HranaHttpError:
        raise
    except Exception as exc:
        raise HranaHttpError(f"{type(exc).__name__}: {exc}") from exc


def write_service_health_http(
    service: str,
    state: str,
    *,
    started_at: Optional[str] = None,
    finished_at: Optional[str] = None,
    error: Optional[dict[str, Any]] = None,
    timeout: float = HRANA_TIMEOUT_S,
) -> None:
    """The canonical ``service_health`` upsert over the bounded transport."""
    try:
        from db.service_health_sql import (
            SERVICE_HEALTH_UPSERT_SQL,
            service_health_upsert_args,
        )
    except ImportError:
        from scripts.db.service_health_sql import (
            SERVICE_HEALTH_UPSERT_SQL,
            service_health_upsert_args,
        )

    hrana_execute(
        SERVICE_HEALTH_UPSERT_SQL,
        service_health_upsert_args(
            service,
            state,
            started_at=started_at,
            finished_at=finished_at,
            error=error,
        ),
        timeout=timeout,
    )
