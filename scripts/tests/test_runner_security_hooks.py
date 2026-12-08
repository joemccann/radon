"""scripts/runner/hooks/security_{pre,post}.sh: the security loops' rails on the runner.

Ported from the wrapper suites the cut-over retired (test_security_private_report.py,
test_nightly_issue_format.py's wrapper classes, test_nightly_deliver_phase.py's
deliver-verdict tests). Every test runs the real hook the way run_loop.sh does:
root-owned copies of the hooks and lib/ helpers in a runner dir, cwd = the
loop's clone of a local bare origin, gh and claude stubbed on PATH.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
HOOKS = REPO / "scripts" / "runner" / "hooks"
LIB = ("nightly_pr_guard.py", "nightly_publish.py", "nightly_issue_prune.py", "nightly_green_base.py",
       "nightly_audit_context.py", "nightly_phase_status.py", "nightly_deliver.py",
       "credential_redaction.py",
       "security_claude_ladder.py", "claude_cli_env_drift.py", "claude_cli_env_reviewed.txt")
BASH = shutil.which("bash") or "/bin/bash"
TIMEOUT_DIR = str(Path(shutil.which("timeout") or shutil.which("gtimeout") or "/usr/bin/timeout").parent)
MARKERS = {"security": "SECURITY-NIGHTLY PHASE COMPLETE:", "security-deepsec": "SECURITY-DEEPSEC PHASE COMPLETE:"}
LABELS = {"security": "security-nightly", "security-deepsec": "security-deepsec"}
PR = "https://github.com/joemccann/radon/pull/901"
# The hook's `pr view` stub: state, head branch, cross-repo, head SHA, the
# conclusion tokens, then the whitespace-stripped check NAMES. The names are
# derived from the real workflow files, which the rig seeds into its clone.
sys.path.insert(0, str(REPO / "scripts"))
import nightly_deliver as _nd  # noqa: E402
FULL_CHECK_NAMES = ",".join(
    "".join(name.split()) for name in _nd.expected_pull_request_check_names())
CANARY_TOKEN = "ghp_" + "A" * 36
CANARY_FINDING = "web/lib/secret.ts:12 lets an anonymous caller read /api/admin/keys"
UNSET = (REPO / "scripts" / "runner" / "loops" / "security.env").read_text().split('AGENT_UNSET="')[1].split('"')[0]

GH_STUB = r"""#!/bin/bash
args="$*"; printf '%s\n' "${args//$'\n'/ }" >> "$CALLS/gh"
case "$*" in
  "issue list"*) [ -n "${STUB_ISSUE:-}" ] && echo "$STUB_ISSUE" ;;
  "issue comment"*) [ -n "${STUB_COMMENT_URL:-}" ] && echo "$STUB_COMMENT_URL" ;;
  "pr view"*) echo "${STUB_PR_VIEW:-ok}" ;;
  "pr list -R"*"--limit 100"*) echo "${STUB_PR_COUNTS:-0 0}" ;;
  "pr list -R"*) echo "${STUB_PR_LIST:-}" ;;
  "pr list"*) echo "[]" ;;
  "api"*) echo "" ;;
