"""Offline tests for the scheduled Spool evaluation job."""
from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from research import spool_eval_job as job


FORECAST_AT = "2026-12-30T06:30:00Z"
SETTLED_YES = {
    "closed": True,  # pragma: allowlist secret
    "outcomes": '["Yes", "No"]',
    "outcomePrices": '["1", "0"]',
    "endDate": "2026-12-30T21:00:00Z",
    "closedTime": "2026-12-31 02:15:37.018211+00",
}
OPEN = {"closed": False, "outcomes": '["Yes", "No"]', "outcomePrices": '["0.6", "0.4"]'}


def save_forecast(root, market_id, *, completed_at=FORECAST_AT):
    dest = root / market_id
    (dest / "spool-run").mkdir(parents=True)
    (dest / "capture.json").write_text(
        json.dumps({"mode": "infer", "markets": [{"id": market_id, "question": "Q?", "midpoint": 0.5}]}),
        encoding="utf-8",
    )
    (dest / "spool-run" / "agents.jsonl").write_text('{"final": {"p": 80}, "solo": {"p": 60}}\n', encoding="utf-8")
    baseline = {"probability": 0.7, "tokens": 10, "runtime_s": 1.0}
    if completed_at:
        baseline["completed_at"] = completed_at
    (dest / "baseline.json").write_text(json.dumps(baseline), encoding="utf-8")
    return dest


class FakePolymarket:
    def __init__(self, markets):
        self.markets = markets
        self.requested = []

    def get_market(self, market_id):
        self.requested.append(market_id)
        live = self.markets[market_id]
        if isinstance(live, Exception):
            raise live
        return live


@pytest.fixture
def empty_discovery(tmp_path, monkeypatch):
    """Runs the job with nothing to discover; any inference call fails the test."""

    def forbidden(name):
        def fail(*_args, **_kwargs):
            raise AssertionError(f"{name} must not run")

        return fail

    health = []
    monkeypatch.setattr(job, "preflight", lambda **k: None)
    monkeypatch.setattr(job.se, "verify_spool_checkout", lambda path: job.PINNED_COMMIT)
    monkeypatch.setattr(job.se, "discover_markets", lambda client, limit=8: [])
    monkeypatch.setattr(job, "record_health", lambda state, error=None: health.append(state))
    for owner, name in ((job, "start_llama"), (job.se, "run_spool"), (job.se, "run_matched_compute")):
        monkeypatch.setattr(owner, name, forbidden(name))

    def run(client):
        return job.run_job(
            out_dir=tmp_path / "out",
            spool_dir=tmp_path / "spool",
            model_path=tmp_path / "model.gguf",
            llama_bin="llama-server",
            client=client,
        )

    return SimpleNamespace(run=run, root=tmp_path / "out", health=health)


def saved_status(root):
    return json.loads((root / "status.json").read_text(encoding="utf-8"))


def test_empty_discovery_scores_a_saved_settled_market_exactly_once(empty_discovery):
    dest = save_forecast(empty_discovery.root, "m1")
    client = FakePolymarket({"m1": SETTLED_YES})

    status = empty_discovery.run(client)

    score = json.loads((dest / "score.json").read_text(encoding="utf-8"))
    assert score["outcome"] == 1
    assert score["probabilities"] == {"swarm": 0.8, "solo": 0.6, "matched_compute": 0.7, "polymarket": 0.5}
    assert status["state"] == "ok"
    assert status["counts"] == {"captured": 1, "scored": 1, "pending": 0, "error": 0}
    assert empty_discovery.health == ["ok"]

    first_bytes = (dest / "score.json").read_bytes()
    with pytest.raises(job.se.EvalError, match="no market"):
        empty_discovery.run(client)
    assert client.requested == ["m1"]
    assert (dest / "score.json").read_bytes() == first_bytes
    assert saved_status(empty_discovery.root)["counts"]["scored"] == 1


def test_counts_separate_scored_pending_and_error(empty_discovery):
    root = empty_discovery.root
    save_forecast(root, "settled")
    save_forecast(root, "open")
    save_forecast(root, "unreachable")
    (root / "models").mkdir()
    status = empty_discovery.run(
        FakePolymarket({"settled": SETTLED_YES, "open": OPEN, "unreachable": RuntimeError("gamma timeout")})
    )
    assert status["counts"] == {"captured": 3, "scored": 1, "pending": 1, "error": 1}
    states = {row["id"]: row for row in status["detail"]["reconciled"]}
    assert states["open"]["state"] == "pending"
    assert "gamma timeout" in states["unreachable"]["error"]


