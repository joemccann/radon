"""The Anthropic user agent follows the installed Claude Code CLI, never a pin.

Live 2026-12-20: a hardcoded ``claude-cli/2.1.140`` got Opus 5.5 refused
("version 2.1.280 or newer is required") while the gateway image shipped
Claude Code 2.1.311. Incomplete responses also log their stop_reason.
"""
from __future__ import annotations

import json
import logging
import subprocess
import threading

import pytest

from model_gateway import engine
from model_gateway.engine import complete_multimodal_json


@pytest.fixture
def real_probe(monkeypatch):
    """Undo conftest's stub so the real `claude --version` probe runs."""
    monkeypatch.setattr(engine, "_installed_claude_code_version", _REAL_PROBE)
    monkeypatch.setattr(engine, "_claude_code_version_cache", None)


_REAL_PROBE = engine._installed_claude_code_version


class _Resp:
    def __init__(self, payload):
        self.status_code = 200
        self._json = payload
        self.text = json.dumps(payload)

    def json(self):
        return self._json


_ENV = {"CLAUDE_CODE_OAUTH_TOKEN": "oauth-sub", "ANTHROPIC_MODEL": "claude-test"}


def _fake_run(stdout: str, returncode: int = 0, calls: list | None = None):
    def run(argv, **kwargs):
        if calls is not None:
            calls.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, returncode, stdout=stdout, stderr="")
    return run


def test_no_pinned_claude_cli_release_in_the_engine():
    source = open(engine.__file__, encoding="utf-8").read()
    assert '"claude-cli/2.' not in source
    assert not hasattr(engine, "_CLAUDE_CODE_USER_AGENT")


def test_user_agent_is_the_installed_cli_version(real_probe, monkeypatch):
    calls: list = []
    monkeypatch.setattr(engine.shutil, "which", lambda name: "/usr/local/bin/claude" if name == "claude" else None)
    monkeypatch.setattr(engine.subprocess, "run", _fake_run("2.1.311 (Claude Code)\n", calls=calls))
    assert engine._claude_code_user_agent() == "claude-cli/2.1.311"
    argv, kwargs = calls[0]
    assert argv == ["/usr/local/bin/claude", "--version"]
    # The probe gets PATH and HOME only: no model secrets cross into the CLI.
    assert set(kwargs["env"]) == {"PATH", "HOME"}