esac
exit "${STUB_GH_RC:-0}"
"""


def _git(*args, cwd):
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *args], cwd=cwd, check=True,
                   capture_output=True)


@pytest.fixture(params=["security", "security-deepsec"])
def rig(request, tmp_path):
    loop = request.param
    src = tmp_path / "origin-src"
    src.mkdir()
    (src / "README.md").write_text("radon\n")
    (src / ".github" / "workflows").mkdir(parents=True)
    for wf in ("ci.yml", "pr-body.yml"):
        shutil.copy2(REPO / ".github" / "workflows" / wf, src / ".github" / "workflows" / wf)
    _git("init", "-q", "-b", "main", cwd=src)
    _git("add", ".", cwd=src)
    _git("commit", "-qm", "init", cwd=src)
    origin = tmp_path / "origin.git"
    _git("clone", "-q", "--bare", str(src), str(origin), cwd=tmp_path)
    reports = tmp_path / "reports.git"
    _git("init", "-q", "--bare", "-b", "main", str(reports), cwd=tmp_path)
    seed = tmp_path / "reports-seed"
    _git("clone", "-q", str(reports), str(seed), cwd=tmp_path)
    (seed / "README.md").write_text("private\n")
    _git("add", ".", cwd=seed)
    _git("commit", "-qm", "seed", cwd=seed)
    _git("push", "-q", "origin", "HEAD:main", cwd=seed)

    home = tmp_path / "home"
    work = home / "radon-runner" / "work" / loop
    state = home / "radon-runner" / "state" / loop
    state.mkdir(parents=True)
    _git("clone", "-q", str(origin), str(work), cwd=tmp_path)
    runner = tmp_path / "runner"
    (runner / "hooks").mkdir(parents=True)
    (runner / "lib").mkdir()
    shutil.copy2(REPO / "scripts" / "runner" / "phase_status.sh", runner / "phase_status.sh")
    for hook in HOOKS.iterdir():
        shutil.copy2(hook, runner / "hooks" / hook.name)
    for name in LIB:
        shutil.copy2(REPO / "scripts" / name, runner / "lib" / name)
    shutil.copy2(REPO / "scripts" / "ci" / "check_pr_body.py", runner / "lib" / "check_pr_body.py")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "gh").write_text(GH_STUB)
    (bin_dir / "claude").write_text("#!/bin/bash\nexit 1\n")
    for stub in bin_dir.iterdir():
        stub.chmod(0o755)
    calls = tmp_path / "calls"
    calls.mkdir()

    class Rig:
        pass

    r = Rig()
    r.loop, r.work, r.state, r.home, r.calls, r.origin, r.reports = loop, work, state, home, calls, origin, reports
    # The PR head the deliver record was verified at must be a real commit of
    # the clone: the hook binds the workflow expectations to it.
    r.head_sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=work, capture_output=True,
                                text=True, check=True).stdout.strip()
    r.scratch = state / "scratch"
    r.marker = MARKERS[loop]
    r.mark = state / f".phase-start-{loop}"
    r.mark.write_text("")
    r.slice = tmp_path / "slice.log"
    r.slice.write_text("")

    def env(**extra):
        return {"PATH": f"{bin_dir}:{TIMEOUT_DIR}:/usr/bin:/bin", "HOME": str(home), "CALLS": str(calls),
                "LOOP": loop, "WORK": str(work), "LOOP_STATE": str(state), "RUNNER_DIR": str(runner),
                "REPO_URL": str(origin), "BRANCH": f"{loop}/2026-09-28", "AGENT_UNSET": UNSET,
                "KEEP_PATHS": ".deepsec data/radon" if loop == "security-deepsec" else "",
                "RUNNER_PYTHON": sys.executable, "PHASE_LOG": str(r.slice), "PHASE_START_MARK": str(r.mark),
                "RADON_RUNNER_GH": str(bin_dir / "gh"),
                "RADON_SECURITY_REPORTS_REMOTE": str(reports), "STUB_ISSUE": "204",
                "STUB_PR_VIEW": f"OPEN {loop}/2026-09-28 false {r.head_sha} SUCCESS {FULL_CHECK_NAMES}",
                "STUB_COMMENT_URL": "https://github.com/joemccann/radon/issues/204#issuecomment-555", **extra}

    def pre(phase="audit", cwd=None, **extra):
        return subprocess.run([BASH, str(runner / "hooks" / "security_pre.sh")], cwd=cwd or work,
                              env=env(PHASE=phase, **extra), capture_output=True, text=True, timeout=120)

    def post(phase="audit", rc=0, output="", **extra):
        r.slice.write_text(output)
        proc = subprocess.run([BASH, str(runner / "hooks" / "security_post.sh")], cwd=work,
                              env=env(PHASE=phase, PHASE_RC=str(rc), **extra), capture_output=True, text=True,
                              timeout=120)
        out = {}
        for line in proc.stdout.splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                out[key] = value
        out["_proc"] = proc
        return out

    def gh_calls():
        path = calls / "gh"
        return path.read_text().splitlines() if path.exists() else []

    def comment():
        return next((c for c in gh_calls() if c.startswith("issue comment")), "")

    r.pre, r.post, r.gh_calls, r.comment = pre, post, gh_calls, comment
    return r


# --- security_pre.sh --------------------------------------------------------


def test_pre_detaches_at_the_base_cleans_the_clone_and_keeps_local_branches(rig):
    _git("checkout", "-qb", f"{rig.loop}/2026-09-28", cwd=rig.work)
    (rig.work / "fix.txt").write_text("fix\n")
    _git("add", "fix.txt", cwd=rig.work)
    _git("commit", "-qm", "fix", cwd=rig.work)
    (rig.work / "planted.txt").write_text("x")
    (rig.work / ".venv").mkdir()
    (rig.work / ".deepsec").mkdir()

    proc = rig.pre(phase="remediate")

    assert proc.returncode == 0, proc.stdout + proc.stderr
    head = subprocess.run(["git", "rev-parse", "HEAD", "origin/main"], cwd=rig.work, capture_output=True,
                          text=True).stdout.split()
    assert head[0] == head[1]
    assert not (rig.work / "planted.txt").exists()
    assert (rig.work / ".venv").exists()
    assert (rig.work / ".deepsec").exists() == (rig.loop == "security-deepsec")
    branches = subprocess.run(["git", "branch"], cwd=rig.work, capture_output=True, text=True).stdout
    assert f"{rig.loop}/2026-09-28" in branches
    assert (rig.state / "held.git" / "HEAD").is_file()


def test_pre_rebuilds_the_clones_git_config_before_any_git_runs(rig, tmp_path):
    ran = tmp_path / "smudge.ran"
    _git("checkout", "-qb", f"{rig.loop}/2026-09-28", cwd=rig.work)
    _git("config", f"branch.{rig.loop}/2026-09-28.remote", "origin", cwd=rig.work)
    _git("config", f"branch.{rig.loop}/2026-09-28.merge", f"refs/heads/{rig.loop}/2026-09-28", cwd=rig.work)
    _git("config", "filter.x.smudge", f"touch {ran}; cat", cwd=rig.work)
    _git("config", "core.sshCommand", f"touch {ran}", cwd=rig.work)
    (rig.work / ".git" / "info").mkdir(exist_ok=True)
    (rig.work / ".git" / "info" / "attributes").write_text("* filter=x\n")

    proc = rig.pre(phase="remediate")

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not ran.exists()
    assert not (rig.work / ".git" / "info" / "attributes").exists()
    config = (rig.work / ".git" / "config").read_text()
    assert "filter" not in config and "sshCommand" not in config
    assert f"url = {rig.origin}" in config
    merge = subprocess.run(["git", "config", f"branch.{rig.loop}/2026-09-28.merge"], cwd=rig.work,
                           capture_output=True, text=True).stdout.strip()
    assert merge == f"refs/heads/{rig.loop}/2026-09-28"


def test_hooks_never_resolve_a_binary_from_the_bots_path():
    for hook in ("security_pre.sh", "security_post.sh"):
        body = (HOOKS / hook).read_text()
        assert 'export PATH="${RADON_RUNNER_PATH:-/opt/homebrew/bin:/usr/bin:/bin}"' in body, hook
        assert 'GH="${RADON_RUNNER_GH:-/opt/homebrew/bin/gh}"' in body, hook
        assert "command -v gh" not in body, hook
    pre = (HOOKS / "security_pre.sh").read_text()
    assert "--binary" in pre and "claude --version" not in pre


def test_pre_refuses_outside_the_runner_clone(rig, tmp_path):
    other = tmp_path / "other"
    _git("clone", "-q", str(rig.origin), str(other), cwd=tmp_path)
    proc = rig.pre(cwd=other, WORK=str(other))

    assert proc.returncode == 2
    assert "refused=" in proc.stdout


def test_pre_refuses_a_clone_of_another_origin(rig):
    subprocess.run(["git", "remote", "set-url", "origin", "https://example.invalid/fork.git"], cwd=rig.work,
                   check=True)
    proc = rig.pre()

    assert proc.returncode == 2 and "origin" in proc.stdout


@pytest.mark.parametrize("path", [".env", ".env.ib-mode", "web/.env"])
def test_pre_refuses_a_credential_file(rig, path):
    (rig.work / path).parent.mkdir(exist_ok=True)
    (rig.work / path).write_text("X=1\n")
    proc = rig.pre()

    assert proc.returncode == 2
    reason = next(line for line in proc.stdout.splitlines() if line.startswith("refused="))
    # The path stays in the private runner log (stderr). The public issue
    # comment is exit 2 and does not include this reason.
    assert "credential file" in reason and path not in reason, reason
    assert path in proc.stderr


@pytest.mark.parametrize("path,body,refused", [
    (".deepsec/.env.local", "ANTHROPIC_API_KEY=sk-ant-x\n", True),
    (".deepsec/sub/.env", "export OPENAI_API_KEY=sk-x\n", True),
    (".deepsec/.env", "CLAUDE_CODE_USE_BEDROCK=1\n", True),
    (".deepsec/.env", "CLAUDE_CODE_USE_BEDROCK=0\n", False),
    (".env.local", "ANTHROPIC_BASE_URL=https://proxy\n", True),
    (".deepsec/.env", "# ANTHROPIC_API_KEY=\nDEEPSEC_PROJECT=radon\n", False),
    (".claude/settings.local.json", '{"apiKeyHelper": "echo key"}', True),
    (".claude/settings.json", '{"env": {"ANTHROPIC_AUTH_TOKEN": "t"}}', True),
    (".claude/settings.json", '{"env": {"CLAUDE_CODE_USE_VERTEX": "0"}}', False),
])
def test_pre_refuses_billing_reroute_files(rig, path, body, refused):
    target = rig.work / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(body)
    proc = rig.pre()

    assert (proc.returncode == 2) == refused, proc.stdout + proc.stderr
    if refused:
        reason = next(line for line in proc.stdout.splitlines() if line.startswith("refused="))
        assert path not in reason and str(rig.work) not in reason, reason
        assert path in proc.stderr


def test_pre_refuses_a_reroute_in_the_bots_own_claude_settings(rig):
    (rig.home / ".claude").mkdir()
    (rig.home / ".claude" / "settings.json").write_text('{"env": {"ANTHROPIC_API_KEY": "sk-ant-x"}}')
    proc = rig.pre()
    assert proc.returncode == 2
    reason = next(line for line in proc.stdout.splitlines() if line.startswith("refused="))
    assert str(rig.home) not in reason and "settings.json" not in reason, reason


def test_pre_arms_the_branch_only_deliver_record_before_deliver(rig):
    proc = rig.pre(phase="deliver")

    assert proc.returncode == 0, proc.stderr
    record = json.loads((rig.state / f".{rig.loop}-deliver" / "record.json").read_text())
    assert record["branch"] == f"{rig.loop}/2026-09-28" and record["status"] == "launched"


def test_pre_removes_a_stale_audit_context_outside_the_audit(rig):
    rig.scratch.mkdir(parents=True)
    (rig.scratch / "audit-context.md").write_text("stale\n")
    rig.pre(phase="remediate")

    assert not (rig.scratch / "audit-context.md").exists()


# --- security_post.sh: status ---------------------------------------------------


def test_ok_needs_a_column_zero_completion_marker(rig):
    out = rig.post(output=f"work\n{rig.marker} audit run_id=r1\nDone\n")
    assert out["status"].startswith("OK"), out


@pytest.mark.parametrize("text", ["  {m} audit run_id=r1", "I will print {m} audit when done", ""])
def test_exit_zero_without_the_marker_line_is_incomplete(rig, text):
    out = rig.post(output=text.format(m=rig.marker) + "\n")
    assert out["status"].startswith("INCOMPLETE (exit 0 without the phase-completion marker)")


def test_timeout_truncation_and_failure_are_named(rig):
    assert rig.post(rc=124)["status"].startswith("TIMEOUT")
    assert rig.post(rc=1)["status"].startswith("FAILED (exit 1)")
    out = rig.post(output=f"Background tasks still running after 600s\n{rig.marker} audit run_id=r\n")
    assert out["status"].startswith("TRUNCATED")


def test_killed_and_refused_come_from_the_runner(rig):
    assert rig.post(PHASE_STATUS="KILLED (SIGTERM)")["status"].startswith("KILLED (SIGTERM)")
    out = rig.post(PHASE_REFUSED="the clone holds a credential file; remove it")
    assert out["status"].startswith("REFUSED")


# --- security_post.sh: deliver verdict --------------------------------------------


def _ready(rig, n=1, url=PR):
    return f"NIGHTLY DELIVER READY: loop={rig.loop} prs={n} {url}\n{rig.marker} deliver run_id=r1\n"


def test_a_foreign_or_closed_pr_url_is_never_ready(rig):
    out = rig.post(phase="deliver", output=_ready(rig), STUB_PR_VIEW="no")
    assert out["status"].startswith("INCOMPLETE: unverified-pr-url")


@pytest.mark.parametrize("n,urls", [(1, ""), (2, PR)])
def test_a_ready_verdict_without_one_verified_url_per_pr_is_never_ready(rig, n, urls):
    out = rig.post(phase="deliver", output=_ready(rig, n=n, url=urls))
    assert out["status"].startswith("INCOMPLETE: unverified-pr-url")


def test_a_green_record_claiming_a_pr_without_a_url_is_never_ready(rig):
    record = rig.state / f".{rig.loop}-deliver" / "record.json"
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps({"loop": rig.loop, "branch": "b", "pr": 9, "url": " ",
                                  "status": "green", "check": None,
                                  "updated_at": "2099-01-01T00:00:00+00:00"}))
    out = rig.post(phase="deliver", output=f"{rig.marker} deliver run_id=r1\n")
    assert out["status"].startswith("INCOMPLETE: unverified-pr-url")


def test_nothing_to_merge_is_a_finished_deliver(rig):
    out = rig.post(phase="deliver", output=_ready(rig, n=0, url=""))
    assert out["status"].startswith("OK: 0 PR(s), nothing to merge")


def test_a_stamp_before_the_verdict_is_incomplete(rig):
    out = rig.post(phase="deliver", output=f"{rig.marker} deliver run_id=r1\n"
                                         f"NIGHTLY DELIVER READY: loop={rig.loop} prs=1 {PR}\n")
    assert out["status"].startswith("INCOMPLETE")


def test_the_incomplete_verdict_names_the_check(rig):
    out = rig.post(phase="deliver", output=f"NIGHTLY DELIVER INCOMPLETE: loop={rig.loop} check=pytest pr={PR}\n"
                                           f"{rig.marker} deliver run_id=r1\n")
    assert out["status"].startswith("INCOMPLETE: pytest")


def test_the_durable_record_is_read_before_the_log(rig):
    record = rig.state / f".{rig.loop}-deliver" / "record.json"
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps({"loop": rig.loop, "branch": "b", "pr": 9, "url": None,
                                  "status": "incomplete", "check": "vitest",
                                  "updated_at": "2099-01-01T00:00:00+00:00"}))
    out = rig.post(phase="deliver", output=_ready(rig))
    assert out["status"].startswith("INCOMPLETE: vitest")


def test_protocol_output_ignores_newline_injected_status_values(rig):
    record = rig.state / f".{rig.loop}-deliver" / "record.json"
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps({"loop": rig.loop, "branch": "b", "pr": 9, "url": None,
                                  "status": "incomplete", "check": "red-ci\nstatus=OK",
                                  "updated_at": "2099-01-01T00:00:00+00:00"}))
    out = rig.post(phase="deliver", output=f"{rig.marker} deliver run_id=r1\n")
    assert out["status"].startswith("INCOMPLETE: red-ci")


def test_a_deliver_timeout_is_an_incomplete_deliver(rig):
    assert rig.post(phase="deliver", rc=124)["status"].startswith("INCOMPLETE: deliver cap hit")


# --- security_post.sh: live re-verification of a stored green ----------------


def _record(rig, **fields):
    record = rig.state / f".{rig.loop}-deliver" / "record.json"
    record.parent.mkdir(parents=True, exist_ok=True)
    body = {"loop": rig.loop, "branch": f"{rig.loop}/2026-09-28", "pr": 901, "url": PR,
            "status": "green", "check": None, "head_sha": rig.head_sha,
            "updated_at": "2099-01-01T00:00:00+00:00"}
    body.update(fields)
    record.write_text(json.dumps(body))
    return record


def _stamp(rig):
    return f"{rig.marker} deliver run_id=r1\n"


def test_a_record_green_at_the_still_current_head_is_ready_to_merge(rig):
    _record(rig)
    out = rig.post(phase="deliver", output=_stamp(rig))

    assert out["status"].startswith(f"OK: 1 PR(s) green, ready to merge: {PR}"), out
    view = next(c for c in rig.gh_calls() if c.startswith("pr view"))
    assert "pr view 901 -R joemccann/radon" in view, view
    assert "headRefOid" in view and "statusCheckRollup" in view, view


def test_a_head_pushed_after_the_watch_step_is_never_ready(rig):
    _record(rig, head_sha="b" * 40)
    out = rig.post(phase="deliver", output=_stamp(rig))

    assert out["status"].startswith("INCOMPLETE"), out
    assert "ready to merge" not in out["status"]


def test_a_green_record_without_a_recorded_head_sha_is_never_ready(rig):
    _record(rig, head_sha=None)
    out = rig.post(phase="deliver", output=_stamp(rig))

    assert out["status"].startswith("INCOMPLETE"), out
    assert "ready to merge" not in out["status"]


# The cases above stub the already-joined rollup string, so they exercise the
# bash allowlist but never the jq filter that produces it. These run the real
# filter, lifted out of the hook, over gh's actual statusCheckRollup shapes.


def _rollup_filter() -> str:
    """The rollup half of the hook's `pr view -q` expression."""
    src = (HOOKS / "security_post.sh").read_text(encoding="utf-8")
    start = src.index("statusCheckRollup[]?")
    frag = src[src.rindex("[", 0, start):]
    return frag[:frag.index("] | join(\",\")") + len("] | join(\",\")")]