@pytest.mark.parametrize(
    "completed_at, message",
    [
        ("2026-12-30T22:00:00Z", "after the market ended"),
        (None, "no completion time"),
    ],
)
def test_a_forecast_not_proven_pre_close_is_an_error_not_a_score(tmp_path, completed_at, message):
    # 22:00Z is after endDate but before closedTime: the answer was already known.
    dest = save_forecast(tmp_path, "m1", completed_at=completed_at)
    rows = job.reconcile_saved(tmp_path, FakePolymarket({"m1": SETTLED_YES}))
    assert rows[0]["state"] == "error"
    assert message in rows[0]["error"]
    assert not (dest / "score.json").exists()


def test_a_market_settled_without_a_complete_forecast_is_an_error(tmp_path):
    dest = save_forecast(tmp_path, "m1")
    (dest / "baseline.json").unlink()
    rows = job.reconcile_saved(tmp_path, FakePolymarket({"m1": SETTLED_YES}))
    assert rows[0]["state"] == "error"
    assert "without a complete forecast" in rows[0]["error"]


def test_a_corrupt_capture_does_not_stop_the_others(tmp_path):
    save_forecast(tmp_path, "a")
    (tmp_path / "a" / "capture.json").write_text("{", encoding="utf-8")
    save_forecast(tmp_path, "b")
    rows = job.reconcile_saved(tmp_path, FakePolymarket({"b": SETTLED_YES}))
    assert [row["state"] for row in rows] == ["error", "scored"]


def test_an_outcome_still_in_dispute_is_not_confirmed():
    assert job.resolved_outcome({**SETTLED_YES, "umaResolutionStatus": "resolved"}) == 1
    assert job.resolved_outcome({**SETTLED_YES, "umaResolutionStatus": None}) == 1
    for status in ("proposed", "disputed"):
        assert job.resolved_outcome({**SETTLED_YES, "umaResolutionStatus": status}) is None


