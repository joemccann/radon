"""PERF-099: the Claude CLI version probe does not hold the user-agent lock.

The gateway reads `claude --version` at most once an hour. That probe used
to run while holding the same lock as the cache read, so every Anthropic
call during the probe waited on the subprocess.
"""
from __future__ import annotations

import threading
import time

from model_gateway import engine


def test_version_probe_does_not_hold_the_user_agent_lock(monkeypatch):
    monkeypatch.setattr(engine, "_claude_code_version_cache", None)
    held_during_probe: list[bool] = []

    def probe() -> str:
        acquired = engine._claude_code_version_lock.acquire(blocking=False)
        held_during_probe.append(not acquired)
        if acquired:
            engine._claude_code_version_lock.release()
        return "2.1.311"

    monkeypatch.setattr(engine, "_installed_claude_code_version", probe)

    assert engine._claude_code_user_agent() == "claude-cli/2.1.311"
    assert held_during_probe == [False], (
        f"version probe held the user-agent lock: {held_during_probe}"
    )


def test_two_cold_callers_still_probe_once(monkeypatch):
    monkeypatch.setattr(engine, "_claude_code_version_cache", None)
    probes = {"n": 0}
    lock = threading.Lock()

    def probe() -> str:
        with lock:
            probes["n"] += 1
        time.sleep(0.05)
        return "2.1.311"

    monkeypatch.setattr(engine, "_installed_claude_code_version", probe)
    errors: list[BaseException] = []

    def call() -> None:
        try:
            assert engine._claude_code_user_agent() == "claude-cli/2.1.311"
        except BaseException as exc:  # noqa: BLE001 — collect thread failures
            errors.append(exc)

    threads = [threading.Thread(target=call) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=3)
    assert not errors, errors
    assert probes["n"] == 1, f"version probes {probes['n']} for 2 cold callers (want 1)"
