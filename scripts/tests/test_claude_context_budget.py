"""Claude's always-loaded instructions stay small, and scoped rules can load.

Claude Code reads a path-scoped rule only when a `paths` glob matches the file
it opens. A glob that matches nothing is a rule nobody ever sees.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
RULES = sorted((REPO / ".claude" / "rules").glob("*.md"))
SCOPED = [rule for rule in RULES if rule.name != "lessons.md"]
LINK = re.compile(r"\]\(([^)#\s]+)(?:#[^)\s]*)?\)")


def _tracked() -> list[str]:
    return subprocess.check_output(["git", "ls-files"], cwd=REPO, text=True).splitlines()


def _expand(glob: str) -> list[str]:
    brace = re.search(r"\{([^{}]*)\}", glob)
    if not brace:
        return [glob]
    return [
        out for option in brace.group(1).split(",")
        for out in _expand(glob[: brace.start()] + option + glob[brace.end():])
    ]


def _regex(glob: str) -> re.Pattern[str]:
    out = re.escape(glob).replace(r"\*\*/", "(?:.*/)?").replace(r"\*\*", ".*").replace(r"\*", "[^/]*")
    return re.compile(f"{out}$")


def _paths(rule: Path) -> list[str]:
    return yaml.safe_load(rule.read_text(encoding="utf-8").split("---\n")[1])["paths"]


@pytest.mark.parametrize("name,limit", [("web/CLAUDE.md", 200), ("cloud/CLAUDE.md", 200)])
def test_split_files_stay_under_the_line_budget(name, limit):
    lines = (REPO / name).read_text(encoding="utf-8").count("\n")
    assert lines <= limit, f"{name} is {lines} lines; move detail into .claude/rules/"


def test_lessons_load_every_session_and_stay_short():
    text = (REPO / ".claude" / "rules" / "lessons.md").read_text(encoding="utf-8")
    assert not text.startswith("---")
    assert text.count("\n") <= 60


@pytest.mark.parametrize("rule", SCOPED, ids=lambda rule: rule.stem)
def test_every_glob_matches_a_tracked_file(rule):
    files = _tracked()
    dead = [
        glob for path in _paths(rule) for glob in _expand(path)
        if not any(_regex(glob).match(name) for name in files)
    ]
    assert not dead, f"{rule.name} globs match nothing: {dead}"


@pytest.mark.parametrize("rule", RULES, ids=lambda rule: rule.stem)
def test_rule_links_resolve(rule):
    missing = [
        link for link in LINK.findall(rule.read_text(encoding="utf-8"))
        if "://" not in link and not (rule.parent / link).exists()
    ]
    assert not missing, f"{rule.name}: {missing}"


@pytest.mark.parametrize("path,rule", [
    ("web/lib/order/risk/index.ts", "web-orders.md"),
    ("web/components/ModifyOrderModal.tsx", "web-orders.md"),
    ("web/lib/positionUtils.ts", "web-pnl.md"),
    ("web/lib/usePrices.ts", "web-realtime.md"),
    ("cloud/scripts/deploy.sh", "cloud-deploy.md"),
    ("cloud/scripts/setup-vps.sh", "cloud-runtime.md"),
    ("cloud/services/radon-api.service", "cloud-systemd.md"),
    ("scripts/model_gateway/engine.py", "cloud-model-gateway.md"),
])
def test_the_files_that_break_most_load_their_rule(path, rule):
    assert (REPO / path).is_file()
    globs = [glob for item in _paths(REPO / ".claude" / "rules" / rule) for glob in _expand(item)]
    assert any(_regex(glob).match(path) for glob in globs)
