"""Shared GitHub PR and check-run verification primitives for release controllers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

REPO = "joemccann/radon"


@dataclass(frozen=True)
class PullRequest:
    number: int
    head_sha: str
    head_branch: str
    base_branch: str = "main"
    author: str = "radon-runner-bot"
    repository: str = REPO
    draft: bool = False
    diff_digest: str = ""
    base_sha: str = ""


@dataclass(frozen=True)
class Check:
    name: str
    status: str
    conclusion: str
    head_sha: str


@dataclass(frozen=True)
class ChecksSnapshot:
    head_sha: str
    expected_names: Sequence[str]
    checks: Sequence[Check]


def _checks_green(snapshot, pr, policy):
    if snapshot.head_sha != pr.head_sha or not snapshot.checks:
        return False
    names = {check.name for check in snapshot.checks}
    if not set(policy.required_checks).issubset(names) or not set(snapshot.expected_names).issubset(names):
        return False
    return all(
        check.head_sha == pr.head_sha
        and check.status.upper() == "COMPLETED"
        and (check.conclusion or "").upper() in ("SUCCESS", "SKIPPED", "NEUTRAL")
        for check in snapshot.checks
    ) and all(
        any(check.name == name and (check.conclusion or "").upper() == "SUCCESS" for check in snapshot.checks)
        for name in policy.required_checks
    )
