"""Provider-contract and point-in-time regressions. No live provider access."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
import json
from unittest.mock import Mock

import pytest

from clients.uw_advanced_client import UWAdvancedClient, decimal_string, display_futures_price
from clients.uw_client import UWAuthError, UWNotFoundError, UWRateLimitError
from uw_research import collect_research, read_research
from utils.atomic_io import atomic_save

NOW = datetime(2026, 10, 21, 16, 0, tzinfo=timezone.utc)


class FakeClient:
    def __init__(self, overrides=None):
        self.overrides = overrides or {}
        self.calls = []

    def __getattr__(self, name):
        def call(*args, **kwargs):
            self.calls.append((name, args, kwargs))
            value = self.overrides.get(name, {"data": [{"value": "1", "date": "2026-10-20"}]})
            if isinstance(value, Exception):
                raise value
            return value(*args, **kwargs) if callable(value) else value
        return call


def adapter():
    client = object.__new__(UWAdvancedClient)
    client._get = Mock(return_value={"data": []})
    return client


def test_multileg_route_uses_ticker_filter_and_explicit_24h_iso_bounds():
    client = adapter()
    client.get_multi_leg("sndk", newer_than=NOW - timedelta(hours=24), older_than=NOW, offset=50)
    route, query = client._get.call_args.args
    assert route == "option-trades/multi-leg"
    assert query == {"ticker_symbol": "SNDK", "newer_than": "2026-10-20T16:00:00+00:00", "older_than": NOW.isoformat(), "limit": 50, "offset": 50}


@pytest.mark.parametrize("start,end", [(NOW - timedelta(hours=25), NOW), (NOW, NOW), (NOW.replace(tzinfo=None), NOW)])
def test_multileg_rejects_invalid_window_before_io(start, end):
    client = adapter()
    with pytest.raises(ValueError):
        client.get_multi_leg("SPY", newer_than=start, older_than=end)
    client._get.assert_not_called()


@pytest.mark.parametrize("value", ["../SPY", "AAPL?token=x", "SPY/../QQQ", "", "A" * 30])
def test_untrusted_ticker_cannot_escape_endpoint_or_snapshot_path(value, tmp_path):
    with pytest.raises(ValueError):
        collect_research(value, client=FakeClient(), data_dir=tmp_path)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("value,expected", [("-0.000000000000000123", "-0.000000000000000123"), (Decimal("-3.52"), "-3.52"), ("NaN", None), ("Infinity", None), (True, None), (None, None)])
def test_decimal_normalization_preserves_credit_precision_and_unknowns(value, expected):
    assert decimal_string(value) == expected


def test_raw_cme_price_factor_is_explicit_and_rest_price_untouched(tmp_path):
    assert display_futures_price("123456", "0.01") == "1234.56"
    assert display_futures_price("123456", "-0.01") is None
    fake = FakeClient({"get_futures_blocks": {"data": [{"price": "1234.56", "is_block": True}]}, "get_futures_display_factor": {"data": {"security_id": 123, "symbol": "ESZ6", "display_factor": "0.01"}}})
    result = collect_research("SPY", client=fake, now=NOW, data_dir=tmp_path, sections=["futures"], futures_contract="ESZ6", security_id=123)
    assert result["sections"]["futures"]["data"]["blocks"]["data"][0]["price"] == "1234.56"
    assert "already displayed" in result["sections"]["futures"]["data"]["price_basis"]


def test_multileg_decimal_side_is_not_held_position_direction(tmp_path):
    fake = FakeClient({"get_multi_leg": {"data": [{"id": "strategy-1", "net_price": "-3.52000001", "net_delta": "-0.45"}]},
                       "get_multi_leg_legs": {"data": [{"side": "bid", "delta": "-0.25", "size": 5}]}})
    result = collect_research("SNDK", sections=["multi_leg"], client=fake, now=NOW, data_dir=tmp_path)
    row = result["sections"]["multi_leg"]["data"]["trades"][0]
    assert row["net_price"] == "-3.52000001" and row["debit_credit"] == "credit"
    assert row["position_direction_inferred"] is False
    assert row["legs"][0] == {"side": "bid", "delta": "-0.25", "size": 5}


def test_multileg_paging_bound_and_leg_budget_are_visible(tmp_path):
    fake = FakeClient({"get_multi_leg": lambda *a, **kw: {"data": [{"id": f"s-{kw['offset'] + i}", "net_price": "1.0"} for i in range(50)]},
                       "get_multi_leg_legs": {"data": []}})
    result = collect_research("SPY", sections=["multi_leg"], client=fake, now=NOW, data_dir=tmp_path)
    data = result["sections"]["multi_leg"]["data"]
    assert len(data["trades"]) == 100
    assert data["coverage"]["truncated"] is True
    assert result["status"] == "partial"
    assert [c[2]["offset"] for c in fake.calls if c[0] == "get_multi_leg"] == [0, 50]
    assert sum(c[0] == "get_multi_leg_legs" for c in fake.calls) == 3


def test_denied_entitlement_differs_from_legitimate_empty(tmp_path):
    denied = FakeClient({"get_company_profile": UWAuthError("sensitive body must not leak", status_code=403), "get_options_pulse": {"data": []}})
    result = collect_research("SPY", sections=["company", "pulse"], client=denied, now=NOW, data_dir=tmp_path)
    assert result["sections"]["company"]["state"] == "unavailable"
    assert result["sections"]["company"]["error_code"] == "entitlement_denied"
    assert result["sections"]["pulse"]["state"] == "empty"
    assert "sensitive" not in json.dumps(result)
    assert result["status"] == "partial"


def test_malformed_200_is_not_empty_success(tmp_path):
    fake = FakeClient({"get_company_profile": {"message": "not an observation"}})
    result = collect_research("SPY", sections=["company"], client=fake, now=NOW, data_dir=tmp_path)
    assert result["status"] == "unavailable"
    assert result["sections"]["company"]["error_code"] == "configuration_or_schema_invalid"


def test_failed_refresh_retains_old_observation_without_refreshing_timestamp(tmp_path):
    first = collect_research("SPY", sections=["pulse"], client=FakeClient(), now=NOW, data_dir=tmp_path)
    later = NOW + timedelta(minutes=5)
    result = collect_research("SPY", sections=["pulse"], client=FakeClient({"get_options_pulse": UWRateLimitError("quota", status_code=429)}), now=later, data_dir=tmp_path)
    row = result["sections"]["pulse"]
    assert row["state"] == "stale"
    assert row["observed_at"] == first["sections"]["pulse"]["observed_at"]
    assert row["attempted_at"] == later.isoformat()
    assert row["error_code"] == "rate_limited"
    assert row["data"] == first["sections"]["pulse"]["data"]


def test_section_cadence_skips_fresh_requests_and_expires_on_read(tmp_path):
    collect_research("SPY", sections=["pulse", "company"], client=FakeClient(), now=NOW, data_dir=tmp_path)
    fake = FakeClient()
    result = collect_research("SPY", sections=["pulse", "company"], client=fake, now=NOW + timedelta(seconds=30), data_dir=tmp_path)
    assert result["request_count"] == 0 and fake.calls == []
    result = read_research("SPY", data_dir=tmp_path, now=NOW + timedelta(minutes=5))
    assert result["sections"]["pulse"]["state"] == "stale"
    assert result["sections"]["company"]["state"] == "ok"


def test_request_budget_prevents_unbounded_enrichment_and_marks_remaining(tmp_path):
    fake = FakeClient()
    result = collect_research("SPY", sections=["company", "pulse", "volatility"], client=fake, now=NOW, data_dir=tmp_path, max_requests=1)
    assert len(fake.calls) == 1
    assert result["sections"]["pulse"]["error_code"] == "request_budget_exhausted"
    assert result["sections"]["volatility"]["error_code"] == "request_budget_exhausted"


def test_transcript_requires_explicit_fiscal_quarter_no_guessing(tmp_path):
    fake = FakeClient()
    result = collect_research("SPY", sections=["transcript"], client=fake, now=NOW, data_dir=tmp_path)
    assert result["sections"]["transcript"]["state"] == "unavailable"
    assert fake.calls == []


def test_new_quarter_does_not_reuse_previous_transcript(tmp_path):
    collect_research("SPY", sections=["transcript"], quarter="2026Q1", client=FakeClient(), now=NOW, data_dir=tmp_path)
    fake = FakeClient()
    collect_research("SPY", sections=["transcript"], quarter="2026Q2", client=fake, now=NOW, data_dir=tmp_path)
    assert fake.calls[0][1] == ("SPY", "2026Q2")


def test_snapshot_identity_and_integrity_fail_closed(tmp_path):
    atomic_save(str(tmp_path / "SPY.json"), {"schema": 1, "ticker": "QQQ", "sections": {}})
    assert read_research("SPY", data_dir=tmp_path, now=NOW)["missing"] is True
    (tmp_path / "SPY.json").write_text('{"schema":1,"ticker":"SPY","sections":{"pulse":null}}')
    assert read_research("SPY", data_dir=tmp_path, now=NOW)["missing"] is True


def test_wrappers_use_official_paths_and_query_names():
    client = adapter()
    client.get_spot_exposures_by_expiry_strike("SPY")
    assert client._get.call_args.args == ("stock/SPY/spot-exposures/expiry-strike", {"limit": 100, "page": 0})
    client.get_fx_history("usd", "eur")
    assert client._get.call_args.args == ("forex/history", {"from": "USD", "to": "EUR", "interval": "daily"})
    client.get_analytics("SPY", sliding=True)
    assert client._get.call_args.args[0] == "analytics/sliding"
    assert client._get.call_args.args[1]["window_size"] == 20
    client.get_company_transcript("SPY", "2026Q2")
    assert client._get.call_args.args[0] == "companies/SPY/transcripts/2026Q2"
    client.get_futures_display_factor(123, contract="ESZ6")
    assert client._get.call_args.args == ("futures/display_factors/123", {"symbol": "ESZ6"})


def test_refresh_archives_first_observed_payload_without_overwriting_prior(tmp_path):
    collect_research("SPY", sections=["pulse"], client=FakeClient({"get_options_pulse": {"data": [{"score": "1"}]}}), now=NOW, data_dir=tmp_path)
    collect_research("SPY", sections=["pulse"], client=FakeClient({"get_options_pulse": {"data": [{"score": "2"}]}}), now=NOW + timedelta(minutes=5), data_dir=tmp_path)
    history = sorted((tmp_path / "history" / "SPY").glob("*.json"))
    assert len(history) == 2
    assert json.loads(history[0].read_text())["sections"]["pulse"]["data"]["data"][0]["score"] == "1"
    assert json.loads(history[1].read_text())["sections"]["pulse"]["data"]["data"][0]["score"] == "2"


def test_snapshot_lock_rejects_competing_refresh_before_provider_call(tmp_path, monkeypatch):
    import uw_research
    fake = FakeClient()
    with uw_research._snapshot_lock(tmp_path, "SPY"):
        monkeypatch.setattr(uw_research.time, "monotonic", Mock(side_effect=[0.0, 2.0]))
        with pytest.raises(ValueError, match="already in progress"):
            collect_research("SPY", sections=["pulse"], client=fake, now=NOW, data_dir=tmp_path)
    assert fake.calls == []


def test_archive_has_bounded_retention(tmp_path, monkeypatch):
    import uw_research
    monkeypatch.setattr(uw_research, "MAX_ARCHIVES_PER_TICKER", 2)
    for minute in [0, 5, 10]:
        collect_research("SPY", sections=["pulse"], client=FakeClient(), now=NOW + timedelta(minutes=minute), data_dir=tmp_path)
    history = sorted((tmp_path / "history" / "SPY").glob("*.json"))
    assert len(history) == 2
    assert json.loads(history[0].read_text())["generated_at"] == (NOW + timedelta(minutes=5)).isoformat()


def test_scheduled_cli_hydrates_settings_before_validated_universe(monkeypatch, capsys):
    import uw_research
    import uw_stream.config
    events = []
    def hydrate():
        events.append("hydrate")
        monkeypatch.setenv("RADON_UW_RESEARCH_TICKERS", "SPY,QQQ")
    monkeypatch.setattr(uw_stream.config, "hydrate_settings", hydrate)
    def collect(ticker, **kwargs):
        events.append(ticker)
        return {"status": "ok", "ticker": ticker}
    monkeypatch.setattr(uw_research, "collect_research", collect)
    heartbeat = Mock()
    monkeypatch.setattr(uw_research, "_record_health", heartbeat)
    assert uw_research.main(["--scheduled", "--json"]) == 0
    assert events == ["hydrate", "SPY", "QQQ"]
    heartbeat.assert_called_once_with("ok")
    assert len(json.loads(capsys.readouterr().out)["results"]) == 2


def test_scheduled_cli_records_failed_cycle_without_raw_error(monkeypatch, capsys):
    import uw_research
    import uw_stream.config
    monkeypatch.setattr(uw_stream.config, "hydrate_settings", lambda: None)
    monkeypatch.setenv("RADON_UW_RESEARCH_TICKERS", "../unsafe")
    heartbeat = Mock()
    monkeypatch.setattr(uw_research, "_record_health", heartbeat)
    assert uw_research.main(["--scheduled"]) == 1
    heartbeat.assert_called_once_with("unavailable")
    text = capsys.readouterr().out
    assert json.loads(text)["error_code"] == "research_collection_unavailable"
    assert "../unsafe" not in text


class _ClientBox:
    """Context manager the scheduled CLI uses in place of UWAdvancedClient."""

    def __init__(self, client):
        self.client = client

    def __enter__(self):
        return self.client

    def __exit__(self, *_args):
        return False


def _scheduled_universe(monkeypatch, tmp_path, client, *, seed=True):  # pragma: allowlist secret
    import uw_research
    import uw_stream.config
    monkeypatch.setattr(uw_stream.config, "hydrate_settings", lambda: None)
    monkeypatch.setenv("RADON_UW_RESEARCH_TICKERS", "SPY")
    monkeypatch.setattr(uw_research, "DATA_DIR", tmp_path)
    monkeypatch.setattr(uw_research, "UWAdvancedClient", lambda *a, **k: _ClientBox(client))
    heartbeat = Mock()
    monkeypatch.setattr(uw_research, "_record_health", heartbeat)
    seed_at = datetime.now(timezone.utc) - timedelta(days=2)
    seeded = collect_research("SPY", client=FakeClient(), now=seed_at, data_dir=tmp_path) if seed else None
    return uw_research, heartbeat, seed_at, seeded


def test_scheduled_rate_limit_keeps_observations_and_exits_zero(monkeypatch, capsys, tmp_path):
    """All-section 429 after retained rows must not fail the hourly oneshot.

    2026-10-28 15:07Z: short-TTL sections were already rate limited and the
    daily company and seasonality TTLs expired on the same fire. Every
    section stayed stale/rate_limited, status became unavailable, and main
    returned 1. systemd recorded Result=exit-code with NRestarts=0.
    """
    limited = FakeClient({
        "get_multi_leg": UWRateLimitError("daily quota body", status_code=429),
        "get_options_pulse": UWRateLimitError("daily quota body", status_code=429),
        "get_volatility_context": UWRateLimitError("daily quota body", status_code=429),
        "get_company_profile": UWRateLimitError("daily quota body", status_code=429),
        "get_monthly_seasonality": UWRateLimitError("daily quota body", status_code=429),
    })
    uw_research, heartbeat, seed_at, seeded = _scheduled_universe(monkeypatch, tmp_path, limited)
    assert uw_research.main(["--scheduled", "--json"]) == 0
    heartbeat.assert_called_once_with("partial")
    text = capsys.readouterr().out
    payload = json.loads(text)
    assert payload["status"] == "unavailable"
    assert "daily quota body" not in text
    for name, section in payload["sections"].items():
        assert section["state"] == "stale"
        assert section["error_code"] == "rate_limited"
        assert section["observed_at"] == seeded["sections"][name]["observed_at"]
        assert section["data"] == seeded["sections"][name]["data"]
    assert seeded["sections"]["company"]["observed_at"] == seed_at.isoformat()


def test_scheduled_schema_failure_with_retained_rows_still_exits_one(monkeypatch, capsys, tmp_path):
    class _Malformed:
        def __getattr__(self, _name):
            def call(*_args, **_kwargs):
                return {"message": "not an observation"}
            return call

    uw_research, heartbeat, _seed_at, _seeded = _scheduled_universe(monkeypatch, tmp_path, _Malformed())
    assert uw_research.main(["--scheduled", "--json"]) == 1
    heartbeat.assert_called_once_with("partial")
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "unavailable"
    assert all(section["error_code"] == "configuration_or_schema_invalid" for section in payload["sections"].values())


def test_ticker_refresh_stays_failed_when_every_section_is_rate_limited(monkeypatch, capsys, tmp_path):
    """Operator refresh is `--ticker`, not `--scheduled`.

    POST /uw/research/refresh treats a zero exit as a completed refresh and
    starts the success cooldown (`scripts/api/routes/uw_research.py`). The
    hourly oneshot is the only caller that may exit 0 on an all-section 429.
    The same retained snapshot on `--ticker` must stay exit 1.
    """
    limited = FakeClient({
        "get_multi_leg": UWRateLimitError("daily quota body", status_code=429),
        "get_options_pulse": UWRateLimitError("daily quota body", status_code=429),
        "get_volatility_context": UWRateLimitError("daily quota body", status_code=429),
        "get_company_profile": UWRateLimitError("daily quota body", status_code=429),
        "get_monthly_seasonality": UWRateLimitError("daily quota body", status_code=429),
    })
    uw_research, heartbeat, _seed_at, seeded = _scheduled_universe(monkeypatch, tmp_path, limited)
    assert uw_research.main(["--ticker", "SPY", "--json"]) == 1
    heartbeat.assert_not_called()
    text = capsys.readouterr().out
    payload = json.loads(text)
    assert payload["status"] == "unavailable"
    for name, section in payload["sections"].items():
        assert section["error_code"] == "rate_limited"
        assert section["observed_at"] == seeded["sections"][name]["observed_at"]
    assert "daily quota body" not in text


def test_scheduled_mixed_rate_limit_and_schema_failure_still_exits_one(monkeypatch, capsys, tmp_path):
    mixed = FakeClient({
        "get_multi_leg": UWRateLimitError("daily quota body", status_code=429),
        "get_options_pulse": UWRateLimitError("daily quota body", status_code=429),
        "get_volatility_context": UWRateLimitError("daily quota body", status_code=429),
        "get_company_profile": {"message": "not an observation"},
        "get_monthly_seasonality": UWRateLimitError("daily quota body", status_code=429),
    })
    uw_research, _heartbeat, _seed_at, _seeded = _scheduled_universe(monkeypatch, tmp_path, mixed)
    assert uw_research.main(["--scheduled", "--json"]) == 1
    text = capsys.readouterr().out
    payload = json.loads(text)
    assert payload["status"] == "unavailable"
    assert payload["sections"]["company"]["error_code"] == "configuration_or_schema_invalid"
    assert payload["sections"]["pulse"]["error_code"] == "rate_limited"
    assert "daily quota body" not in text


def test_scheduled_bounded_multileg_truncation_alone_reports_healthy(monkeypatch, capsys, tmp_path):
    """A declared multi-leg page bound is coverage disclosure, not a failed dataset.

    2026-10-29 16:08Z onward: AAPL filled both 50-row pages every cycle and
    every section was ok, yet `coverage.truncated` made status partial and the
    uw-research writer reported ERROR on every hourly run.
    """
    full = FakeClient({"get_multi_leg": lambda *a, **kw: {"data": [{"id": f"s-{kw['offset'] + i}", "net_price": "1.0"} for i in range(50)]},
                       "get_multi_leg_legs": {"data": []}})
    uw_research, heartbeat, _seed_at, _seeded = _scheduled_universe(monkeypatch, tmp_path, full)
    assert uw_research.main(["--scheduled", "--json", "--force"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "partial"
    assert payload["sections"]["multi_leg"]["data"]["coverage"]["truncated"] is True
    heartbeat.assert_called_once_with("ok")


def test_scheduled_volatility_document_is_a_complete_dataset(monkeypatch, capsys, tmp_path):
    """A context document is the observation. Rejecting it leaves every hourly run incomplete."""
    documented = FakeClient({
        "get_volatility_context": {"ticker": "SPY", "date": "2026-12-11", "iv30": 0.2},
    })
    uw_research, heartbeat, _seed_at, _seeded = _scheduled_universe(monkeypatch, tmp_path, documented)
    assert uw_research.main(["--scheduled", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    section = payload["sections"]["volatility"]
    assert section["state"] == "ok"
    assert section["data"] == {"ticker": "SPY", "date": "2026-12-11", "iv30": 0.2}
    assert "error_code" not in section
    heartbeat.assert_called_once_with("ok")


def test_scheduled_missing_company_profile_does_not_fail_the_writer(monkeypatch, capsys, tmp_path):
    """The default universe has no issuer profile. That 404 must not latch the writer error."""
    missing = FakeClient({
        "get_company_profile": UWNotFoundError("absent", status_code=404),
        "get_volatility_context": {"ticker": "SPY", "date": "2026-12-11", "iv30": 0.2},
    })
    uw_research, heartbeat, _seed_at, _seeded = _scheduled_universe(monkeypatch, tmp_path, missing, seed=False)
    assert uw_research.main(["--scheduled", "--json"]) == 0
    text = capsys.readouterr().out
    payload = json.loads(text)
    company = payload["sections"]["company"]
    assert company["state"] == "unavailable"
    assert company["error_code"] == "not_found"
    assert company["data"] is None
    assert payload["sections"]["volatility"]["state"] == "ok"
    assert payload["sections"]["pulse"]["state"] == "ok"
    assert "absent" not in text
    heartbeat.assert_called_once_with("ok")


def test_scheduled_lost_company_profile_stays_incomplete(monkeypatch, capsys, tmp_path):
    missing = FakeClient({"get_company_profile": UWNotFoundError("absent", status_code=404)})
    uw_research, heartbeat, _seed_at, seeded = _scheduled_universe(monkeypatch, tmp_path, missing)
    assert uw_research.main(["--scheduled", "--json"]) == 0
    text = capsys.readouterr().out
    payload = json.loads(text)
    company = payload["sections"]["company"]
    assert company["state"] == "stale"
    assert company["error_code"] == "not_found"
    assert company["data"] == seeded["sections"]["company"]["data"]
    assert "absent" not in text
    heartbeat.assert_called_once_with("partial")


def test_scheduled_pulse_not_found_stays_incomplete(monkeypatch, capsys, tmp_path):
    missing = FakeClient({"get_options_pulse": UWNotFoundError("absent", status_code=404)})
    uw_research, heartbeat, _seed_at, _seeded = _scheduled_universe(monkeypatch, tmp_path, missing, seed=False)
    assert uw_research.main(["--scheduled", "--json"]) == 0
    text = capsys.readouterr().out
    payload = json.loads(text)
    assert payload["sections"]["pulse"]["error_code"] == "not_found"
    assert payload["sections"]["pulse"]["state"] == "unavailable"
    assert "absent" not in text
    heartbeat.assert_called_once_with("partial")


def test_scheduled_profile_denial_stays_incomplete(monkeypatch, capsys, tmp_path):
    denied = FakeClient({"get_company_profile": UWAuthError("secret body", status_code=403)})
    uw_research, heartbeat, _seed_at, _seeded = _scheduled_universe(monkeypatch, tmp_path, denied, seed=False)
    assert uw_research.main(["--scheduled", "--json"]) == 0
    text = capsys.readouterr().out
    payload = json.loads(text)
    assert payload["sections"]["company"]["error_code"] == "entitlement_denied"
    assert payload["sections"]["company"]["state"] == "unavailable"
    assert "secret body" not in text
    heartbeat.assert_called_once_with("partial")


def test_scheduled_unavailable_legs_still_reports_incomplete(monkeypatch, capsys, tmp_path):
    failing = FakeClient({"get_multi_leg": {"data": [{"id": "s-1", "net_price": "1.0"}]},
                          "get_multi_leg_legs": UWRateLimitError("quota", status_code=429)})
    uw_research, heartbeat, _seed_at, _seeded = _scheduled_universe(monkeypatch, tmp_path, failing)
    uw_research.main(["--scheduled", "--json", "--force"])
    heartbeat.assert_called_once_with("partial")


def test_futures_rejects_reassigned_security_id_before_reading_blocks(tmp_path):
    fake = FakeClient({"get_futures_display_factor": {"data": {"security_id": 123, "symbol": "ESU6", "display_factor": "0.01"}}})
    result = collect_research("SPY", sections=["futures"], client=fake, now=NOW, data_dir=tmp_path, futures_contract="ESZ6", security_id=123)
    assert result["sections"]["futures"]["state"] == "unavailable"
    assert len(fake.calls) == 1


def test_failed_new_quarter_cannot_retain_unrelated_transcript(tmp_path):
    collect_research("SPY", sections=["transcript"], quarter="2026Q1", client=FakeClient(), now=NOW, data_dir=tmp_path)
    fake = FakeClient({"get_company_transcript": UWAuthError("denied", status_code=403)})
    result = collect_research("SPY", sections=["transcript"], quarter="2026Q2", client=fake, now=NOW, data_dir=tmp_path)
    section = result["sections"]["transcript"]
    assert len(fake.calls) == 1
    assert section["data"] is None and section["state"] == "unavailable"
    assert section["observed_at"] is None
    assert section["request"] == {"schema": 1, "ticker": "SPY", "section": "transcript", "params": {"quarter": "2026Q2"}}


def test_failed_new_futures_contract_cannot_retain_prior_contract(tmp_path):
    first = FakeClient({"get_futures_display_factor": {"data": {"security_id": 123, "symbol": "ESZ6", "display_factor": "0.01"}}})
    collect_research("SPY", sections=["futures"], futures_contract="ESZ6", security_id=123, client=first, now=NOW, data_dir=tmp_path)
    fake = FakeClient({"get_futures_display_factor": UWRateLimitError("limited", status_code=429)})
    result = collect_research("SPY", sections=["futures"], futures_contract="ESH7", security_id=456, client=fake, now=NOW, data_dir=tmp_path)
    section = result["sections"]["futures"]
    assert len(fake.calls) == 1
    assert section["data"] is None and section["state"] == "unavailable"
    assert section["request"]["params"]["contract"] == "ESH7"
    assert section["request"]["params"]["security_id"] == 456


def test_legacy_unknown_request_identity_requires_refetch_and_cannot_retain(tmp_path):
    old = {"schema": 1, "ticker": "SPY", "sections": {"transcript": {"state": "ok", "data": {"data": "old quarter"}, "observed_at": NOW.isoformat(), "expires_at": (NOW + timedelta(days=1)).isoformat()}}}
    atomic_save(str(tmp_path / "SPY.json"), old)
    fake = FakeClient({"get_company_transcript": UWAuthError("denied", status_code=403)})
    result = collect_research("SPY", sections=["transcript"], quarter="2026Q2", client=fake, now=NOW, data_dir=tmp_path)
    assert len(fake.calls) == 1
    assert result["sections"]["transcript"]["data"] is None
    assert result["sections"]["transcript"]["state"] == "unavailable"


def test_same_canonical_quarter_reuses_only_its_own_fresh_observation(tmp_path):
    collect_research("SPY", sections=["transcript"], quarter="2026Q1", client=FakeClient(), now=NOW, data_dir=tmp_path)
    fake = FakeClient()
    result = collect_research("spy", sections=["transcript"], quarter="2026Q1", client=fake, now=NOW, data_dir=tmp_path)
    assert fake.calls == []
    assert result["sections"]["transcript"]["request"]["ticker"] == "SPY"


def test_fixed_analytics_macro_parameters_are_part_of_cache_identity(tmp_path):
    result = collect_research("SPY", sections=["analytics", "macro"], client=FakeClient(), now=NOW, data_dir=tmp_path)
    analytics = result["sections"]["analytics"]["request"]["params"]
    assert analytics["range"] == "2month" and analytics["sliding_window_size"] == 20
    assert analytics["calculations"] == ["MEAN", "STDDEV", "MAX_DRAWDOWN"]
    assert result["sections"]["macro"]["request"]["params"] == {"indicator": "fed-funds"}
