"""Offline tests for the manual Spool evaluation script.

Every network, subprocess, and model call is mocked. These tests must not
touch Polymarket, a Spool checkout inference run, or any model endpoint.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from research import spool_eval as se

PIN = "7ca885a56ba408444b84cdc7463a742425912a55"
REPO = Path(__file__).resolve().parents[2]


def _market(**overrides):
    row = {
        "id": "7360130",
        "slug": "will-nvidia-nvda-q4-data-center-revenue-be-above-125b",
        "question": "Will NVIDIA (NVDA) Q4 Data Center revenue be above $125B?",
        "active": True,  # pragma: allowlist secret
        "closed": False,
        "archived": False,
        "acceptingOrders": True,  # pragma: allowlist secret
        "endDate": "2027-12-31T00:00:00Z",
        "outcomes": '["Yes", "No"]',
        "clobTokenIds": '["yes-token", "no-token"]',
        "bestBid": 0.49,
        "bestAsk": 0.53,
        "description": "Fixture NVIDIA contract rules.",
        "volume24hr": 100,
    }
    row.update(overrides)
    return row


def _client(markets=None, midpoint=0.51):
    client = MagicMock()
    rows = markets if markets is not None else [_market()]
    client.get_markets.return_value = rows
    client.get_events.return_value = [{"slug": "nvda-event", "markets": rows}]
    client.get_midpoint.return_value = midpoint
    client.__enter__.return_value = client
    client.__exit__.return_value = None
    return client


def _agents_jsonl(path: Path, finals, solos):
    lines = []
    for i, (final_p, solo_p) in enumerate(zip(finals, solos)):
        lines.append(
            json.dumps(
                {
                    "id": f"agent-{i:05d}",
                    "final": {"p": final_p, "text": "final"},
                    "solo": {"p": solo_p, "text": "solo"},
                }
            )
        )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _spool_checkout(tmp_path: Path, head: str = PIN) -> Path:
    checkout = tmp_path / "spool"
    checkout.mkdir()
    subprocess.run(["git", "init"], cwd=checkout, check=True, capture_output=True)  # pragma: allowlist secret
    subprocess.run(
        ["git", "config", "user.email", "eval@example.test"],
        cwd=checkout,
        check=True,  # pragma: allowlist secret
        capture_output=True,  # pragma: allowlist secret
    )
    subprocess.run(
        ["git", "config", "user.name", "Eval"],
        cwd=checkout,
        check=True,  # pragma: allowlist secret
        capture_output=True,  # pragma: allowlist secret
    )
    (checkout / "README").write_text("pin\n", encoding="utf-8")
    subprocess.run(["git", "add", "README"], cwd=checkout, check=True, capture_output=True)  # pragma: allowlist secret
    subprocess.run(
        ["git", "commit", "-m", "pin"],
        cwd=checkout,
        check=True,  # pragma: allowlist secret
        capture_output=True,  # pragma: allowlist secret
    )
    # Tests stub rev-parse rather than rewriting history to the real pin.
    return checkout


# ── dry-run default ────────────────────────────────────────────────


def test_default_mode_is_capture_dry_run(tmp_path, monkeypatch):
    out = tmp_path / "private-eval"
    client = _client()
    ran = []

    monkeypatch.setattr(se, "PolymarketClient", lambda: client)
    monkeypatch.setattr(se, "run_spool", lambda *a, **k: ran.append("spool"))
    monkeypatch.setattr(se, "run_matched_compute", lambda *a, **k: ran.append("baseline"))

    rc = se.main(["--out", str(out), "--discover"])
    assert rc == 0
    assert ran == []
    capture = json.loads((out / "capture.json").read_text(encoding="utf-8"))
    assert capture["mode"] == "dry-run"
    assert capture["inference"] is False
    assert capture["markets"][0]["midpoint"] == pytest.approx(0.51)


def test_infer_flag_is_required_to_run_spool(tmp_path, monkeypatch):
    out = tmp_path / "private-eval"
    called = []
    monkeypatch.setattr(se, "PolymarketClient", lambda: _client())
    monkeypatch.setattr(se, "verify_spool_checkout", lambda path: PIN)
    monkeypatch.setattr(se, "run_spool", lambda *a, **k: called.append(k) or {"ok": True})  # pragma: allowlist secret
    monkeypatch.setattr(
        se,
        "run_matched_compute",
        lambda *a, **k: {"probability": 0.5, "tokens": 10, "runtime_s": 0.1, "samples": [50]},
    )

    link = (
        "https://polymarket.com/event/nvda/"
        "will-nvidia-nvda-q4-data-center-revenue-be-above-125b"
    )
    se.main(["--out", str(out), "--link", link])
    assert called == []

    def fake_spool(*_a, **kwargs):
        called.append(kwargs)
        run = Path(kwargs["out_dir"]) / "spool-run"
        run.mkdir(parents=True, exist_ok=True)  # pragma: allowlist secret
        (run / "metadata.json").write_text(
            json.dumps({"clock_s": 1.0, "usage": {"prompt_tokens": 8, "completion_tokens": 2}}),
            encoding="utf-8",
        )
        (run / "agents.jsonl").write_text(
            json.dumps({"final": {"p": 50}, "solo": {"p": 50}}) + "\n",
            encoding="utf-8",
        )
        return {"ok": True}  # pragma: allowlist secret

    monkeypatch.setattr(se, "run_spool", fake_spool)
    se.main(
        [
            "--out",
            str(out),
            "--link",
            link,
            "--infer",
            "--spool-dir",
            str(tmp_path / "spool"),
        ]
    )
    assert called, " --infer must be present before Spool runs"


# ── agent cap and spool CLI defaults ───────────────────────────────


def test_default_agent_count_is_16():
    args = se.parse_args(["--out", "/tmp/spool-eval-out"])
    assert args.agents == 16
    assert args.slots == se.DEFAULT_SLOTS
    assert args.infer is False


def test_agent_count_hard_cap_is_32():
    with pytest.raises(se.EvalError, match="32"):
        se.validate_agents(33)
    assert se.validate_agents(32) == 32
    assert se.validate_agents(16) == 16


def test_spool_command_always_passes_count_and_slots(tmp_path):
    cmd = se.spool_command(
        spool_dir=tmp_path / "spool",
        out_dir=tmp_path / "run",
        snapshot=tmp_path / "snap.json",
        agents=16,
        slots=2,
        question="Will NVIDIA beat the threshold?",
        notes="Public 10-Q excerpt.",
        python="python",
    )
    assert cmd[:3] == ["python", "-m", "spool.research"]
    assert "--count" in cmd and cmd[cmd.index("--count") + 1] == "16"
    assert "--slots" in cmd and cmd[cmd.index("--slots") + 1] == "2"
    assert "10000" not in cmd
    assert "256" not in cmd


def test_cli_rejects_agents_above_cap(tmp_path):
    with pytest.raises(SystemExit):
        se.parse_args(["--out", str(tmp_path / "out"), "--agents", "33"])


# ── character limits and public notes ──────────────────────────────


def test_question_limit_is_300():
    se.validate_question("Q" * 300)
    with pytest.raises(se.EvalError, match="300"):
        se.validate_question("Q" * 301)


def test_note_limit_is_550():
    se.validate_notes("N" * 550)
    with pytest.raises(se.EvalError, match="550"):
        se.validate_notes("N" * 551)


def test_notes_must_be_short_and_public():
    with pytest.raises(se.EvalError, match="public"):
        se.validate_notes("api_key=sk-secret-value")
    with pytest.raises(se.EvalError, match="public"):
        se.validate_notes("password: hunter2")
    assert se.validate_notes("Company 10-Q filed 2026-11-20.") == "Company 10-Q filed 2026-11-20."


# ── percentage conversion ──────────────────────────────────────────


def test_spool_percentages_convert_to_unit_interval():
    assert se.percent_to_unit(0) == pytest.approx(0.0)
    assert se.percent_to_unit(51) == pytest.approx(0.51)
    assert se.percent_to_unit(100) == pytest.approx(1.0)
    with pytest.raises(se.EvalError):
        se.percent_to_unit(101)
    with pytest.raises(se.EvalError):
        se.percent_to_unit(-1)


def test_swarm_and_solo_means_use_converted_units(tmp_path):
    path = tmp_path / "agents.jsonl"
    _agents_jsonl(path, finals=[40, 60], solos=[20, 80])
    swarm, solo = se.read_swarm_and_solo(path)
    assert swarm == pytest.approx(0.50)
    assert solo == pytest.approx(0.50)


# ── output path refusal ────────────────────────────────────────────


def test_refuses_output_path_inside_the_repo(tmp_path):
    inside = REPO / "data" / "spool-eval-should-refuse"
    with pytest.raises(se.EvalError, match="outside"):
        se.resolve_out_dir(inside, repo_root=REPO)
    with pytest.raises(se.EvalError, match="outside"):
        se.resolve_out_dir(REPO, repo_root=REPO)
    allowed = se.resolve_out_dir(tmp_path / "private", repo_root=REPO)
    assert allowed == (tmp_path / "private").resolve()


def test_cli_refuses_repo_output_path():
    rc = se.main(["--out", str(REPO / "tmp-spool-eval"), "--discover"])
    assert rc != 0
    assert not (REPO / "tmp-spool-eval").exists()


# ── pinned commit ──────────────────────────────────────────────────


def test_pinned_commit_must_match(tmp_path, monkeypatch):
    checkout = _spool_checkout(tmp_path)
    monkeypatch.setattr(se, "git_head", lambda path: "0" * 40)
    with pytest.raises(se.EvalError, match="7ca885a56ba408444b84cdc7463a742425912a55"):
        se.verify_spool_checkout(checkout)

    monkeypatch.setattr(se, "git_head", lambda path: PIN)
    assert se.verify_spool_checkout(checkout) == PIN


def test_infer_refuses_unpinned_checkout(tmp_path, monkeypatch):
    out = tmp_path / "private-eval"
    checkout = _spool_checkout(tmp_path)
    monkeypatch.setattr(se, "PolymarketClient", lambda: _client())
    monkeypatch.setattr(se, "git_head", lambda path: "deadbeef" * 5)
    ran = []
    monkeypatch.setattr(se, "run_spool", lambda *a, **k: ran.append(1))

    rc = se.main(
        [
            "--out",
            str(out),
            "--discover",
            "--infer",
            "--spool-dir",
            str(checkout),
        ]
    )
    assert rc != 0
    assert ran == []


# ── Brier math and matched-compute baseline ────────────────────────


def test_brier_score_is_squared_error():
    assert se.brier_score(0.7, 1) == pytest.approx(0.09)
    assert se.brier_score(0.7, 0) == pytest.approx(0.49)
    assert se.brier_score(1.0, 1) == pytest.approx(0.0)
    assert se.mean_brier([0.7, 0.2], [1, 0]) == pytest.approx((0.09 + 0.04) / 2)


def test_score_reports_four_briers_runtime_and_tokens(tmp_path):
    run = tmp_path / "run"
    run.mkdir()
    _agents_jsonl(run / "agents.jsonl", finals=[80, 60], solos=[40, 40])
    (run / "metadata.json").write_text(
        json.dumps(
            {
                "clock_s": 12.5,
                "usage": {"calls": 4, "prompt_tokens": 100, "completion_tokens": 20},
            }
        ),
        encoding="utf-8",
    )
    (run / "capture.json").write_text(
        json.dumps({"markets": [{"id": "m1", "midpoint": 0.55}]}),
        encoding="utf-8",
    )
    (run / "baseline.json").write_text(
        json.dumps(
            {
                "probability": 0.65,
                "tokens": 120,
                "runtime_s": 3.0,
                "samples": [70, 60],
                "token_budget": 120,
            }
        ),
        encoding="utf-8",
    )
    outcomes = tmp_path / "outcomes.json"
    outcomes.write_text(json.dumps({"m1": 1}), encoding="utf-8")

    report = se.score_run(run, outcomes)
    # swarm mean 70% -> 0.70, outcome 1, brier 0.09
    assert report["brier"]["swarm"] == pytest.approx(0.09)
    # solo mean 40% -> 0.40, brier 0.36
    assert report["brier"]["solo"] == pytest.approx(0.36)
    # matched-compute 0.65, brier 0.1225
    assert report["brier"]["matched_compute"] == pytest.approx(0.1225)
    # midpoint 0.55, brier 0.2025
    assert report["brier"]["polymarket"] == pytest.approx(0.2025)
    assert report["runtime_s"]["swarm"] == pytest.approx(12.5)
    assert report["tokens"]["swarm"] == 120
    assert report["tokens"]["matched_compute"] == 120
    assert report["runtime_s"]["matched_compute"] == pytest.approx(3.0)


def test_matched_compute_uses_swarm_token_budget(monkeypatch):
    def fake_sample(prompt, **kwargs):
        return {"p": 60, "tokens": 40, "text": "sample"}

    monkeypatch.setattr(se, "sample_loopback_model", fake_sample)
    result = se.run_matched_compute(
        question="Will NVIDIA beat the threshold?",
        midpoint=0.51,
        token_budget=120,
        base_url="http://[::1]:8000/v1",
        timeout_s=5,
    )
    assert result["token_budget"] == 120
    assert result["tokens"] >= 120
    assert result["probability"] == pytest.approx(0.60)
    assert len(result["samples"]) == 3


def test_matched_compute_refuses_remote_or_paid_endpoints():
    with pytest.raises(se.EvalError, match="loopback"):
        se.require_loopback_model_url("https://openrouter.ai/api/v1")
    with pytest.raises(se.EvalError, match="loopback"):
        se.require_loopback_model_url("https://api-inference.huggingface.co/v1")
    assert se.require_loopback_model_url("http://[::1]:8000/v1").startswith("http://[::1]")


def test_score_cli_requires_outcomes_and_does_not_call_models(tmp_path, monkeypatch):
    run = tmp_path / "private-eval"
    run.mkdir()
    _agents_jsonl(run / "agents.jsonl", finals=[50], solos=[50])
    (run / "metadata.json").write_text(
        json.dumps({"clock_s": 1.0, "usage": {"prompt_tokens": 8, "completion_tokens": 2}}),
        encoding="utf-8",
    )
    (run / "capture.json").write_text(
        json.dumps({"markets": [{"id": "m1", "midpoint": 0.5}]}),
        encoding="utf-8",
    )
    (run / "baseline.json").write_text(
        json.dumps({"probability": 0.5, "tokens": 10, "runtime_s": 0.2, "samples": [50]}),
        encoding="utf-8",
    )
    outcomes = tmp_path / "outcomes.json"
    outcomes.write_text(json.dumps({"m1": 0}), encoding="utf-8")
    monkeypatch.setattr(se, "sample_loopback_model", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("model")))
    monkeypatch.setattr(se, "run_spool", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("spool")))

    rc = se.main(["--out", str(run), "--score", "--outcomes", str(outcomes)])
    assert rc == 0
    report = json.loads((run / "score.json").read_text(encoding="utf-8"))
    assert report["brier"]["swarm"] == pytest.approx(0.25)
    assert "matched_compute" in report["brier"]


def test_saved_spool_snapshot_is_accepted_without_network(tmp_path, monkeypatch):
    snap = tmp_path / "nvda.json"
    snap.write_text(
        json.dumps(
            {
                "market": {
                    "id": "7360130",
                    "question": "Will NVIDIA (NVDA) Q4 Data Center revenue be above $125B?",
                    "url": "https://polymarket.com/event/nvda/nvda-125b",
                    "token": "yes-token",
                },
                "book": {"market_id": "7360130", "yes": 0.51},
                "history": [],
            }
        ),
        encoding="utf-8",
    )
    client = _client()
    monkeypatch.setattr(se, "PolymarketClient", lambda: client)
    out = tmp_path / "private-eval"
    rc = se.main(["--out", str(out), "--snapshot", str(snap)])
    assert rc == 0
    client.get_markets.assert_not_called()
    capture = json.loads((out / "capture.json").read_text(encoding="utf-8"))
    assert capture["markets"][0]["midpoint"] == pytest.approx(0.51)
    assert (out / "snapshot.json").is_file()


def test_git_head_reads_a_real_checkout(tmp_path):
    checkout = _spool_checkout(tmp_path)
    head = se.git_head(checkout)
    assert len(head) == 40


def test_verify_missing_checkout(tmp_path):
    with pytest.raises(se.EvalError, match="not found"):
        se.verify_spool_checkout(tmp_path / "missing-spool")


def test_link_parser_rejects_non_polymarket_urls():
    with pytest.raises(se.EvalError, match="Polymarket"):
        se.parse_polymarket_link("https://example.com/event/foo/bar")
    with pytest.raises(se.EvalError, match="Polymarket"):
        se.parse_polymarket_link("https://polymarket.com/market/foo")
    event, slug = se.parse_polymarket_link("https://www.polymarket.com/event/nvda-event")
    assert event == "nvda-event"
    assert slug == "nvda-event"


def test_yes_token_falls_back_to_token_field():
    assert se.yes_token_id({"token": "abc"}) == "abc"
    assert se.yes_token_id({}) is None
    assert se.market_url({}) == ""
    assert se.market_url({"slug": "m", "eventSlug": "e"}).endswith("/e/m")


def _stock_market(**overrides):
    row = _market(
        acceptingOrders=True,  # pragma: allowlist secret
        archived=False,
        endDate="2027-12-31T00:00:00Z",
        description="Fixture NVIDIA contract rules.",
        volume24hr=100,
    )
    row.update(overrides)
    return row


def _event(markets, slug="nvda-event"):
    return {"slug": slug, "markets": markets}


def test_discover_skips_long_questions_and_uses_bid_ask(tmp_path):
    long_q = "Q" * 301
    client = _client(
        markets=[
            _stock_market(question=long_q),
            _stock_market(id="2", question="Will NVIDIA (NVDA) beat?", clobTokenIds="not-json"),
        ],
        midpoint=None,
    )
    client.get_midpoint.side_effect = RuntimeError("no book")
    found = se.discover_markets(client)
    assert found == []


def test_discover_rejects_non_stock_and_out_of_band_quotes():
    political = _stock_market(
        id="559651",
        slug="xi-jinping-out-before-2027",
        question="Xi Jinping out before 2027?",
        bestBid=0.001,
        bestAsk=0.002,
    )
    extreme = _stock_market(
        id="low",
        question="Will NVIDIA (NVDA) close above $1?",
        bestBid=0.001,
        bestAsk=0.002,
    )
    wide = _stock_market(
        id="wide",
        question="Will NVIDIA (NVDA) close above $200?",
        bestBid=0.20,
        bestAsk=0.50,
    )
    good = _stock_market(id="ok")
    client = _client()
    client.get_events.return_value = [_event([political, extreme, wide, good])]
    found = se.discover_markets(client, limit=8)
    assert [row["id"] for row in found] == ["ok"]
    assert found[0]["url"].endswith("/nvda-event/will-nvidia-nvda-q4-data-center-revenue-be-above-125b")


def test_discover_limit_applies_after_stock_filter():
    political = [
        _stock_market(id=f"p{i}", question=f"Will candidate {i} win?", bestBid=0.4, bestAsk=0.5)
        for i in range(8)
    ]
    stocks = [
        _stock_market(id="s1", question="Will NVIDIA (NVDA) close above $140?", volume24hr=10),
        _stock_market(id="s2", question="Will Tesla (TSLA) close above $380?", volume24hr=20),
    ]
    client = _client()
    client.get_events.return_value = [_event(political + stocks)]
    found = se.discover_markets(client, limit=2)
    assert [row["id"] for row in found] == ["s2", "s1"]


def test_resolve_link_miss_and_long_question():
    client = _client()
    with pytest.raises(se.EvalError, match="No active"):
        se.resolve_link(client, "https://polymarket.com/event/nvda/missing-slug")
    client = _client(markets=[_market(question="Q" * 301)])
    with pytest.raises(se.EvalError, match="stock contract"):
        se.resolve_link(
            client,
            "https://polymarket.com/event/nvda/will-nvidia-nvda-q4-data-center-revenue-be-above-125b",
        )


def test_read_swarm_rejects_incomplete_rows(tmp_path):
    path = tmp_path / "agents.jsonl"
    path.write_text(json.dumps({"final": {"p": 10}}) + "\n", encoding="utf-8")
    with pytest.raises(se.EvalError, match="solo"):
        se.read_swarm_and_solo(path)
    path.write_text("\n", encoding="utf-8")
    with pytest.raises(se.EvalError, match="no swarm"):
        se.read_swarm_and_solo(path)


def test_validate_helpers_reject_bad_inputs():
    with pytest.raises(se.EvalError):
        se.validate_agents("16")  # type: ignore[arg-type]
    with pytest.raises(se.EvalError):
        se.validate_agents(8)
    with pytest.raises(se.EvalError):
        se.validate_slots(0)
    with pytest.raises(se.EvalError):
        se.validate_slots(5)
    with pytest.raises(se.EvalError, match="required"):
        se.validate_question("  ")
    with pytest.raises(se.EvalError):
        se.percent_to_unit("nope")
    with pytest.raises(se.EvalError):
        se.brier_score(1.2, 1)
    with pytest.raises(se.EvalError):
        se.brier_score(0.2, 0.5)
    with pytest.raises(se.EvalError):
        se.mean_brier([], [])
    with pytest.raises(se.EvalError, match="loopback"):
        se.require_loopback_model_url("")
    with pytest.raises(se.EvalError, match="budget"):
        se.run_matched_compute(
            question="Will NVIDIA beat?",
            midpoint=0.5,
            token_budget=0,
            base_url="http://[::1]:8000/v1",
            timeout_s=1,
        )


def test_spool_command_can_pass_link(tmp_path):
    cmd = se.spool_command(
        spool_dir=tmp_path,
        out_dir=tmp_path / "run",
        snapshot=None,
        agents=16,
        slots=2,
        question="Will NVIDIA beat?",
        notes="",
        python="python",
        link="https://polymarket.com/event/nvda/nvda",
    )
    assert "--link" in cmd
    assert "--snapshot" not in cmd


def test_sample_loopback_model_reads_mocked_loopback(monkeypatch):
    class _Resp:
        def read(self):
            return json.dumps(
                {
                    "choices": [{"message": {"content": '{"p": 44, "text": "ok"}'}}],
                    "usage": {"prompt_tokens": 5, "completion_tokens": 3},
                }
            ).encode()

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return None

    monkeypatch.setattr(se.urllib.request, "urlopen", lambda *a, **k: _Resp())
    row = se.sample_loopback_model(
        "question",
        base_url="http://[::1]:8000/v1",
        timeout_s=2,
    )
    assert row["p"] == 44
    assert row["tokens"] == 8


def test_baseline_request_leaves_the_model_room_to_answer(monkeypatch):
    """Qwen3.5 thinks by default and spent the whole reply on it, returning no text."""
    sent = []

    def refuse(request, **_kwargs):
        sent.append(json.loads(request.data))
        raise se.urllib.error.URLError("captured")

    monkeypatch.setattr(se.urllib.request, "urlopen", refuse)
    with pytest.raises(se.EvalError, match="captured"):
        se.sample_loopback_model("q", base_url="http://[::1]:8000/v1", timeout_s=1)

    assert sent[0]["chat_template_kwargs"] == {"enable_thinking": False}
    assert sent[0]["max_tokens"] == 198
    reply = sent[0]["response_format"]["json_schema"]["schema"]
    assert reply["required"] == ["p", "text"]
    assert reply["properties"]["p"] == {"type": "integer", "minimum": 0, "maximum": 100}


def test_sample_loopback_model_rejects_bad_payload(monkeypatch):
    class _Resp:
        def read(self):
            return json.dumps({"choices": [{"message": {"content": "nope"}}]}).encode()

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return None

    monkeypatch.setattr(se.urllib.request, "urlopen", lambda *a, **k: _Resp())
    with pytest.raises(se.EvalError, match="integer p"):
        se.sample_loopback_model("q", base_url="http://[::1]:8000/v1", timeout_s=1)


def test_run_spool_success_timeout_and_failure(tmp_path, monkeypatch):
    checkout = _spool_checkout(tmp_path)
    monkeypatch.setattr(se, "verify_spool_checkout", lambda path: PIN)
    monkeypatch.setenv("VLLM_BASE_URL", "http://[::1]:8000/v1")
    out = tmp_path / "private"
    out.mkdir()

    def ok_run(*a, **k):
        return SimpleResult(0, "done", "")

    monkeypatch.setattr(se.subprocess, "run", ok_run)
    result = se.run_spool(
        spool_dir=checkout,
        out_dir=out,
        snapshot=tmp_path / "snap.json",
        link="",
        agents=16,
        slots=2,
        question="Will NVIDIA beat?",
        notes="",
        timeout_s=5,
        backend="llama",
        python="python",
    )
    assert result["run_dir"].endswith("spool-run")

    def boom(*a, **k):
        raise se.subprocess.TimeoutExpired(cmd="spool", timeout=1)

    monkeypatch.setattr(se.subprocess, "run", boom)
    with pytest.raises(se.EvalError, match="timed out"):
        se.run_spool(
            spool_dir=checkout,
            out_dir=tmp_path / "private-2",
            snapshot=None,
            link="https://polymarket.com/event/nvda/nvda",
            agents=16,
            slots=2,
            question="Will NVIDIA beat?",
            notes="",
            timeout_s=1,
            backend="llama",
        )

    monkeypatch.setattr(se.subprocess, "run", lambda *a, **k: SimpleResult(1, "", "nope"))
    with pytest.raises(se.EvalError, match="nope"):
        se.run_spool(
            spool_dir=checkout,
            out_dir=tmp_path / "private-3",
            snapshot=None,
            link="",
            agents=16,
            slots=2,
            question="Will NVIDIA beat?",
            notes="",
            timeout_s=1,
            backend="vllm",
        )


def test_run_spool_failure_reports_the_cause_and_logs_the_traceback(tmp_path, monkeypatch, capsys):
    traceback = (
        "Traceback (most recent call last):\n"
        '  File "/var/lib/radon/spool/spool/data.py", line 273, in from_link\n'
        "    raise Unavailable(\n"
        "spool.data.Unavailable: Choose an active binary stock contract with a two-sided quote.\n"
    )
    monkeypatch.setattr(se, "verify_spool_checkout", lambda path: PIN)
    monkeypatch.setenv("VLLM_BASE_URL", "http://[::1]:8000/v1")
    monkeypatch.setattr(se.subprocess, "run", lambda *a, **k: SimpleResult(1, "", traceback))

    with pytest.raises(se.EvalError) as failure:
        se.run_spool(
            spool_dir=_spool_checkout(tmp_path),
            out_dir=tmp_path / "private",
            snapshot=None,
            link="",
            agents=16,
            slots=2,
            question="Will NVIDIA beat?",
            notes="",
            timeout_s=1,
            backend="llama",
        )

    assert str(failure.value) == (
        "spool.data.Unavailable: Choose an active binary stock contract with a two-sided quote."
    )
    assert "line 273, in from_link" in capsys.readouterr().err


def test_failure_cause_reads_through_a_task_group_traceback():
    stderr = (
        "  + Exception Group Traceback (most recent call last):\n"
        "  | ExceptionGroup: unhandled errors in a TaskGroup (1 sub-exception)\n"
        "  +-+---------------- 1 ----------------\n"
        "    | Traceback (most recent call last):\n"
        "    | ValueError: No valid model output for agent-3\n"
        "    +------------------------------------\n"
    )
    assert se.failure_cause(stderr) == "ValueError: No valid model output for agent-3"
    assert se.failure_cause(" \n") == ""


def test_run_spool_child_gets_only_allowlisted_environment(tmp_path, monkeypatch):
    checkout = _spool_checkout(tmp_path)
    monkeypatch.setattr(se, "verify_spool_checkout", lambda path: PIN)
    for name in list(se.os.environ):
        monkeypatch.delenv(name)
    allowed = {"PATH": "/usr/bin", "HOME": "/home/eval", "SPOOL_MODEL": "local-model", "SPOOL_BIN": "/opt/spool/bin"}
    withheld = (
        "UW_TOKEN",
        "OPENROUTER_API_KEY",
        "VLLM_API_KEY",
        "HF_TOKEN",
        "SPOOL_JUDGE_URL",
        "SOME_FUTURE_CREDENTIAL",
    )
    for name, value in allowed.items():
        monkeypatch.setenv(name, value)
    for name in withheld:
        monkeypatch.setenv(name, "withheld")
    monkeypatch.setenv("VLLM_BASE_URL", "http://[::1]:8000/v1/")
    monkeypatch.setenv("PYTHONPATH", "/opt/deps")
    seen = {}

    def capture_run(cmd, **kwargs):
        seen.update(kwargs["env"])
        return SimpleResult(0, "done", "")

    monkeypatch.setattr(se.subprocess, "run", capture_run)
    se.run_spool(
        spool_dir=checkout,
        out_dir=tmp_path / "private",
        snapshot=None,
        link="",
        agents=16,
        slots=2,
        question="Will NVIDIA beat?",
        notes="",
        timeout_s=1,
        backend="llama",
    )
    assert seen == {
        **allowed,
        "PYTHONPATH": f"{checkout}{se.os.pathsep}/opt/deps",
        "VLLM_BASE_URL": "http://[::1]:8000/v1",
    }


class SimpleResult:
    def __init__(self, returncode, stdout, stderr):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def test_score_errors_and_url_outcome(tmp_path):
    run = tmp_path / "run"
    run.mkdir()
    (run / "capture.json").write_text(json.dumps({"markets": []}), encoding="utf-8")
    outcomes = tmp_path / "outcomes.json"
    outcomes.write_text("{}", encoding="utf-8")
    with pytest.raises(se.EvalError, match="no markets"):
        se.score_run(run, outcomes)

    (run / "capture.json").write_text(
        json.dumps({"markets": [{"id": "m1", "url": "https://polymarket.com/x", "midpoint": 0.4}]}),
        encoding="utf-8",
    )
    with pytest.raises(se.EvalError, match="No resolved"):
        se.score_run(run, outcomes)

    _agents_jsonl(run / "agents.jsonl", finals=[40], solos=[40])
    (run / "metadata.json").write_text(json.dumps({"clock_s": 1, "usage": {}}), encoding="utf-8")
    outcomes.write_text(json.dumps({"https://polymarket.com/x": 0}), encoding="utf-8")
    with pytest.raises(se.EvalError, match="baseline"):
        se.score_run(run, outcomes)

    (run / "baseline.json").write_text(
        json.dumps({"probability": 0.4, "tokens": 1, "runtime_s": 0.1}),
        encoding="utf-8",
    )
    report = se.score_run(run, outcomes)
    assert report["brier"]["polymarket"] == pytest.approx(0.16)


def test_cli_error_paths(tmp_path, monkeypatch):
    monkeypatch.setattr(se, "PolymarketClient", lambda: _client(markets=[]))
    rc = se.main(["--out", str(tmp_path / "empty"), "--discover"])
    assert rc != 0

    rc = se.main(["--out", str(tmp_path / "score-missing"), "--score"])
    assert rc != 0

    snap = tmp_path / "snap.json"
    snap.write_text(
        json.dumps(
            {
                "market": {"id": "1", "question": "Will NVIDIA beat?", "url": "https://polymarket.com/event/a/b"},
                "book": {"yes": 0.4},
            }
        ),
        encoding="utf-8",
    )
    rc = se.main(["--out", str(tmp_path / "need-spool"), "--snapshot", str(snap), "--infer"])
    assert rc != 0

    monkeypatch.setattr(se, "discover_markets", lambda client: (_ for _ in ()).throw(RuntimeError("boom")))
    rc = se.main(["--out", str(tmp_path / "boom"), "--discover"])
    assert rc == 1


def test_git_head_error(tmp_path):
    with pytest.raises(se.EvalError, match="HEAD"):
        se.git_head(tmp_path / "not-a-repo")


def test_write_capture_from_embedded_snapshot(tmp_path):
    out = tmp_path / "cap"
    se.write_capture(
        out,
        [{"id": "1", "snapshot": {"market": {"id": "1"}, "book": {"yes": 0.2}, "history": []}}],
    )
    assert (out / "snapshot.json").is_file()


def test_main_module_guard():
    assert callable(se.main)


def test_run_spool_refuses_existing_output(tmp_path, monkeypatch):
    checkout = _spool_checkout(tmp_path)
    monkeypatch.setattr(se, "verify_spool_checkout", lambda path: PIN)
    monkeypatch.setenv("VLLM_BASE_URL", "http://[::1]:8000/v1")
    out = tmp_path / "private"
    run = out / "spool-run"
    run.mkdir(parents=True)  # pragma: allowlist secret
    (run / "agents.jsonl").write_text("{}\n", encoding="utf-8")
    with pytest.raises(se.EvalError, match="already exists"):
        se.run_spool(
            spool_dir=checkout,
            out_dir=out,
            snapshot=None,
            link="",
            agents=16,
            slots=2,
            question="Will NVIDIA beat?",
            notes="",
            timeout_s=1,
            backend="llama",
        )
    assert (run / "agents.jsonl").is_file()


def test_run_spool_retries_an_incomplete_output_directory(tmp_path, monkeypatch):
    checkout = _spool_checkout(tmp_path)
    monkeypatch.setattr(se, "verify_spool_checkout", lambda path: PIN)
    monkeypatch.setenv("VLLM_BASE_URL", "http://[::1]:8000/v1")
    out = tmp_path / "private"
    leftover = out / "spool-run"
    leftover.mkdir(parents=True)  # pragma: allowlist secret
    seen = []

    def ok_run(cmd, **kwargs):
        seen.append(cmd)
        return SimpleResult(0, "done", "")

    monkeypatch.setattr(se.subprocess, "run", ok_run)
    result = se.run_spool(
        spool_dir=checkout,
        out_dir=out,
        snapshot=None,
        link="https://polymarket.com/event/nvda/nvda",
        agents=16,
        slots=2,
        question="Will NVIDIA (NVDA) beat?",
        notes="",
        timeout_s=5,
        backend="llama",
        python="python",
    )
    assert result["run_dir"].endswith("spool-run")
    assert seen
    assert not leftover.exists() or leftover.is_dir()


def test_score_reads_nested_spool_run(tmp_path):
    run = tmp_path / "run"
    nested = run / "spool-run"
    nested.mkdir(parents=True)  # pragma: allowlist secret
    _agents_jsonl(nested / "agents.jsonl", finals=[100], solos=[0])
    (nested / "metadata.json").write_text(
        json.dumps({"clock_s": 2.0, "usage": {"prompt_tokens": 4, "completion_tokens": 1}}),
        encoding="utf-8",
    )
    (run / "capture.json").write_text(
        json.dumps({"markets": [{"id": "m1", "midpoint": 0.9}]}),
        encoding="utf-8",
    )
    (run / "baseline.json").write_text(
        json.dumps({"probability": 0.8, "tokens": 5, "runtime_s": 0.4}),
        encoding="utf-8",
    )
    outcomes = tmp_path / "outcomes.json"
    outcomes.write_text(json.dumps({"m1": 1}), encoding="utf-8")
    report = se.score_run(run, outcomes)
    assert report["brier"]["swarm"] == pytest.approx(0.0)
    assert report["tokens"]["swarm"] == 5


def test_score_requires_midpoint(tmp_path):
    run = tmp_path / "run"
    run.mkdir()
    _agents_jsonl(run / "agents.jsonl", finals=[50], solos=[50])
    (run / "capture.json").write_text(json.dumps({"markets": [{"id": "m1"}]}), encoding="utf-8")
    (run / "baseline.json").write_text(json.dumps({"probability": 0.5}), encoding="utf-8")
    outcomes = tmp_path / "outcomes.json"
    outcomes.write_text(json.dumps({"m1": 1}), encoding="utf-8")
    with pytest.raises(se.EvalError, match="midpoint"):
        se.score_run(run, outcomes)


def test_parse_args_rejects_long_question(tmp_path):
    with pytest.raises(SystemExit):
        se.parse_args(["--out", str(tmp_path / "out"), "--question", "Q" * 301])


def test_sample_loopback_model_network_error(monkeypatch):
    def boom(*a, **k):
        raise se.urllib.error.URLError("down")

    monkeypatch.setattr(se.urllib.request, "urlopen", boom)
    with pytest.raises(se.EvalError, match="failed"):
        se.sample_loopback_model("q", base_url="http://[::1]:9/v1", timeout_s=1)


def test_candidate_bid_ask_type_error():
    assert se.spool_contract(_market(bestBid="x", bestAsk="y")) is None
    assert se.market_url({"url": "https://polymarket.com/event/a/b"}).endswith("/a/b")
    assert se.yes_token_id({"outcomes": ["Yes"], "clobTokenIds": []}) is None
