"""Shared HTTP model ladder for Radon multimodal and text JSON callers.

Joe's exact order (2026-10-30). Do not leave a band until it is exhausted or
unavailable:

  1. subscription: antigravity (``agy -p``) -> anthropic -> grok -> cursor -> codex
  2. nvidia (API key OK; paused by default via PAUSED_BY_DEFAULT)
  3. cerebras (cheap paid, last; paused by default; RADON_LADDER_PAUSED_PROVIDERS adds more)

Subscription-tier rungs (Anthropic / Grok / Codex / Antigravity) use
**subscription credentials only**: Claude Max OAuth, Grok device-auth,
ChatGPT+Codex OAuth, the Antigravity CLI's own Google sign-in. Prepaid console
keys for those providers are never read or sent, under any flag (operator
policy 2026-10-26; the deny list is ``clients/prepaid_denylist.json``). A set
deny-listed variable is ignored with one stderr warning naming it. Without
subscription material the rung is skipped and the ladder continues to NVIDIA
then Cerebras. Knowledge distill (``scripts/knowledge/distill.py`` ->
``complete_text_json``) and the newsfeed tagger (``model_ladder_cli.py``)
share this helper. See ``docs/oauth-subscription-auth.md``.

Cursor has no vision HTTP path in Radon; it is recorded as unwired and the rest
of the subscription band still runs. Only a full-cascade miss is an ops_only /
hard fail — never "top up Anthropic" while another keyed provider remains.

NVIDIA is first-class before Cerebras whenever ``NVIDIA_API_KEY`` is present.
Every rung, including the paused ones, resolves its model through
``latest.resolved_default``: an env override, else the provider's own latest
alias or account default, else the catalog refresh's newest flagship by
release date. There is no pinned snapshot id. Inject keys via
``/etc/radon/env``; never commit secrets.
"""
from __future__ import annotations

import base64
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
import threading
import time
import shutil
import subprocess
import stat
import tempfile
import json
import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

from clients import prepaid_denylist, provider_cooldown
from .contracts import (MODEL_LADDER_ORDER, MODEL_LADDER_TIERS, MIN_FALLBACK_SLICE_S, ModelLadderExhausted, ModelResponseError, LadderResult, VisionResult, parse_json_object, parse_json_rows, safe_error_message, accept_tags_payload, accept_distill_payload)

logger = logging.getLogger(__name__)

# One HTTP/1.1 pool for every provider POST. httpx.post and a fresh Client
# opened a TCP handshake per call. Idle expiry stays above the newsfeed tag
# gap and embedding-batch spacing; the library default is 5s.
_HTTP_KEEPALIVE_EXPIRY_S = 30.0
_http_client = None
_http_client_lock = threading.Lock()


def close_http_client() -> None:
    """Drop the pooled provider socket. Tests call this before stopping a fake server."""
    global _http_client
    with _http_client_lock:
        client = _http_client
        _http_client = None
    if client is not None:
        client.close()


def _pooled_http_client():
    import httpx

    global _http_client
    with _http_client_lock:
        client = _http_client
        if client is not None and type(client) is not httpx.Client:
            _http_client = None
            closer = getattr(client, "close", None)
            if callable(closer):
                closer()
            client = None
        if client is None or getattr(client, "is_closed", False):
            client = httpx.Client(
                limits=httpx.Limits(
                    max_keepalive_connections=8,
                    max_connections=16,
                    keepalive_expiry=_HTTP_KEEPALIVE_EXPIRY_S,
                ),
            )
            _http_client = client
        return client

@dataclass
class AttemptState:
    deadline: float
    seen: set[tuple[str, str]]
    clock: Callable[[], float]
    cancelled: Callable[[], bool]
    locks: Mapping[str, Any]
    refresh: Callable[[str], None] | None = None
    slice_seconds: float = 120.0
    attempt_deadline: float | None = None


_ATTEMPT_STATE: ContextVar[AttemptState | None] = ContextVar("gateway_attempt", default=None)


@contextmanager
def attempt_scope(*, deadline: float, seen: set[tuple[str, str]], clock=time.monotonic,
                  cancelled=lambda: False, locks=None, refresh=None):
    state = AttemptState(deadline, seen, clock, cancelled, locks or {}, refresh)
    token = _ATTEMPT_STATE.set(state)
    try:
        yield state
    finally:
        _ATTEMPT_STATE.reset(token)


def scoped_timeout(timeout: float) -> float:
    state = _ATTEMPT_STATE.get()
    if state is None:
        return timeout
    if state.cancelled():
        raise ModelResponseError("cancelled", "Model request was cancelled")
    remaining = state.deadline - state.clock()
    if remaining <= 0:
        raise ModelResponseError("deadline_exceeded", "Model request deadline exceeded")
    if state.attempt_deadline is not None:
        attempt_remaining = state.attempt_deadline - state.clock()
        if attempt_remaining <= 0:
            raise RuntimeError("network:ReadTimeout")
        remaining = min(remaining, attempt_remaining)
    return min(timeout, state.slice_seconds, remaining)



def acquire_model_slot(limiter, max_wait):
    """Retain the pacer's account clock; abort waits without reserving a new slot."""
    state = _ATTEMPT_STATE.get()
    if state is None:
        return limiter.acquire(max_wait)
    remaining = scoped_timeout(max_wait)
    deadline = state.clock() + remaining
    try:
        while True:
            scoped_timeout(0)
            if limiter.acquire(0):
                return True
            scoped_timeout(0)
            left = deadline - state.clock()
            if left <= 0:
                return False
            time.sleep(min(.05, left))
    except ModelResponseError:
        raise
    except RuntimeError as exc:
        # The per-provider slice may expire while waiting; other providers
        # still own the remainder of the original request deadline.
        if str(exc) == "network:ReadTimeout":
            return False
        raise


# Bounded in-flight calls per provider (provider_gate.ProviderGate). The first
# pass only probes for a slot so the ladder can fail over; a busy provider gets
# a second pass that waits for it, because a busy subscription still works.
_PROVIDER_BUSY = "provider_busy"
_BUSY_PROBE_SECONDS = 1.0
_DEFERRED_LOCK_WAIT_SECONDS = 60.0


def _invoke_provider(call, name, auth, model, *, lock_wait=_BUSY_PROBE_SECONDS):
    state = _ATTEMPT_STATE.get()
    lock = state.locks.get(name) if state else None
    if lock is None:
        scoped_timeout(120)
        return call(name, auth, model)
    if not lock.acquire(timeout=scoped_timeout(lock_wait)):
        raise RuntimeError(_PROVIDER_BUSY)
    try:
        scoped_timeout(120)
        return call(name, auth, model)
    finally:
        lock.release()





# Rungs paused in every environment (operator, 2026-11-01). Cerebras: every
# model answers 402 payment_required. NVIDIA: won 4 of ~1,550 gateway requests
# over 3 days and its research figure match is unsafe in either model order
# (pilot results, PR #1382). Unpause by removing the name.
PAUSED_BY_DEFAULT = frozenset({"cerebras", "nvidia"})

_NVIDIA_KEYS = ("NVIDIA_API_KEY",)
_CEREBRAS_KEYS = ("CEREBRAS_API_KEY",)

# Claude Max / Pro subscription (claude setup-token or ~/.claude/.credentials.json).
_ANTHROPIC_SUBSCRIPTION_ENV = ("CLAUDE_CODE_OAUTH_TOKEN",)
_ANTHROPIC_OAUTH_BETA = "oauth-2025-04-20"
# A Claude Max grant is honoured only for Claude Code traffic: the Messages API
# answers a bare 429 unless the system prompt opens with this identity block
# (live 2026-09-18: 200 with it, 429 without, 401 when sent as x-api-key).
_CLAUDE_CODE_SYSTEM_PREFIX = "You are Claude Code, Anthropic's official CLI for Claude."
# The user agent names the Claude Code CLI installed beside the gateway, read
# from `claude --version`; never a pinned release. The Messages API refuses
# newer models to an old client (live 2026-12-20: "Claude Code 2.1.140 does not
# support this model; version 2.1.280 or newer is required"), so the CLI is
# kept current and the header follows it. No CLI, no Anthropic rung.
_CLAUDE_CODE_VERSION_RE = re.compile(r"^\s*(\d+\.\d+\.\d+)\b")
_CLAUDE_CODE_VERSION_TTL_S = 3600.0
# A miss is often one timed-out probe, so it expires sooner than a version.
_CLAUDE_CODE_VERSION_MISS_TTL_S = 60.0
_claude_code_version_cache: tuple[float, str] | None = None
# Cache reads take this lock. The probe must not: `claude --version` can
# take the full 15s timeout, and every Anthropic call reads the cache.
_claude_code_version_lock = threading.Lock()
_claude_code_probe_lock = threading.Lock()


def _installed_claude_code_version() -> str:
    """Version of the installed `claude` CLI, or "" when absent or unreadable."""
    binary = shutil.which("claude")
    if not binary:
        return ""
    try:
        done = subprocess.run([binary, "--version"], capture_output=True, text=True,
                              timeout=15, check=False, env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                                                            "HOME": os.environ.get("HOME", "/tmp")})
    except (OSError, subprocess.SubprocessError):
        return ""
    match = _CLAUDE_CODE_VERSION_RE.match(done.stdout or "") if done.returncode == 0 else None
    return match.group(1) if match else ""