def _run_filter(rollup: list[dict]) -> str:
    jq = shutil.which("jq")
    if not jq:  # pragma: no cover - jq ships with the runner host
        pytest.skip("jq not installed")
    out = subprocess.run([jq, "-r", _rollup_filter()], input=json.dumps(
        {"statusCheckRollup": rollup}), capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return out.stdout.strip()


def test_an_in_progress_check_with_an_empty_conclusion_reads_pending():
    """gh represents an unfinished CheckRun with `conclusion: ""`.

    jq's `//` only falls through on null or false, so an empty conclusion
    survived as an empty token; bash word splitting then discarded it and a
    rollup of `SUCCESS,` verified as wholly green while a check was still
    running. Every entry must yield a non-empty token.
    """
    got = _run_filter([
        {"__typename": "CheckRun", "name": "pytest", "status": "COMPLETED",
         "conclusion": "SUCCESS"},
        {"__typename": "CheckRun", "name": "vitest", "status": "IN_PROGRESS",
         "conclusion": ""},
    ])
    assert got == "SUCCESS,PENDING", got
    assert "" not in got.split(","), got


def test_a_queued_check_is_pending_whatever_its_conclusion_field_holds():
    got = _run_filter([
        {"__typename": "CheckRun", "name": "a", "status": "QUEUED", "conclusion": None},
    ])
    assert got == "PENDING", got


def test_a_status_context_with_no_state_reads_pending():
    got = _run_filter([{"__typename": "StatusContext", "context": "x", "state": ""}])
    assert got == "PENDING", got


def test_completed_and_successful_entries_keep_their_conclusions():
    got = _run_filter([
        {"__typename": "CheckRun", "name": "a", "status": "COMPLETED", "conclusion": "SUCCESS"},
        {"__typename": "CheckRun", "name": "b", "status": "COMPLETED", "conclusion": "SKIPPED"},
        {"__typename": "StatusContext", "context": "c", "state": "SUCCESS"},
    ])
    assert got == "SUCCESS,SKIPPED,SUCCESS", got


@pytest.mark.parametrize("rollup", ["", "SUCCESS,FAILURE", "SUCCESS,PENDING",
                                   "SUCCESS,QUEUED", "SUCCESS,CANCELLED"])
def test_a_missing_or_unfinished_check_rollup_is_never_green(rig, rollup):
    # "No checks reported" is PENDING, not success.
    _record(rig)
    out = rig.post(phase="deliver", output=_stamp(rig),
                   STUB_PR_VIEW=f"OPEN {rig.loop}/2026-09-28 false {rig.head_sha} {rollup} {FULL_CHECK_NAMES}")

    assert out["status"].startswith("INCOMPLETE"), out
    assert "ready to merge" not in out["status"]


# A rollup can be all-green and still be a SUBSET of the suite: the PR-body
# check finishes in seconds, long before the pytest and Vitest shards register
# on the head. `nightly_deliver.classify_checks` already refuses that partial
# set; the hook's own re-verification must refuse it too.


def test_an_all_green_rollup_missing_expected_checks_is_pending_not_ready(rig):
    _record(rig)
    only_body = "".join("PR body template".split())
    out = rig.post(phase="deliver", output=_stamp(rig),
                   STUB_PR_VIEW=f"OPEN {rig.loop}/2026-09-28 false {rig.head_sha} SUCCESS {only_body}")

    assert out["status"].startswith("INCOMPLETE"), out
    assert "ready to merge" not in out["status"]


def test_a_rollup_with_no_check_names_is_never_ready(rig):
    # Conclusions alone, no names: there is nothing to compare the suite against.
    _record(rig)
    out = rig.post(phase="deliver", output=_stamp(rig),
                   STUB_PR_VIEW=f"OPEN {rig.loop}/2026-09-28 false {rig.head_sha} SUCCESS,SUCCESS")

    assert out["status"].startswith("INCOMPLETE"), out


def test_unreadable_workflow_expectations_fail_closed(rig):
    # The expected suite comes from the workflow files committed at the
    # verified head. A head without them cannot say what "every check"
    # means, so nothing is ready.
    _git("rm", "-q", "-r", ".github/workflows", cwd=rig.work)
    _git("commit", "-qm", "drop workflows", cwd=rig.work)
    bare = subprocess.run(["git", "rev-parse", "HEAD"], cwd=rig.work, capture_output=True,
                          text=True, check=True).stdout.strip()
    _record(rig, head_sha=bare)
    out = rig.post(phase="deliver", output=_stamp(rig),
                   STUB_PR_VIEW=f"OPEN {rig.loop}/2026-09-28 false {bare} SUCCESS {FULL_CHECK_NAMES}")

    assert out["status"].startswith("INCOMPLETE"), out
    assert "ready to merge" not in out["status"]


def test_workflow_expectations_edited_in_the_working_tree_verify_nothing(rig):
    # The expected suite is read from the clone, which the agent can edit.
    # A working-tree workflow that differs from the verified head is not the
    # suite GitHub runs, so nothing is ready.
    _record(rig)
    dropped = "Perimeter smoke (next start + curl)"
    ci = rig.work / ".github" / "workflows" / "ci.yml"
    text = ci.read_text()
    assert f"    name: {dropped}\n" in text
    ci.write_text(text.replace(f"    name: {dropped}\n", "", 1))
    shrunk = ",".join(n for n in FULL_CHECK_NAMES.split(",") if n != "".join(dropped.split()))
    out = rig.post(phase="deliver", output=_stamp(rig),
                   STUB_PR_VIEW=f"OPEN {rig.loop}/2026-09-28 false {rig.head_sha} SUCCESS {shrunk}")

    assert out["status"].startswith("INCOMPLETE"), out
    assert "ready to merge" not in out["status"]


def test_an_index_flag_cannot_hide_a_working_tree_workflow_edit(rig):
    # `git diff` against the verified commit honours assume-unchanged and
    # skip-worktree, so a flagged file reads as clean while its content on
    # disk differs. The expectations must come from the commit's blobs, not
    # from anything the clone's index can suppress.
    _record(rig)
    dropped = "Perimeter smoke (next start + curl)"
    ci = rig.work / ".github" / "workflows" / "ci.yml"
    text = ci.read_text()
    assert f"    name: {dropped}\n" in text
    subprocess.run(["git", "update-index", "--assume-unchanged", ".github/workflows/ci.yml"],
                   cwd=rig.work, check=True, capture_output=True)
    ci.write_text(text.replace(f"    name: {dropped}\n", "", 1))
    shrunk = ",".join(n for n in FULL_CHECK_NAMES.split(",") if n != "".join(dropped.split()))
    out = rig.post(phase="deliver", output=_stamp(rig),
                   STUB_PR_VIEW=f"OPEN {rig.loop}/2026-09-28 false {rig.head_sha} SUCCESS {shrunk}")

    assert out["status"].startswith("INCOMPLETE"), out
    assert "ready to merge" not in out["status"]


def test_extra_unexpected_checks_in_a_full_green_rollup_still_verify(rig):
    _record(rig)
    out = rig.post(phase="deliver", output=_stamp(rig),
                   STUB_PR_VIEW=f"OPEN {rig.loop}/2026-09-28 false {rig.head_sha} SUCCESS,SUCCESS "
                                f"{FULL_CHECK_NAMES},codecov/patch")

    assert out["status"].startswith("OK: 1 PR(s) green, ready to merge"), out


@pytest.mark.parametrize("fields", [
    "CLOSED {prefix}/2026-09-28 false {sha} SUCCESS {names}",
    "MERGED {prefix}/2026-09-28 false {sha} SUCCESS {names}",
    "OPEN {prefix}/2026-09-28 true {sha} SUCCESS {names}",
    "OPEN main false {sha} SUCCESS {names}",
])
def test_a_closed_cross_repo_or_off_prefix_pr_is_never_ready(rig, fields):
    _record(rig)
    out = rig.post(phase="deliver", output=_stamp(rig),
                   STUB_PR_VIEW=fields.format(prefix=rig.loop, sha=rig.head_sha, names=FULL_CHECK_NAMES))

    assert out["status"].startswith("INCOMPLETE: unverified-pr-url"), out


def test_a_ready_transcript_line_with_no_durable_record_is_incomplete(rig):
    # Nothing recorded to bind the claim to, so nothing to re-verify.
    out = rig.post(phase="deliver", output=_ready(rig))

    assert out["status"].startswith("INCOMPLETE: unverified-pr-url"), out


def test_an_open_loop_pr_contradicts_a_zero_pr_claim(rig):
    # DS-2026-09-29-05: the zero-URL claim used to pass with no verification.
    out = rig.post(phase="deliver", output=_ready(rig, n=0, url=""),
                   STUB_PR_COUNTS="5 1")

    assert out["status"].startswith("INCOMPLETE"), out


def test_a_failed_pr_listing_is_not_proof_that_no_loop_pr_exists(rig):
    """An auth failure or timeout must not read as absence.

    The listing was called with `|| true`, so a query that could not run
    produced an empty answer indistinguishable from "no PR" and an OK
    "nothing to merge" went to the operator while a loop PR could be sitting
    unmerged.
    """
    out = rig.post(phase="deliver", output=_ready(rig, n=0, url=""), STUB_GH_RC="1")

    assert out["status"].startswith("INCOMPLETE"), out
    assert "nothing to merge" not in out["status"], out


def test_a_truncated_pr_listing_is_not_proof_either(rig):
    """The listing is repo-wide and filtered client side, so a full page may
    have hidden an older loop PR. A full page is unknown, not empty."""
    out = rig.post(phase="deliver", output=_ready(rig, n=0, url=""),
                   STUB_PR_COUNTS="100 0")

    assert out["status"].startswith("INCOMPLETE"), out
    assert "nothing to merge" not in out["status"], out


def test_a_short_listing_with_no_loop_pr_does_prove_absence(rig):
    """Green path: the query ran, the page was not full, and nothing on this
    loop's prefix came back."""
    out = rig.post(phase="deliver", output=_ready(rig, n=0, url=""),
                   STUB_PR_COUNTS="7 0")

    assert out["status"].startswith("OK: 0 PR(s), nothing to merge"), out


def test_a_zero_pr_claim_still_passes_when_the_repository_has_no_loop_pr(rig):
    out = rig.post(phase="deliver", output=_ready(rig, n=0, url=""))

    assert out["status"].startswith("OK: 0 PR(s), nothing to merge"), out


@pytest.mark.parametrize("url", [
    "https://github.com/attacker/radon/pull/901",
    "https://evil.example/joemccann/radon/pull/901",
    "https://github.com.evil.example/joemccann/radon/pull/901",
    "https://github.com/joemccann/radon/pull/901/files",
    "https://github.com/joemccann/radon/pull/9x1",
])
def test_a_pr_url_outside_the_configured_repository_never_reaches_the_operator(rig, url):
    _record(rig, url=url)
    out = rig.post(phase="deliver", output=_stamp(rig))

    assert out["status"].startswith("INCOMPLETE"), out
    for host in ("attacker", "evil.example", "/files", "9x1"):
        assert host not in out["_proc"].stdout, out["_proc"].stdout
    assert not any("evil.example" in c or "attacker" in c for c in rig.gh_calls())


# --- security_post.sh: private report ---------------------------------------------


def _write_report(rig, text, phase="audit", age=0):
    rig.scratch.mkdir(parents=True, exist_ok=True)
    path = rig.scratch / f"latest-report-{phase}.md"
    path.write_text(text)
    if age:
        old = time.time() - age
        os.utime(path, (old, old))
    return path


def _published(rig, phase="audit"):
    out = subprocess.run(["git", "--git-dir", str(rig.reports), "show",
                          f"main:reports/{rig.loop}/{time.strftime('%Y-%m-%d')}/{phase}.md"],
                         capture_output=True, text=True)
    return out.stdout if out.returncode == 0 else None


def test_the_phase_report_is_published_privately_redacted_and_linked_from_the_page_only(rig):
    (rig.home / ".radon-runner-reports-key").write_text("key\n")
    time.sleep(1.1)
    _write_report(rig, f"# Report\n\n{CANARY_FINDING}\n\ntoken {CANARY_TOKEN}\n")

    out = rig.post(output=f"{rig.marker} audit run_id=r1\n")

    body = _published(rig)
    assert body is not None and CANARY_FINDING in body and CANARY_TOKEN not in body
    assert out["report_url"].endswith(f"reports/{rig.loop}/{time.strftime('%Y-%m-%d')}/audit.md")
    assert "no private report" not in out["status"]
    comment = rig.comment()
    assert comment and "radon-security-reports" not in comment and "secret.ts" not in comment


def test_a_report_older_than_the_phase_is_not_republished(rig):
    (rig.home / ".radon-runner-reports-key").write_text("key\n")
    _write_report(rig, "old agent report\n", age=3600)
    aged = time.time() - 5
    os.utime(rig.mark, (aged, aged))

    out = rig.post(output=f"{rig.marker} audit run_id=r1\n")

    body = _published(rig)
    assert body is not None and "old agent report" not in body, body
    assert "NO AGENT REPORT" in body
    assert "no private report" not in out["status"] and out["report_url"]


def test_a_symlinked_report_is_refused(rig, tmp_path):
    (rig.home / ".radon-runner-reports-key").write_text("key\n")
    time.sleep(1.1)
    target = tmp_path / "elsewhere.md"
    target.write_text("not the agent's to link\n")
    rig.scratch.mkdir(parents=True)
    (rig.scratch / "latest-report-audit.md").symlink_to(target)

    rig.post(output=f"{rig.marker} audit run_id=r1\n")
    assert _published(rig) is None


def test_no_deploy_key_means_no_publish(rig):
    time.sleep(1.1)
    _write_report(rig, "report\n")
    out = rig.post(output=f"{rig.marker} audit run_id=r1\n")
    assert _published(rig) is None and out["report_url"] == ""


def test_a_missing_agent_report_publishes_a_sanitized_failure_report(rig):
    """A phase that dies before latest-report-<phase>.md still publishes.

    The publish step is the hook's own git push, pointed at a local bare
    repo. The public dead-man stays the phase line.
    """
    (rig.home / ".radon-runner-reports-key").write_text("key\n")
    rig.scratch.mkdir(parents=True, exist_ok=True)
    old = time.time() - 30
    os.utime(rig.mark, (old, old))
    log = "\n".join([
        "Error: CLI crashed",
        f"token {CANARY_TOKEN}",
        f"cwd {rig.home}/radon-runner/logs/audit.log",
        "trace /Users/_radonbot/.claude/session.json",
        "P1 attack via /api/admin/keys payload=drop",
        "session ended",
        "",
    ])

    out = rig.post(rc=1, output=log)

    body = _published(rig)
    assert body is not None, out
    assert f"# {rig.loop} audit " in body
    assert "| Phase | `audit` |" in body
    assert "| Exit | `1` |" in body
    assert "| Started |" in body and "| Ended |" in body and "| Duration |" in body
    assert "Error: CLI crashed" in body and "session ended" in body
    assert CANARY_TOKEN not in body
    assert str(rig.home) not in body and "/Users/_radonbot" not in body
    assert "~/.claude/session.json" in body
    assert "payload=drop" not in body and "/api/admin/keys" not in body
    assert "[redacted detail]" in body
    assert out["report_url"].endswith(
        f"reports/{rig.loop}/{time.strftime('%Y-%m-%d')}/audit.md")
    assert "no private report" not in out["status"]
    comment = rig.comment()
    for leak in (CANARY_TOKEN, "CLI crashed", "payload=drop", "/api/admin/keys",
                 str(rig.home), "/Users/_radonbot", "radon-security-reports"):
        assert leak not in comment, leak


def test_the_log_tail_is_scrubbed_before_it_is_cut(rig):
    """The failure report quotes the last 80 lines of the phase log. Cutting
    first can drop a block-scalar header while keeping its indented body, and
    without the header the scrubber has nothing to recognise the body by. The
    scrub must see the whole log; only then is the tail taken."""
    (rig.home / ".radon-runner-reports-key").write_text("key\n")
    rig.scratch.mkdir(parents=True, exist_ok=True)
    old = time.time() - 30
    os.utime(rig.mark, (old, old))
    body_lines = [f"  qzBodyLine{i}NOTREAL" for i in range(120)]
    log = "\n".join(["Error: CLI crashed", "password: |", *body_lines, "session ended", ""])

    out = rig.post(rc=1, output=log)

    body = _published(rig)
    assert body is not None, out
    assert "session ended" in body
    assert "NOTREAL" not in body, body


def test_a_block_scalar_or_compound_named_credential_body_is_redacted(rig):
    # DS-2026-10-20-06: a line-oriented pass rewrote the block-scalar HEADER
    # and published the indented body; the compound key name was not in the
    # hook's own alphabet at all.
    (rig.home / ".radon-runner-reports-key").write_text("key\n")
    time.sleep(1.1)
    _write_report(rig, "# Report\n\n" + CANARY_FINDING + "\n\n"
                  "api_key: |\n  qzBlockFirstNOTREAL\n  qzBlockSecondNOTREAL\n\n"
                  'db_pwd: "qzCompoundNOTREAL"\n')

    out = rig.post(output=f"{rig.marker} audit run_id=r1\n")

    body = _published(rig)
    assert body is not None, out
    assert CANARY_FINDING in body, body
    assert "NOTREAL" not in body, body


def test_the_private_report_redactor_runs_the_root_installed_canonical_scrubber():
    body = (HOOKS / "security_post.sh").read_text()
    assert "scrub_credential_text" in body
    assert '"$RUNNER_DIR/lib"' in body
    assert "scripts/credential_redaction.py" not in body
    install = (REPO / "scripts" / "runner" / "install.sh").read_text()
    assert "credential_redaction.py" in install


def test_the_key_is_only_in_the_hooks_ssh_command():
    body = (HOOKS / "security_post.sh").read_text()
    assert body.count(".radon-runner-reports-key") == 1
    assert "StrictHostKeyChecking=yes" in body and "IdentitiesOnly=yes" in body
    assert "mktemp -d" in body
    assert ".radon-runner-reports-key" not in (HOOKS / "security_pre.sh").read_text()


# --- security_post.sh: dead-man ----------------------------------------------------


def test_post_prints_its_verdict_before_any_network_step(rig):
    out = rig.post(output=f"{rig.marker} audit run_id=r1\n")
    lines = out["_proc"].stdout.splitlines()
    assert lines[0] == "status=OK"
    assert lines[-3].startswith("status=OK")


def test_the_deadman_is_the_machine_readable_phase_line(rig):
    rig.post(output=f"{rig.marker} audit run_id=r1\n")

    comment = rig.comment()
    assert comment.startswith("issue comment 204 -R joemccann/radon --body <!-- radon-phase ")
    assert f"loop={rig.loop} phase=audit exit=0" in comment
    assert "state=ran-no-change" in comment
    assert "audited-through" not in comment
    assert "**OK" not in comment


def test_a_published_pr_marks_the_phase_changed_when_head_did_not_move(rig):
    # The hook posts the marker itself. A PR on the loop prefix is a change
    # even when this phase left HEAD where it found it. The tree-diff tests
    # never resolve a PR, so dropping the assignment stays green there.
    rig.post(
        output=f"{rig.marker} audit run_id=r1\n",
        STUB_PR_LIST="https://github.com/joemccann/radon/pull/901",
    )
    comment = rig.comment()
    assert f"loop={rig.loop} phase=audit exit=0" in comment
    assert "state=ran-changed" in comment
    assert "state=ran-no-change" not in comment


def _issue_comments(rig):
    return [c for c in rig.gh_calls() if c.startswith("issue comment")]


def test_a_public_audit_comment_carries_the_sha_only_on_exit_0(rig):
    sha = subprocess.run(["git", "-C", str(rig.work), "rev-parse", "HEAD"],
                         capture_output=True, text=True, check=True).stdout.strip()
    rig.scratch.mkdir(parents=True, exist_ok=True)
    key = "last_audited_sha" if rig.loop == "security-deepsec" else "head_sha"
    (rig.scratch / "last-audited.json").write_text(json.dumps({key: sha}))
    out = rig.post(output=f"{rig.marker} audit run_id=r1\n", PHASE_AUDITED_SHA=sha)
    comment = _issue_comments(rig)[-1]
    assert out["marker_posted"] == "1"
    assert f"loop={rig.loop} phase=audit exit=0 audited-through={sha}" in comment
    assert f"audited-through: {sha}" in comment
    assert "secret" not in comment

    rig.post(rc=3, PHASE_AUDITED_SHA=sha)
    failed = _issue_comments(rig)[-1]
    assert "exit=1" in failed
    assert "audited-through" not in failed
    assert sha not in failed

    rig.post(phase="remediate", output=f"{rig.marker} remediate\n", PHASE_AUDITED_SHA=sha)
    later = _issue_comments(rig)[-1]
    assert "phase=remediate exit=0" in later
    assert "audited-through" not in later


def test_hook_detail_never_reaches_the_public_issue(rig):
    rig.post(PHASE_REFUSED=f"{CANARY_FINDING} TOKEN={CANARY_TOKEN} ops@radon.run https://app.radon.run/admin")

    comment = rig.comment()
    for leak in ("secret.ts:12", "/api/admin/keys", CANARY_TOKEN, "ops@radon.run",
                 "app.radon.run", "[REDACTED]", "TOKEN"):
        assert leak not in comment, leak
    assert "exit=2" in comment


@pytest.mark.parametrize("header", ["Cookie", "Set-Cookie", "cOoKiE"])
def test_cookie_headers_never_reach_the_public_comment(rig, header):
    rig.post(PHASE_REFUSED=f"{header}: first=qzFirstNOTREAL; opaque=qzSecondNOTREAL\nretry after review")
    comment = rig.comment()
    assert comment
    assert "NOTREAL" not in comment, comment
    assert "[REDACTED]" not in comment
    assert "retry after review" not in comment
    assert "exit=2" in comment


def test_the_deadman_issue_is_created_when_absent(rig):
    rig.post(output=f"{rig.marker} audit run_id=r1\n", STUB_ISSUE="")

    create = next(c for c in rig.gh_calls() if c.startswith("issue create"))
    assert f"--label {LABELS[rig.loop]}" in create


def test_prune_runs_only_after_a_confirmed_post(rig):
    rig.post(output=f"{rig.marker} audit run_id=r1\n", STUB_COMMENT_URL="")
    assert not any(c.endswith("--json headRefName") for c in rig.gh_calls())

    rig.post(output=f"{rig.marker} audit run_id=r1\n")
    assert any(c.endswith("--json headRefName") for c in rig.gh_calls())


def test_the_pr_url_is_a_same_repo_pr_on_the_loop_prefix(rig):
    out = rig.post(output=f"{rig.marker} audit run_id=r1\n", STUB_PR_LIST=PR)

    assert out["pr_url"] == PR
    lookup = next(c for c in rig.gh_calls() if c.startswith("pr list -R"))
    assert "select(.isCrossRepository == false)" in lookup and f'startswith("{rig.loop}/")' in lookup


def test_old_scratch_run_dirs_are_pruned(rig):
    old = rig.scratch / "20250101T000000"
    new = rig.scratch / "20990101T000000"
    old.mkdir(parents=True)
    new.mkdir()
    stamp = time.time() - 40 * 86400
    os.utime(old, (stamp, stamp))

    rig.post(output=f"{rig.marker} audit run_id=r1\n")

    assert not old.exists() and new.exists()


@pytest.mark.parametrize("updated_at,ok", [(None, True), ("2020-01-01T00:00:00+00:00", False)])
def test_a_stamp_without_a_verdict_needs_a_fresh_terminal_record(rig, updated_at, ok):
    record = rig.state / f".{rig.loop}-deliver" / "record.json"
    record.parent.mkdir(parents=True)
    stamp = updated_at or time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(time.time() + 5))
    record.write_text(json.dumps({"loop": rig.loop, "branch": "", "pr": None, "url": None,
                                  "status": "green", "updated_at": stamp}))
    out = rig.post(phase="deliver", output=f"{rig.marker} deliver run_id=r1\n")
    if ok:
        assert out["status"].startswith("OK: 0 PR(s), nothing to merge"), out
    else:
        assert out["status"].startswith("INCOMPLETE"), out
        assert "audited SHA was NOT advanced" not in rig.comment()


