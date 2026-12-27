"""The native security-audit workflow must never send an agent at a live host.

2026-12-24 security-nightly remediate: the `verify:vps/infra/deploy` agent
answered "is this exploitable" by running `curl http://radon-app:8321/...`
against the production app host from the runner, and offered the HTTP 200 as
its decisive proof. Rail 3 of the runner prompt forbids touching production,
but the workflow's agents never see that prompt: their only instructions are
this file's preamble, dimension scope and verifier template. The rail has to
live where the agent reads it.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
WORKFLOWS = sorted((REPO / ".claude" / "workflows").glob("security-audit*.mjs"))

# The phrases an agent needs in front of it, not a paraphrase.
REQUIRED = (
    "never send a request to a Radon host",
    "no curl, dig, ssh, port scan or DNS lookup",
    "external posture is an operator question",
)


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_every_agent_prompt_carries_the_no_live_target_rail(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    preamble = re.search(r"const PREAMBLE = `(.*?)`\n", text, re.S)
    assert preamble, f"{path.name} has no PREAMBLE to carry the rail"
    body = preamble.group(1)
    missing = [phrase for phrase in REQUIRED if phrase not in body]
    assert not missing, f"{path.name} preamble omits the live-target rail: {missing}"


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_the_verifier_answers_from_source_not_from_a_live_response(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    verifier = re.search(r"function verifyPrompt\(.*?\n}", text, re.S)
    assert verifier, f"{path.name} has no verifyPrompt"
    assert "from the source and the committed configuration alone" in verifier.group(0)


def test_workflows_found() -> None:
    assert any(p.name == "security-audit.mjs" for p in WORKFLOWS)
