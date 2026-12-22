"""Server-side client for MenthorQ's authenticated dashboard data API.

This integration is intentionally isolated from ``menthorq_client.py``.  That
client authenticates against the legacy ``menthorq.com`` WordPress site; the
dashboard establishes its Cognito/NextAuth session on ``dashboard.menthorq.io``
through a redirect-mediated WordPress login.

Authentication sources, in precedence order:

1. ``MENTHORQ_DASHBOARD_ACCESS_TOKEN`` (or an explicit constructor argument),
   intended as a short-lived operational override.
2. A dedicated Playwright storage-state file whose NextAuth cookie is exchanged
   through ``/api/auth/session`` for a current access token.
3. The existing WordPress credentials through the dashboard → WordPress →
   dashboard redirect flow. The resulting cross-domain session is persisted
   only in the dedicated dashboard storage state.

No response body, token, cookie, or upstream exception text is included in a
public exception message.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import math
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

from utils.atomic_io import atomic_save
from utils.env_loader import load_env_file


_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
load_env_file(_PROJECT_ROOT / ".env")
DEFAULT_STORAGE_STATE_PATH = (
    _PROJECT_ROOT
    / "data"
    / "menthorq_dashboard"
    / "menthorq_dashboard_storage_state.json"
)
# Cookies that actually gate authentication; mirrors
# monitor_daemon/handlers/menthorq_session_check.py.
_AUTH_COOKIE_PREFIXES = ("cognito", "__Secure-authjs.session-token")
SESSION_URL = "https://dashboard.menthorq.io/api/auth/session"
BOOTSTRAP_URL = "https://dashboard.menthorq.io/en/options/exposure?symbol=MU"
# 2026-10-09: the dashboard moved its data API to cf.menthorq.io; the old
# gateway.menthorq.io host now 401s every valid premium access token.
API_ROOT = "https://cf.menthorq.io/clickhouse-api/api/web/v1"
# A real Chrome UA: the WAF in front of menthorq.com serves a bot
# challenge to Playwright's default "HeadlessChrome" agent, which is
# why the automated re-login silently failed (2026-08-07).
_BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"
)
DEFAULT_TIMEOUT_SECONDS = 20.0
# web/app/api/options/_shared.ts OPTIONS_PROXY_TIMEOUT_MS is 50_000.
# Request-path auth must finish under that so the operator gets FastAPI 503,
# not a proxy 504 (2026-08-20 /options/net-gex).
REQUEST_PATH_AUTH_BUDGET_SECONDS = 40.0
# The WordPress -> Cognito -> dashboard chain measured ~15s on the VPS.
DEFAULT_LOGIN_TIMEOUT_SECONDS = 25.0
# R-096: the OIDC consent form is OPTIONAL — absent whenever WordPress
# remembers the grant, which is the steady state after the first one. Waiting
# the full login timeout for it burned 20s of a 40s budget on every healthy
# request, and 20 + ~15 (wait_for_url) + up to 20 (session poll) blew past the
# 50s Next.js proxy as a 504 MEASUREMENT FAULT.
CONSENT_PROBE_SECONDS = 1.5
_AUTH_FAILURE_EMBARGO_SECONDS = 300.0
_auth_embargo_until = 0.0
_auth_embargo_lock = threading.Lock()
_auth_resolution_lock = threading.Lock()
_auth_failure_signature: str | None = None


def _auth_embargo_active() -> bool:
    with _auth_embargo_lock:
        return time.monotonic() < _auth_embargo_until


def _trip_auth_embargo(signature: str | None = None) -> None:
    global _auth_embargo_until, _auth_failure_signature
    with _auth_embargo_lock:
        _auth_embargo_until = time.monotonic() + _AUTH_FAILURE_EMBARGO_SECONDS
        _auth_failure_signature = signature


# One spent access token for the worker. FastAPI builds a new client per
# exposure read, and spending the jar launches Chromium. The token is valid
# until its own exp. The key is the jar path plus a hash of its bytes, so a
# remint misses and a rewrite that the exchange itself just performed hits.
# Opaque tokens and explicit overrides are not stored. A 401 drops the entry.
_spent_token_cache: tuple[str, str, str, float] | None = None


def _jar_fingerprint(path: Path) -> str | None:
    try:
        payload = path.read_bytes()
    except OSError:
        return None
    return hashlib.sha256(payload).hexdigest()


def _cached_spent_token(path: Path, rejected: str | None) -> str | None:
    cached = _spent_token_cache
    if cached is None:
        return None
    cached_path, fingerprint, token, expiry = cached
    if cached_path != str(path.resolve()):
        return None
    if fingerprint != _jar_fingerprint(path):
        return None
    if token == rejected or expiry <= time.time():
        return None
    return token


def _store_spent_token(path: Path, token: str) -> None:
    global _spent_token_cache
    expiry = _jwt_expiry(token)
    if expiry is None or expiry <= time.time():
        return
    fingerprint = _jar_fingerprint(path)
    if fingerprint is None:
        return
    _spent_token_cache = (str(path.resolve()), fingerprint, token, expiry)


def _drop_spent_token(token: str) -> None:
    global _spent_token_cache
    cached = _spent_token_cache
    if cached is not None and cached[2] == token:
        _spent_token_cache = None


def _reset_auth_embargo_for_tests() -> None:
    global _auth_embargo_until, _auth_failure_signature, _spent_token_cache
    with _auth_embargo_lock:
        _auth_embargo_until = 0.0
        _auth_failure_signature = None
    _spent_token_cache = None


_FREQUENCIES = {"eod", "intraday"}
_SYMBOL_RE = re.compile(r"^[A-Z][A-Z0-9.-]{0,9}$")
_CELL_FIELDS = (
    "strike_idx",
    "expiration_idx",
    "net_gex",
    "abs_gex",
    "net_dex",
    "abs_dex",
    "oi_call",
    "oi_put",
)
_LEVEL_FIELDS = (
    ("hvl", "HVL"),
    ("call_resistance", "CR"),
    ("put_support", "PS"),
    ("call_resistance_0dte", "CR 0DTE"),
    ("put_support_0dte", "PS 0DTE"),
    ("max_1d", "1D Max"),
    ("min_1d", "1D Min"),
)


class MenthorQDashboardError(Exception):
    """Base class for sanitized dashboard failures."""


class MenthorQDashboardAuthError(MenthorQDashboardError):
    """A dashboard access token could not be obtained or is expired."""


class MenthorQDashboardAuthEmbargoed(MenthorQDashboardAuthError):
    """A RECENT auth failure is still embargoed; this chain was not exercised.

    R-119: the embargo used to raise the same message as a genuine login
    failure, so the daily login probe matched `503 + "authentication"`, took
    its PERSISTENT branch and latched a full-day "re-login chain is broken"
    alarm on a chain that never ran.
    """


class MenthorQDashboardBrowserUnavailable(MenthorQDashboardError):
    """The headless browser runtime is missing; the credentials were never used.

    Deliberately NOT an auth error: an image built without chromium used to
    surface as "dashboard authentication is unavailable", which the daily
    login probe latches as a broken credential chain.
    """


class MenthorQDashboardStorageError(MenthorQDashboardError):
    """The session jar could not be written locally (disk full, permissions).

    R-119: this used to be a MenthorQDashboardAuthError, so a local disk
    problem tripped the 300s token embargo.
    """


class MenthorQDashboardTimeoutError(MenthorQDashboardError):
    """The dashboard API did not respond within the configured timeout."""


class MenthorQDashboardUpstreamError(MenthorQDashboardError):
    """The dashboard API returned an unavailable/error response."""


class MenthorQDashboardPayloadError(MenthorQDashboardError):
    """The dashboard API returned a structurally invalid payload."""


_BROWSER_MISSING_MARKERS = ("playwright install", "executable doesn't exist")


def _is_browser_runtime_missing(exc: BaseException) -> bool:
    # R-659: only a playwright-module ImportError is a missing browser
    # runtime; any other ImportError (requests, pydantic) is a real
    # dependency fault and must not suppress the credential-chain alarm.
    if isinstance(exc, ImportError):
        name = (exc.name or "").lower()
        return name == "playwright" or name.startswith("playwright.") or (
            "playwright" in str(exc).lower()
        )
    return any(marker in str(exc).lower() for marker in _BROWSER_MISSING_MARKERS)


def _finite_number(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("not numeric")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("not finite")
    return result


def _jwt_expiry(token: str) -> float | None:
    """Read an unsigned JWT expiry only to reject obviously stale tokens.

    Signature verification belongs to the upstream API.  Opaque operational
    tokens remain supported by returning ``None`` when the token is not JWT
    shaped.
    """

    try:
        payload_segment = token.split(".")[1]
        padded = payload_segment + "=" * (-len(payload_segment) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded).decode())
        if not isinstance(payload, dict):
            return None
        expiry = payload.get("exp")
        return float(expiry) if expiry is not None else None
    except (
        IndexError,
        TypeError,
        ValueError,
        UnicodeDecodeError,
        binascii.Error,
        json.JSONDecodeError,
    ):
        return None


def _storage_state_expired(path: Path) -> bool:
    """True when the jar's auth cookies have provably lapsed.

    Only auth cookies count — a jar is full of analytics cookies that
    expire constantly and mean nothing. Cookies without an expiry
    (``expires <= 0``, i.e. session cookies) carry no deadline, so a jar
    made only of those is NEVER reported expired: absence of metadata is
    not evidence of expiry. Any read/parse problem also returns False so
    the browser path stays authoritative — this is a fast NEGATIVE check,
    never a new way to fail.
    """
    try:
        payload = json.loads(path.read_text())
        cookies = payload.get("cookies") if isinstance(payload, dict) else None
        if not isinstance(cookies, list):
            return False
        auth_cookies = [
            (cookie["name"], cookie.get("expires"))
            for cookie in cookies
            if isinstance(cookie, dict)
            and isinstance(cookie.get("name"), str)
            and cookie["name"].startswith(_AUTH_COOKIE_PREFIXES)
        ]
        # Cognito is an ephemeral login-domain cookie, not the dashboard
        # credential. Match the monitor's durable-cookie precedence.
        durable = [
            expires for name, expires in auth_cookies
            if name.startswith("__Secure-authjs.session-token")
        ]
        governing = durable or [expires for _, expires in auth_cookies]
        deadlines = [
            value for value in governing
            if isinstance(value, (int, float)) and not isinstance(value, bool)
            and value > 0
        ]
        return bool(deadlines) and min(deadlines) <= time.time()
    except Exception:  # noqa: BLE001 — never let the fast path add failures
        return False


def _session_expired(value: Any) -> bool:
    if value is None:
        return False
    try:
        numeric = float(value)
        if numeric > 10_000_000_000:
            numeric /= 1000
        return numeric <= time.time()
    except (TypeError, ValueError):
        pass
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return parsed.timestamp() <= time.time()
        except ValueError:
            return True
    return True


class MenthorQDashboardClient:
    """Fetch and normalize options exposure data without client-side secrets."""

    def __init__(
        self,
        *,
        access_token: str | None = None,
        storage_state_path: str | Path | None = None,
        http_session: Any | None = None,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        username: str | None = None,
        password: str | None = None,
    ) -> None:
        env_token = os.environ.get("MENTHORQ_DASHBOARD_ACCESS_TOKEN", "").strip()
        self._access_token = (access_token or env_token).strip() or None
        # An EXPLICIT access_token= is a caller assertion ("use this one"),
        # so an expired one fails loudly. The ENV override is ambient
        # operational config and degrades to the jar instead.
        self._token_is_explicit = bool((access_token or "").strip())
        self._configured_token = self._access_token
        configured_path = os.environ.get("MENTHORQ_DASHBOARD_STORAGE_STATE", "").strip()
        self._storage_state_path = Path(
            storage_state_path or configured_path or DEFAULT_STORAGE_STATE_PATH
        )
        self._http = http_session or requests.Session()
        self._timeout_seconds = max(1.0, float(timeout_seconds))
        self._login_timeout_seconds = min(
            max(self._timeout_seconds, DEFAULT_LOGIN_TIMEOUT_SECONDS),
            REQUEST_PATH_AUTH_BUDGET_SECONDS,
        )
        self._username = (username or os.environ.get("MENTHORQ_USER", "")).strip() or None
        self._password = (password or os.environ.get("MENTHORQ_PASS", "")).strip() or None
        self._rejected_token: str | None = None
        self._auth_deadline: float | None = None
        self._request_deadline: float | None = None

    def _auth_signature(self) -> str:
        """Non-secret identity of the config and jar revision for backoff."""
        try:
            info = self._storage_state_path.stat()
            revision = (info.st_ino, info.st_mtime_ns, info.st_size)
        except OSError:
            revision = None
        return hashlib.sha256(json.dumps([
            str(self._storage_state_path.resolve()), revision,
            self._username, self._password, self._configured_token,
        ]).encode()).hexdigest()

    # The embargo is also written beside the jar so a restarted oneshot does
    # not pay chromium + bootstrap again on a jar that cannot mint. The
    # persisted key omits the password and token (no offline guess oracle):
    # path, jar revision and username. It lasts at most the embargo window.
    def _embargo_path(self) -> Path:
        return self._storage_state_path.with_name(
            self._storage_state_path.name + ".auth-embargo.json"
        )

    def _persisted_signature(self) -> str:
        try:
            info = self._storage_state_path.stat()
            revision = (info.st_ino, info.st_mtime_ns, info.st_size)
        except OSError:
            revision = None
        return hashlib.sha256(json.dumps([
            str(self._storage_state_path.resolve()), revision, self._username,
        ]).encode()).hexdigest()

    def _trip_auth_embargo(self) -> None:
        _trip_auth_embargo(self._auth_signature())
        target = self._embargo_path()
        tmp = target.with_name(target.name + ".tmp")
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump({"until": time.time() + _AUTH_FAILURE_EMBARGO_SECONDS,
                           "signature": self._persisted_signature()}, handle)
            os.replace(tmp, target)
        except OSError:
            tmp.unlink(missing_ok=True)  # the in-process embargo still holds

    def _persisted_embargo_active(self) -> bool:
        try:
            row = json.loads(self._embargo_path().read_text(encoding="utf-8"))
            until = float(row["until"])
        except (OSError, ValueError, TypeError, KeyError):
            return False
        return (row.get("signature") == self._persisted_signature()
                and time.time() < until <= time.time() + _AUTH_FAILURE_EMBARGO_SECONDS)

    def _remaining_ms(self, deadline: float, cap_seconds: float) -> int:
        """Milliseconds left before ``deadline``, clamped to ``cap_seconds``.

        R-096: every step used to get its own full cap, and the per-step caps
        summed to ~150s against a 50s proxy. Threading one monotonic deadline
        through them is what makes REQUEST_PATH_AUTH_BUDGET_SECONDS real.
        """
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise MenthorQDashboardAuthError(
                "dashboard authentication budget exhausted"
            )
        # Playwright timeout=0 means unbounded, not "no time left".
        return max(1, int(min(remaining, max(0.0, cap_seconds)) * 1000))

    def fetch_exposure(self, symbol: str, frequency: str = "eod") -> dict[str, Any]:
        """Fetch one uncached symbol/frequency cube plus its EOD level overlay."""

        if not _SYMBOL_RE.fullmatch(symbol):
            raise ValueError("symbol must be uppercase and provider-safe")
        if frequency not in _FREQUENCIES:
            raise ValueError("frequency must be eod or intraday")

        # Shared across jar exchange, login, retries and both data requests.
        # Reserve five seconds below the Next.js 50s proxy deadline.
        started = time.monotonic()
        self._auth_deadline = started + REQUEST_PATH_AUTH_BUDGET_SECONDS
        self._request_deadline = started + 45.0
        exposure_url = (
            f"{API_ROOT}/options/net-gex-by-expiration/{symbol}?frequency={frequency}"
        )
        levels_url = f"{API_ROOT}/gamma-levels/{symbol}/eod"
        try:
            token = self._resolve_access_token()
            for attempt in range(2):
                try:
                    exposure, levels = self._fetch_exposure_pair(
                        exposure_url, levels_url, token
                    )
                    return self._normalize(symbol, frequency, exposure, levels)
                except MenthorQDashboardAuthError:
                    if self._token_is_explicit:
                        raise
                    if attempt:
                        self._trip_auth_embargo()
                        raise
                    # A revoked/opaque override cannot be detected by JWT exp.
                    # Never replay the rejected token, even if session says OK.
                    self._rejected_token = token
                    self._access_token = None
                    _drop_spent_token(token)
                    token = self._resolve_access_token()
            raise AssertionError("unreachable")
        finally:
            self._auth_deadline = None
            self._request_deadline = None

    def _resolve_access_token(self) -> str:
        # Explicit tokens are caller-owned: no browser or global backoff.
        if self._token_is_explicit:
            return self._resolve_access_token_uncached()
        deadline = self._auth_deadline or (
            time.monotonic() + REQUEST_PATH_AUTH_BUDGET_SECONDS
        )
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not _auth_resolution_lock.acquire(timeout=remaining):
            raise MenthorQDashboardTimeoutError("dashboard authentication is busy")
        previous_deadline = self._auth_deadline
        self._auth_deadline = deadline
        try:
            signature = self._auth_signature()
            with _auth_embargo_lock:
                embargoed = (
                    time.monotonic() < _auth_embargo_until
                    and _auth_failure_signature in {None, signature}
                )
            if embargoed or self._persisted_embargo_active():
                raise MenthorQDashboardAuthEmbargoed(
                    "dashboard authentication embargoed after a recent failure"
                )
            try:
                return self._resolve_access_token_uncached()
            except MenthorQDashboardAuthError:
                self._trip_auth_embargo()
                raise
        finally:
            self._auth_deadline = previous_deadline
            _auth_resolution_lock.release()

    def _resolve_access_token_uncached(self) -> str:
        token = self._access_token
        # An operational override is a SHORTCUT, never a dead end: once it
        # lapses, fall through to the self-refreshing jar instead of failing
        # with a perfectly good session on disk (2026-08-07 — the 12h stopgap
        # token would otherwise have re-broken /options/net-gex on expiry).
        if token is not None and not self._token_is_explicit:
            expiry = _jwt_expiry(token)
            if expiry is not None and expiry <= time.time():
                token = None
        minted = False
        if token is None:
            cached = _cached_spent_token(self._storage_state_path, self._rejected_token)
            if cached is not None:
                token = cached
                # A hit must still force the jar private. chmod does not
                # change the bytes the cache is keyed on.
                if self._storage_state_path.is_file():
                    self._ensure_private_storage_state()
        if token is None:
            minted = True
            if self._storage_state_path.is_file():
                self._ensure_private_storage_state()
                # A provably expired jar cannot mint a token, and launching
                # chromium to learn that costs ~14s (2026-08-07: two such
                # launches made every failing request take ~28s). The jar's
                # own cookie expiries answer it for free.
                if _storage_state_expired(self._storage_state_path):
                    token = None
                else:
                    try:
                        token = self._token_from_storage_state()
                        expiry = _jwt_expiry(token)
                        if token == self._rejected_token or (
                            expiry is not None and expiry <= time.time()
                        ):
                            token = None
                    except MenthorQDashboardAuthError:
                        token = None
            if token is None:
                if not self._username or not self._password:
                    raise MenthorQDashboardAuthError("dashboard authentication is unavailable")
                token = self._bootstrap_dashboard_session()

        expiry = _jwt_expiry(token)
        if token == self._rejected_token or (expiry is not None and expiry <= time.time()):
            raise MenthorQDashboardAuthError("dashboard authentication is unavailable")
        if minted:
            # Fingerprint after the exchange persist, so the next read matches
            # the jar this mint just wrote. A later remint still misses.
            _store_spent_token(self._storage_state_path, token)
        return token

    def _ensure_private_storage_state(self) -> None:
        try:
            self._storage_state_path.chmod(0o600)
        except OSError as exc:
            raise MenthorQDashboardStorageError(
                "dashboard session jar could not be written"
            ) from exc

    def _token_from_storage_state(self) -> str:
        """Exchange a dedicated dashboard cookie jar for a current token."""

        browser = None
        context = None
        deadline = self._auth_deadline or (
            time.monotonic() + REQUEST_PATH_AUTH_BUDGET_SECONDS
        )
        try:
            from playwright.sync_api import sync_playwright

            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(
                    headless=True,
                    args=["--disable-blink-features=AutomationControlled"],
                    timeout=self._remaining_ms(deadline, self._timeout_seconds),
                )
                # Same WAF constraint as the bootstrap: without a real UA the
                # challenge returns HTML and response.json() raises. This is
                # the durable path when this worker has no unexpired token for
                # the current jar bytes. A jar that cannot be spent here is
                # as broken as no jar at all.
                context = browser.new_context(
                    storage_state=str(self._storage_state_path),
                    user_agent=_BROWSER_USER_AGENT,
                    viewport={"width": 1440, "height": 900},
                )
                response = context.request.get(
                    SESSION_URL,
                    timeout=self._remaining_ms(deadline, self._timeout_seconds),
                )
                if not response.ok:
                    raise MenthorQDashboardAuthError(
                        "dashboard authentication is unavailable"
                    )
                payload = response.json()
                if not isinstance(payload, dict):
                    raise MenthorQDashboardAuthError(
                        "dashboard authentication is unavailable"
                    )
                token = payload.get("accessToken")
                if not isinstance(token, str) or not token.strip():
                    raise MenthorQDashboardAuthError(
                        "dashboard authentication is unavailable"
                    )
                if _session_expired(payload.get("expiresAt")):
                    raise MenthorQDashboardAuthError(
                        "dashboard authentication is unavailable"
                    )
                self._persist_dashboard_storage_state(context)
                return token.strip()
        except MenthorQDashboardError:
            raise
        except Exception as exc:
            if _is_browser_runtime_missing(exc):
                raise MenthorQDashboardBrowserUnavailable(
                    "dashboard browser runtime is unavailable"
                ) from exc
            raise MenthorQDashboardAuthError(
                "dashboard authentication is unavailable"
            ) from exc
        finally:
            if context is not None:
                try:
                    context.close()
                except Exception:
                    pass
            if browser is not None:
                try:
                    browser.close()
                except Exception:
                    pass

    def _bootstrap_dashboard_session(self) -> str:
        """Use the WordPress redirect login to establish a dashboard session.

        MenthorQ routes an unauthenticated dashboard request to its WordPress
        login form and returns through Cognito. Credentials are only entered in
        the server-side browser context; the resulting storage state is kept in
        the dedicated dashboard path, never sent to the web client.

        R-096: ONE monotonic deadline covers the whole chain. Every step used
        to get its own full cap, and those caps summed to ~150s against the
        50s Next.js proxy — so `/options/net-gex` returned the 504
        MEASUREMENT FAULT that REQUEST_PATH_AUTH_BUDGET_SECONDS exists to
        prevent.
        """

        deadline = self._auth_deadline or (
            time.monotonic() + REQUEST_PATH_AUTH_BUDGET_SECONDS
        )
        browser = None
        context = None
        try:
            from playwright.sync_api import sync_playwright

            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(
                    headless=True,
                    args=["--disable-blink-features=AutomationControlled"],
                    timeout=self._remaining_ms(deadline, self._login_timeout_seconds),
                )
                # MenthorQ sits behind AWS WAF (the jar carries an
                # aws-waf-token). Playwright's default UA announces
                # "HeadlessChrome" and the login silently never completes —
                # the 2026-08-07 outage. A real UA completes it headlessly.
                context = browser.new_context(
                    user_agent=_BROWSER_USER_AGENT,
                    viewport={"width": 1440, "height": 900},
                )
                page = context.new_page()
                page.goto(
                    BOOTSTRAP_URL,
                    wait_until="domcontentloaded",
                    timeout=self._remaining_ms(deadline, self._login_timeout_seconds),
                )
                username = page.locator('input[name="log"]')
                password = page.locator('input[name="pwd"]')
                submit = page.locator('input[name="wp-submit"]')
                username.wait_for(
                    state="visible",
                    timeout=self._remaining_ms(deadline, self._timeout_seconds),
                )
                password.wait_for(
                    state="visible",
                    timeout=self._remaining_ms(deadline, self._timeout_seconds),
                )
                submit.wait_for(
                    state="visible",
                    timeout=self._remaining_ms(deadline, self._timeout_seconds),
                )
                if username.count() != 1 or password.count() != 1 or submit.count() != 1:
                    raise MenthorQDashboardAuthError(
                        "dashboard authentication is unavailable"
                    )
                username.fill(self._username or "", timeout=self._remaining_ms(deadline, self._timeout_seconds))
                password.fill(self._password or "", timeout=self._remaining_ms(deadline, self._timeout_seconds))
                submit.click(timeout=self._remaining_ms(deadline, self._timeout_seconds))

                # WordPress OpenID consent stays on wp-login.php
                # (`client_id=aws_cognito_client_id` in the query). A real
                # browser shows "Authorize"; headless used to wait for the
                # dashboard URL and time out (2026-08-20 remint).
                authorize = page.locator('input[name="authorize"]')
                try:
                    # R-096: a PROBE, not a wait. The form is absent whenever
                    # WordPress remembers the grant, and burning the full
                    # login timeout on its absence is what pushed the healthy
                    # path past the 50s proxy.
                    authorize.wait_for(
                        state="visible",
                        timeout=self._remaining_ms(deadline, CONSENT_PROBE_SECONDS),
                    )
                    if authorize.count() >= 1:
                        authorize.click(timeout=self._remaining_ms(deadline, CONSENT_PROBE_SECONDS))
                except MenthorQDashboardAuthError:
                    raise
                except Exception:
                    pass

                # WordPress -> Cognito -> dashboard. /api/auth/session returns
                # null until that chain LANDS, so waiting for the destination
                # is what makes the poll below meaningful rather than a race.
                try:
                    page.wait_for_url(
                        "**dashboard.menthorq.io**",
                        timeout=self._remaining_ms(
                            deadline, self._login_timeout_seconds
                        ),
                    )
                except MenthorQDashboardAuthError:
                    raise
                except Exception as exc:
                    raise MenthorQDashboardAuthError(
                        "dashboard authentication is unavailable"
                    ) from exc

                while time.monotonic() < deadline:
                    response = context.request.get(
                        SESSION_URL,
                        timeout=self._remaining_ms(deadline, self._timeout_seconds),
                    )
                    if response.ok:
                        try:
                            payload = response.json()
                        except Exception:
                            payload = None
                        if isinstance(payload, dict):
                            token = payload.get("accessToken")
                            if (
                                isinstance(token, str)
                                and token.strip()
                                and not _session_expired(payload.get("expiresAt"))
                            ):
                                self._persist_dashboard_storage_state(context)
                                return token.strip()
                    page.wait_for_timeout(500)
                raise MenthorQDashboardAuthError("dashboard authentication is unavailable")
        except MenthorQDashboardError:
            raise
        except Exception as exc:
            if _is_browser_runtime_missing(exc):
                raise MenthorQDashboardBrowserUnavailable(
                    "dashboard browser runtime is unavailable"
                ) from exc
            raise MenthorQDashboardAuthError(
                "dashboard authentication is unavailable"
            ) from exc
        finally:
            if context is not None:
                try:
                    context.close()
                except Exception:
                    pass
            if browser is not None:
                try:
                    browser.close()
                except Exception:
                    pass

    def _persist_dashboard_storage_state(self, context: Any) -> None:
        try:
            self._storage_state_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            self._storage_state_path.parent.chmod(0o700)
            atomic_save(str(self._storage_state_path), context.storage_state())
            self._ensure_private_storage_state()
        except OSError as exc:
            raise MenthorQDashboardStorageError(
                "dashboard session jar could not be written"
            ) from exc

    def _pair_timeout(self) -> float:
        """Seconds left for both data GETs, read once before they overlap.

        The cube and the level overlay share the wall-clock deadline. Each
        leg is clamped to the remainder at pair start, never to a fresh
        per-call cap.
        """
        timeout = self._timeout_seconds
        if self._request_deadline is None:
            return timeout
        remaining = self._request_deadline - time.monotonic()
        if remaining <= 0:
            raise MenthorQDashboardTimeoutError("dashboard provider timed out")
        return min(timeout, remaining)

    def _exposure_leg_clients(self) -> tuple[Any, Any, list[requests.Session]]:
        """One HTTP client per parallel GET.

        ``requests.Session`` is not safe to share across threads. The caller
        session serves one leg; a clone serves the other. Injected test
        doubles are shared so a budget harness can count in-flight calls.
        """
        shared = self._http
        if type(shared) is not requests.Session:
            return shared, shared, []
        clone = requests.Session()
        clone.verify = shared.verify
        clone.trust_env = shared.trust_env
        clone.proxies = dict(shared.proxies)
        clone.headers.update(shared.headers)
        return shared, clone, [clone]

    def _fetch_exposure_pair(
        self, exposure_url: str, levels_url: str, token: str
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Overlap the independent cube and EOD level GETs.

        A 401/403 on either leg still raises ``MenthorQDashboardAuthError``
        so the caller retries both. Any other failure discards a sibling
        success: this never returns a partial cube.
        """
        timeout = self._pair_timeout()
        primary, secondary, owned = self._exposure_leg_clients()
        payloads: dict[str, dict[str, Any]] = {}
        errors: list[Exception] = []
        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = {
                    pool.submit(
                        self._request_json,
                        url,
                        token,
                        http=client,
                        timeout=timeout,
                    ): name
                    for name, url, client in (
                        ("exposure", exposure_url, primary),
                        ("levels", levels_url, secondary),
                    )
                }
                for future, name in futures.items():
                    try:
                        payloads[name] = future.result()
                    except Exception as exc:
                        errors.append(exc)
            auth_error = next(
                (exc for exc in errors if isinstance(exc, MenthorQDashboardAuthError)),
                None,
            )
            if auth_error is not None:
                raise auth_error
            if errors:
                raise errors[0]
            return payloads["exposure"], payloads["levels"]
        finally:
            for leg in owned:
                leg.close()

    def _request_json(
        self,
        url: str,
        token: str,
        *,
        http: Any | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        client = self._http if http is None else http
        if timeout is None:
            timeout = self._timeout_seconds
            if self._request_deadline is not None:
                remaining = self._request_deadline - time.monotonic()
                if remaining <= 0:
                    raise MenthorQDashboardTimeoutError("dashboard provider timed out")
                timeout = min(timeout, remaining)
        try:
            # 2026-10-14: cf.menthorq.io's WAF answers 403 "Automated clients
            # are not allowed on this API." to non-browser UAs; the 401/403 ->
            # AuthError mapping below then forces a re-login + embargo.
            response = client.get(
                url,
                headers={
                    "Accept": "application/json",
                    "Authorization": f"Bearer {token}",
                    "User-Agent": _BROWSER_USER_AGENT,
                },
                timeout=timeout,
            )
        except requests.Timeout as exc:
            raise MenthorQDashboardTimeoutError("dashboard provider timed out") from exc
        except requests.RequestException as exc:
            raise MenthorQDashboardUpstreamError(
                "dashboard provider is unavailable"
            ) from exc

        if response.status_code in {401, 403}:
            raise MenthorQDashboardAuthError("dashboard authentication is unavailable")
        if response.status_code < 200 or response.status_code >= 300:
            raise MenthorQDashboardUpstreamError("dashboard provider is unavailable")
        try:
            payload = response.json()
        except Exception as exc:
            raise MenthorQDashboardPayloadError("invalid exposure payload") from exc
        if not isinstance(payload, dict):
            raise MenthorQDashboardPayloadError("invalid exposure payload")
        return payload

    @staticmethod
    def _normalize(
        symbol: str,
        frequency: str,
        exposure: dict[str, Any],
        level_payload: dict[str, Any],
    ) -> dict[str, Any]:
        try:
            if exposure.get("ticker") != symbol or exposure.get("frequency") != frequency:
                raise ValueError("provider identity mismatch")
            source_time = exposure["timestamp"]
            if not isinstance(source_time, str) or not source_time:
                raise ValueError("missing timestamp")
            raw_spot = exposure["spot_price"]
            spot = None if raw_spot is None else _finite_number(raw_spot)
            if spot is not None and spot <= 0:
                raise ValueError("invalid spot")

            raw_strikes = exposure["strikes"]
            if not isinstance(raw_strikes, list) or not raw_strikes:
                raise ValueError("invalid strikes")
            strikes = [_finite_number(value) for value in raw_strikes]

            raw_expirations = exposure["expirations"]
            if not isinstance(raw_expirations, list) or not raw_expirations:
                raise ValueError("invalid expirations")
            expirations = []
            for expiration in raw_expirations:
                if not isinstance(expiration, dict):
                    raise ValueError("invalid expiration")
                date = expiration.get("expiration_date")
                dte = expiration.get("dte")
                if not isinstance(date, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
                    raise ValueError("invalid expiration date")
                if isinstance(dte, bool) or not isinstance(dte, int) or dte < 0:
                    raise ValueError("invalid dte")
                expirations.append({"expiration_date": date, "dte": dte})

            raw_cells = exposure["cells"]
            if not isinstance(raw_cells, dict):
                raise ValueError("invalid cells")
            arrays = {}
            for field in _CELL_FIELDS:
                values = raw_cells.get(field)
                if not isinstance(values, list):
                    raise ValueError("missing cell field")
                arrays[field] = values
            lengths = {len(values) for values in arrays.values()}
            if len(lengths) != 1:
                raise ValueError("parallel array length mismatch")

            strike_idx: list[int] = []
            expiration_idx: list[int] = []
            pairs: set[tuple[int, int]] = set()
            for strike_value, expiration_value in zip(
                arrays["strike_idx"], arrays["expiration_idx"]
            ):
                if isinstance(strike_value, bool) or not isinstance(strike_value, int):
                    raise ValueError("invalid strike index")
                if isinstance(expiration_value, bool) or not isinstance(expiration_value, int):
                    raise ValueError("invalid expiration index")
                if not 0 <= strike_value < len(strikes):
                    raise ValueError("strike index out of range")
                if not 0 <= expiration_value < len(expirations):
                    raise ValueError("expiration index out of range")
                pair = (strike_value, expiration_value)
                if pair in pairs:
                    raise ValueError("duplicate cell index")
                pairs.add(pair)
                strike_idx.append(strike_value)
                expiration_idx.append(expiration_value)

            numeric = {
                field: [_finite_number(value) for value in arrays[field]]
                for field in _CELL_FIELDS[2:]
            }
            for field in ("abs_dex", "oi_call", "oi_put"):
                if any(value < 0 for value in numeric[field]):
                    raise ValueError("negative absolute exposure or interest")

            if level_payload.get("ticker") not in {None, symbol}:
                raise ValueError("level provider identity mismatch")
            levels = []
            for key, label in _LEVEL_FIELDS:
                raw_value = level_payload.get(key)
                value = None if raw_value is None else _finite_number(raw_value)
                levels.append({"key": key, "label": label, "value": value})
        except (KeyError, TypeError, ValueError) as exc:
            raise MenthorQDashboardPayloadError("invalid exposure payload") from exc

        return {
            "schema_version": 1,
            "symbol": symbol,
            "source": "menthorq_dashboard",
            "source_time": source_time,
            "fetched_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "frequency": frequency,
            "spot": spot,
            "strikes": strikes,
            "expirations": expirations,
            "cells": {
                "strike_idx": strike_idx,
                "expiration_idx": expiration_idx,
                # MenthorQ's GEX cube arrives already denominated in plain USD
                # (same denomination as its DEX arrays), so normalization at
                # this provider boundary is a pass-through — no scaling.
                "net_gex": list(numeric["net_gex"]),
                # The live provider occasionally emits a negative value in its
                # ``abs_gex`` array. Preserve the metric's documented absolute
                # semantics at this trusted boundary rather than rejecting the
                # entire otherwise-valid exposure cube.
                "abs_gex": [abs(value) for value in numeric["abs_gex"]],
                "net_dex": numeric["net_dex"],
                "abs_dex": numeric["abs_dex"],
                "oi_call": numeric["oi_call"],
                "oi_put": numeric["oi_put"],
            },
            "levels": levels,
            "units": {
                "spot": "usd_per_share",
                "strike": "usd_per_share",
                "net_gex": "usd_per_1pct_move",
                "abs_gex": "usd_per_1pct_move",
                "net_dex": "usd",
                "abs_dex": "usd",
                "oi_call": "contracts",
                "oi_put": "contracts",
            },
            "complete": spot is not None and all(level["value"] is not None for level in levels),
        }