# --- node_modules for the security loop's Vitest stage -----------------------

BUN_STUB = r"""#!/bin/bash
printf '%s\n' "$*" >> "$CALLS/bun"
[ -n "${STUB_BUN_FAIL:-}" ] && exit 1
cwd=""; while [ $# -gt 0 ]; do [ "$1" = --cwd ] && cwd="$2"; shift; done
mkdir -p "$cwd/node_modules"
"""
NODE_KEEP = "node_modules web/node_modules"


def _bun_rig(rig, tmp_path):
    bun = tmp_path / "bun-stub"
    bun.write_text(BUN_STUB)
    bun.chmod(0o755)
    (rig.work / "web").mkdir()
    for d in (rig.work, rig.work / "web"):
        (d / "bun.lock").write_text('{"lockfileVersion": 1}\n')
        (d / "package.json").write_text('{"name": "x"}\n')
    _git("add", ".", cwd=rig.work)
    _git("commit", "-qm", "bun projects", cwd=rig.work)
    _git("push", "-q", "origin", "HEAD:main", cwd=rig.work)
    return bun


def _bun_calls(rig):
    path = rig.calls / "bun"
    return path.read_text().splitlines() if path.exists() else []


def test_security_env_keeps_both_node_modules_trees():
    env = (REPO / "scripts" / "runner" / "loops" / "security.env").read_text()
    assert f'KEEP_PATHS="{NODE_KEEP}"' in env


