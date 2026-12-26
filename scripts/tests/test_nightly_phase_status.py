"""Formatter and parser for the harness-emitted nightly phase line.

The line comes from scripts/runner/phase_status.sh, not from the agent.
Python is the parser the report uses, including the legacy-comment fallback.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

import nightly_phase_status as nps

REPO = Path(__file__).resolve().parents[2]
BASH_LIB = REPO / "scripts" / "runner" / "phase_status.sh"
TS = "2026-10-18T15:47:00Z"
SHA = "0123456789abcdef0123456789abcdef01234567"


def _bash_exit(rc, status="", *, refused="", killed="", hook_required=""):
    script = (
        f'. "{BASH_LIB}"\n'
        'phase_status_exit "$1"\n'
    )
    env = {
        **os.environ,
        "PHASE_RC": str(rc),
        "PHASE_REFUSED": refused,
        "PHASE_KILLED": killed,
        "PHASE_HOOK_REQUIRED": hook_required,
    }
    proc = subprocess.run(
        ["bash", "-c", script, "phase_status_exit", status],
        capture_output=True, text=True, env=env, timeout=15, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return int(proc.stdout.strip())


def _bash_body(loop, phase, status, *, rc="0", sha="", ts=TS, refused=""):
    script = (
        f'. "{BASH_LIB}"\n'
        'phase_status_body "$1" "$2" "$3" "$4"\n'
    )
    env = {
        **os.environ,
        "PHASE_RC": str(rc),
        "PHASE_REFUSED": refused,
        "PHASE_AUDITED_SHA": sha,
        "PHASE_KILLED": "",
        "PHASE_HOOK_REQUIRED": "",
    }
    proc = subprocess.run(
        ["bash", "-c", script, "phase_status_body", loop, phase, status, ts],
        capture_output=True, text=True, env=env, timeout=15, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return proc.stdout


class TestPhaseExit:
    def test_zero_is_ok(self):
        assert nps.phase_exit(0) == 0
        assert nps.phase_exit(0, hook_status="OK") == 0
        assert nps.phase_exit(0, hook_status="OK: 0 PR(s), nothing to merge") == 0

    def test_nonzero_agent_exit_is_failed(self):
        assert nps.phase_exit(3) == 1
        assert nps.phase_exit(9, hook_status="FAILED (exit 9)") == 1

    def test_timeout_is_124(self):
        assert nps.phase_exit(124) == 124
        assert nps.phase_exit(124, hook_status="INCOMPLETE: deliver cap hit (TIMEOUT)") == 124

    def test_missing_hook_status_is_failed(self):
        assert nps.phase_exit(0, hook_status="", hook_required=True) == 1
        assert nps.phase_exit(0, hook_status="FAILED (post-run hook gave no status)") == 1

    def test_refused_ground_truth_incomplete_and_killed(self):
        assert nps.phase_exit(0, refused=True) == 2
        assert nps.phase_exit(2) == 2
        assert nps.phase_exit(70) == 70
        assert nps.phase_exit(0, hook_status="INCOMPLETE (exit 0 without the phase-completion marker)") == 75
        assert nps.phase_exit(0, hook_status="TRUNCATED (background work killed before the phase finished)") == 75
        assert nps.phase_exit(143, killed=True) == 1
        assert nps.phase_exit(143) == 1

    @pytest.mark.parametrize(
        "rc,status,refused,killed,hook_required",
        [
            (0, "", "", "", ""),
            (0, "OK", "", "", ""),
            (3, "FAILED (exit 3)", "", "", ""),
            (124, "TIMEOUT", "", "", ""),
            (124, "INCOMPLETE: deliver cap hit (TIMEOUT)", "", "", ""),
            (0, "", "", "", "1"),
            (0, "FAILED (post-run hook gave no status)", "", "", "1"),
            (0, "REFUSED", "credential file present", "", ""),
            (2, "", "x", "", ""),
            (70, "GROUND TRUTH FAILED", "", "", ""),
            (0, "INCOMPLETE (exit 0 without the phase-completion marker)", "", "", ""),
            (143, "KILLED (SIGTERM)", "", "1", ""),
            (75, "", "", "", ""),
        ],
    )
    def test_bash_matches_python(self, rc, status, refused, killed, hook_required):
        expect = nps.phase_exit(
            rc,
            refused=bool(refused),
            killed=bool(killed),
            hook_status=status,
            hook_required=hook_required == "1",
        )
        assert _bash_exit(rc, status, refused=refused, killed=killed, hook_required=hook_required) == expect


class TestFormat:
    def test_ok_audit_has_html_visible_line_and_cursor(self):
        body = nps.format_phase_comment(
            loop="testing", phase="audit", exit_code=0, audited_through=SHA, timestamp=TS,
        )
        assert body == (
            f"<!-- radon-phase loop=testing phase=audit exit=0 audited-through={SHA} ts={TS} state=ran-no-change -->\n"
            f"radon-phase loop=testing phase=audit exit=0 audited-through={SHA} ts={TS} state=ran-no-change\n"
            f"audited-through: {SHA}\n"
        )

    def test_failed_phase_omits_the_sha(self):
        body = nps.format_phase_comment(
            loop="security", phase="audit", exit_code=1, audited_through=SHA, timestamp=TS,
        )
        assert "audited-through" not in body
        assert "exit=1" in body
        assert SHA not in body

    def test_non_audit_success_omits_the_sha(self):
        body = nps.format_phase_comment(
            loop="security-deepsec", phase="deliver", exit_code=0,
            audited_through=SHA, timestamp=TS,
        )
        assert "exit=0" in body
        assert "audited-through" not in body

    def test_public_body_has_only_loop_phase_exit_sha_and_timestamp(self):
        body = nps.format_phase_comment(
            loop="security", phase="audit", exit_code=0, audited_through=SHA, timestamp=TS,
        )
        assert "pull/" not in body
        assert "/" not in body.replace(f"ts={TS}", "")
        assert "secret" not in body
        assert body.count("\n") == 3

    def test_bash_body_matches_python(self):
        bash = _bash_body("testing", "audit", "OK", rc="0", sha=SHA)
        py = nps.format_phase_comment(
            loop="testing", phase="audit", exit_code=0, audited_through=SHA, timestamp=TS,
        )
        assert bash == py

    def test_bash_failed_body_drops_a_secret_in_the_status(self):
        bash = _bash_body(
            "security", "remediate", "FAILED (exit 3) TOKEN=not-a-real-secret /api/admin",
            rc="3", sha=SHA,
        )
        assert "not-a-real-secret" not in bash
        assert "/api/admin" not in bash
        assert "exit=1" in bash
        assert "audited-through" not in bash


class TestParse:
    def test_round_trip(self):
        body = nps.format_phase_comment(
            loop="ci-performance", phase="audit", exit_code=0, audited_through=SHA, timestamp=TS,
        )
        row = nps.parse_phase_status(body)
        assert row["loop"] == "ci-performance"
        assert row["phase"] == "audit"
        assert row["exit"] == 0
        assert row["audited_through"] == SHA
        assert row["timestamp"] == TS
        assert row["source"] == "marker"

    def test_html_comment_wins_and_visible_duplicate_is_one_row(self):
        body = nps.format_phase_comment(
            loop="reliability", phase="audit", exit_code=75, audited_through=SHA, timestamp=TS,
        )
        rows = nps.parse_phase_statuses(body)
        assert len(rows) == 1
        assert rows[0]["exit"] == 75
        assert rows[0]["audited_through"] == ""

    def test_machine_line_beats_a_contradictory_banner(self):
        body = (
            "> [!NOTE]\n> **Healthy** · testing · 2026-09-23 · audit\n\n"
            + nps.format_phase_comment(
                loop="testing", phase="audit", exit_code=1, timestamp=TS,
            )
        )
        assert nps.read_phase_status(body)["exit"] == 1
        assert nps.read_phase_status(body)["source"] == "marker"


class TestLegacyFallback:
    def test_banner_words(self):
        healthy = "> [!NOTE]\n> **Healthy** · testing · 2026-09-23 · audit → remediate → deliver\n"
        assert nps.infer_legacy_status(healthy)["exit"] == 0
        assert nps.infer_legacy_status(healthy)["loop"] == "testing"
        incomplete = "> [!CAUTION]\n> **Incomplete** · reliability · 2026-09-23 · remediate\n"
        row = nps.infer_legacy_status(incomplete)
        assert row["exit"] == 75 and row["phase"] == "remediate" and row["loop"] == "reliability"
        needs = "> [!WARNING]\n> **Needs you** · documentation · 2026-09-23 · deliver\n"
        assert nps.infer_legacy_status(needs)["exit"] == 0
        fixed = "> [!TIP]\n> **Fixed** · ci-performance · 2026-09-23 · audit\n"
        assert nps.infer_legacy_status(fixed)["exit"] == 0

    def test_old_phase_stamp_words(self):
        assert nps.infer_legacy_status("**audit** 20261018T120000 **OK**\n")["exit"] == 0
        assert nps.infer_legacy_status("**audit** 20261018T120000 **FAILED (exit 3)**\n")["exit"] == 1
        assert nps.infer_legacy_status("**deliver** 20261018T120000 **TIMEOUT**\n")["exit"] == 124
        assert nps.infer_legacy_status("**audit** 20261018T120000 **REFUSED**\n")["exit"] == 2
        refused = nps.infer_legacy_status("**audit** 20261018T120000 **GROUND TRUTH FAILED**\n")
        assert refused["exit"] == 70
        incomplete = "**audit** 20261018T120000 **INCOMPLETE (exit 0 without the phase-completion marker)**\n"
        assert nps.infer_legacy_status(incomplete)["exit"] == 75

    def test_legacy_keeps_an_audited_through_sha(self):
        body = f"**Healthy** · testing · 2026-09-23 · audit\naudited-through: `{SHA[:12]}`\n"
        row = nps.read_phase_status(body)
        assert row["source"] == "legacy"
        assert row["audited_through"] == SHA[:12]
        assert row["exit"] == 0

    def test_a_nonzero_marker_does_not_advance_the_cursor(self):
        failed = nps.format_phase_comment(
            loop="security", phase="audit", exit_code=1, audited_through=SHA, timestamp=TS,
        ) + f"audited-through: {SHA}\n"
        assert nps.cursor_allowed(failed) is False
        ok = nps.format_phase_comment(
            loop="security", phase="audit", exit_code=0, audited_through=SHA, timestamp=TS,
        )
        assert nps.cursor_allowed(ok) is True
        assert nps.cursor_allowed(f"audited-through: {SHA}\n") is True
        deliver = nps.format_phase_comment(
            loop="security", phase="deliver", exit_code=0, timestamp=TS,
        )
        assert nps.cursor_allowed(deliver) is False


class TestUnreviewed:
    """Counts-only coverage line the security post-run hook appends."""

    def _bash(self, count, since, reason):
        script = f'. "{BASH_LIB}"\nphase_status_body "$1" "$2" "$3" "$4"\n'
        env = {**os.environ, "PHASE_RC": "0", "PHASE_REFUSED": "", "PHASE_AUDITED_SHA": "",
               "PHASE_KILLED": "", "PHASE_HOOK_REQUIRED": "",
               "PHASE_UNREVIEWED_COUNT": count, "PHASE_UNREVIEWED_SINCE": since,
               "PHASE_UNREVIEWED_REASON": reason}
        proc = subprocess.run(["bash", "-c", script, "x", "security-deepsec", "audit", "OK", TS],
                              capture_output=True, text=True, env=env, timeout=15, check=False)
        assert proc.returncode == 0, proc.stderr
        return proc.stdout

    @pytest.mark.parametrize("count, since, reason", [
        ("12", "2026-10-24", "incomplete"),
        ("unknown", "", "no-checkpoint"),
        ("0", "2026-10-24", "incomplete"),
        ("12", "not-a-date", "incomplete"),
        ("12", "2026-10-24", "Bad Reason /api/admin"),
        ("1e3", "2026-10-24", "incomplete"),
        ("", "", ""),
    ])
    def test_bash_matches_python(self, count, since, reason):
        py = nps.format_phase_comment(
            loop="security-deepsec", phase="audit", exit_code=0, timestamp=TS,
            unreviewed_count=count or None, unreviewed_since=since, unreviewed_reason=reason,
        )
        assert self._bash(count, since, reason) == py

    def test_the_line_is_counts_date_and_reason_only(self):
        body = nps.format_phase_comment(
            loop="security-deepsec", phase="audit", exit_code=75, timestamp=TS,
            unreviewed_count=12, unreviewed_since="2026-10-24", unreviewed_reason="incomplete",
        )
        assert body.splitlines()[-1] == "unreviewed: 12 commits since 2026-10-24, reason incomplete"
        assert nps.parse_unreviewed(body) == {"count": 12, "since": "2026-10-24", "reason": "incomplete"}
        assert nps.parse_phase_status(body)["exit"] == 75

    def test_zero_or_invalid_emits_nothing(self):
        assert nps.unreviewed_line(0, "2026-10-24", "incomplete") == ""
        assert nps.unreviewed_line(3, "", "incomplete") == ""
        assert nps.unreviewed_line(3, "2026-10-24", "") == ""
        assert nps.parse_unreviewed("radon-phase loop=x phase=audit exit=0 ts=" + TS) is None

    def test_unknown_parses_without_a_count(self):
        body = nps.format_phase_comment(
            loop="security", phase="audit", exit_code=1, timestamp=TS,
            unreviewed_count="unknown", unreviewed_reason="checkpoint-not-ancestor",
        )
        assert nps.parse_unreviewed(body) == {"count": None, "since": "", "reason": "checkpoint-not-ancestor"}


class TestState:
    def test_a_marker_without_state_still_parses(self):
        body = (
            f"<!-- radon-phase loop=testing phase=audit exit=0 audited-through={SHA} ts={TS} -->\n"
            f"radon-phase loop=testing phase=audit exit=0 audited-through={SHA} ts={TS}\n"
        )
        row = nps.parse_phase_status(body)
        assert row["exit"] == 0
        assert row["state"] == ""
        assert row["reason"] == ""
        assert row["audited_through"] == SHA

    def test_explicit_state_and_reason_round_trip(self):
        body = nps.format_phase_comment(
            loop="reliability", phase="deliver", exit_code=0, timestamp=TS,  # pragma: allowlist secret
            state="skipped", reason="nothing-to-publish",
        )
        row = nps.parse_phase_status(body)
        assert row["state"] == "skipped"
        assert row["reason"] == "nothing-to-publish"
        assert row["exit"] == 0
        assert "audited-through" not in body

    def test_bash_skipped_body_matches_python(self):
        script = f'. "{BASH_LIB}"\nphase_status_body "$1" "$2" "$3" "$4"\n'
        env = {**os.environ, "PHASE_RC": "0", "PHASE_STATE": "skipped",
               "PHASE_REASON": "not-started", "PHASE_REFUSED": "", "PHASE_AUDITED_SHA": "",
               "PHASE_KILLED": "", "PHASE_HOOK_REQUIRED": "", "PHASE_CHANGED": ""}
        proc = subprocess.run(
            ["bash", "-c", script, "x", "testing", "remediate", "", TS],
            capture_output=True, text=True, env=env, timeout=15, check=False,  # pragma: allowlist secret
        )
        assert proc.returncode == 0, proc.stderr
        py = nps.format_phase_comment(
            loop="testing", phase="remediate", exit_code=0, timestamp=TS,
            state="skipped", reason="not-started",
        )
        assert proc.stdout == py

    def test_refused_exit_is_skipped_with_a_reason(self):
        body = nps.format_phase_comment(
            loop="security", phase="audit", exit_code=2, timestamp=TS,
        )
        assert "exit=2" in body
        assert "state=skipped" in body
        assert "reason=gate-refused" in body


class TestSessionPlan:
    @pytest.mark.parametrize("rc,changed,published,expect", [
        (0, False, False, [  # pragma: allowlist secret
            ("audit", 0, "ran-no-change", ""),
            ("remediate", 0, "ran-no-change", ""),
            ("deliver", 0, "skipped", "nothing-to-publish"),  # pragma: allowlist secret
        ]),
        (0, True, False, [  # pragma: allowlist secret
            ("audit", 0, "ran-no-change", ""),
            ("remediate", 0, "ran-changed", ""),
            ("deliver", 1, "failed", "no-pr"),  # pragma: allowlist secret
        ]),
        (0, True, True, [  # pragma: allowlist secret
            ("audit", 0, "ran-no-change", ""),
            ("remediate", 0, "ran-changed", ""),
            ("deliver", 0, "ran-changed", ""),  # pragma: allowlist secret
        ]),
        (2, False, False, [  # pragma: allowlist secret
            ("audit", 2, "skipped", "gate-refused"),
            ("remediate", 0, "skipped", "not-started"),
            ("deliver", 0, "skipped", "not-started"),  # pragma: allowlist secret
        ]),
        (124, False, False, [  # pragma: allowlist secret
            ("audit", 124, "failed", ""),
            ("remediate", 0, "skipped", "not-started"),
            ("deliver", 0, "skipped", "not-started"),  # pragma: allowlist secret
        ]),
        (1, True, False, [  # pragma: allowlist secret
            ("audit", 1, "failed", ""),
            ("remediate", 1, "failed", "session-incomplete"),
            ("deliver", 0, "skipped", "not-started"),  # pragma: allowlist secret
        ]),
    ])
    def test_python_matches_the_shell_plan(self, rc, changed, published, expect):
        rows = nps.session_phase_plan(rc, changed=changed, published=published)
        assert [(r["phase"], r["exit"], r["state"], r["reason"]) for r in rows] == expect
        script = f'. "{BASH_LIB}"\nsession_phase_plan "$1" "$2" "$3"\n'
        proc = subprocess.run(
            ["bash", "-c", script, "x", str(rc), "1" if changed else "0", "1" if published else "0"],
            capture_output=True, text=True, timeout=15, check=False,  # pragma: allowlist secret
        )
        assert proc.returncode == 0, proc.stderr
        shell_rows = []
        for line in proc.stdout.splitlines():
            phase, code, state, reason = (line.split("\t") + [""])[:4]
            shell_rows.append((phase, int(code), state, reason))
        assert shell_rows == expect


class TestMissingMarker:
    def test_a_loop_that_posted_nothing_is_failed(self):
        rows = nps.account_phases("", loop="security")
        assert [row["phase"] for row in rows] == ["audit", "remediate", "deliver"]  # pragma: allowlist secret
        assert {row["exit"] for row in rows} == {1}
        assert {row["state"] for row in rows} == {"failed"}
        assert {row["source"] for row in rows} == {"missing"}

    def test_the_latest_marker_wins_when_a_failed_audit_follows_a_checkpoint(self):
        older = nps.format_phase_comment(
            loop="security", phase="audit", exit_code=0, timestamp="2026-12-24T09:37:12Z",
            audited_through="6cbf00a077fc77c00ced7257c75b6a2ffe148e93",
        )
        newer = nps.format_phase_comment(
            loop="security", phase="audit", exit_code=1, timestamp="2026-12-26T09:10:00Z",
        )
        rows = {row["phase"]: row for row in nps.account_phases([older, newer], loop="security")}
        assert rows["audit"]["exit"] == 1
        assert rows["audit"]["state"] == "failed"
        assert rows["audit"]["timestamp"] == "2026-12-26T09:10:00Z"

    def test_a_missing_phase_beside_a_posted_one_is_incomplete(self):
        audit = nps.format_phase_comment(
            loop="reliability", phase="audit", exit_code=0, timestamp=TS,
        )
        rows = {row["phase"]: row for row in nps.account_phases(audit, loop="reliability")}
        assert rows["audit"]["exit"] == 0
        assert rows["audit"]["source"] == "marker"
        assert rows["audit"]["state"] == "ran-no-change"
        assert rows["remediate"]["exit"] == 75
        assert rows["remediate"]["state"] == "failed"
        assert rows["remediate"]["source"] == "missing"
        assert rows["deliver"]["exit"] == 75  # pragma: allowlist secret
        assert rows["deliver"]["reason"] == "no-marker"  # pragma: allowlist secret

    def test_performance_with_no_marker_is_one_failed_phase(self):
        rows = nps.account_phases([], loop="performance")
        assert len(rows) == 1
        assert rows[0]["phase"] == "perf"
        assert rows[0]["exit"] == 1
        assert rows[0]["state"] == "failed"

    def test_roster_follows_each_loop_env(self):
        loops = REPO / "scripts" / "runner" / "loops"
        for path in sorted(loops.glob("*.env")):
            spec = ""
            for line in path.read_text().splitlines():
                if line.startswith("PHASES="):
                    spec = line.split("=", 1)[1].strip().strip('"')
            assert nps.expected_phases(path.stem) == nps.expected_phases(path.stem, spec)