def _read_cached_claude_code_version(now: float) -> str | None:
    """Cached version (1 hour) or remembered miss (60 seconds), else None.

    An empty string is a remembered miss. It is not a reason to run
    ``claude --version`` again inside its window (R-756 / REL-345).
    """
    cached = _claude_code_version_cache
    if cached is None:
        return None
    probed_at, version = cached
    ttl = _CLAUDE_CODE_VERSION_TTL_S if version else _CLAUDE_CODE_VERSION_MISS_TTL_S
    return version if now - probed_at < ttl else None


def _claude_code_user_agent() -> str:
    """`claude-cli/<installed version>`, re-read hourly so a CLI update takes effect."""
    global _claude_code_version_cache
    with _claude_code_version_lock:
        version = _read_cached_claude_code_version(time.monotonic())
    if version is None:
        # One probe at a time, outside the cache lock (PERF-099). A miss is
        # remembered for its shorter window, so a wedged `claude --version`
        # is not re-run on every header build (R-756 / REL-345).
        with _claude_code_probe_lock:
            with _claude_code_version_lock:
                version = _read_cached_claude_code_version(time.monotonic())
            if version is None:
                version = _installed_claude_code_version()
                with _claude_code_version_lock:
                    _claude_code_version_cache = (time.monotonic(), version)
    if not version:
        # The ladder continues on RuntimeError and records str(exc) as the
        # rung code. ValueError leaves this function and aborts every later
        # provider (R-755 / REL-344).
        raise RuntimeError("claude_cli_unavailable")
    return f"claude-cli/{version}"
# ChatGPT subscription endpoint the codex CLI uses. api.openai.com meters the
# prepaid wallet and rejects the grant ("no credits remaining", live 2026-09-18).
_CHATGPT_CODEX_RESPONSES_URL = "https://chatgpt.com/backend-api/codex/responses"
# Google access runs ONLY through the Antigravity CLI (`agy -p`), operator
# 2026-09-18: no Google API key or OAuth token path, under any flag. The
# Antigravity grant lacks the generativelanguage scope (403 live), so there is
# no HTTP path. ~/.gemini/antigravity-cli is Google's fixed on-disk location.
_ANTIGRAVITY_TOKEN_RELPATH = Path(".gemini") / "antigravity-cli" / "antigravity-oauth-token"
_ANTIGRAVITY_CLI_TIMEOUT_SECONDS = 120.0
# macOS agy stores its grant with /usr/bin/security, which follows $HOME, not a
# token file. The Mac runner gateway gives agy a dedicated home holding only an
# empty-password, no-timeout keychain (scripts/runner/install.sh). Unset on the
# VPS, where the Linux token-file path above applies.
_ANTIGRAVITY_KEYCHAIN_HOME_ENV = "RADON_ANTIGRAVITY_KEYCHAIN_HOME"
_ANTIGRAVITY_KEYCHAIN = Path("Library") / "Keychains" / "radon-agy.keychain-db"
# macOS agy 1.3.1 writes service "gemini", account "antigravity" (dump-keychain).
_ANTIGRAVITY_KEYCHAIN_SERVICE = "gemini"
_ANTIGRAVITY_KEYCHAIN_ACCOUNT = "antigravity"
_SECURITY_BIN = "/usr/bin/security"
# Mirrors subscription_tokens.CLI_ENV_ALLOWLIST: everything a third-party
# agent CLI may inherit, and nothing else. PATH is added because agy invokes
# helpers; secrets from /etc/radon/env must never cross this boundary.
_ANTIGRAVITY_CLI_ENV_ALLOWLIST = frozenset(
    {
        "PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "LC_ALL", "TERM", "TMPDIR",
        "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_RUNTIME_DIR",
        "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "https_proxy", "http_proxy", "no_proxy",
        "SSL_CERT_FILE", "SSL_CERT_DIR", "NODE_EXTRA_CA_CERTS",
    }
)

# Env inventory for cloud/.env.example tests: subscription material only.
_ANTHROPIC_KEYS = _ANTHROPIC_SUBSCRIPTION_ENV + ("CLAUDE_CODE_OAUTH_TOKEN_FILE",)
_OPTIONAL_LADDER_ENV = (
    "NVIDIA_VISION_MODEL",
    "NVIDIA_TEXT_MODEL",
    "NVIDIA_MODEL",
    "CLAUDE_CONFIG_DIR",
    "CODEX_HOME",
    "RADON_LADDER_NO_AUTH_FILES",
    "ANTIGRAVITY_CLI",
    "ANTIGRAVITY_MODEL",
    "RADON_ANTIGRAVITY_ISOLATED",
)

_CREDIT_MARKERS = (
    "credit balance",
    "credit_balance",
    "too low",
    "plans & billing",
    "billing",
    "quota",
    "insufficient_quota",
    "rate limit",
    "rate_limit",
    "overloaded",
    "capacity",
    "payment required",
    "exceeded your current quota",
)

# Cerebras reasoning defaults to high; disable so JSON extraction is not
# consumed by chain-of-thought on the last ladder rung.
_CEREBRAS_REQUEST_EXTRAS = {"reasoning_effort": "none"}

_SECRET_PATTERN = re.compile(
    r"(sk-[a-zA-Z0-9_-]{8,}|xai-[a-zA-Z0-9_-]{8,}|nvapi-[a-zA-Z0-9_-]{8,}|"
    r"csk-[a-zA-Z0-9_-]{8,}|Bearer\s+[a-zA-Z0-9._-]{8,})",
    re.IGNORECASE,
)






@dataclass(frozen=True)
class AuthMaterial:
    """Resolved bearer/api credential for one ladder rung."""

    token: str
    kind: str  # "subscription" | "api_key"
    mechanism: str  # env var name, auth file path label, etc.
    account_id: str = ""  # ChatGPT account for the codex grant (chatgpt-account-id)






def _env_get(env: Mapping[str, str], *names: str) -> str:
    for name in names:
        value = (env.get(name) or "").strip()
        if value:
            return value
    return ""


def _first_env_model(env: Mapping[str, str], *names: str, default: str) -> str:
    return _env_get(env, *names) or default


def wired_providers(env: Mapping[str, str] | None = None) -> tuple[str, ...]:
    """Return ladder providers that have a real HTTP path and a credential."""
    src = env if env is not None else os.environ
    wired: list[str] = []
    for name in MODEL_LADDER_ORDER:
        if name == "cursor":
            continue
        if _auth_for(name, src) is not None:
            wired.append(name)
    return tuple(wired)


def _home_dir(env: Mapping[str, str]) -> Path:
    raw = (env.get("HOME") or "").strip()
    return Path(raw) if raw else Path.home()


def _auth_files_disabled(env: Mapping[str, str]) -> bool:
    """``RADON_LADDER_NO_AUTH_FILES=1`` makes auth discovery env-var-only.

    Credential-free loops scrub their env, but the implicit ``Path.home()``
    fallback still discovered host auth files; the flag keeps their children
    keyless.
    """
    raw = (env.get("RADON_LADDER_NO_AUTH_FILES") or "").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def _read_secret_file(path: Path) -> str:
    try:
        if not path.is_file():
            return ""
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _json_load_object(path: Path) -> dict[str, Any] | None:
    try:
        if not path.is_file():
            return None
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _token_from_mapping(data: Mapping[str, Any], *paths: tuple[str, ...]) -> str:
    for path in paths:
        cur: Any = data
        for key in path:
            if not isinstance(cur, Mapping):
                cur = None
                break
            cur = cur.get(key)
        if isinstance(cur, str) and cur.strip():
            return cur.strip()
    return ""


def _anthropic_subscription_auth(env: Mapping[str, str]) -> AuthMaterial | None:
    token = _env_get(env, *_ANTHROPIC_SUBSCRIPTION_ENV)
    if token:
        return AuthMaterial(token, "subscription", "CLAUDE_CODE_OAUTH_TOKEN")
    if _auth_files_disabled(env):
        return None
    file_env = (env.get("CLAUDE_CODE_OAUTH_TOKEN_FILE") or "").strip()
    if file_env:
        token = _read_secret_file(Path(file_env))
        if token:
            return AuthMaterial(token, "subscription", "CLAUDE_CODE_OAUTH_TOKEN_FILE")
    config_dir = (env.get("CLAUDE_CONFIG_DIR") or "").strip()
    cred_path = (
        Path(config_dir) / ".credentials.json"
        if config_dir
        else _home_dir(env) / ".claude" / ".credentials.json"
    )
    data = _json_load_object(cred_path)
    if data:
        token = _token_from_mapping(
            data,
            ("claudeAiOauth", "accessToken"),
            ("claudeAiOauth", "access_token"),
            ("accessToken",),
            ("access_token",),
        )
        if token:
            return AuthMaterial(
                token, "subscription", f"claude_credentials:{cred_path.name}"
            )
    return None