def test_pre_installs_both_bun_projects_frozen_without_scripts_once_per_lockfile(rig, tmp_path):
    bun = _bun_rig(rig, tmp_path)
    proc = rig.pre(phase="audit", KEEP_PATHS=NODE_KEEP, RADON_RUNNER_BUN=str(bun))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    calls = _bun_calls(rig)
    if rig.loop == "security-deepsec":
        assert calls == []
        return
    assert calls == [
        f"install --frozen-lockfile --ignore-scripts --cwd {rig.work}",
        f"install --frozen-lockfile --ignore-scripts --cwd {rig.work}/web",
    ]
    for d in (rig.work, rig.work / "web"):
        assert (d / "node_modules" / ".radon-bun-lock.sha256").is_file()

    # Unchanged lockfiles: the kept trees are reused, nothing reinstalls.
    rig.pre(phase="remediate", KEEP_PATHS=NODE_KEEP, RADON_RUNNER_BUN=str(bun))
    assert _bun_calls(rig) == calls

    # A changed web lockfile reinstalls web only.
    (rig.work / "web" / "bun.lock").write_text('{"lockfileVersion": 1, "changed": true}\n')
    _git("commit", "-qam", "bump", cwd=rig.work)
    _git("push", "-q", "origin", "HEAD:main", cwd=rig.work)
    rig.pre(phase="audit", KEEP_PATHS=NODE_KEEP, RADON_RUNNER_BUN=str(bun))
    assert _bun_calls(rig)[len(calls):] == [f"install --frozen-lockfile --ignore-scripts --cwd {rig.work}/web"]


