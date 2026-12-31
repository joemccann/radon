"""Offline tests for the scheduled Spool evaluation job."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from research import spool_eval_job as job

# The 2026-12-31 oneshot printed this stderr and exited 1. Spool's from_link
# refuses a link that is not an active binary stock contract with a two-sided
# quote. The first generic market must not abort later stock contracts.
_STOCK_REFUSAL = (
    'File "/var/lib/radon/spool/spool/data.py", line 273, in from_link\n'
    "    raise Unavailable(\n"
    '        "Choose an active binary stock contract with a two-sided quote."\n'
    "    )\n"
    "spool.data.Unavailable: Choose an active binary stock contract with a two-sided quote."
)


def _stock_row(market_id, slug, question):
    return {
        "id": market_id,
        "slug": slug,
        "question": question,
        "active": True,  # pragma: allowlist secret
        "closed": False,
        "archived": False,
        "acceptingOrders": True,  # pragma: allowlist secret
        "endDate": "2099-01-01T00:00:00Z",
        "outcomes": ["Yes", "No"],
        "clobTokenIds": ["yes-token", "no-token"],
        "bestBid": 0.42,
        "bestAsk": 0.48,
        "description": "Public resolution text.",
        "volume24hr": 1000,
    }


def test_ineligible_link_does_not_abort_later_stock_contracts(tmp_path, monkeypatch):
    """First generic market is refused; a later stock contract must still run."""
    politics = {
        "id": "race-1",
        "slug": "race",
        "question": "Will the fixture candidate win?",
        "url": "https://polymarket.com/event/election/race",
        "active": True,  # pragma: allowlist secret
        "closed": False,
        "outcomes": ["Yes", "No"],
        "clobTokenIds": ["yes-token", "no-token"],
        "bestBid": 0.40,
        "bestAsk": 0.60,
    }
    nvda = _stock_row("nvda-1", "nvda-close-above-100", "Will NVIDIA (NVDA) close above $100?")
    aapl = _stock_row("aapl-1", "aapl-close-above-100", "Will Apple (AAPL) close above $100?")
    client = MagicMock()
    client.get_markets.return_value = [politics]
    client.get_events.return_value = [{"slug": "nvda-above", "markets": [nvda, aapl]}]
    client.get_midpoint.return_value = 0.45
    client.get_market.return_value = {"closed": False}
    links = []

    def run_spool(**kwargs):
        link = kwargs["link"]
        links.append(link)
        if "aapl-close-above-100" not in link:
            raise job.se.EvalError(_STOCK_REFUSAL)
        return {"run_dir": str(kwargs["out_dir"])}

    monkeypatch.setattr(job, "preflight", lambda **_k: None)
    monkeypatch.setattr(job.se, "verify_spool_checkout", lambda _path: "pinned")
    monkeypatch.setattr(job.se, "run_spool", run_spool)
    health = []
    monkeypatch.setattr(job, "record_health", lambda state, error=None: health.append((state, error)))

    status = job.run_job(
        out_dir=tmp_path / "spool-eval",
        spool_dir=tmp_path / "spool",
        model_path=tmp_path / "model.gguf",
        llama_bin="llama-server",
        client=client,
        start_server=False,
    )

    assert links == [
        "https://polymarket.com/event/nvda-above/nvda-close-above-100",
        "https://polymarket.com/event/nvda-above/aapl-close-above-100",
    ]
    assert "election/race" not in links
    assert status["state"] == "ok"
    assert [row["state"] for row in status["detail"]["markets"]] == ["ineligible", "captured"]
    assert all(state != "error" for state, _error in health)


def _eligible_client():
    row = _stock_row("nvda-1", "nvda-close-above-100", "Will NVIDIA (NVDA) close above $100?")
    client = MagicMock()
    client.get_events.return_value = [{"slug": "nvda-above", "markets": [row]}]
    client.get_market.return_value = {"closed": False}
    return client


def _run_with_spool_error(tmp_path, monkeypatch, message):
    monkeypatch.setattr(job, "preflight", lambda **_k: None)
    monkeypatch.setattr(job.se, "verify_spool_checkout", lambda _path: "pinned")
    monkeypatch.setattr(job.se, "run_spool", lambda **_k: (_ for _ in ()).throw(job.se.EvalError(message)))
    monkeypatch.setattr(job, "record_health", lambda *_a, **_k: None)
    return job.run_job(
        out_dir=tmp_path / "spool-eval",
        spool_dir=tmp_path / "spool",
        model_path=tmp_path / "model.gguf",
        llama_bin="llama-server",
        client=_eligible_client(),
        start_server=False,
    )


def test_spool_upstream_outage_still_fails_the_oneshot(tmp_path, monkeypatch):
    with pytest.raises(job.se.EvalError, match="unavailable"):
        _run_with_spool_error(
            tmp_path,
            monkeypatch,
            "gamma-api.polymarket.com is unavailable. Please retry.",
        )


def test_spool_inference_failure_still_fails_the_oneshot(tmp_path, monkeypatch):
    with pytest.raises(job.se.EvalError, match="inference failed"):
        _run_with_spool_error(tmp_path, monkeypatch, "Spool inference failed")


def test_preflight_skips_when_disk_is_low(tmp_path):
    model = tmp_path / "model.gguf"
    model.write_text("x", encoding="utf-8")
    reason = job.preflight(
        disk_path=tmp_path,
        model_path=model,
        disk_usage=lambda _p: SimpleNamespace(free=1024),
        meminfo_text="MemAvailable: 8000000 kB\n",
    )
    assert reason and reason.startswith("skip: free disk")


def test_preflight_skips_when_ram_is_low(tmp_path):
    model = tmp_path / "model.gguf"
    model.write_text("x", encoding="utf-8")
    reason = job.preflight(
        disk_path=tmp_path,
        model_path=model,
        disk_usage=lambda _p: SimpleNamespace(free=8 * 1024 * 1024 * 1024),
        meminfo_text="MemAvailable: 1000 kB\n",
    )
    assert reason and "RAM" in reason


def test_resolved_outcome_reads_closed_yes_price():
    assert job.resolved_outcome({"closed": False, "outcomes": ["Yes", "No"], "outcomePrices": ["0.4", "0.6"]}) is None
    assert job.resolved_outcome({"closed": True, "outcomes": '["Yes","No"]', "outcomePrices": '["1","0"]'}) == 1  # pragma: allowlist secret
    assert job.resolved_outcome({"closed": True, "outcomes": ["Yes", "No"], "outcomePrices": ["0", "1"]}) == 0  # pragma: allowlist secret


def test_run_market_skips_already_scored(tmp_path, monkeypatch):
    root = tmp_path / "runs"
    dest = root / "m1"
    dest.mkdir(parents=True)  # pragma: allowlist secret
    (dest / "score.json").write_text("{}", encoding="utf-8")
    called = []
    monkeypatch.setattr(job.se, "write_capture", lambda *a, **k: called.append("capture"))
    state = job.run_market(
        root=root,
        market={"id": "m1", "question": "Will the fixture resolve Yes?", "midpoint": 0.5},
        client=SimpleNamespace(get_market=lambda _id: {}),
        spool_dir=tmp_path / "spool",
        infer=True,  # pragma: allowlist secret
    )
    assert state == "skipped"
    assert called == []


def test_run_market_scores_when_polymarket_resolves(tmp_path, monkeypatch):
    root = tmp_path / "runs"
    dest = root / "m1"
    dest.mkdir(parents=True)  # pragma: allowlist secret
    (dest / "capture.json").write_text(json.dumps({"markets": [{"id": "m1", "midpoint": 0.5}]}), encoding="utf-8")
    (dest / "baseline.json").write_text(json.dumps({"probability": 0.6}), encoding="utf-8")
    scored = []
    monkeypatch.setattr(job.se, "score_run", lambda run, outcomes: scored.append(json.loads(Path(outcomes).read_text())))
    state = job.run_market(
        root=root,
        market={"id": "m1", "question": "Will the fixture resolve Yes?", "midpoint": 0.5},
        client=SimpleNamespace(get_market=lambda _id: {"closed": True, "outcomes": ["Yes", "No"], "outcomePrices": ["1", "0"]}),  # pragma: allowlist secret
        spool_dir=tmp_path / "spool",
        infer=False,
    )
    assert state == "scored"
    assert scored == [{"m1": 1}]


def test_job_preflight_skip_writes_status_without_inference(tmp_path, monkeypatch):
    out = tmp_path / "spool-eval"
    monkeypatch.setattr(job, "preflight", lambda **k: "skip: free disk 1 is below 2")
    started = []
    monkeypatch.setattr(job, "start_llama", lambda *a, **k: started.append(1))
    monkeypatch.setattr(job, "record_health", lambda *a, **k: None)
    status = job.run_job(
        out_dir=out,
        spool_dir=tmp_path / "spool",
        model_path=tmp_path / "missing.gguf",
        llama_bin="llama-server",
        client=SimpleNamespace(discover=None),
    )
    assert status["state"] == "skipped"
    assert started == []
    saved = json.loads((out / "status.json").read_text(encoding="utf-8"))
    assert saved["state"] == "skipped"
    assert saved["next_run_at"]


def test_llama_server_does_not_inherit_the_service_credentials(tmp_path, monkeypatch):
    for name in list(job.os.environ):
        monkeypatch.delenv(name)
    monkeypatch.setenv("PATH", "/usr/bin")
    monkeypatch.setenv("UW_TOKEN", "withheld")
    seen = {}
    monkeypatch.setattr(job.subprocess, "Popen", lambda cmd, **kwargs: seen.update(kwargs))
    job.start_llama(tmp_path / "model.gguf", "llama-server")
    assert seen["env"] == {"PATH": "/usr/bin"}