def _codex_subscription_auth(env: Mapping[str, str]) -> AuthMaterial | None:
    if _auth_files_disabled(env):
        return None
    codex_home = (env.get("CODEX_HOME") or "").strip()
    auth_path = (
        Path(codex_home) / "auth.json"
        if codex_home
        else _home_dir(env) / ".codex" / "auth.json"
    )
    data = _json_load_object(auth_path)
    if not data:
        return None
    if str(data.get("auth_mode", "")).lower() in {"apikey", "api_key"}:
        return None  # a prepaid API-key login, not a ChatGPT subscription
    token = _token_from_mapping(
        data,
        ("tokens", "access_token"),
        ("tokens", "accessToken"),
        ("access_token",),
        ("accessToken",),
    )
    if token:
        account_id = _token_from_mapping(data, ("tokens", "account_id"), ("account_id",))
        return AuthMaterial(token, "subscription", "codex_auth.json", account_id)
    return None


def _rfc3339_expired(value: str) -> bool:
    from datetime import datetime, timezone

    try:
        stamp = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return False
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp <= datetime.now(timezone.utc)


def _grok_subscription_auth(env: Mapping[str, str]) -> AuthMaterial | None:
    if _auth_files_disabled(env):
        return None
    auth_path = _home_dir(env) / ".grok" / "auth.json"
    data = _json_load_object(auth_path)
    if not data:
        return None
    token = _token_from_mapping(
        data,
        ("access_token",),
        ("accessToken",),
        ("token",),
        ("credentials", "access_token"),
    )
    if not token:
        # The grok CLI's live shape (2026-09): one entry per "<issuer>::<client>",
        # the OIDC access token under `key`, RFC 3339 `expires_at`. An expired
        # entry is skipped so a stale file is "no grant", not a guaranteed 401.
        for entry in data.values():
            if not isinstance(entry, Mapping):
                continue
            candidate = entry.get("key")
            if not isinstance(candidate, str) or not candidate.strip():
                continue
            expires_at = entry.get("expires_at")
            if isinstance(expires_at, str) and _rfc3339_expired(expires_at):
                continue
            token = candidate.strip()
            break
    if token:
        return AuthMaterial(token, "subscription", "grok_auth.json")
    return None  # an api_key in auth.json is a prepaid key: never read


def _expired_grant(name: str, env: Mapping[str, str]) -> bool:
    """A renewable grant is on disk but its access token has expired.

    Only grok's reader drops an expired entry; the others surface as a 401,
    which already triggers renewal.
    """
    if name != "grok" or _auth_files_disabled(env):
        return False
    data = _json_load_object(_home_dir(env) / ".grok" / "auth.json") or {}
    return any(
        isinstance(entry, Mapping)
        and isinstance(entry.get("key"), str) and entry["key"].strip()
        and isinstance(entry.get("expires_at"), str) and _rfc3339_expired(entry["expires_at"])
        for entry in data.values()
    )


def _antigravity_keychain_home(env: Mapping[str, str]) -> Path | None:
    raw = (env.get(_ANTIGRAVITY_KEYCHAIN_HOME_ENV) or "").strip()
    return Path(raw) if raw and Path(raw).is_absolute() else None