def test_preflight_skip_still_reconciles_saved_markets(empty_discovery, monkeypatch):
    save_forecast(empty_discovery.root, "m1")
    monkeypatch.setattr(job, "preflight", lambda **k: "skip: free disk 1 is below 2")
    status = empty_discovery.run(FakePolymarket({"m1": SETTLED_YES}))
    assert status["state"] == "skipped"
    assert status["counts"]["scored"] == 1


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
    (dest / "baseline.json").write_text(json.dumps({"probability": 0.6, "completed_at": FORECAST_AT}), encoding="utf-8")
    scored = []
    monkeypatch.setattr(job.se, "score_run", lambda run, outcomes: scored.append(json.loads(Path(outcomes).read_text())))
    state = job.run_market(
        root=root,
        market={"id": "m1", "question": "Will the fixture resolve Yes?", "midpoint": 0.5},
        client=SimpleNamespace(get_market=lambda _id: SETTLED_YES),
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


def test_run_job_continues_after_one_market_fails(tmp_path, monkeypatch):
    out = tmp_path / "spool-eval"
    monkeypatch.setattr(job, "preflight", lambda **k: None)
    monkeypatch.setattr(job.se, "verify_spool_checkout", lambda path: job.PINNED_COMMIT)
    monkeypatch.setattr(job, "record_health", lambda *a, **k: None)
    monkeypatch.setattr(
        job.se,
        "discover_markets",
        lambda client, limit=8: [
            {"id": "bad", "question": "Will NVIDIA (NVDA) fail?", "url": "https://polymarket.com/event/a/b", "midpoint": 0.4},
            {"id": "good", "question": "Will NVIDIA (NVDA) work?", "url": "https://polymarket.com/event/c/d", "midpoint": 0.5},
        ],
    )

    def fake_run_market(*, root, market, client, spool_dir, infer):
        if market["id"] == "bad":
            raise job.se.EvalError("Choose an active binary stock contract with a two-sided quote.")
        dest = root / "good"
        dest.mkdir(parents=True, exist_ok=True)  # pragma: allowlist secret
        (dest / "capture.json").write_text('{"mode":"infer","inference":true,"markets":[]}\n', encoding="utf-8")  # pragma: allowlist secret
        return "inferred"

    monkeypatch.setattr(job, "run_market", fake_run_market)
    status = job.run_job(
        out_dir=out,
        spool_dir=tmp_path / "spool",
        model_path=tmp_path / "model.gguf",
        llama_bin="llama-server",
        client=SimpleNamespace(close=lambda: None),
        start_server=False,  # pragma: allowlist secret
    )
    assert status["state"] == "ok"
    states = {row["id"]: row["state"] for row in status["detail"]["markets"]}
    assert states["bad"] == "error"
    assert states["good"] == "inferred"


def test_run_job_errors_when_no_market_succeeds(tmp_path, monkeypatch):
    out = tmp_path / "spool-eval"
    monkeypatch.setattr(job, "preflight", lambda **k: None)
    monkeypatch.setattr(job.se, "verify_spool_checkout", lambda path: job.PINNED_COMMIT)
    health = []
    monkeypatch.setattr(job, "record_health", lambda state, error=None: health.append(state))
    monkeypatch.setattr(
        job.se,
        "discover_markets",
        lambda client, limit=8: [
            {"id": "bad", "question": "Xi Jinping out before 2027?", "url": "https://polymarket.com/event/x/x", "midpoint": 0.0015},
        ],
    )
    monkeypatch.setattr(
        job,
        "run_market",
        lambda **k: (_ for _ in ()).throw(job.se.EvalError("Choose an active binary stock contract with a two-sided quote.")),
    )
    with pytest.raises(job.se.EvalError, match="no market"):
        job.run_job(
            out_dir=out,
            spool_dir=tmp_path / "spool",
            model_path=tmp_path / "model.gguf",
            llama_bin="llama-server",
            client=SimpleNamespace(close=lambda: None),
            start_server=False,  # pragma: allowlist secret
        )
    saved = json.loads((out / "status.json").read_text(encoding="utf-8"))
    assert saved["state"] == "error"
    assert health == ["error"]


def test_run_market_records_infer_mode(tmp_path, monkeypatch):
    root = tmp_path / "runs"
    monkeypatch.setattr(job.se, "validate_question", lambda q: q)
    monkeypatch.setattr(job.se, "run_spool", lambda **k: {"run_dir": "spool-run"})
    monkeypatch.setattr(
        job.se,
        "run_matched_compute",
        lambda **k: {"probability": 0.5, "tokens": 10, "runtime_s": 0.1, "samples": [50]},
    )
    dest = root / "m1"
    dest.mkdir(parents=True)  # pragma: allowlist secret
    (dest / "spool-run").mkdir()
    (dest / "spool-run" / "agents.jsonl").write_text("{}\n", encoding="utf-8")
    (dest / "spool-run" / "metadata.json").write_text(
        json.dumps({"usage": {"prompt_tokens": 4, "completion_tokens": 1}}),
        encoding="utf-8",
    )
    state = job.run_market(
        root=root,
        market={"id": "m1", "question": "Will NVIDIA (NVDA) close above $140?", "midpoint": 0.5, "url": "https://polymarket.com/event/n/n"},
        client=SimpleNamespace(get_market=lambda _id: {"closed": False}),
        spool_dir=tmp_path / "spool",
        infer=True,  # pragma: allowlist secret
    )
    capture = json.loads((dest / "capture.json").read_text(encoding="utf-8"))
    assert json.loads((dest / "baseline.json").read_text(encoding="utf-8"))["completed_at"]
    assert capture["mode"] == "infer"
    assert capture["inference"] is True  # pragma: allowlist secret
    assert state == "inferred"


def test_retrying_an_unforecast_market_refreshes_its_price(tmp_path, monkeypatch):
    """Otherwise Polymarket is scored on an older price than the swarm read."""
    seen = {}

    def timed_out(**kwargs):
        seen.update(kwargs)
        raise job.se.EvalError("Spool inference timed out")

    monkeypatch.setattr(job.se, "run_spool", timed_out)
    for midpoint in (0.4, 0.6):
        market = {"id": "m1", "question": "Will NVIDIA (NVDA) rise?", "midpoint": midpoint, "url": "https://polymarket.com/event/n/n"}
        with pytest.raises(job.se.EvalError, match="timed out"):
            job.run_market(
                root=tmp_path,
                market=market,
                client=FakePolymarket({}),
                spool_dir=tmp_path / "spool",
                infer=True,  # pragma: allowlist secret
            )

    capture = json.loads((tmp_path / "m1" / "capture.json").read_text(encoding="utf-8"))
    assert capture["markets"][0]["midpoint"] == 0.6
    assert seen["timeout_s"] == job.SPOOL_TIMEOUT_S


def test_a_saved_forecast_keeps_its_captured_price(tmp_path):
    dest = save_forecast(tmp_path, "m1")
    job.run_market(
        root=tmp_path,
        market={"id": "m1", "question": "Q?", "midpoint": 0.9},
        client=FakePolymarket({"m1": OPEN}),
        spool_dir=tmp_path / "spool",
        infer=True,  # pragma: allowlist secret
    )
    assert json.loads((dest / "capture.json").read_text(encoding="utf-8"))["markets"][0]["midpoint"] == 0.5


def test_no_market_starts_after_the_window_and_status_is_still_written(tmp_path, monkeypatch):
    clock = SimpleNamespace(now=0.0)
    started = []

    def slow_market(*, market, **_kwargs):
        started.append(market["id"])
        clock.now += job.NEW_MARKET_WINDOW_S
        return "inferred"

    monkeypatch.setattr(job.time, "monotonic", lambda: clock.now)
    monkeypatch.setattr(job, "preflight", lambda **k: None)
    monkeypatch.setattr(job, "record_health", lambda *a, **k: None)
    monkeypatch.setattr(job.se, "verify_spool_checkout", lambda path: job.PINNED_COMMIT)
    monkeypatch.setattr(job.se, "discover_markets", lambda client, limit: [{"id": "a"}, {"id": "b"}])
    monkeypatch.setattr(job, "run_market", slow_market)

    status = job.run_job(
        out_dir=tmp_path / "out",
        spool_dir=tmp_path / "spool",
        model_path=tmp_path / "model.gguf",
        llama_bin="llama-server",
        client=FakePolymarket({}),
        start_server=False,  # pragma: allowlist secret
    )

    assert started == ["a"]
    assert status["state"] == "ok"


def test_the_unit_outlives_the_last_market_it_may_start():
    unit = (Path(job.__file__).parents[2] / "cloud/services/radon-spool-eval.service").read_text(encoding="utf-8")
    limit = int(re.search(r"^TimeoutStartSec=(\d+)$", unit, re.MULTILINE).group(1))
    assert limit >= job.NEW_MARKET_WINDOW_S + job.SPOOL_TIMEOUT_S + job.BASELINE_ALLOWANCE_S


def test_llama_context_fits_long_spool_rules(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setattr(job.subprocess, "Popen", lambda cmd, **kwargs: seen.update({"cmd": cmd}))
    job.start_llama(tmp_path / "model.gguf", "llama-server")
    assert "-c" in seen["cmd"]
    assert int(seen["cmd"][seen["cmd"].index("-c") + 1]) >= 8192


def test_llama_prompt_cache_fits_the_unit_memory_cap(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setattr(job.subprocess, "Popen", lambda cmd, **kwargs: seen.update({"cmd": cmd}))
    job.start_llama(tmp_path / "model.gguf", "llama-server")
    # Left out, llama.cpp allows 8192 MiB; 0 < limit, since -1 means no limit.
    assert 0 < int(seen["cmd"][seen["cmd"].index("--cache-ram") + 1]) <= 512


def test_llama_server_does_not_inherit_the_service_credentials(tmp_path, monkeypatch):
    for name in list(job.os.environ):
        monkeypatch.delenv(name)
    monkeypatch.setenv("PATH", "/usr/bin")
    monkeypatch.setenv("UW_TOKEN", "withheld")
    seen = {}
    monkeypatch.setattr(job.subprocess, "Popen", lambda cmd, **kwargs: seen.update(kwargs))
    job.start_llama(tmp_path / "model.gguf", "llama-server")
    assert seen["env"] == {"PATH": "/usr/bin"}
