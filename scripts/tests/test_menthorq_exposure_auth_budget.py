"""PERF-098: exposure reads reuse a live jar token until it expires.

GET /options/exposure/{symbol} constructs a new MenthorQDashboardClient.
A live jar is spent by launching Chromium and calling /api/auth/session.
The cube stays uncached. The access token is valid until its JWT exp, and
a reminted jar or a rejected token must not keep the old exchange.
"""
from __future__ import annotations

import threading
import time

from clients.menthorq_dashboard_client import MenthorQDashboardClient
from tests.test_menthorq_dashboard_client import (
    _Response,
    _exposure_payload,
    _jwt,
    _levels_payload,
    _live_dashboard_jar,
)

_READS = 4


class _CubeSession:
    """Counts data GETs. Not a requests.Session, so both legs share it."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.lock = threading.Lock()

    def get(self, url: str, **_kwargs):
        with self.lock:
            self.calls.append(url)
        if "gamma-levels" in url:
            return _Response(_levels_payload())
        return _Response(_exposure_payload(ticker="MU"))


def _isolate_env(monkeypatch) -> None:
    for name in (
        "MENTHORQ_DASHBOARD_ACCESS_TOKEN",
        "MENTHORQ_USER",
        "MENTHORQ_PASS",
    ):
        monkeypatch.delenv(name, raising=False)


def test_four_fresh_clients_exchange_a_live_jar_once(tmp_path, monkeypatch):
    _isolate_env(monkeypatch)
    jar = _live_dashboard_jar(tmp_path)
    exchanges = {"n": 0}
    token = _jwt()

    def exchange(self):
        exchanges["n"] += 1
        return token

    monkeypatch.setattr(MenthorQDashboardClient, "_token_from_storage_state", exchange)
    sessions = [_CubeSession() for _ in range(_READS)]

    for session in sessions:
        client = MenthorQDashboardClient(
            storage_state_path=jar, http_session=session,
        )
        result = client.fetch_exposure("MU", "eod")
        assert result["symbol"] == "MU"
        assert result["source"] == "menthorq_dashboard"

    assert exchanges["n"] == 1, (
        f"jar exchanges {exchanges['n']} for {_READS} fresh clients (want 1)"
    )
    # The cube is not cached: each read still fetches both provider legs.
    assert sum(len(session.calls) for session in sessions) == _READS * 2


def test_reminted_jar_exchanges_again(tmp_path, monkeypatch):
    _isolate_env(monkeypatch)
    jar = _live_dashboard_jar(tmp_path)
    exchanges = {"n": 0}

    def exchange(self):
        exchanges["n"] += 1
        return _jwt()

    monkeypatch.setattr(MenthorQDashboardClient, "_token_from_storage_state", exchange)
    session = _CubeSession()
    MenthorQDashboardClient(
        storage_state_path=jar, http_session=session,
    ).fetch_exposure("MU", "eod")

    jar.write_text(jar.read_text() + " ")
    jar.chmod(0o600)
    MenthorQDashboardClient(
        storage_state_path=jar, http_session=_CubeSession(),
    ).fetch_exposure("MU", "eod")

    assert exchanges["n"] == 2


def test_expired_jwt_is_not_reused(tmp_path, monkeypatch):
    _isolate_env(monkeypatch)
    jar = _live_dashboard_jar(tmp_path)
    expires_at = int(time.time()) + 3600
    exchanges = {"n": 0}

    def exchange(self):
        exchanges["n"] += 1
        # The second mint must still be live under the patched clock.
        return _jwt(expires_at=expires_at + (7200 if exchanges["n"] > 1 else 0))

    monkeypatch.setattr(MenthorQDashboardClient, "_token_from_storage_state", exchange)
    MenthorQDashboardClient(
        storage_state_path=jar, http_session=_CubeSession(),
    ).fetch_exposure("MU", "eod")

    monkeypatch.setattr(time, "time", lambda: expires_at + 1)
    MenthorQDashboardClient(
        storage_state_path=jar, http_session=_CubeSession(),
    ).fetch_exposure("MU", "eod")

    assert exchanges["n"] == 2


def test_rejected_token_is_not_replayed_from_the_cache(tmp_path, monkeypatch):
    _isolate_env(monkeypatch)
    jar = _live_dashboard_jar(tmp_path)
    token = _jwt()
    exchanges = {"n": 0}

    def exchange(self):
        exchanges["n"] += 1
        return token

    monkeypatch.setattr(MenthorQDashboardClient, "_token_from_storage_state", exchange)

    class _RejectOnce:
        def __init__(self) -> None:
            self.seen = 0

        def get(self, url: str, **kwargs):
            self.seen += 1
            if kwargs["headers"]["Authorization"] == f"Bearer {token}":
                return _Response({}, status_code=401)
            if "gamma-levels" in url:
                return _Response(_levels_payload())
            return _Response(_exposure_payload())

    first = _CubeSession()
    MenthorQDashboardClient(
        storage_state_path=jar, http_session=first,
    ).fetch_exposure("MU", "eod")
    assert exchanges["n"] == 1

    rejected = _RejectOnce()
    client = MenthorQDashboardClient(
        storage_state_path=jar,
        username="u",
        password="p",
        http_session=rejected,
    )
    monkeypatch.setattr(
        client, "_bootstrap_dashboard_session",
        lambda: _jwt(expires_at=int(time.time()) + 7200),
    )
    assert client.fetch_exposure("MU", "eod")["symbol"] == "MU"
    # The cached exchange is dropped on 401. Recovery mints once more, then
    # bootstraps, and does not send the rejected token again after that.
    assert exchanges["n"] == 2
    assert rejected.seen >= 2