def _unlock_antigravity_keychain(home: Path) -> Path | None:
    """Unlock agy's dedicated keychain; None when it does not exist or will not open."""
    keychain = home / _ANTIGRAVITY_KEYCHAIN
    if not keychain.is_file():
        return None
    try:
        unlocked = subprocess.run([_SECURITY_BIN, "unlock-keychain", "-p", "", str(keychain)],
                                  env={"HOME": str(home), "PATH": "/usr/bin:/bin"},
                                  capture_output=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return keychain if unlocked.returncode == 0 else None


def _antigravity_keychain_grant(home: Path) -> bool:
    keychain = _unlock_antigravity_keychain(home)
    if keychain is None:
        return False
    try:
        found = subprocess.run([_SECURITY_BIN, "find-generic-password", "-s", _ANTIGRAVITY_KEYCHAIN_SERVICE,
                                "-a", _ANTIGRAVITY_KEYCHAIN_ACCOUNT, str(keychain)],
                               env={"HOME": str(home), "PATH": "/usr/bin:/bin"},
                               capture_output=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return found.returncode == 0


def _antigravity_cli(env: Mapping[str, str]) -> str:
    """Path of the Antigravity CLI when it and its grant are present, else ""."""
    if _auth_files_disabled(env):
        return ""
    keychain_home = _antigravity_keychain_home(env)
    if keychain_home is not None:
        if not _antigravity_keychain_grant(keychain_home):
            return ""
    elif not (_home_dir(env) / _ANTIGRAVITY_TOKEN_RELPATH).is_file():
        return ""
    home = _home_dir(env)
    explicit = (env.get("ANTIGRAVITY_CLI") or "").strip()
    candidates = [explicit] if explicit else [str(home / ".local" / "bin" / "agy")]
    for candidate in candidates:
        if candidate and os.access(candidate, os.X_OK):
            return candidate
    # Only the caller's own PATH: a hermetic env with no PATH must not discover
    # the host's ~/.local/bin/agy.
    path = (env.get("PATH") or "").strip()
    found = shutil.which("agy", path=path) if path else None
    return found or ""


def _antigravity_subscription_auth(env: Mapping[str, str]) -> AuthMaterial | None:
    """Google via the Antigravity CLI only; the token is the CLI path."""
    cli = _antigravity_cli(env)
    if cli:
        return AuthMaterial(cli, "subscription", "antigravity_cli")
    return None


_SUBSCRIPTION_AUTH: dict[str, Callable[[Mapping[str, str]], "AuthMaterial | None"]] = {
    "anthropic": _anthropic_subscription_auth,
    "grok": _grok_subscription_auth,
    "codex": _codex_subscription_auth,
    # Google: the Antigravity CLI only, no key and no OAuth token path.
    "antigravity": _antigravity_subscription_auth,
}


def _auth_for(name: str, env: Mapping[str, str]) -> AuthMaterial | None:
    """Subscription credentials only for sub-tier rungs; prepaid keys never."""
    # Operator pause (e.g. a billing hold): the rung reads as unkeyed, so the
    # ladder skips it without sending a request. The key stays stored. The env
    # list adds to the shipped baseline; it cannot unpause a baseline rung.
    paused = _env_get(env, "RADON_LADDER_PAUSED_PROVIDERS") or ""
    if name in PAUSED_BY_DEFAULT or name in {part.strip().lower() for part in paused.split(",")}:
        return None
    if name in _SUBSCRIPTION_AUTH:
        prepaid_denylist.warn_ignored(env)
        return _SUBSCRIPTION_AUTH[name](env)
    if name == "nvidia":
        token = _env_get(env, *_NVIDIA_KEYS)
        if token:
            return AuthMaterial(token, "api_key", "NVIDIA_API_KEY")
        return None
    if name == "cerebras":
        token = _env_get(env, *_CEREBRAS_KEYS)
        if token:
            return AuthMaterial(token, "api_key", "CEREBRAS_API_KEY")
        return None
    return None


def _model_for(
    name: str, env: Mapping[str, str], *, kind: str = "vision", auth_kind: str = "api_key"
) -> str:
    """Env override, else the provider's latest alias or catalog flagship.

    ``auth_kind`` is retained for callers. Subscription and API sessions
    share one resolution path, so a retired snapshot is not kept for either.
    """
    del auth_kind
    from .latest import resolved_default

    if name == "anthropic":
        if kind == "text":
            chosen = _first_env_model(
                env, "RADON_RESEARCH_MODEL", "ANTHROPIC_MODEL", default=""
            )
        else:
            chosen = _first_env_model(
                env, "ANTHROPIC_VISION_MODEL", "ANTHROPIC_MODEL", default=""
            )
        return chosen or resolved_default(name, kind=kind)
    if name == "grok":
        return _first_env_model(env, "XAI_MODEL", "GROK_MODEL", default="") or resolved_default(name, kind=kind)
    if name == "codex":
        if kind == "vision":
            chosen = _first_env_model(env, "OPENAI_VISION_MODEL", "OPENAI_MODEL", default="")
        else:
            chosen = _first_env_model(env, "OPENAI_MODEL", default="")
        return chosen or resolved_default(name, kind=kind)
    if name == "antigravity":
        return _first_env_model(env, "ANTIGRAVITY_MODEL", default="") or resolved_default(name, kind=kind)
    if name == "nvidia":
        if kind == "vision":
            chosen = _first_env_model(env, "NVIDIA_VISION_MODEL", "NVIDIA_MODEL", default="")
        else:
            chosen = _first_env_model(env, "NVIDIA_TEXT_MODEL", "NVIDIA_MODEL", default="")
        return chosen or resolved_default(name, kind=kind)
    if name == "cerebras":
        chosen = _first_env_model(env, "CEREBRAS_VISION_MODEL", "CEREBRAS_MODEL", default="")
        return chosen or resolved_default(name, kind=kind)
    if name == "cursor":
        return ""
    return ""


def _nvidia_vision_models(env: Mapping[str, str]) -> tuple[str, ...]:
    """The resolved NVIDIA vision id. No second pinned fallback."""
    return (_model_for("nvidia", env, kind="vision"),)


def _anthropic_headers(api_key: str, *, subscription: bool) -> dict[str, str]:
    headers = {
        "anthropic-version": "2023-06-01",
        "content-type": "application/json",
    }
    if not subscription:
        # Subscriptions only (2026-10-26): no x-api-key path exists.
        raise ValueError("Anthropic requests require a Claude subscription grant")
    # Claude Max OAuth grant: Bearer plus the oauth beta and the Claude Code
    # user agent. As an x-api-key the same grant is a 401.
    headers["authorization"] = f"Bearer {api_key}"
    headers["anthropic-beta"] = _ANTHROPIC_OAUTH_BETA
    headers["user-agent"] = _claude_code_user_agent()
    return headers


def _anthropic_system(system: str, *, subscription: bool) -> Any:
    """Lead with the Claude Code identity block when metering a Max grant."""
    if not subscription:
        return system
    blocks: list[dict[str, str]] = [{"type": "text", "text": _CLAUDE_CODE_SYSTEM_PREFIX}]
    if system:
        blocks.append({"type": "text", "text": system})
    return blocks


def _classify_http_failure(status: int, body: str) -> str:
    lowered = body.lower()
    if "credit balance" in lowered or "credit_balance" in lowered or "too low" in lowered:
        return "credit_balance"
    if any(marker in lowered for marker in _CREDIT_MARKERS):
        return "quota_or_billing"
    if status in {401, 402, 403}:
        return f"http_{status}"
    if status == 429:
        return "http_429"
    if status >= 500:
        return f"http_{status}"
    if status != 200:
        return f"http_{status}"
    return "provider_error"


def _error_envelope(payload: Any) -> str:
    """Text of a provider error envelope inside a 2xx body, else ""."""
    if not isinstance(payload, dict):
        return ""
    if payload.get("error"):
        err = payload["error"]
        return err if isinstance(err, str) else json.dumps(err)
    if payload.get("type") == "error":
        return json.dumps(payload)
    return ""


def _is_hard_fail(status: int, payload: Any) -> bool:
    # A 200 is judged by its envelope only: the body is the model's answer, and
    # research text routinely says "capacity", "quota" or "billing".
    if status != 200:
        return True
    return bool(_error_envelope(payload))




def _nvidia_limiter(env: Mapping[str, str], post: Callable[..., Any]) -> Any:
    """Host-wide NVIDIA pacer for real network calls; None for an injected post.

    The NVIDIA key is rate limited per key (about 40 requests a minute) and
    shared with the nightly fx loops; see scripts/nvidia_rate_limit.py.
    """
    if post is not _default_post:
        return None
    try:
        import nvidia_rate_limit
    except ImportError:  # imported without scripts/ on sys.path
        import sys

        sys.path.append(str(Path(__file__).resolve().parents[1]))
        import nvidia_rate_limit

    return nvidia_rate_limit.shared_limiter(env)


def _nvidia_max_wait(env: Mapping[str, str]) -> float:
    try:
        return max(0.0, float((env.get("RADON_NVIDIA_LADDER_MAX_WAIT_S") or "15").strip()))
    except ValueError:
        return 15.0


def _body_snippet(text: str) -> str:
    return safe_error_message(RuntimeError(text), max_len=200) if text.strip() else ""








def _text_from_anthropic(payload: dict[str, Any]) -> str:
    for block in payload.get("content") or []:
        if isinstance(block, dict) and block.get("type") == "text":
            return str(block.get("text") or "")
    return ""


def _text_from_openai(payload: dict[str, Any]) -> str:
    choices = payload.get("choices") or []
    if not choices:
        return ""
    message = (choices[0] or {}).get("message") or {}
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, dict) and part.get("type") == "text":
                parts.append(str(part.get("text") or ""))
            elif isinstance(part, str):
                parts.append(part)
        return "".join(parts)
    return ""


def _default_post(
    url: str,
    *,
    headers: dict[str, str],
    json: dict[str, Any],
    timeout: float | tuple[float, float],
    stream: bool = False,
):
    if url == "https://api.anthropic.com/v1/messages" and not json.get("model"):
        raise ValueError("model_unavailable")

    client = _pooled_http_client()
    if stream:
        request = client.build_request(
            "POST", url, headers=headers, json=json, timeout=timeout,
        )
        response = client.send(request, stream=True)

        class StreamingResponse:
            def __getattr__(self, name: str) -> Any:
                return getattr(response, name)

            def iter_bytes(self, chunk_size: int | None = None):
                return response.iter_bytes(chunk_size)

            def iter_content(self, chunk_size: int | None = None):
                return response.iter_bytes(chunk_size)

            def close(self) -> None:
                # Release the socket back to the pool. Closing the client
                # would drop the keep-alive connection this call just paid for.
                response.close()

        return StreamingResponse()
    return client.post(url, headers=headers, json=json, timeout=timeout)


def _request(
    post: Callable[..., Any],
    url: str,
    headers: dict[str, str],
    body: dict[str, Any],
    *,
    timeout: float = 60.0,
    stream: bool = False,
    max_bytes: int = 0,
    raw_text_only: bool = False,
) -> tuple[int, str, Any]:
    state = _ATTEMPT_STATE.get()
    if state is not None:
        budget = scoped_timeout(sum(timeout) if isinstance(timeout, tuple) else float(timeout))
        timeout = (min(3.0, budget / 4), max(0.001, budget - min(3.0, budget / 4))) if isinstance(timeout, tuple) else budget
    try:
        kwargs: dict[str, Any] = {"headers": headers, "json": body, "timeout": timeout}
        if stream:
            kwargs["stream"] = True
        resp = post(url, **kwargs)
    except Exception as exc:  # noqa: BLE001 — network is a hard provider fail
        raise RuntimeError(f"network:{type(exc).__name__}") from exc

    stream_iter = getattr(resp, "iter_content", None) or getattr(resp, "iter_bytes", None)
    if stream and max_bytes and callable(stream_iter):
        raw = bytearray()
        try:
            try:
                for chunk in stream_iter(None):
                    scoped_timeout(120)
                    raw.extend(chunk)
                    if len(raw) > max_bytes:
                        raise ModelResponseError(
                            "response_too_large",
                            "Research reviewer response exceeds limit",
                        )
            except ModelResponseError:
                raise
            except Exception as exc:  # noqa: BLE001 — a streamed body can fail after headers
                raise RuntimeError(f"network:{type(exc).__name__}") from exc
            text = raw.decode("utf-8", errors="replace")
            payload = None if raw_text_only else json.loads(text)
            status = int(getattr(resp, "status_code", 0) or 0)
        finally:
            close = getattr(resp, "close", None)
            if callable(close):
                close()
        return status, text, payload

    try:
        text = getattr(resp, "text", "") or ""
        try:
            payload = resp.json()
        except Exception:
            payload = None
        return int(getattr(resp, "status_code", 0) or 0), text, payload
    finally:
        # Non-stream bodies are already read. Closing returns the socket to
        # the pool; a dedicated httpx.post client used to die with the call.
        close = getattr(resp, "close", None)
        if callable(close):
            close()


def _request_raw(
    post: Callable[..., Any],
    url: str,
    headers: dict[str, str],
    body: dict[str, Any],
    *,
    timeout: float | tuple[float, float],
    max_bytes: int,
) -> tuple[int, str, Any]:
    """Streamed request whose body is returned as text (SSE), never JSON-parsed."""
    return _request(
        post, url, headers, body, timeout=timeout, stream=True,
        max_bytes=max_bytes or 2_000_000, raw_text_only=True,
    )


def _uses_max_completion_tokens(model: str) -> bool:
    """OpenAI gpt-5.x / o-series chat completions reject max_tokens (HTTP 400)."""
    lowered = (model or "").strip().lower()
    return lowered.startswith("gpt-5") or lowered.startswith(("o1", "o3", "o4"))


def _openai_token_field(model: str, max_tokens: int) -> dict[str, int]:
    if _uses_max_completion_tokens(model):
        return {"max_completion_tokens": max_tokens}
    return {"max_tokens": max_tokens}


def _anthropic_vision_body(
    model: str, b64: str, prompt: str, *, subscription: bool = False
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": model,
        "max_tokens": 4096,
        "messages": [
            {
                "role": "user",
                "content": [
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": "image/png",
                            "data": b64,
                        },
                    },
                    {"type": "text", "text": prompt},
                ],
            }
        ],
    }
    if subscription:
        body["system"] = _anthropic_system("", subscription=True)
    return body


def _openai_vision_body(
    model: str,
    b64: str,
    prompt: str,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": model,
        **_openai_token_field(model, 4096),
        "messages": [
            {
                "role": "user",
                "content": [
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/png;base64,{b64}"},
                    },
                    {"type": "text", "text": prompt},
                ],
            }
        ],
    }
    if extra:
        body.update(extra)
    return body


def _labeled_images_to_b64(
    images: Sequence[tuple[str, Path | bytes]],
) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for label, source in images:
        raw = source if isinstance(source, bytes) else Path(source).read_bytes()
        out.append((label, base64.b64encode(raw).decode("utf-8")))
    return out


