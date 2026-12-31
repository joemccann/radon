"""Offline tests for the scheduled Spool evaluation job."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from research import spool_eval_job as job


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
