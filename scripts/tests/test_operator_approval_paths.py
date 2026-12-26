"""Order, authentication and deployment changes wait for the operator.

Policy: docs/SECURITY.md "Approval policy". The release controller merges other
eligible candidates unattended; nightly security and reliability repairs are exempt.
"""
import re
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from scripts import unattended_release as ur
from scripts.tests.test_unattended_release import MAIN, _context_pr, _policy, _source_context_fixture

ROOT = Path(__file__).resolve().parents[2]
ORDER_PATH = "scripts/ib_place_order.py"
PRIVATE = "joemccann/radon-security-reports"
SENDS_OR_GATES_ORDERS = re.compile(
    r"radonFetch\([^)]*/orders/(?:place|modify|cancel|replace)"
    r"|fetch\(\s*[\"'`]/api/orders/(?:place|modify|cancel|replace)"
    r"|\.(?:placeOrder|cancelOrder|place_order|modify_order|cancel_order)\("
)


def _review_input(monkeypatch, tmp_path, *paths, repository=ur.REPO, **pr_fields):
    reviews = ur.CodexReviews(_policy(), tmp_path / "reviews")
    objects, _ = _source_context_fixture(monkeypatch, reviews, repository=repository)
    tree = objects[f'repos/{repository}/git/trees/{"2" * 40}?recursive=1']["tree"]
    tree.extend(dict(tree[0], path=path) for path in paths)
    pr, diff = _context_pr(repository)
    return reviews, replace(pr, **pr_fields), diff


@pytest.mark.parametrize("path", [
    ORDER_PATH,
    "scripts/api/server.py",
    "scripts/order_limits.py",
    "web/app/api/orders/place/route.ts",
    "web/lib/order/risk/OrderRiskGate.tsx",
    "web/components/ticker-detail/OptionsChainTab.tsx",
    "scripts/api/auth.py",
    "web/middleware.ts",
    "web/lib/routeAccess.ts",
    "cloud/scripts/deploy.sh",
    "cloud/services/radon-api.service",
    "docker/app/Dockerfile.python",
    "scripts/unattended_release.py",
])
def test_high_risk_change_is_held_before_any_reviewer_runs(monkeypatch, tmp_path, path):
    reviews, pr, diff = _review_input(
        monkeypatch, tmp_path, path, head_branch="fix/example", author="joemccann")
    monkeypatch.setattr(ur, "_command", lambda *a, **kw: pytest.fail("no reviewer may run"))
    assert reviews.review(pr, diff, repository=ur.REPO, base_sha=MAIN) == []
    assert "operator" in reviews.failure_reason and "no approval" in reviews.failure_reason


@pytest.mark.parametrize("path", [
    "scripts/fetch_flow.py",
    "web/components/VolConePanel.tsx",
    "docs/operations.md",
    "cloud/CLAUDE.md",
    "cloud/tests/test_systemd_services.py",
])
def test_other_changes_are_not_held(monkeypatch, tmp_path, path):
    reviews, pr, diff = _review_input(
        monkeypatch, tmp_path, path, head_branch="fix/example", author="joemccann")
    assert reviews._review_payload(pr, diff, repository=ur.REPO, base_sha=MAIN)


@pytest.mark.parametrize("branch,author", [
    ("security/2026-12-26", "radon-runner-bot"),
    ("security-deepsec/2026-12-26", "radon-runner-bot"),
    ("reliability/2026-12-26", "radon-runner-bot"),
    ("security-private-release/" + "2" * 40, "joemccann"),
])
def test_nightly_security_and_reliability_repairs_are_exempt(monkeypatch, tmp_path, branch, author):
    reviews, pr, diff = _review_input(
        monkeypatch, tmp_path, ORDER_PATH, head_branch=branch, author=author)
    assert reviews._review_payload(pr, diff, repository=ur.REPO, base_sha=MAIN)


def test_private_validation_of_a_security_repair_is_exempt(monkeypatch, tmp_path):
    reviews, pr, diff = _review_input(
        monkeypatch, tmp_path, ORDER_PATH, repository=PRIVATE, head_branch="validation/fix/a/b")
    assert reviews._review_payload(pr, diff, repository=PRIVATE, base_sha=MAIN)


@pytest.mark.parametrize("branch,author", [
    ("security/not-nightly", "joemccann"),
    ("reliability/not-nightly", "joemccann"),
    ("security-private-release/not-a-sha", "joemccann"),
    ("performance/2026-12-26", "radon-runner-bot"),
    ("testing/2026-12-26", "radon-runner-bot"),
])
def test_exemption_needs_both_the_nightly_branch_and_its_author(monkeypatch, tmp_path, branch, author):
    reviews, pr, diff = _review_input(
        monkeypatch, tmp_path, ORDER_PATH, head_branch=branch, author=author)
    with pytest.raises(ur.HumanMergeRequired):
        reviews._review_payload(pr, diff, repository=ur.REPO, base_sha=MAIN)


def test_nightly_repair_that_changes_ci_is_still_held(monkeypatch, tmp_path):
    reviews, pr, diff = _review_input(
        monkeypatch, tmp_path, ".github/workflows/ci.yml",
        head_branch="security/2026-12-26", author="radon-runner-bot")
    with pytest.raises(ur.HumanMergeRequired):
        reviews._review_payload(pr, diff, repository=ur.REPO, base_sha=MAIN)


def test_removing_a_high_risk_file_is_held(monkeypatch, tmp_path):
    reviews = ur.CodexReviews(_policy(), tmp_path / "reviews")
    objects, _ = _source_context_fixture(monkeypatch, reviews)
    before = objects[f'repos/{ur.REPO}/git/trees/{"1" * 40}?recursive=1']["tree"]
    before.append(dict(before[0], path=ORDER_PATH))
    pr, diff = _context_pr()
    pr = replace(pr, head_branch="fix/example", author="joemccann")
    with pytest.raises(ur.HumanMergeRequired):
        reviews._review_payload(pr, diff, repository=ur.REPO, base_sha=MAIN)


def test_every_file_that_sends_or_gates_orders_is_covered():
    tracked = subprocess.check_output(
        ["git", "ls-files", "web/app", "web/lib", "web/components", "scripts"], cwd=ROOT, text=True).splitlines()
    sources = [p for p in tracked if p.endswith((".py", ".ts", ".tsx", ".js"))
               and not re.search(r"(^|/)(tests?|e2e)/|(^|/)test_|\.test\.", p)]
    senders = [p for p in sources if SENDS_OR_GATES_ORDERS.search((ROOT / p).read_text(encoding="utf-8"))]
    assert ORDER_PATH in senders
    missing = [p for p in senders if not ur.needs_operator_approval(p)]
    assert not missing, f"add to the operator approval paths in scripts/unattended_release.py: {missing}"


def test_every_named_path_exists():
    missing = [p for p in ur.OPERATOR_APPROVAL_PATHS if not (ROOT / p).exists()]
    assert not missing