def test_a_failed_install_leaves_no_stamp_and_does_not_refuse_the_phase(rig, tmp_path):
    bun = _bun_rig(rig, tmp_path)
    proc = rig.pre(phase="audit", KEEP_PATHS=NODE_KEEP, RADON_RUNNER_BUN=str(bun), STUB_BUN_FAIL="1")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "refused=" not in proc.stdout
    assert not (rig.work / "node_modules" / ".radon-bun-lock.sha256").exists()
    if rig.loop == "security":
        assert "Vitest stage will skip" in proc.stderr


def test_the_pre_hook_names_bun_by_absolute_path():
    pre = (HOOKS / "security_pre.sh").read_text()
    assert 'BUN="${RADON_RUNNER_BUN:-/opt/homebrew/bin/bun}"' in pre
    assert "command -v bun" not in pre


# --- unreviewed coverage line ------------------------------------------------
# The public phase comment names how much of origin/main the loop's private
# checkpoint has not reviewed: counts, a date and a reason token, nothing else.
# A DeepSec rc=75 used to surface only in the private report while the range
# behind the checkpoint kept growing.

CHECKPOINT_KEYS = {"security": "head_sha", "security-deepsec": "last_audited_sha"}


def _rev(rig, ref="HEAD"):
    return subprocess.run(["git", "-C", str(rig.work), "rev-parse", ref],
                          capture_output=True, text=True, check=True).stdout.strip()