def _anthropic_multimodal_body(
    model: str,
    system: str,
    instruction: str,
    labeled_b64: Sequence[tuple[str, str]],
    *,
    max_tokens: int,
    subscription: bool = False,
) -> dict[str, Any]:
    content: list[dict[str, Any]] = []
    for label, b64 in labeled_b64:
        content.extend(
            [
                {"type": "text", "text": label},
                {
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": "image/png",
                        "data": b64,
                    },
                },
            ]
        )
    content.append({"type": "text", "text": instruction})
    body: dict[str, Any] = {
        "model": model,
        "max_tokens": max_tokens,
        "messages": [{"role": "user", "content": content}],
    }
    if subscription:
        body["system"] = _anthropic_system(system, subscription=True)
    elif system:
        body["system"] = system
    return body


def _chatgpt_responses_body(
    model: str,
    system: str,
    instruction: str,
    labeled_b64: Sequence[tuple[str, str]],
) -> dict[str, Any]:
    """Responses-API body for chatgpt.com's codex endpoint (streaming only)."""
    content: list[dict[str, Any]] = []
    for label, b64 in labeled_b64:
        content.append({"type": "input_text", "text": label})
        content.append({"type": "input_image", "image_url": f"data:image/png;base64,{b64}"})
    content.append({"type": "input_text", "text": instruction})
    body: dict[str, Any] = {
        "model": model,
        "input": [{"role": "user", "content": content}],
        "store": False,
        "stream": True,
    }
    if system:
        body["instructions"] = system
    return body


def _chatgpt_headers(auth: AuthMaterial) -> dict[str, str]:
    headers = {
        "authorization": f"Bearer {auth.token}",
        "content-type": "application/json",
        "accept": "text/event-stream",
        "OpenAI-Beta": "responses=experimental",
    }
    if auth.account_id:
        headers["chatgpt-account-id"] = auth.account_id
    return headers


def _request_sse_responses(
    post: Callable[..., Any],
    url: str,
    headers: dict[str, str],
    body: dict[str, Any],
    *,
    timeout: float | tuple[float, float],
    max_bytes: int,
) -> tuple[int, str, Any]:
    """Fold a Responses SSE stream into the chat-completions shape the ladder parses."""
    status, raw_text, _payload = _request_raw(
        post, url, headers, body, timeout=timeout, max_bytes=max_bytes
    )
    if status < 200 or status >= 300:
        return status, raw_text, None
    text_parts: list[str] = []
    completed = False
    for line in raw_text.splitlines():
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            continue
        try:
            event = json.loads(data)
        except ValueError:
            raise RuntimeError("invalid_response_stream") from None
        if not isinstance(event, dict):
            raise RuntimeError("invalid_response_stream")
        kind = event.get("type")
        if kind in {"response.failed", "response.incomplete", "response.error", "error"}:
            # Never expose provider error payloads or partial reviewer JSON.
            raise RuntimeError("incomplete_response_stream")
        if kind == "response.output_text.delta" and isinstance(event.get("delta"), str):
            text_parts.append(event["delta"])
        elif kind == "response.completed":
            response = event.get("response")
            if not isinstance(response, dict) or response.get("status") != "completed":
                raise RuntimeError("incomplete_response_stream")
            completed = True
    if not completed:
        raise RuntimeError("incomplete_response_stream")
    text = "".join(text_parts)
    payload = {"choices": [{"message": {"content": text}, "finish_reason": "completed"}]}
    return status, text, payload


def _antigravity_complete(
    cli: str,
    env: Mapping[str, str],
    model: str,
    system: str,
    instruction: str,
    labeled_b64: Sequence[tuple[str, str]],
) -> tuple[int, str, Any]:
    """Google via `agy -p`; images are not supported, so that rung is skipped."""
    if labeled_b64:
        return 415, "antigravity_cli: image input unsupported", None
    prompt = f"{system}\n\n{instruction}" if system else instruction
    argv = [cli, "-p", prompt, "--output-format", "json"]
    if model:
        argv += ["--model", model]
    # agy is an unpinned third-party CLI; services load /etc/radon/env, so a
    # full os.environ passthrough would hand it every Radon secret. Same
    # allowlist rationale as subscription_tokens.CLI_ENV_ALLOWLIST.
    child_env = {
        k: v
        for k, v in os.environ.items()
        if k in _ANTIGRAVITY_CLI_ENV_ALLOWLIST
    }
    child_env.update({k: v for k, v in env.items() if isinstance(v, str)})
    try:
        with ExitStack() as session:
            execution = {}
            keychain_home = _antigravity_keychain_home(os.environ)
            if os.environ.get("RADON_ANTIGRAVITY_ISOLATED") == "1" and keychain_home is not None:
                # macOS: agy's own home holds only its keychain grant; scratch
                # state goes to a throwaway directory, as on the Linux path.
                if _unlock_antigravity_keychain(keychain_home) is None:
                    raise OSError("Antigravity keychain is unavailable")
                private = Path(session.enter_context(tempfile.TemporaryDirectory(prefix="radon-agy-")))
                child_env["HOME"] = str(keychain_home)
                for key, relative in (("XDG_CONFIG_HOME", ".config"), ("XDG_DATA_HOME", ".local/share"),
                                      ("XDG_CACHE_HOME", ".cache"), ("XDG_RUNTIME_DIR", ".run"), ("TMPDIR", "tmp")):
                    directory = private / relative
                    directory.mkdir(parents=True, mode=0o700)
                    child_env[key] = str(directory)
                argv += ["--mode", "plan", "--sandbox", "--disable-slash-commands"]
                execution["cwd"] = str(private)
            elif os.environ.get("RADON_ANTIGRAVITY_ISOLATED") == "1":
                # Third-party article workers receive a read-only host seed.
                # Copy only that grant, never host projects/config or other grants.
                private = Path(session.enter_context(tempfile.TemporaryDirectory(prefix="radon-agy-")))
                target = private / _ANTIGRAVITY_TOKEN_RELPATH
                target.parent.mkdir(parents=True, mode=0o700)
                source = _home_dir(child_env) / _ANTIGRAVITY_TOKEN_RELPATH
                with os.fdopen(os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as grant:
                    if not stat.S_ISREG(os.fstat(grant.fileno()).st_mode):
                        raise OSError("invalid Antigravity grant seed")
                    data = grant.read(65_537)
                if not data or len(data) > 65_536:
                    raise OSError("invalid Antigravity grant seed size")
                with os.fdopen(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as grant:
                    grant.write(data)
                child_env["HOME"] = str(private)
                for key, relative in (("XDG_CONFIG_HOME", ".config"), ("XDG_DATA_HOME", ".local/share"),
                                      ("XDG_CACHE_HOME", ".cache"), ("XDG_RUNTIME_DIR", ".run"), ("TMPDIR", "tmp")):
                    directory = private / relative
                    directory.mkdir(parents=True, mode=0o700)
                    child_env[key] = str(directory)
                argv += ["--mode", "plan", "--sandbox", "--disable-slash-commands"]
                execution["cwd"] = str(private)
            completed = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                timeout=scoped_timeout(_ANTIGRAVITY_CLI_TIMEOUT_SECONDS),
                env=child_env,
                stdin=subprocess.DEVNULL,
                check=False,
                **execution,
            )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f"network:{type(exc).__name__}") from exc
    if completed.returncode != 0:
        return 502, (completed.stderr or completed.stdout or "")[:2000], None
    try:
        doc = json.loads(completed.stdout)
    except ValueError:
        return 502, "antigravity_cli: non-JSON output", None
    response = doc.get("response") if isinstance(doc, dict) else None
    if not isinstance(response, str) or str(doc.get("status", "")).upper() not in {"SUCCESS", ""}:
        return 502, completed.stdout[:2000], None
    payload = {"choices": [{"message": {"content": response}}]}
    return 200, response, payload


def _openai_multimodal_body(
    model: str,
    system: str,
    instruction: str,
    labeled_b64: Sequence[tuple[str, str]],
    *,
    max_tokens: int,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    content: list[dict[str, Any]] = []
    for label, b64 in labeled_b64:
        content.extend(
            [
                {"type": "text", "text": label},
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:image/png;base64,{b64}"},
                },
            ]
        )
    content.append({"type": "text", "text": instruction})
    messages: list[dict[str, Any]] = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": content})
    body: dict[str, Any] = {
        "model": model,
        **_openai_token_field(model, max_tokens),
        "messages": messages,
    }
    if extra:
        body.update(extra)
    return body


def _nvidia_request_extras(model: str) -> dict[str, Any]:
    """Keep Nemotron reasoning within our small, final-JSON budgets.

    API token streaming is separate from the bounded HTTP transport reader:
    the latter expects one JSON document, not SSE events. The family check
    follows whichever Nemotron the catalog currently resolved.
    """
    if (model or "").startswith("nvidia/nemotron"):
        return {"reasoning_effort": "none", "stream": False}
    return {}


