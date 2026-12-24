"""The Claude Code hook that scans a commit for secrets must actually block.

The first version matched on `Bash(git commit*)` and exited 1. Claude Code
compares a matcher with the tool name only and treats exit 1 as non-blocking,
so it never ran and could not have blocked if it had.
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "ci" / "check_staged_secrets.py"
MARK = "LEAK" + "MARKER"

_spec = importlib.util.spec_from_file_location("check_staged_secrets", SCRIPT)
hook_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(hook_module)

# Stands in for gitleaks, which the pytest runners do not install. It reads
# the staged diff the way gitleaks does, so GIT_INDEX_FILE must reach it.
STUB = f"""#!/bin/sh
echo "$@" >> "$STUB_CALLS"
git diff --cached | grep -q {MARK} && exit 1
exit 0
"""


@pytest.fixture
def rig(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "gitleaks"
    stub.write_text(STUB)
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("STUB_CALLS", str(tmp_path / "calls"))
    for name in ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE"):
        monkeypatch.delenv(name, raising=False)
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "tracked.txt").write_text("base\n")
    _git(repo, "add", "tracked.txt")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base")
    return repo


def _git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout


def _hook(command, cwd, **env):
    payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(cwd)}
    return subprocess.run(
        [sys.executable, str(SCRIPT)], input=json.dumps(payload), text=True,
        capture_output=True, timeout=60, env={**os.environ, **env},
    )


def test_settings_register_the_hook_on_a_matcher_that_fires():
    entries = json.loads((REPO / ".claude" / "settings.json").read_text())["hooks"]["PreToolUse"]
    ours = [e for e in entries for h in e["hooks"] if "check_staged_secrets.py" in h["command"]]
    assert ours and all(re.search(e["matcher"], "Bash") for e in ours)
    assert not [e for e in entries if "(" in e.get("matcher", "")]


def test_staged_secret_blocks_with_exit_2(rig):
    (rig / "leak.txt").write_text(MARK)
    _git(rig, "add", "leak.txt")
    proc = _hook("git commit -m x", rig)
    assert proc.returncode == 2
    assert "Commit blocked" in proc.stderr and MARK not in proc.stderr + proc.stdout


def test_clean_commit_passes(rig):
    (rig / "ok.txt").write_text("fine\n")
    _git(rig, "add", "ok.txt")
    assert _hook("git commit -m x", rig).returncode == 0


@pytest.mark.parametrize("command", [
    "git add leak.txt && git commit -m x",
    "git add leak.txt; git commit -m 'a; b'",
    "git add leak.txt\ngit commit -m \"$(cat <<'EOF'\nfix: it's done\nEOF\n)\"",
    "git -c user.name=t add leak.txt && FOO=1 git commit -qm x",
    "rtk git add leak.txt && rtk git commit -m x",
])
def test_add_in_the_same_command_is_scanned_without_touching_the_index(rig, command):
    (rig / "leak.txt").write_text(MARK)
    before = _git(rig, "status", "--porcelain")
    assert _hook(command, rig).returncode == 2
    assert _git(rig, "status", "--porcelain") == before


@pytest.mark.parametrize("command", [
    "git commit -am x", "git commit --all -m x", "git commit -m x tracked.txt",
    "git commit -m x -- tracked.txt",
])
def test_commit_that_stages_tracked_changes_is_scanned(rig, command):
    (rig / "tracked.txt").write_text(MARK)
    assert _hook(command, rig).returncode == 2


@pytest.mark.parametrize("command", ["cd repo && git commit -m x", "git -C repo commit -m x"])
def test_the_repository_named_by_the_command_is_scanned(rig, command):
    (rig / "leak.txt").write_text(MARK)
    _git(rig, "add", "leak.txt")
    assert _hook(command, rig.parent).returncode == 2


def test_unparseable_quoting_still_scans_the_index(rig):
    (rig / "leak.txt").write_text(MARK)
    _git(rig, "add", "leak.txt")
    assert _hook("git commit -m \"it's", rig).returncode == 2


@pytest.mark.parametrize("command", ["git status", "git log --grep commit", "echo git commit"])
def test_other_commands_do_not_scan(rig, tmp_path, command):
    (rig / "leak.txt").write_text(MARK)
    _git(rig, "add", "leak.txt")
    assert _hook(command, rig).returncode == 0
    assert not (tmp_path / "calls").exists()


def test_missing_scanner_warns_and_allows(rig, tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    proc = _hook("git commit -m x", rig, PATH=str(empty))
    assert proc.returncode == 0
    assert "gitleaks is not installed" in json.loads(proc.stdout)["systemMessage"]


def test_malformed_payload_never_blocks():
    proc = subprocess.run([sys.executable, str(SCRIPT)], input="not json",
                          capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0


def test_repository_policy_is_passed_to_the_scanner(rig, tmp_path):
    (rig / "cloud").mkdir()
    (rig / "cloud" / ".gitleaks.toml").write_text("title = 't'\n")
    _hook("git commit -m x", rig)
    assert "cloud/.gitleaks.toml" in (tmp_path / "calls").read_text()


def test_message_value_is_not_read_as_a_path():
    assert hook_module.commit_stages(["-m", "a message"]) == []
    assert hook_module.commit_stages(["-am", "a message"]) == [["-u"]]