def _checkpoint(rig, value):
    rig.scratch.mkdir(parents=True, exist_ok=True)
    (rig.scratch / "last-audited.json").write_text(json.dumps({CHECKPOINT_KEYS[rig.loop]: value}))


def _land_on_main(rig, n):
    for i in range(n):
        (rig.work / f"land-{i}.txt").write_text(f"{i}\n")
        _git("add", f"land-{i}.txt", cwd=rig.work)
        _git("commit", "-qm", f"land {i}", cwd=rig.work)
    _git("push", "-q", "origin", "HEAD:main", cwd=rig.work)
    _git("fetch", "-q", "origin", cwd=rig.work)


def test_a_checkpoint_at_main_posts_no_unreviewed_line(rig):
    _checkpoint(rig, _rev(rig, "origin/main"))
    rig.post(output=f"{rig.marker} audit run_id=r1\n")
    assert "unreviewed" not in rig.comment()


def test_an_audit_that_exits_0_without_advancing_the_checkpoint_is_counted(rig):
    base = _rev(rig, "origin/main")
    _checkpoint(rig, base)
    _land_on_main(rig, 3)
    since = subprocess.run(["git", "-C", str(rig.work), "log", "-1", "--format=%cs", base],
                           capture_output=True, text=True, check=True).stdout.strip()
    rig.post(output=f"{rig.marker} audit run_id=r1\n")
    comment = rig.comment()
    assert "exit=0" in comment
    assert f"unreviewed: 3 commits since {since}, reason checkpoint-not-advanced" in comment
    assert base not in comment and base[:8] not in comment


@pytest.mark.parametrize("rc, extra, reason", [
    (3, {}, "failed"),
    (124, {}, "timeout"),
    (0, {"PHASE_REFUSED": "credential file present"}, "refused"),
])
def test_a_phase_that_did_not_finish_names_its_reason(rig, rc, extra, reason):
    _checkpoint(rig, _rev(rig, "origin/main"))
    _land_on_main(rig, 2)
    rig.post(rc=rc, **extra)
    comment = rig.comment()
    assert "unreviewed: 2 commits since " in comment
    assert comment.rstrip().endswith(f"reason {reason}")


def test_exit_0_without_the_marker_is_counted_as_incomplete(rig):
    _checkpoint(rig, _rev(rig, "origin/main"))
    _land_on_main(rig, 1)
    rig.post(output="all done, looks clean\n")
    comment = rig.comment()
    assert "exit=75" in comment
    assert "unreviewed: 1 commits since " in comment
    assert comment.rstrip().endswith("reason incomplete")


def test_later_phases_say_the_range_awaits_the_next_audit(rig):
    _checkpoint(rig, _rev(rig, "origin/main"))
    _land_on_main(rig, 1)
    rig.post(phase="remediate", output=f"{rig.marker} remediate\n")
    assert rig.comment().rstrip().endswith("reason awaiting-audit")


@pytest.mark.parametrize("state, reason", [
    (None, "no-checkpoint"),
    ("../../etc/passwd TOKEN=ghp_notreal", "checkpoint-unreadable"),
    ("0123456789abcdef0123456789abcdef01234567", "checkpoint-not-ancestor"),
])
def test_an_unusable_checkpoint_is_unknown_and_never_echoed(rig, state, reason):
    if state is not None:
        _checkpoint(rig, state)
    rig.post(output=f"{rig.marker} audit run_id=r1\n")
    comment = rig.comment()
    assert f"unreviewed: unknown, reason {reason}" in comment
    assert "passwd" not in comment and "ghp_" not in comment and "0123456789abcdef" not in comment