def _call_vision_provider(
    name: str,
    auth: AuthMaterial,
    model: str,
    b64: str,
    prompt: str,
    post: Callable[..., Any],
    *,
    max_response_bytes: int = 2_000_000,
) -> tuple[int, str, Any]:
    api_key = auth.token
    if name == "anthropic":
        subscription = auth.kind == "subscription"
        return _request(
            post,
            "https://api.anthropic.com/v1/messages",
            _anthropic_headers(api_key, subscription=subscription),
            _anthropic_vision_body(model, b64, prompt, subscription=subscription),
            timeout=(10.0, 120.0),
            stream=True,
            max_bytes=max_response_bytes,
        )
    if name == "grok":
        return _request(
            post,
            "https://api.x.ai/v1/chat/completions",
            {
                "authorization": f"Bearer {api_key}",
                "content-type": "application/json",
            },
            _openai_vision_body(model, b64, prompt),
            timeout=120.0,
            stream=True,
            max_bytes=max_response_bytes,
        )
    if name == "codex":
        if auth.kind == "subscription":
            return _request_sse_responses(
                post,
                _CHATGPT_CODEX_RESPONSES_URL,
                _chatgpt_headers(auth),
                _chatgpt_responses_body(model, "", prompt, [("image", b64)]),
                timeout=60.0,
                max_bytes=max_response_bytes,
            )
        raise ValueError("Codex requests require a ChatGPT subscription grant")
    if name == "antigravity":
        return _antigravity_complete(api_key, {}, model, "", prompt, [("image", b64)])
    if name == "nvidia":
        return _request(
            post,
            "https://integrate.api.nvidia.com/v1/chat/completions",
            {
                "authorization": f"Bearer {api_key}",
                "content-type": "application/json",
            },
            _openai_vision_body(model, b64, prompt, extra=_nvidia_request_extras(model)),
            timeout=120.0,
            stream=True,
            max_bytes=max_response_bytes,
        )
    if name == "cerebras":
        return _request(
            post,
            "https://api.cerebras.ai/v1/chat/completions",
            {
                "authorization": f"Bearer {api_key}",
                "content-type": "application/json",
            },
            _openai_vision_body(model, b64, prompt, extra=_CEREBRAS_REQUEST_EXTRAS),
            timeout=120.0,
            stream=True,
            max_bytes=max_response_bytes,
        )
    raise RuntimeError(f"{name}:unwired")


def _call_text_provider(
    name: str,
    auth: AuthMaterial,
    model: str,
    system: str,
    instruction: str,
    labeled_b64: Sequence[tuple[str, str]],
    post: Callable[..., Any],
    *,
    max_tokens: int,
    stream_anthropic: bool,
    read_timeout: float,
    max_response_bytes: int,
    env: Mapping[str, str] | None = None,
) -> tuple[int, str, Any]:
    api_key = auth.token
    if name == "anthropic":
        subscription = auth.kind == "subscription"
        body = _anthropic_multimodal_body(
            model, system, instruction, labeled_b64,
            max_tokens=max_tokens, subscription=subscription,
        )
        return _request(
            post,
            "https://api.anthropic.com/v1/messages",
            _anthropic_headers(api_key, subscription=subscription),
            body,
            timeout=(10.0, read_timeout),
            stream=True,
            max_bytes=max_response_bytes,
        )
    if name == "grok":
        return _request(
            post,
            "https://api.x.ai/v1/chat/completions",
            {
                "authorization": f"Bearer {api_key}",
                "content-type": "application/json",
            },
            _openai_multimodal_body(
                model, system, instruction, labeled_b64, max_tokens=max_tokens
            ),
            timeout=read_timeout,
            stream=True,
            max_bytes=max_response_bytes,
        )
    if name == "codex":
        if auth.kind == "subscription":
            return _request_sse_responses(
                post,
                _CHATGPT_CODEX_RESPONSES_URL,
                _chatgpt_headers(auth),
                _chatgpt_responses_body(model, system, instruction, labeled_b64),
                timeout=(10.0, read_timeout),
                max_bytes=max_response_bytes,
            )
        raise ValueError("Codex requests require a ChatGPT subscription grant")
    if name == "antigravity":
        return _antigravity_complete(api_key, {}, model, system, instruction, labeled_b64)
    if name == "nvidia":
        return _request(
            post,
            "https://integrate.api.nvidia.com/v1/chat/completions",
            {
                "authorization": f"Bearer {api_key}",
                "content-type": "application/json",
            },
            _openai_multimodal_body(
                model, system, instruction, labeled_b64, max_tokens=max_tokens,
                extra=_nvidia_request_extras(model),
            ),
            timeout=read_timeout,
            stream=True,
            max_bytes=max_response_bytes,
        )
    if name == "cerebras":
        return _request(
            post,
            "https://api.cerebras.ai/v1/chat/completions",
            {
                "authorization": f"Bearer {api_key}",
                "content-type": "application/json",
            },
            _openai_multimodal_body(
                model,
                system,
                instruction,
                labeled_b64,
                max_tokens=max_tokens,
                extra=_CEREBRAS_REQUEST_EXTRAS,
            ),
            timeout=read_timeout,
            stream=True,
            max_bytes=max_response_bytes,
        )
    raise RuntimeError(f"{name}:unwired")


def _extract_text(name: str, payload: dict[str, Any]) -> str:
    if name == "anthropic":
        return _text_from_anthropic(payload)
    return _text_from_openai(payload)


def _models_for_attempt(
    name: str,
    env: Mapping[str, str],
    *,
    kind: str,
    model_override: str | None,
    nvidia_vision: bool,
    auth_kind: str,
) -> tuple[str, ...]:
    if name == "anthropic" and model_override:
        return (model_override,)
    if name == "nvidia" and (kind == "vision" or nvidia_vision):
        return _nvidia_vision_models(env)
    if name == "codex" and nvidia_vision:
        kind = "vision"  # Research JSON calls carry attached images separately from their text contract.
    return (_model_for(name, env, kind=kind, auth_kind=auth_kind),)


LAST_RESORT_PROVIDER = "cerebras"

# Per-rung time budget. A rung may spend all of the remaining request deadline
# except FALLBACK_RESERVE_S for each later live rung, and never less than an
# even split. An even split gave the first of six rungs 20s of 120s, so slow
# but healthy multimodal replies timed out while later rungs had time to spare.
# A rejected draft does not keep this leftover: each later live rung gets
# MIN_FALLBACK_SLICE_S, and the deadline grows by only the shortfall.
_FALLBACK_RESERVE_S = 20.0
# A rung whose models all failed for a reason that does not clear in seconds
# (missing model, billing, refused key) is still attempted, but stops reserving
# time from the rungs ahead of it until the memory expires or it answers.
_DEAD_RUNG_TTL_S = 600.0
_DEAD_RUNG_CODES = frozenset({"http_401", "http_402", "http_403", "http_404",
                              "quota_or_billing", "credit_balance"})
# One provider's unfinished or oversized body is that rung's failure. The next
# live rung still runs. Cancellation and a spent request deadline are not in
# this set: those abort the whole request. A ladder that never leaves this set
# still raises the original ModelResponseError, so a sole incomplete provider
# does not accept partial JSON.
_RUNG_RESPONSE_CODES = frozenset({"incomplete", "response_too_large"})
_dead_until: dict[str, float] = {}
_dead_clock = time.monotonic


def _rung_slice(remaining: float, live: int) -> float:
    live = max(1, live)
    return max(0.001, remaining / live, remaining - _FALLBACK_RESERVE_S * (live - 1))


def _extend_fallback_deadline(state: AttemptState, live: int) -> float:
    """Give each remaining rung MIN_FALLBACK_SLICE_S after a rejected draft.

    The success path does not call this, so an accepted draft still finishes
    inside the original read_timeout. The extension is only the shortfall.
    """
    live = max(1, live)
    needed = MIN_FALLBACK_SLICE_S * live
    remaining = state.deadline - state.clock()
    if remaining < needed:
        state.deadline = state.clock() + needed
        remaining = needed
    return remaining


def _fallback_slice(remaining: float, live: int) -> float:
    """Current rung's slice, leaving MIN_FALLBACK_SLICE_S for each later rung."""
    live = max(1, live)
    reserved = MIN_FALLBACK_SLICE_S * (live - 1)
    current = remaining - reserved
    if current < MIN_FALLBACK_SLICE_S:
        current = remaining / live
    return max(0.001, min(remaining, current))


def _defer_busy_provider(queue, position, state, name, model, lock_wait) -> None:
    """Retry a busy provider after the other rungs, waiting for its lock that time.

    The retry still runs ahead of a pending last-resort rung.
    """
    if state is not None:
        state.seen.discard((name, model))
    if lock_wait != _BUSY_PROBE_SECONDS:
        return
    last_resort = next((index for index in range(position, len(queue))
                        if queue[index][0] == LAST_RESORT_PROVIDER), len(queue))
    queue.insert(last_resort, (name, _DEFERRED_LOCK_WAIT_SECONDS))


def _rung_dead(name: str) -> bool:
    until = _dead_until.get(name)
    return until is not None and until > _dead_clock()


def _note_provider_cooldown(name: str, status: int, body_text: str, env: Mapping[str, str]) -> bool:
    """Record a cooldown for a spent quota or a reset-naming 429.

    Returns True when the failure is an exhausted quota, so the rung's other
    models (same account) are not tried. A bare 429 records nothing: the next
    document or oneshot may try the rung again.
    """
    seconds = provider_cooldown.reset_seconds(body_text, None)
    if provider_cooldown.is_quota_exhausted(body_text):
        provider_cooldown.note_quota(name, seconds, env)
        return True
    if status == 429 and seconds is not None:
        provider_cooldown.note(name, seconds, env)
    return False