def test_a_cli_update_takes_effect_after_the_cache_window(real_probe, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(engine.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(engine.shutil, "which", lambda name: "/usr/local/bin/claude")
    monkeypatch.setattr(engine.subprocess, "run", _fake_run("2.1.311 (Claude Code)\n"))
    assert engine._claude_code_user_agent() == "claude-cli/2.1.311"
    monkeypatch.setattr(engine.subprocess, "run", _fake_run("2.1.400 (Claude Code)\n"))
    clock[0] += engine._CLAUDE_CODE_VERSION_TTL_S - 1
    assert engine._claude_code_user_agent() == "claude-cli/2.1.311"
    clock[0] += 2
    assert engine._claude_code_user_agent() == "claude-cli/2.1.400"


@pytest.mark.parametrize("which,stdout,code", [
    (None, "", 0),
    ("/usr/local/bin/claude", "", 0),
    ("/usr/local/bin/claude", "not a version", 0),
    ("/usr/local/bin/claude", "2.1.311 (Claude Code)\n", 1),
])
def test_missing_or_unreadable_cli_fails_closed(real_probe, monkeypatch, which, stdout, code):
    monkeypatch.setattr(engine.shutil, "which", lambda name: which)
    monkeypatch.setattr(engine.subprocess, "run", _fake_run(stdout, returncode=code))
    with pytest.raises(RuntimeError, match="claude_cli_unavailable"):
        engine._claude_code_user_agent()


def test_anthropic_request_sends_the_installed_version(monkeypatch):
    monkeypatch.setattr(engine, "_installed_claude_code_version", lambda: "2.1.311")
    captured: list[dict] = []

    def post(url, *, headers=None, json=None, timeout=None, stream=False):
        captured.append(dict(headers or {}))
        return _Resp({"content": [{"type": "text", "text": '{"ok": true}'}], "stop_reason": "end_turn"})

    result = complete_multimodal_json(
        "evaluate", env=_ENV, post=post,
        stream_anthropic=False, providers=["anthropic"],
    )
    assert result.provider == "anthropic"
    assert captured[0]["user-agent"] == "claude-cli/2.1.311"


def test_unreadable_cli_skips_the_anthropic_rung(real_probe, monkeypatch, tmp_path):
    """A missing Claude CLI must not abort the ladder (R-755 / REL-344).

    The documented contract is a rung skip named ``claude_cli_unavailable``.
    The next live provider still runs, and Anthropic is not called.
    """
    home = tmp_path / "home"
    (home / ".grok").mkdir(parents=True)
    (home / ".grok" / "auth.json").write_text(json.dumps({"access_token": "grok-grant"}))
    monkeypatch.setattr(engine.shutil, "which", lambda name: None)
    calls: list[str] = []

    def post(url, *, headers=None, json=None, timeout=None, stream=False):
        calls.append(url)
        return _Resp({"choices": [{"message": {"content": '{"ok": true}'}}]})

    result = complete_multimodal_json(
        "evaluate",
        env={
            "CLAUDE_CODE_OAUTH_TOKEN": "oauth-sub",
            "ANTHROPIC_MODEL": "claude-test",
            "HOME": str(home),
            "XAI_MODEL": "grok-test",
        },
        post=post,
        stream_anthropic=False,
        providers=["anthropic", "grok"],
    )
    assert result.provider == "grok"
    assert result.data == {"ok": True}
    assert "anthropic:claude_cli_unavailable" in result.attempted
    assert calls and "api.x.ai" in calls[0]
    assert all("api.anthropic.com" not in url for url in calls)


def test_unreadable_cli_is_remembered_for_the_miss_window(real_probe, monkeypatch):
    """A failed probe must not run again inside the miss window (R-756)."""
    calls: list[str] = []

    def which(name):
        calls.append(name)
        return None

    monkeypatch.setattr(engine.shutil, "which", which)
    monkeypatch.setattr(engine, "_claude_code_version_cache", None)
    with pytest.raises(RuntimeError, match="claude_cli_unavailable"):
        engine._claude_code_user_agent()
    with pytest.raises(RuntimeError, match="claude_cli_unavailable"):
        engine._claude_code_user_agent()
    assert calls == ["claude"]


def test_a_failed_probe_is_retried_after_the_miss_window(real_probe, monkeypatch):
    """One timed-out probe must not cost the Anthropic rung a full hour."""
    clock = [1000.0]
    probes: list[str] = []
    monkeypatch.setattr(engine.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(engine.shutil, "which", lambda name: "/usr/local/bin/claude")

    def timed_out(argv, **kwargs):
        probes.append("timeout")
        raise subprocess.TimeoutExpired(argv, 15)

    monkeypatch.setattr(engine.subprocess, "run", timed_out)
    with pytest.raises(RuntimeError, match="claude_cli_unavailable"):
        engine._claude_code_user_agent()
    monkeypatch.setattr(engine.subprocess, "run", _fake_run("2.1.311 (Claude Code)\n"))
    clock[0] += 59
    with pytest.raises(RuntimeError, match="claude_cli_unavailable"):
        engine._claude_code_user_agent()
    assert probes == ["timeout"]
    clock[0] += 2
    assert engine._claude_code_user_agent() == "claude-cli/2.1.311"
    # The recovered version is a hit again, kept for the full hourly window.
    monkeypatch.setattr(engine.subprocess, "run", timed_out)
    clock[0] += engine._CLAUDE_CODE_VERSION_TTL_S - 1
    assert engine._claude_code_user_agent() == "claude-cli/2.1.311"
    assert probes == ["timeout"]


def test_version_probe_does_not_hold_the_header_lock(monkeypatch):
    """A slow claude --version must not block other header builds (R-756)."""
    started = threading.Event()
    release = threading.Event()

    def slow():
        started.set()
        assert release.wait(2)
        return "2.1.311"

    monkeypatch.setattr(engine, "_installed_claude_code_version", slow)
    monkeypatch.setattr(engine, "_claude_code_version_cache", None)
    worker = threading.Thread(target=engine._claude_code_user_agent)
    worker.start()
    assert started.wait(1)
    acquired = engine._claude_code_version_lock.acquire(timeout=0.2)
    if acquired:
        engine._claude_code_version_lock.release()
    release.set()
    worker.join(3)
    assert acquired
    assert not worker.is_alive()


def test_incomplete_logs_stop_reason_and_token_counts(caplog):
    def post(url, *, headers=None, json=None, timeout=None, stream=False):
        return _Resp({
            "content": [{"type": "text", "text": '{"title": "secret draft'}],
            "stop_reason": "max_tokens",
            "usage": {"input_tokens": 9120, "output_tokens": 3000},
        })

    with caplog.at_level(logging.WARNING, logger=engine.logger.name):
        with pytest.raises(Exception):
            complete_multimodal_json(
                "evaluate", env=_ENV, post=post,
                stream_anthropic=False, providers=["anthropic"], require_end_turn=True,
            )
    lines = [r.getMessage() for r in caplog.records if "failed incomplete" in r.getMessage()]
    assert lines, caplog.text
    assert "stop_reason=max_tokens" in lines[0]
    assert "input_tokens=9120" in lines[0] and "output_tokens=3000" in lines[0]
    # Model output never reaches the log.
    assert "secret draft" not in caplog.text