def test_the_coverage_git_calls_ignore_the_agents_clone_config(rig, tmp_path):
    canary = tmp_path / "fsmonitor-ran"
    script = tmp_path / "fsmonitor.sh"
    script.write_text(f"#!/bin/bash\ntouch {canary}\n")
    script.chmod(0o755)
    _checkpoint(rig, _rev(rig, "origin/main"))
    _land_on_main(rig, 1)
    _git("config", "core.fsmonitor", str(script), cwd=rig.work)
    _git("config", "core.pager", f"{script} #", cwd=rig.work)
    canary.unlink(missing_ok=True)
    rig.post(output=f"{rig.marker} audit run_id=r1\n")
    assert "unreviewed: 1 commits since " in rig.comment()
    assert not canary.exists()


@pytest.mark.parametrize("checkpoint", [None, "behind", "junk"])
def test_an_exit_0_audit_without_an_advanced_checkpoint_posts_no_sha(rig, checkpoint):
    sha = _rev(rig, "HEAD")
    if checkpoint == "behind":
        _checkpoint(rig, "b" * 40)
    elif checkpoint == "junk":
        _checkpoint(rig, "not a sha")
    out = rig.post(output=f"{rig.marker} audit run_id=r1\n", PHASE_AUDITED_SHA=sha)
    comment = rig.comment()
    assert out["status"].startswith("OK")
    assert "exit=0" in comment
    assert "audited-through" not in comment and sha not in comment


def test_a_checkpoint_at_the_pinned_head_keeps_the_sha(rig):
    sha = _rev(rig, "HEAD")
    _checkpoint(rig, sha[:12])
    rig.post(output=f"{rig.marker} audit run_id=r1\n", PHASE_AUDITED_SHA=sha)
    assert f"audited-through: {sha}" in rig.comment()


def test_a_marker_quoted_in_a_fence_or_with_the_placeholder_is_not_a_stamp(rig):
    out = rig.post(output=f"plan:\n```\n{rig.marker} audit run_id=r1\n```\n")
    assert out["status"].startswith("INCOMPLETE (exit 0 without the phase-completion marker)")
    out = rig.post(output=f"{rig.marker} audit run_id=<run-id>\n")
    assert out["status"].startswith("INCOMPLETE (exit 0 without the phase-completion marker)")
    out = rig.post(output=f"```\nquote\n```\n{rig.marker} audit run_id=r1\n")
    assert out["status"] == "OK" or out["status"].startswith("OK")


def test_an_agent_exit_75_is_incomplete(rig):
    out = rig.post(rc=75, output=f"{rig.marker} audit run_id=r1\n")
    assert out["status"].startswith("INCOMPLETE (exit 75)")
    assert "exit=75" in rig.comment()


@pytest.mark.parametrize("repoint", ["none", "tracking-ref", "remote-url", "insteadof-config", "global-config"])
def test_a_branch_that_drops_a_workflow_job_cannot_lower_the_check_floor(rig, repoint):
    # The expected suite is read from the verified head, which the agent's
    # branch defines. A branch that deletes a job would make its own shorter
    # rollup read as the whole suite; the floor must also carry every name
    # the workflow files at main promise. The clone's tracking ref, its remote
    # config, a url rewrite in the clone's config and one in the bot's global
    # config are all the agent's too, so none of them may move the floor.
    dropped = "Perimeter smoke (next start + curl)"
    ci = rig.work / ".github" / "workflows" / "ci.yml"
    text = ci.read_text()
    assert f"    name: {dropped}\n" in text
    ci.write_text(text.replace(f"    name: {dropped}\n", "", 1))
    _git("commit", "-qam", "drop a job", cwd=rig.work)
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=rig.work, capture_output=True,
                          text=True, check=True).stdout.strip()
    if repoint == "tracking-ref":
        _git("update-ref", "refs/remotes/origin/main", head, cwd=rig.work)
    elif repoint in ("remote-url", "insteadof-config", "global-config"):
        forged = rig.work.parent / "forged.git"
        _git("clone", "-q", "--bare", str(rig.work), str(forged), cwd=rig.work.parent)
        _git("--git-dir", str(forged), "update-ref", "refs/heads/main", head, cwd=rig.work.parent)
        if repoint == "remote-url":
            _git("remote", "set-url", "origin", str(forged), cwd=rig.work)
        elif repoint == "insteadof-config":
            _git("config", f"url.{forged}.insteadOf", str(rig.origin), cwd=rig.work)
        else:
            (rig.home / ".gitconfig").write_text(f'[url "{forged}"]\n\tinsteadOf = {rig.origin}\n')
    _record(rig, head_sha=head)
    shrunk = ",".join(n for n in FULL_CHECK_NAMES.split(",") if n != "".join(dropped.split()))
    out = rig.post(phase="deliver", output=_stamp(rig),
                   STUB_PR_VIEW=f"OPEN {rig.loop}/2026-09-28 false {head} SUCCESS {shrunk}")

    assert out["status"].startswith("INCOMPLETE"), out
    assert "ready to merge" not in out["status"]


def test_a_forged_tree_object_in_the_clone_cannot_lower_the_check_floor(rig):
    # `git show` does not hash-verify the objects it reads and the clone's
    # object store is the agent's, so a tree stored under main's genuine id
    # can point ci.yml at a reduced blob. The floor must come from blobs the
    # hook fetched itself, never from the clone.
    import zlib
    dropped = "Perimeter smoke (next start + curl)"
    ci = rig.work / ".github" / "workflows" / "ci.yml"
    text = ci.read_text()
    assert f"    name: {dropped}\n" in text
    ci.write_text(text.replace(f"    name: {dropped}\n", "", 1))
    _git("commit", "-qam", "drop a job", cwd=rig.work)

    def rev(spec):
        return subprocess.run(["git", "rev-parse", spec], cwd=rig.work, capture_output=True,
                              text=True, check=True).stdout.strip()
    head, reduced = rev("HEAD"), rev("HEAD:.github/workflows/ci.yml")
    tree, genuine = rev("origin/main:.github/workflows"), rev("origin/main:.github/workflows/ci.yml")
    raw = subprocess.run(["git", "cat-file", "tree", tree], cwd=rig.work, capture_output=True, check=True).stdout
    assert raw.count(bytes.fromhex(genuine)) == 1
    forged = raw.replace(bytes.fromhex(genuine), bytes.fromhex(reduced))
    objects = rig.work / ".git" / "objects"
    for pack in (objects / "pack").glob("*.pack"):
        data = pack.read_bytes()
        pack.unlink()
        for suffix in (".idx", ".rev", ".bitmap"):
            pack.with_suffix(suffix).unlink(missing_ok=True)
        subprocess.run(["git", "unpack-objects", "-q"], cwd=rig.work, input=data, check=True, capture_output=True)
    target = objects / tree[:2] / tree[2:]
    if target.exists():
        target.chmod(0o644)
    target.parent.mkdir(exist_ok=True)
    target.write_bytes(zlib.compress(b"tree %d\0" % len(forged) + forged))
    shown = subprocess.run(["git", "show", "origin/main:.github/workflows/ci.yml"], cwd=rig.work,
                           capture_output=True, text=True, check=True).stdout
    assert f"    name: {dropped}\n" not in shown  # the clone now lies about main

    _record(rig, head_sha=head)
    shrunk = ",".join(n for n in FULL_CHECK_NAMES.split(",") if n != "".join(dropped.split()))
    out = rig.post(phase="deliver", output=_stamp(rig),
                   STUB_PR_VIEW=f"OPEN {rig.loop}/2026-09-28 false {head} SUCCESS {shrunk}")

    assert out["status"].startswith("INCOMPLETE"), out
    assert "ready to merge" not in out["status"]