def _last_resort_last(order: Sequence[str]) -> tuple[str, ...]:
    """Cerebras is the last resort: nothing runs after it, whatever the caller passed."""
    rest = tuple(name for name in order if name != LAST_RESORT_PROVIDER)
    return rest + ((LAST_RESORT_PROVIDER,) if LAST_RESORT_PROVIDER in order else ())


# Subscription OAuth rungs whose credential the subscription-token daemon can
# refresh in place (scripts.subscription_tokens PROVIDERS keys).
_REFRESHABLE_SUBSCRIPTIONS = frozenset({"anthropic", "codex", "grok", "antigravity"})
_EXPIRED_TOKEN_MARKERS = (
    "token has expired",
    "token expired",
    "expired token",
    "token is expired",
    "re-authenticate",
    "invalid_token",
)


def _is_expired_subscription_token(name: str, auth: "AuthMaterial", status: int, body: str) -> bool:
    if status != 401 or auth.kind != "subscription" or name not in _REFRESHABLE_SUBSCRIPTIONS:
        return False
    lowered = (body or "").lower()
    return any(marker in lowered for marker in _EXPIRED_TOKEN_MARKERS)


def _refresh_subscription_token(name: str) -> None:
    """Best-effort in-band refresh of one subscription credential.

    Runs the same ``subscription_tokens`` pass the 30min timer runs, scoped to
    one provider and under its run lock. If the timer is mid-run the lock is
    held and this is a no-op; the caller re-reads the credential either way.
    Never raises: a failed refresh just means the retry fails too.
    """
    try:
        import subscription_tokens  # type: ignore  # PYTHONPATH=scripts (units)
    except ImportError:
        try:
            from scripts import subscription_tokens  # type: ignore
        except ImportError:
            logger.warning("subscription refresh unavailable: module not importable")
            return
    try:
        # No push login from the request path (it can block for minutes and
        # needs Joe), and no service heartbeat: a one-provider pass must not
        # overwrite the timer's fleet-wide health row.
        runtime = subscription_tokens.Runtime(
            login=lambda *_a, **_k: False,
            heartbeat=lambda *_a, **_k: None,
        )
        subscription_tokens.run("once", [name], runtime)
    except Exception as exc:  # noqa: BLE001 - refresh is best-effort
        logger.warning("subscription refresh provider=%s failed: %s", name, type(exc).__name__)


def _run_ladder(
    *,
    env: Mapping[str, str],
    post: Callable[..., Any],
    kind: str,
    log_prefix: str,
    call_provider: Callable[[str, AuthMaterial, str], tuple[int, str, Any]],
    parse_success: Callable[[str, dict[str, Any]], Any],
    model_override: str | None = None,
    providers: Sequence[str] | None = None,
    nvidia_vision: bool = False,
    refresh_token: Callable[[str], None] | None = None,
) -> tuple[Any, str, str, str, tuple[str, ...]]:
    state = _ATTEMPT_STATE.get()
    refresh_token = refresh_token or (state.refresh if state else None) or _refresh_subscription_token
    # A continuation already recorded the rejected winner in seen. A fresh
    # request starts empty and only reserves fallback time after a rejection.
    rejected_draft = state is not None and bool(state.seen)
    attempted: list[str] = []
    skipped: list[str] = []
    order = _last_resort_last(providers or MODEL_LADDER_ORDER)
    keyed = {name for name in order if name != "cursor" and _auth_for(name, env) is not None}

    queue = [(name, _BUSY_PROBE_SECONDS) for name in order]
    position = 0
    last_response_error: ModelResponseError | None = None

    def note_response_failure(exc: ModelResponseError, model: str) -> bool:
        nonlocal last_response_error
        if exc.code not in _RUNG_RESPONSE_CODES:
            return False
        last_response_error = exc
        attempted.append(f"{name}:{exc.code}")
        # The detail carries only fixed text, an enumerated stop_reason and
        # token counts (see parse_success), never model output.
        logger.warning(
            "%s provider=%s model=%s failed %s detail=%s",
            log_prefix, name, model, exc.code, str(exc)[:240],
        )
        return True

    while position < len(queue):
        name, lock_wait = queue[position]
        position += 1
        if name == "cursor":
            skipped.append("cursor:unwired")
            logger.info("%s skip provider=cursor reason=unwired", log_prefix)
            continue
        auth = _auth_for(name, env)
        if auth is None and _expired_grant(name, env):
            # Without this a host with no renewal timer (the Mac gateway)
            # never renews: an expired grant is never sent, so never 401s.
            refresh_token(name)
            auth = _auth_for(name, env)
            if auth is None:
                attempted.append(f"{name}:token_refresh_pending")
                logger.warning("%s provider=%s grant expired; renewal requested", log_prefix, name)
                continue
        if auth is None:
            skipped.append(f"{name}:no_key")
            continue
        if provider_cooldown.rate_limited(name, env):
            attempted.append(f"{name}:rate_limited_cooldown")
            logger.warning(
                "%s provider=%s skipped: rate-limit cooldown; no request sent",
                log_prefix,
                name,
            )
            continue
        logger.info(
            "%s try provider=%s auth=%s mechanism=%s",
            log_prefix,
            name,
            auth.kind,
            auth.mechanism,
        )
        models = _models_for_attempt(
            name, env, kind=kind, model_override=model_override, nvidia_vision=nvidia_vision,
            auth_kind=auth.kind,
        )
        provider_won = False
        refreshed_once = False
        won_model = ""
        won_parsed: Any = None
        won_text = ""
        rung_start = len(attempted)
        limiter = _nvidia_limiter(env, post) if name == "nvidia" else None
        for model in models:
            if state is not None:
                if (name, model) in state.seen:
                    skipped.append(f"{name}:already_attempted")
                    continue
                state.attempt_deadline = None
                remaining = state.deadline - state.clock()
                live = sum(1 for candidate, _wait in queue[position:]
                           if candidate in keyed and not _rung_dead(candidate)
                           and not provider_cooldown.rate_limited(candidate, env))
                if rejected_draft:
                    remaining = _extend_fallback_deadline(state, live + 1)
                    state.slice_seconds = _fallback_slice(remaining, live + 1)
                else:
                    state.slice_seconds = _rung_slice(remaining, live + 1)
                state.attempt_deadline = state.clock() + state.slice_seconds
                scoped_timeout(300.0)
                state.seen.add((name, model))
            if limiter is not None and not acquire_model_slot(limiter, _nvidia_max_wait(env)):
                attempted.append(f"{name}:rate_limited_local")
                logger.warning(
                    "%s provider=%s skipped: NVIDIA rate budget spent or paused; "
                    "no request sent",
                    log_prefix,
                    name,
                )
                break
            try:
                status, raw, payload = _invoke_provider(
                    call_provider, name, auth, model, lock_wait=lock_wait
                )
            except ModelResponseError as exc:
                if note_response_failure(exc, model):
                    continue
                raise
            except RuntimeError as exc:
                code = str(exc) or "network"
                attempted.append(f"{name}:{code}")
                logger.warning(
                    "%s provider=%s model=%s failed %s", log_prefix, name, model, code
                )
                if code == _PROVIDER_BUSY:
                    _defer_busy_provider(queue, position, state, name, model, lock_wait)
                    break
                continue

            body_text = raw if isinstance(raw, str) else ""
            if not refreshed_once and _is_expired_subscription_token(
                name, auth, status, body_text
            ):
                # Expired OAuth access token: refresh once in-band, reload the
                # credential, and retry this model once before falling through.
                refreshed_once = True
                logger.warning(
                    "%s provider=%s model=%s auth=subscription token expired; "
                    "refreshing and retrying once",
                    log_prefix,
                    name,
                    model,
                )
                attempted.append(f"{name}:token_expired_refreshed")
                refresh_token(name)
                fresh = _auth_for(name, env)
                if fresh is None or (fresh.token, fresh.account_id) == (auth.token, auth.account_id):
                    # The gateway refresh is asynchronous (a queued job); the
                    # credential on disk is still the expired one. Resending
                    # it is a guaranteed 401, and every model on this rung
                    # shares it: move to the next rung.
                    attempted.append(f"{name}:token_refresh_pending")
                    logger.warning(
                        "%s provider=%s refresh pending; stale token not resent",
                        log_prefix,
                        name,
                    )
                    break
                auth = fresh
                try:
                    status, raw, payload = _invoke_provider(call_provider, name, auth, model)
                except ModelResponseError as exc:
                    if note_response_failure(exc, model):
                        continue
                    raise
                except RuntimeError as exc:
                    code = str(exc) or "network"
                    attempted.append(f"{name}:{code}")
                    logger.warning(
                        "%s provider=%s model=%s failed %s", log_prefix, name, model, code
                    )
                    continue
                body_text = raw if isinstance(raw, str) else ""
            if limiter is not None:
                if status == 429:
                    limiter.note_429(None)
                elif status in (401, 403):
                    limiter.note_auth_failure(status)
                elif status == 200:
                    limiter.note_success()
            if name == "nvidia" and status in (401, 403):
                logger.error(
                    "%s NVIDIA AUTHORIZATION FAILED status=%s model=%s: key refused or "
                    "temporarily blocked; not retried body=%r",
                    log_prefix,
                    status,
                    model,
                    _body_snippet(body_text),
                )
            if payload is None or _is_hard_fail(status, payload):
                failure_text = _error_envelope(payload) if status == 200 else body_text
                code = _classify_http_failure(status, failure_text)
                attempted.append(f"{name}:{code}")
                logger.warning(
                    "%s provider=%s model=%s auth=%s failed %s status=%s body=%r",
                    log_prefix,
                    name,
                    model,
                    auth.kind,
                    code,
                    status,
                    _body_snippet(body_text) if status != 200 else "",
                )
                if _note_provider_cooldown(name, status, failure_text, env) or status == 429:
                    break
                continue

            if not isinstance(payload, dict):
                attempted.append(f"{name}:unparseable")
                rejected_draft = True
                logger.warning(
                    "%s provider=%s model=%s unparseable", log_prefix, name, model
                )
                continue

            try:
                parsed, text = parse_success(name, payload)
            except ModelResponseError as exc:
                if note_response_failure(exc, model):
                    continue
                raise
            except (ValueError, TypeError, KeyError):
                attempted.append(f"{name}:unparseable")
                rejected_draft = True
                logger.warning(
                    "%s provider=%s model=%s unparseable", log_prefix, name, model
                )
                continue

            if parsed is None:
                attempted.append(f"{name}:unparseable")
                rejected_draft = True
                logger.warning(
                    "%s provider=%s model=%s unparseable", log_prefix, name, model
                )
                continue

            provider_won = True
            won_model = model
            won_parsed = parsed
            won_text = text
            break

        rung_codes = [entry.split(":", 1)[1] for entry in attempted[rung_start:]]
        if provider_won:
            _dead_until.pop(name, None)
            provider_cooldown.clear(name, env)
        elif rung_codes and all(code in _DEAD_RUNG_CODES for code in rung_codes):
            _dead_until[name] = _dead_clock() + _DEAD_RUNG_TTL_S
        if provider_won:
            logger.info(
                "%s won provider=%s model=%s auth=%s",
                log_prefix,
                name,
                won_model,
                auth.kind,
            )
            return (
                won_parsed,
                won_text,
                name,
                won_model,
                tuple(attempted + [f"{name}:ok"]),
            )

    tried = " ".join(attempted) or "none"
    skip = " ".join(skipped) or "none"
    if (
        last_response_error is not None
        and attempted
        and all(entry.split(":", 1)[-1] in _RUNG_RESPONSE_CODES for entry in attempted)
    ):
        raise last_response_error
    if not attempted:
        raise ModelLadderExhausted(
            f"Model ladder exhausted: no keyed provider. "
            f"order={' -> '.join(MODEL_LADDER_ORDER)}; skipped={skip}."
        )
    raise ModelLadderExhausted(
        f"Model ladder exhausted after trying every keyed provider. "
        f"tried={tried}; skipped={skip}."
    )


def extract_via_vision(
    png_bytes: bytes,
    prompt: str,
    *,
    env: Mapping[str, str] | None = None,
    post: Callable[..., Any] | None = None,
    max_response_bytes: int = 2_000_000,
) -> VisionResult:
    src = env if env is not None else os.environ
    sender = post or _default_post
    b64 = base64.b64encode(png_bytes).decode("utf-8")

    def call_provider(name: str, auth: AuthMaterial, model: str) -> tuple[int, str, Any]:
        return _call_vision_provider(name, auth, model, b64, prompt, sender, max_response_bytes=max_response_bytes)

    def parse_success(name: str, payload: dict[str, Any]) -> tuple[Any, str]:
        text = _extract_text(name, payload)
        rows = parse_json_rows(text)
        return rows, text

    parsed, _text, provider, model, attempted = _run_ladder(
        env=src,
        post=sender,
        kind="vision",
        log_prefix="vision",
        call_provider=call_provider,
        parse_success=parse_success,
        nvidia_vision=True,
    )
    return VisionResult(
        rows=parsed,
        provider=provider,
        model=model,
        attempted=attempted,
    )


def complete_multimodal_json(
    instruction: str,
    images: Sequence[tuple[str, Path | bytes]] = (),
    *,
    system: str = "",
    env: Mapping[str, str] | None = None,
    post: Callable[..., Any] | None = None,
    model_override: str | None = None,
    max_tokens: int = 6000,
    stream_anthropic: bool = True,
    read_timeout: float = 120.0,
    max_response_bytes: int = 2_000_000,
    require_end_turn: bool = True,
    accept: Callable[[Any], bool] | None = None,
    log_prefix: str = "research",
    providers: Sequence[str] | None = None,
) -> LadderResult:
    """Run multimodal JSON completion through the shared ladder."""
    src = env if env is not None else os.environ
    sender = post or _default_post
    labeled_b64 = _labeled_images_to_b64(images)

    def call_provider(name: str, auth: AuthMaterial, model: str) -> tuple[int, str, Any]:
        use_stream = stream_anthropic and name == "anthropic"
        return _call_text_provider(
            name,
            auth,
            model,
            system,
            instruction,
            labeled_b64,
            sender,
            max_tokens=max_tokens,
            stream_anthropic=use_stream,
            read_timeout=read_timeout,
            max_response_bytes=max_response_bytes,
            env=src,
        )

    def parse_success(name: str, payload: dict[str, Any]) -> tuple[Any, str]:
        if require_end_turn and name == "anthropic" and payload.get("stop_reason") != "end_turn":
            reason = payload.get("stop_reason")
            safe_reason = "missing" if reason is None else "other"
            if reason in ("max_tokens", "stop_sequence", "tool_use", "pause_turn",
                          "refusal", "model_context_window_exceeded"):
                safe_reason = reason
            usage = payload.get("usage")
            usage = usage if isinstance(usage, dict) else {}
            counts = []
            for key in ("input_tokens", "output_tokens"):
                value = usage.get(key)
                counts.append(str(value) if type(value) is int and 0 <= value <= 1_000_000_000
                              else "unknown")
            raise ModelResponseError(
                "incomplete",
                "Research reviewer did not finish a complete response "
                f"(stop_reason={safe_reason}; input_tokens={counts[0]}; output_tokens={counts[1]})",
            )
        text = _extract_text(name, payload)
        obj = parse_json_object(text)
        if obj is not None and accept is not None and not accept(obj):
            return None, text
        return obj, text

    parsed, text, provider, model, attempted = _run_ladder(
        env=src,
        post=sender,
        kind="text",
        log_prefix=log_prefix,
        call_provider=call_provider,
        parse_success=parse_success,
        model_override=model_override,
        nvidia_vision=bool(labeled_b64),
        providers=providers,
    )
    return LadderResult(
        data=parsed,
        text=text,
        provider=provider,
        model=model,
        attempted=attempted,
    )






def complete_text_json(
    instruction: str,
    *,
    system: str = "",
    env: Mapping[str, str] | None = None,
    post: Callable[..., Any] | None = None,
    model_override: str | None = None,
    max_tokens: int = 800,
    read_timeout: float = 30.0,
    max_response_bytes: int = 2_000_000,
    require_end_turn: bool = False,
    accept: Callable[[Any], bool] | None = None,
    log_prefix: str = "text",
    providers: Sequence[str] | None = None,
) -> LadderResult:
    """Text-only JSON completion through the shared ladder. Cerebras is last."""
    return complete_multimodal_json(
        instruction,
        images=(),
        system=system,
        env=env,
        post=post,
        model_override=model_override,
        max_tokens=max_tokens,
        stream_anthropic=True,
        read_timeout=read_timeout,
        max_response_bytes=max_response_bytes,
        require_end_turn=require_end_turn,
        accept=accept,
        log_prefix=log_prefix,
        providers=providers,
    )


def subscription_auth(name: str, env: Mapping[str, str] | None = None) -> AuthMaterial | None:
    """Resolved credential for one provider under the subscriptions-only policy.

    The public seam for scripts that call a provider directly instead of
    running the whole ladder (CTA share copy, X search, catalog refresh): the
    subscription grant or None. Prepaid keys are never returned.
    """
    return _auth_for(name, os.environ if env is None else env)


def anthropic_request_headers(auth: AuthMaterial) -> dict[str, str]:
    """Messages-API headers for a resolved Anthropic credential."""
    return _anthropic_headers(auth.token, subscription=auth.kind == "subscription")


def anthropic_request_system(auth: AuthMaterial, system: str) -> Any:
    """`system` field for a resolved Anthropic credential (identity block first on a grant)."""
    return _anthropic_system(system, subscription=auth.kind == "subscription")


__all__ = [
    "MODEL_LADDER_ORDER",
    "MODEL_LADDER_TIERS",
    "AuthMaterial",
    "LadderResult",
    "ModelLadderExhausted",
    "VisionResult",
    "accept_distill_payload",
    "accept_tags_payload",
    "anthropic_request_headers",
    "anthropic_request_system",
    "complete_multimodal_json",
    "complete_text_json",
    "extract_via_vision",
    "parse_json_object",
    "parse_json_rows",
    "safe_error_message",
    "subscription_auth",
    "wired_providers",
]
