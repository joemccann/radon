"""scripts/runner/run_loop.sh: fresh clone of main, one agent session, one notification.

Every test drives the real script against a local bare origin with each agent
CLI, gh and curl stubbed on PATH. Stubs record argv, cwd, env and stdin.
"""
from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
RUNNER = REPO / "scripts" / "runner" / "run_loop.sh"
BASH = shutil.which("bash") or "/bin/bash"
PROMPT_BODY = "Audit the docs.\n"
PR_URL = "https://github.com/stub/radon/pull/7"

STUB = r"""#!/bin/bash
name="$(basename "$0")"
printf '%s\n' "$name $*" >> "$CALLS/argv"
pwd > "$CALLS/$name.cwd"
env > "$CALLS/$name.env"
case "$name" in codex|fx) cat > "$CALLS/$name.stdin" ;; esac
var="STUB_$(echo "$name" | tr a-z A-Z)"
[[ -n "${STUB_QUIET:-}" ]] || echo "stub session output"
eval "${!var:-exit 0}"
"""
GH_STUB = f"""#!/bin/bash
printf '%s\\n' "$*" >> "$CALLS/gh.argv"
case "$*" in
  "pr list"*)
    if [[ -n "${{STUB_PR_URL+x}}" ]]; then printf '%s\\n' "$STUB_PR_URL"
    else printf '%s\\n' "{PR_URL}"
    fi
    ;;
  "issue list"*) echo "${{STUB_ISSUE:-81}}" ;;
  "issue comment"*) echo "https://github.com/stub/radon/issues/81#issuecomment-1" ;;
  "issue create"*) echo "https://github.com/stub/radon/issues/81" ;;
esac
"""
CURL_STUB = """#!/bin/bash
printf '%s\\n' "$@" >> "$CALLS/curl.argv"
echo --- >> "$CALLS/curl.argv"
cat >> "$CALLS/curl"
echo --- >> "$CALLS/curl"
"""


def _curl_config_value(raw):
    out, i = [], 0
    while i < len(raw):
        if raw[i] == "\\" and i + 1 < len(raw):
            out.append({"n": "\n", "r": "\r", "t": "\t"}.get(raw[i + 1], raw[i + 1]))
            i += 2
        else:
            out.append(raw[i])
            i += 1
    return "".join(out)


def _git(*args, cwd):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def rig(tmp_path):
    origin_src = tmp_path / "origin-src"
    (origin_src / ".claude" / "runner-prompts").mkdir(parents=True)
    (origin_src / ".claude" / "runner-prompts" / "doc.md").write_text(PROMPT_BODY)
    _git("init", "-q", "-b", "main", cwd=origin_src)
    _git("-c", "user.email=t@t", "-c", "user.name=t", "add", ".", cwd=origin_src)
    _git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init", cwd=origin_src)
    origin = tmp_path / "origin.git"
    _git("clone", "-q", "--bare", str(origin_src), str(origin), cwd=tmp_path)

    install = tmp_path / "install"
    (install / "loops").mkdir(parents=True)
    shutil.copy2(RUNNER, install / "run_loop.sh")
    shutil.copy2(REPO / "scripts" / "runner" / "phase_status.sh", install / "phase_status.sh")
    shutil.copy2(REPO / "scripts" / "runner" / "runner_logd.py", install / "runner_logd.py")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    clients = tmp_path / "model-clients"
    (clients / "lib").mkdir(parents=True)
    shutil.copytree(REPO / "scripts/model_gateway", clients / "lib/model_gateway", ignore=shutil.ignore_patterns("__pycache__"))
    (clients / "bin").symlink_to(bin_dir, target_is_directory=True)
    for name in ("claude", "codex", "grok", "agy", "fx"):
        (bin_dir / name).write_text(STUB)
    (bin_dir / "gh").write_text(GH_STUB)
    (bin_dir / "curl").write_text(CURL_STUB)
    for path in bin_dir.iterdir():
        path.chmod(0o755)

    calls = tmp_path / "calls"
    calls.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    (home / ".radon-runner.env").write_text("PUSHOVER_USER=u-dummy\nPUSHOVER_TOKEN='t-dummy'\nGH_TOKEN=gh-dummy\n")

    class Rig:
        state = home / "radon-runner"

        def configure(self, **values):
            body = {"REPO_URL": str(origin), "PROMPT": ".claude/runner-prompts/doc.md",
                    "AGENTS": "grok codex", "TIMEOUT_SECS": "60", "KILL_AFTER_SECS": "2", **values}
            (install / "loops" / "doc.env").write_text("".join(f'{k}="{v}"\n' for k, v in body.items()))

        def env(self, **stub_env):
            # PATH_SUFFIX replaces the ambient PATH, so a test can pin what the
            # runner can actually resolve.
            suffix = stub_env.pop("PATH_SUFFIX", os.environ["PATH"])
            return {"PATH": f"{bin_dir}:{suffix}", "HOME": str(home), "CALLS": str(calls),
                    "RADON_MODEL_CLIENTS_ROOT": str(clients),
                    "RADON_RUNNER_CURL": str(bin_dir / "curl"),
                    "RADON_RUNNER_RETRY_PAUSE": "0", "RADON_RUNNER_PYTHON": sys.executable, **stub_env}

        def run(self, **stub_env):
            return subprocess.run([BASH, str(install / "run_loop.sh"), "doc"], env=self.env(**stub_env),
                                  capture_output=True, text=True, timeout=120)

        def start(self, **stub_env):
            return subprocess.Popen([BASH, str(install / "run_loop.sh"), "doc"], env=self.env(**stub_env),
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

        def called(self):
            path = calls / "argv"
            return [line.split()[0] for line in path.read_text().splitlines()] if path.exists() else []

        def notifications(self):
            path = calls / "curl"
            pages = path.read_text().split("---\n") if path.exists() else []
            parsed = []
            for page in pages:
                fields = {}
                for line in page.splitlines():
                    m = re.fullmatch(r'form-string = "(.*)"', line)
                    if m:
                        key, _, value = _curl_config_value(m.group(1)).partition("=")
                        fields[key] = value
                if fields:
                    parsed.append(fields)
            return parsed

        def curl_argv(self):
            path = calls / "curl.argv"
            return path.read_text() if path.exists() else ""

        def notification(self):
            return self.notifications()[-1]

        def hook(self, name, body):
            (install / "hooks").mkdir(exist_ok=True)
            (install / "hooks" / name).write_text("#!/bin/bash\n" + body)

        def resolver(self, body):
            (install / "lib").mkdir(exist_ok=True)
            (install / "lib" / "resolver.py").write_text(body)

        def guard(self, body="exec gh-real \"$@\"\n"):
            (install / "guard" / "doc").mkdir(parents=True, exist_ok=True)
            shim = install / "guard" / "doc" / "gh"
            shim.write_text("#!/bin/bash\n" + body)
            shim.chmod(0o755)
            return shim

        def log(self):
            return "".join(p.read_text() for p in (self.state / "logs" / "doc").glob("*.log"))

    rig = Rig()
    rig.calls = calls
    rig.install = install
    rig.origin = origin
    rig.origin_src = origin_src
    rig.work = home / "radon-runner" / "work" / "doc"
    rig.loop_state = home / "radon-runner" / "state" / "doc"
    rig.configure()
    return rig


def test_first_agent_succeeds_and_the_rest_never_run(rig):
    proc = rig.run(STUB_GROK="echo 'RESULT: https://x/pull/7 - fixed a stale runbook'; exit 0")

    assert proc.returncode == 0, proc.stderr + rig.log()
    assert rig.called() == ["grok"]
    note = rig.notification()
    assert note["title"] == "radon doc: done via grok"
    assert note["message"] == "RESULT: https://x/pull/7 - fixed a stale runbook"
    assert note["url"] == PR_URL
    assert note["token"] == "t-dummy" and note["user"] == "u-dummy"


def test_agent_runs_in_a_clone_of_main_with_the_header_and_prompt(rig):
    rig.run()

    work = rig.state / "work" / "doc"
    assert Path((rig.calls / "grok.cwd").read_text().strip()).resolve() == work.resolve()
    argv = (rig.calls / "argv").read_text().split()
    prompt = Path(argv[argv.index("--prompt-file") + 1]).read_text()
    header, body = prompt.split("\n\n", 1)
    assert header.startswith("Date: ") and "Branch: doc/" in header
    assert body == PROMPT_BODY
    assert "--always-approve" in argv


def test_agent_never_sees_the_notification_credentials(rig):
    rig.run()
    env = (rig.calls / "grok.env").read_text()
    assert "t-dummy" not in env and "u-dummy" not in env
    assert "GH_TOKEN=gh-dummy" in env


def test_pushover_credentials_stay_off_the_curl_command_line(rig):
    rig.configure()
    rig.run()
    page = rig.notification()
    assert page["token"] == "t-dummy" and page["user"] == "u-dummy"
    argv = rig.curl_argv()
    assert "t-dummy" not in argv and "u-dummy" not in argv
    assert "--config" in argv and "-q" in argv.splitlines()[0]


def test_a_quote_or_newline_in_a_page_cannot_break_the_curl_config(rig):
    rig.configure()
    rig.run(STUB_GROK='echo "RESULT: said \\"hi\\" \\\\ ok"; exit 0')
    assert rig.notification()["message"] == 'RESULT: said "hi" \\ ok'


def test_a_failing_agent_falls_through_to_the_next(rig):
    proc = rig.run(STUB_GROK="exit 3")

    assert proc.returncode == 0
    assert rig.called() == ["grok", "codex"]
    assert (rig.calls / "codex.stdin").read_text().endswith(PROMPT_BODY)
    assert rig.notification()["title"] == "radon doc: done via codex"


def test_a_grok_exit_0_with_no_output_falls_through_to_the_next(rig):
    # Grok 1.0.70 with an empty model catalog prints one newline and exits 0.
    proc = rig.run(STUB_QUIET="1", STUB_GROK="echo; exit 0")

    assert proc.returncode == 0, rig.log()
    assert rig.called() == ["grok", "codex"]
    assert rig.notification()["title"] == "radon doc: done via codex"
    assert "grok exited 0 with no output" in rig.log()


def test_a_silent_grok_with_no_other_rung_fails_and_posts_no_audited_sha(rig):
    rig.configure(AGENTS="grok", DEADMAN_LABEL="testing-nightly", DEADMAN_TITLE="Nightly testing runner")
    proc = rig.run(STUB_QUIET="1")

    assert proc.returncode == 1, rig.log()
    note = rig.notification()
    assert note["title"] == "radon doc: FAILED"
    assert "grok=65" in note["message"]
    posted = _gh_argv(rig)
    assert "loop=doc phase=audit exit=1" in posted
    assert "audited-through" not in posted


def test_a_silent_grok_rerun_cannot_pass_on_the_same_days_earlier_output(rig):
    rig.configure(AGENTS="grok", DEADMAN_LABEL="testing-nightly", DEADMAN_TITLE="Nightly testing runner")
    first = rig.run(STUB_GROK="echo 'RESULT: https://x/pull/7 - real work'; exit 0")
    assert first.returncode == 0, rig.log()
    (rig.calls / "gh.argv").unlink()

    rerun = rig.run(STUB_QUIET="1", STUB_GROK="echo; exit 0")

    assert rerun.returncode == 1, rig.log()
    assert rig.notification()["title"] == "radon doc: FAILED"
    assert "audited-through" not in _gh_argv(rig)


def test_a_rung_without_a_result_line_falls_through_when_the_loop_requires_one(rig):
    # 2026-12-25/26 ci-performance: grok printed only "Hooks loaded with 6
    # errors" and exited 0 in two seconds. Non-blank output passed the
    # empty-output check, so the night scored an audit that never ran.
    rig.configure(AGENTS="grok codex", REQUIRE_RESULT="1",
                  DEADMAN_LABEL="testing-nightly", DEADMAN_TITLE="Nightly testing runner")
    proc = rig.run(
        STUB_PR_URL="",
        STUB_GROK="echo 'Hooks loaded with 6 errors. See /hooks or grok inspect.'; exit 0",
        STUB_CODEX="echo 'RESULT: no PR - nothing cleared the bar'; exit 0",
    )
    assert proc.returncode == 0, rig.log()
    assert rig.called() == ["grok", "codex"]
    assert "grok exited 0 without a RESULT line" in rig.log()
    assert rig.notification()["title"] == "radon doc: done via codex"


def test_every_rung_without_a_result_line_fails_the_night_and_posts_no_audited_sha(rig):
    rig.configure(AGENTS="grok codex", REQUIRE_RESULT="1",
                  DEADMAN_LABEL="testing-nightly", DEADMAN_TITLE="Nightly testing runner")
    proc = rig.run(STUB_PR_URL="", STUB_GROK="echo 'Hooks loaded'; exit 0", STUB_CODEX="echo done; exit 0")
    assert proc.returncode == 1, rig.log()
    note = rig.notification()
    assert note["title"] == "radon doc: FAILED"
    assert "grok=65" in note["message"] and "codex=65" in note["message"]
    audit = _one_phase(rig, "audit")
    assert "state=failed" in audit and "audited-through=" not in audit


def test_a_result_line_from_an_earlier_rung_does_not_pass_a_later_one(rig):
    rig.configure(AGENTS="grok codex", REQUIRE_RESULT="1")
    proc = rig.run(STUB_GROK="echo 'RESULT: no PR - x'; exit 3", STUB_CODEX="echo done; exit 0")
    assert proc.returncode == 1, rig.log()
    assert "codex exited 0 without a RESULT line" in rig.log()


def test_without_require_result_a_rung_needs_no_result_line(rig):
    proc = rig.run(STUB_GROK="echo 'Hooks loaded'; exit 0")
    assert proc.returncode == 0, rig.log()
    assert rig.called() == ["grok"]


def test_the_grok_ladder_loops_require_a_result_line():
    for loop in ("ci-performance", "documentation", "performance", "reliability", "testing"):
        assert _loop_env_assignments(loop).get("REQUIRE_RESULT") == "1", loop


def test_only_grok_is_held_to_the_output_check(rig):
    proc = rig.run(STUB_QUIET="1", STUB_GROK="exit 3")

    assert proc.returncode == 0, rig.log()
    assert rig.notification()["title"] == "radon doc: done via codex"


def test_every_agent_failing_is_reported_as_failed(rig):
    proc = rig.run(STUB_GROK="exit 3", STUB_CODEX="exit 5")

    assert proc.returncode == 1
    note = rig.notification()
    assert note["title"] == "radon doc: FAILED"
    assert "grok=3" in note["message"] and "codex=5" in note["message"]


def test_a_timeout_stops_the_night_and_reaps_leftover_processes(rig, tmp_path):
    rig.configure(TIMEOUT_SECS="2")
    pidfile = tmp_path / "child.pid"
    proc = rig.run(STUB_GROK=f"sleep 300 & echo $! > {pidfile}; sleep 300")

    assert proc.returncode == 1
    assert rig.called() == ["grok"], "a timeout must not start another full budget"
    assert "grok=124" in rig.notification()["message"]
    child = int(pidfile.read_text())
    time.sleep(0.5)
    with pytest.raises(ProcessLookupError):
        os.kill(child, 0)


def test_leftover_processes_are_reaped_after_a_clean_exit(rig, tmp_path):
    pidfile = tmp_path / "server.pid"
    rig.run(STUB_GROK=f"(sleep 300 & echo $! > {pidfile}); exit 0")

    time.sleep(0.5)
    with pytest.raises(ProcessLookupError):
        os.kill(int(pidfile.read_text()), 0)


def test_nothing_from_a_previous_night_survives(rig):
    work = rig.state / "work" / "doc"
    rig.run()
    (work / "planted.txt").write_text("x")
    hook = work / ".git" / "hooks" / "post-checkout"
    hook.write_text("#!/bin/sh\necho pwned\n")

    rig.run(STUB_GROK="test ! -e planted.txt && test ! -e .git/hooks/post-checkout")

    assert rig.notification()["title"].endswith("via grok")


@pytest.mark.parametrize("rung", ["fx:cerebras", "fx:nvidia", "agy"])
def test_legacy_execution_rungs_use_capable_native_local_tools(rig, rung):
    rig.configure(AGENTS=rung)
    proc = rig.run()
    assert proc.returncode == 0, proc.stderr + rig.log()
    assert rig.called() == ["codex"]
    assert (rig.calls / "codex.stdin").read_text().endswith(PROMPT_BODY)
    args = (rig.calls / "argv").read_text()
    assert "--dangerously-bypass-approvals-and-sandbox" in args
    assert 'wire_api="responses"' in args
    env = (rig.calls / "codex.env").read_text()
    assert "RADON_AGENT_BRIDGE_TOKEN=" in env
    assert "NVIDIA_API_KEY=" not in env


def _lstart(pid):
    out = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True).stdout
    return " ".join(out.split())


def test_a_live_lock_skips_the_night_and_pages_it(rig):
    lock = rig.state / "doc.lock"
    lock.mkdir(parents=True)
    (lock / "pid").write_text(str(os.getpid()))
    (lock / "start").write_text(_lstart(os.getpid()) + "\n")

    proc = rig.run()

    assert proc.returncode == 0
    assert rig.called() == []
    assert lock.exists(), "another run's lock is never removed"
    assert rig.notification()["title"] == "radon doc: skipped"


def test_a_live_subscription_lock_skips_before_the_agent(rig):
    """The other Claude loop still running must not start this fire."""
    rig.configure(SUBSCRIPTION_LOCK="claude")
    peer = rig.state / "subscription-claude.lock"
    peer.mkdir(parents=True)
    (peer / "pid").write_text(str(os.getpid()))
    (peer / "start").write_text(_lstart(os.getpid()) + "\n")

    proc = rig.run()

    assert proc.returncode == 0, proc.stderr + rig.log()
    assert rig.called() == []
    assert peer.is_dir()
    assert not (rig.state / "doc.lock").exists()
    assert rig.notification()["title"] == "radon doc: skipped"


def test_a_dead_subscription_lock_is_reclaimed(rig):
    rig.configure(SUBSCRIPTION_LOCK="claude")
    peer = rig.state / "subscription-claude.lock"
    peer.mkdir(parents=True)
    (peer / "pid").write_text("999999")

    proc = rig.run()

    assert proc.returncode == 0, proc.stderr + rig.log()
    assert rig.called() == ["grok"]
    assert not peer.exists()
    assert not (rig.state / "doc.lock").exists()


def test_an_uncertain_subscription_lock_refuses_without_cloning(rig):
    rig.configure(SUBSCRIPTION_LOCK="claude")
    peer = rig.state / "subscription-claude.lock"
    peer.mkdir(parents=True)
    rig.work.mkdir(parents=True)
    sentinel = rig.work / "keep-me"
    sentinel.write_text("x")

    proc = rig.run()

    assert proc.returncode != 0
    assert rig.called() == []
    assert peer.is_dir()
    assert sentinel.read_text() == "x"
    assert not (rig.state / "doc.lock").exists()


def test_a_subscription_lock_name_must_be_one_token(rig):
    rig.configure(SUBSCRIPTION_LOCK="../escape")

    proc = rig.run()

    assert proc.returncode != 0
    assert rig.called() == []


@pytest.mark.parametrize("start", ["Mon Jan  1 00:00:00 2001"])
def test_a_lock_whose_pid_was_reused_is_reclaimed(rig, start):
    lock = rig.state / "doc.lock"
    lock.mkdir(parents=True)
    (lock / "pid").write_text(str(os.getpid()))
    if start:
        (lock / "start").write_text(start + "\n")

    proc = rig.run()

    assert proc.returncode == 0
    assert rig.called() == ["grok"]


def test_a_dead_lock_is_reclaimed(rig):
    lock = rig.state / "doc.lock"
    lock.mkdir(parents=True)
    (lock / "pid").write_text("999999")

    proc = rig.run()

    assert proc.returncode == 0
    assert rig.called() == ["grok"]
    assert not lock.exists()


def test_a_clone_failure_is_reported(rig, tmp_path):
    rig.configure(REPO_URL=str(tmp_path / "missing.git"))

    proc = rig.run()

    assert proc.returncode == 70
    assert rig.called() == []
    note = rig.notification()
    assert note["title"] == "radon doc: FAILED" and "could not clone" in note["message"]


def test_the_log_follower_starts_only_after_the_secrets_are_loaded():
    # scrub_line redacts the values of the loaded secrets from the follower's
    # environment. A follower forked before load_secrets never sees them.
    src = RUNNER.read_text()
    config = src.split("load_config() {", 1)[1].split("\n}\n", 1)[0]
    assert "start_log_follow" not in config
    main = src.split("\nmain() {", 1)[1].split("\n}\n", 1)[0]
    assert main.index("load_secrets") < main.index("start_log_follow") < main.index("acquire_lock")


def test_installed_daemon_runs_the_root_owned_runner_as_the_bot_user():
    import plistlib

    out = subprocess.run([BASH, str(REPO / "scripts" / "runner" / "install.sh"), "--print-plist", "documentation"],
                         capture_output=True, check=True)
    plist = plistlib.loads(out.stdout)
    assert plist["Label"] == "com.radon.runner.documentation"
    assert plist["UserName"] == "_radonbot"
    assert plist["ProgramArguments"] == ["/opt/homebrew/bin/python3.13", "-I", "/usr/local/radon-runner/lifecycle_gate.py", "documentation"]
    assert plist["EnvironmentVariables"]["HOME"] == "/Users/_radonbot"
    # Per-user CLI installs (agy and fx in ~/.local/bin, grok in ~/.grok/bin) go on the agent's PATH
    # only; run_loop.sh prepends them there. codex comes from Homebrew.
    assert plist["EnvironmentVariables"]["PATH"] == "/opt/homebrew/bin:/usr/bin:/bin"
    assert 'AGENT_PATH_PREFIX="$RUNNER_DIR/model-bin:$MODEL_CLIENTS_ROOT/bin:$HOME/.bun/bin"' in RUNNER.read_text()
    assert plist["StartCalendarInterval"] == [{"Weekday": 0, "Hour": 3, "Minute": 0}]


def test_ci_performance_runs_on_the_runner_in_the_old_loops_slot():
    """ci-performance moved off scripts/ci_performance_nightly.sh: same branch
    prefix and 00:20 start, and a prompt from main that ends on a RESULT line."""
    import plistlib

    out = subprocess.run([BASH, str(REPO / "scripts" / "runner" / "install.sh"), "--print-plist", "ci-performance"],
                         capture_output=True, check=True)
    plist = plistlib.loads(out.stdout)
    assert plist["Label"] == "com.radon.runner.ci-performance"
    assert plist["UserName"] == "_radonbot"
    assert plist["ProgramArguments"] == ["/opt/homebrew/bin/python3.13", "-I", "/usr/local/radon-runner/lifecycle_gate.py", "ci-performance"]
    assert plist["StartCalendarInterval"] == {"Hour": 0, "Minute": 20}

    env = (REPO / "scripts" / "runner" / "loops" / "ci-performance.env").read_text()
    assert "\nBRANCH_PREFIX=ci-performance\n" in env
    prompt = REPO / ".claude" / "runner-prompts" / "ci-performance.md"
    assert f"\nPROMPT={prompt.relative_to(REPO)}\n" in env
    body = prompt.read_text()
    assert "RESULT: <PR URL>" in body and "RESULT: no PR" in body
    assert not (REPO / "scripts" / "ci_performance_nightly.sh").exists()
    assert not (REPO / "config" / "com.radon.ci-performance-daily.plist").exists()


@pytest.mark.parametrize(
    "loop,interval,retired",
    [
        ("testing", [{"Weekday": 6, "Hour": 0, "Minute": 10}], ("scripts/testing_weekend.sh", "scripts/setup_testing_weekend.sh",
                            "config/com.radon.testing-daily.plist", ".claude/skills/testing-weekend")),
        ("reliability", {"Hour": 0, "Minute": 0}, ("scripts/reliability_weekend.sh", "scripts/setup_reliability_weekend.sh",
                               "config/com.radon.reliability-daily.plist", ".claude/skills/reliability-weekend")),
    ],
)
def test_testing_and_reliability_run_on_the_runner_in_their_old_slots(loop, interval, retired):
    """Cut over from the per-loop wrappers: same branch prefix (so PR history
    and the rolling issue stay continuous) and start time, a prompt read from
    main that ends on a RESULT line, and the old launcher gone."""
    import plistlib

    out = subprocess.run([BASH, str(REPO / "scripts" / "runner" / "install.sh"), "--print-plist", loop],
                         capture_output=True, check=True)
    plist = plistlib.loads(out.stdout)
    assert plist["Label"] == f"com.radon.runner.{loop}"
    assert plist["UserName"] == "_radonbot"
    assert plist["ProgramArguments"] == ["/opt/homebrew/bin/python3.13", "-I", "/usr/local/radon-runner/lifecycle_gate.py", loop]
    assert plist["StartCalendarInterval"] == interval

    env = (REPO / "scripts" / "runner" / "loops" / f"{loop}.env").read_text()
    assert f"\nBRANCH_PREFIX={loop}\n" in env
    prompt = REPO / ".claude" / "runner-prompts" / f"{loop}.md"
    assert f"\nPROMPT={prompt.relative_to(REPO)}\n" in env
    body = prompt.read_text()
    assert "RESULT: <PR URL>" in body and "RESULT: no PR" in body
    for path in retired:
        assert not (REPO / path).exists(), path


def _loop_env_assignments(name: str) -> dict[str, str]:
    out = {}
    for line in (REPO / "scripts" / "runner" / "loops" / f"{name}.env").read_text().splitlines():
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            out[key] = value.strip('"')
    return out


def _loops_without_post_run() -> list[str]:
    names = []
    for path in sorted((REPO / "scripts" / "runner" / "loops").glob("*.env")):
        if "POST_RUN" not in _loop_env_assignments(path.stem):
            names.append(path.stem)
    return names


def _operations_issue_label(loop: str) -> str:
    for line in (REPO / "docs" / "operations.md").read_text().splitlines():
        if line.startswith(f"| {loop} |"):
            cells = [c.strip() for c in line.strip("|").split("|")]
            if cells and cells[-1]:
                return cells[-1].strip("`")
    return f"{loop}-nightly"


def _gh_argv(rig) -> str:
    path = rig.calls / "gh.argv"
    return path.read_text() if path.exists() else ""


@pytest.mark.parametrize("loop", _loops_without_post_run())
def test_loops_without_a_post_run_hook_post_the_dead_man_from_the_prompt(loop):
    """The agent prompt still posts the narrative dead-man comment. The
    harness posts the machine-readable phase line separately, so every loop
    without POST_RUN must still tell the agent to post the write-up."""
    env = _loop_env_assignments(loop)
    assert "POST_RUN" not in env
    prompt = REPO / ".claude" / "runner-prompts" / f"{loop}.md"
    assert env.get("PROMPT") == str(prompt.relative_to(REPO))
    body = prompt.read_text()
    label = _operations_issue_label(loop)
    assert f"--label {label}" in body
    assert "gh issue comment" in body
    assert "audited-through:" in body
    assert "## Rolling issue comment" in body


PUSHOVER_OWNERSHIP = (
    "The runner sends every Pushover notification, including `radon PR green`."
)


@pytest.mark.parametrize(
    "prompt", sorted((REPO / ".claude" / "runner-prompts").glob("*.md")), ids=lambda p: p.stem
)
def test_runner_prompts_leave_pushover_to_the_runner(prompt):
    """run_loop.sh unsets PUSHOVER_USER / PUSHOVER_TOKEN in the agent and
    notifies itself. Root CLAUDE.md tells agents to send `radon PR green`, so
    without this line every runner PR listed the absent keys under Next
    (#870)."""
    body = prompt.read_text()
    assert PUSHOVER_OWNERSHIP in body
    assert "do not list it under Next" in body or "do not list it under Operator Next Steps" in body


# --- claude rungs -----------------------------------------------------------


def _claude_argv(rig):
    return (rig.calls / "argv").read_text()


def test_a_claude_rung_pins_the_model_effort_and_the_background_ceiling(rig):
    rig.configure(AGENTS="claude:claude-opus-5")
    proc = rig.run()

    assert proc.returncode == 0, proc.stderr + rig.log()
    argv = _claude_argv(rig)
    assert "--model claude-opus-5 --effort medium" in argv
    assert "--disallowedTools ScheduleWakeup Monitor CronCreate" in argv
    env = (rig.calls / "claude.env").read_text().splitlines()
    assert "CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS=0" in env
    # A nested claude (the security Stage 4 scan) reads the rung from here.
    assert "RADON_RUNNER_AGENT=claude" in env and "RADON_RUNNER_MODEL=claude-opus-5" in env


def test_a_bare_claude_rung_passes_no_model_but_still_medium_effort(rig):
    rig.configure(AGENTS="claude")
    rig.run()

    argv = _claude_argv(rig)
    assert "--model" not in argv
    assert "--effort medium" in argv


# --- loop-env knobs -----------------------------------------------------------


def test_agent_env_is_set_and_agent_unset_is_removed_and_named_without_its_value(rig):
    rig.configure(AGENT_ENV="RADON_LADDER_NO_AUTH_FILES=1 RADON_WEEKEND_BROWSER_HOST=unavailable:disabled",
                  AGENT_UNSET="ANTHROPIC_API_KEY CLAUDE_CODE_USE_BEDROCK")
    rig.run(ANTHROPIC_API_KEY="sk-ant-dummy-value", CLAUDE_CODE_USE_BEDROCK="1")

    env = (rig.calls / "grok.env").read_text().splitlines()
    assert "RADON_LADDER_NO_AUTH_FILES=1" in env
    assert "RADON_WEEKEND_BROWSER_HOST=unavailable:disabled" in env
    assert not any(line.startswith(("ANTHROPIC_API_KEY=", "CLAUDE_CODE_USE_BEDROCK=")) for line in env)
    log = rig.log()
    assert "IGNORING: ANTHROPIC_API_KEY" in log and "IGNORING: CLAUDE_CODE_USE_BEDROCK" in log
    assert "sk-ant-dummy-value" not in log


def test_a_rung_outside_allowed_agents_is_refused_before_cloning(rig):
    rig.configure(AGENTS="claude grok", ALLOWED_AGENTS="claude")
    proc = rig.run()

    assert proc.returncode == 2
    assert rig.called() == []
    assert not rig.work.exists()
    notes = rig.notifications()
    assert len(notes) == 1 and "REFUSED" in notes[0]["title"]
    assert "grok" in notes[0]["message"]


def test_the_resolver_replaces_agents(rig):
    rig.configure(AGENTS="claude:safety-model", ALLOWED_AGENTS="claude", AGENTS_RESOLVER="lib/resolver.py")
    rig.resolver("import sys\nassert sys.argv[1:] == ['--rungs'] and sys.flags.isolated\nprint('claude:resolved-model')\n")
    proc = rig.run()

    assert proc.returncode == 0, proc.stderr + rig.log()
    assert "--model resolved-model" in _claude_argv(rig)


def test_an_empty_or_failed_resolver_keeps_agents_as_the_safety_ladder(rig):
    rig.configure(AGENTS="claude:safety-model", AGENTS_RESOLVER="lib/resolver.py")
    rig.resolver("import sys\nsys.exit(1)\n")
    rig.run()

    assert "--model safety-model" in _claude_argv(rig)
    assert "safety ladder claude:safety-model" in rig.log()


def test_a_resolver_naming_a_disallowed_agent_is_refused(rig):
    rig.configure(AGENTS="claude", ALLOWED_AGENTS="claude", AGENTS_RESOLVER="lib/resolver.py")
    rig.resolver("print('codex')\n")
    proc = rig.run()

    assert proc.returncode == 2
    assert rig.called() == []


# --- persistent state and KEEP_PATHS -----------------------------------------


def test_loop_state_is_private_persistent_and_exported(rig):
    rig.run(STUB_GROK='echo night1 > "$RADON_RUNNER_LOOP_STATE/memo"')
    rig.run(STUB_GROK='test "$(cat "$RADON_RUNNER_LOOP_STATE/memo")" = night1 || exit 9')

    assert rig.notification()["title"].endswith("via grok")
    assert (rig.loop_state.stat().st_mode & 0o777) == 0o700
    env = (rig.calls / "grok.env").read_text().splitlines()
    assert f"RADON_RUNNER_LOOP_STATE={rig.loop_state}" in env
    assert f"RADON_RUNNER_PIDFILE={rig.loop_state}/pids" in env


def test_keep_paths_survive_the_nightly_reclone_and_nothing_else_does(rig):
    rig.configure(KEEP_PATHS=".deepsec data/radon")
    rig.run(STUB_GROK="mkdir -p .deepsec/node_modules data/radon && echo pin > .deepsec/pin "
                      "&& echo st > data/radon/state.json && echo x > planted.txt")
    first_work = rig.work.resolve()

    rig.run(STUB_GROK="test \"$(cat .deepsec/pin)\" = pin && test -f data/radon/state.json "
                      "&& test -d .deepsec/node_modules && test ! -e planted.txt || exit 9")

    assert rig.notification()["title"].endswith("via grok"), rig.log()
    assert rig.work.resolve() == first_work, "WORK's path is stable, so rootPath stays valid"
    assert not [p for p in (rig.loop_state / "keep").rglob("*") if p.is_file()], "kept paths are back in the clone"


def test_an_operator_seeded_or_crash_stranded_keep_dir_is_restored(rig):
    rig.configure(KEEP_PATHS=".deepsec")
    seeded = rig.loop_state / "keep" / ".deepsec"
    seeded.mkdir(parents=True)
    (seeded / "deepsec.config.ts").write_text("seeded\n")

    rig.run(STUB_GROK="grep -q seeded .deepsec/deepsec.config.ts || exit 9")

    assert rig.notification()["title"].endswith("via grok"), rig.log()


# --- phases and hooks ---------------------------------------------------------


def test_phases_run_in_order_each_with_its_own_header_budget_and_page(rig):
    rig.configure(PHASES="audit:60 deliver:120")
    proc = rig.run()

    assert proc.returncode == 0, proc.stderr + rig.log()
    assert rig.called() == ["grok", "grok"]
    prompts = sorted((rig.state / "logs" / "doc").glob("*.prompt.md"))
    headers = [p.read_text().split("\n\n", 1)[0] for p in prompts]
    assert any("Phase: audit" in h and "Time budget: 1 minutes" in h for h in headers)
    assert any("Phase: deliver" in h and "Time budget: 2 minutes" in h for h in headers)
    assert all(f"State: {rig.loop_state}" in h for h in headers)
    titles = [n["title"] for n in rig.notifications()]
    assert titles == ["radon doc audit", "radon doc deliver"]


def test_every_phase_runs_whatever_the_earlier_rc_and_the_night_exits_75(rig):
    rig.configure(AGENTS="grok", PHASES="audit:60 remediate:60")
    proc = rig.run(STUB_GROK='test -e "$CALLS/grok.ran" && exit 0; touch "$CALLS/grok.ran"; exit 3')

    assert rig.called() == ["grok", "grok"]
    assert proc.returncode == 75
    messages = [n["message"] for n in rig.notifications()]
    assert messages[0].startswith("FAILED") and messages[1].startswith("OK")


def test_post_run_reads_only_its_phase_slice_and_drives_the_page(rig):
    rig.configure(PHASES="audit:60 deliver:60", POST_RUN="hooks/post.sh")
    rig.hook("post.sh", 'env > "$CALLS/post.$PHASE.env"\ncp "$PHASE_LOG" "$CALLS/slice.$PHASE"\n'
                        'echo "status=OK: $PHASE done"\necho "pr_url=https://x/pull/$PHASE"\n'
                        'echo "report_url=https://reports/$PHASE.md"\n')
    rig.run(STUB_GROK='grep "^Phase:" "$PROMPT_FILE"')

    assert "Phase: audit" in (rig.calls / "slice.audit").read_text()
    assert "deliver" not in (rig.calls / "slice.audit").read_text()
    assert "Phase: deliver" in (rig.calls / "slice.deliver").read_text()
    env = (rig.calls / "post.deliver.env").read_text().splitlines()
    for key in ("LOOP=doc", "PHASE=deliver", "PHASE_RC=0", f"WORK={rig.work}", f"LOOP_STATE={rig.loop_state}"):
        assert key in env, key
    assert any(line.startswith("BRANCH=doc/") for line in env)
    assert any(line.startswith("PHASE_START_MARK=") for line in env)
    note = rig.notifications()[1]
    assert note["title"] == "radon doc deliver"
    assert note["message"] == "OK: deliver done https://x/pull/deliver"
    assert note["url"] == "https://reports/deliver.md"
    assert note["url_title"] == "Open private report"


@pytest.mark.parametrize("post", ["sleep 30\n", "exit 3\n", None])
def test_a_post_run_that_gives_no_status_fails_the_phase(rig, post):
    rig.configure(PHASES="audit:60", POST_RUN="hooks/post.sh")
    if post is not None:
        rig.hook("post.sh", post)
    proc = rig.run(RADON_RUNNER_HOOK_SECS="2")

    assert proc.returncode == 75, rig.log()
    assert rig.notification()["message"].startswith("FAILED (post-run hook gave no status)")


def test_the_first_status_line_stands_when_post_run_is_killed_later(rig):
    rig.configure(PHASES="audit:60", POST_RUN="hooks/post.sh")
    rig.hook("post.sh", 'echo "status=INCOMPLETE (no marker)"\nsleep 30\n')
    proc = rig.run(RADON_RUNNER_HOOK_SECS="2")

    assert proc.returncode == 75
    assert rig.notification()["message"] == "INCOMPLETE (no marker)"


def test_a_pinned_base_tells_the_agent_to_branch_from_head(rig):
    rig.configure(PHASES="audit:60", PRE_RUN="hooks/pre.sh")
    rig.hook("pre.sh", "exit 0\n")
    rig.run()

    header = next((rig.state / "logs" / "doc").glob("*.audit.prompt.md")).read_text().split("\n\n", 1)[0]
    assert "create it from HEAD" in header and "origin/main" not in header


def test_hooks_get_the_runner_path_and_the_agent_gets_its_cli_dirs(rig):
    rig.configure(PHASES="audit:60", PRE_RUN="hooks/pre.sh")
    rig.hook("pre.sh", 'echo "$PATH" > "$CALLS/pre.path"\n')
    runner_path = f"{Path(shutil.which('gtimeout') or shutil.which('timeout')).parent}:/usr/bin:/bin"
    rig.run(RADON_RUNNER_PATH=runner_path)

    assert (rig.calls / "pre.path").read_text().strip() == runner_path
    env = (rig.calls / "grok.env").read_text().splitlines()
    path = next(line for line in env if line.startswith("PATH=")).split("=", 1)[1].split(":")
    home = rig.state.parent
    assert path[0] == f"{rig.install}/model-bin"
    assert path[1].endswith("model-clients/bin")
    assert path[2] == f"{home}/.bun/bin"
    assert "GIT_CONFIG_NOSYSTEM=1" in env
    assert f"GIT_CONFIG_GLOBAL={rig.install}/gitconfig" in env


def test_sigterm_during_a_slow_pre_run_pages_killed_at_once(rig, tmp_path):
    rig.configure(PHASES="audit:60", PRE_RUN="hooks/pre.sh", POST_RUN="hooks/post.sh")
    marker = tmp_path / "hook.pid"
    rig.hook("pre.sh", f"echo $$ > {marker}; sleep 300\n")
    rig.hook("post.sh", 'echo "status=[$PHASE_STATUS]" >> "$CALLS/post"\n')
    proc = rig.start()
    for _ in range(100):
        if marker.exists() and marker.read_text().strip():
            break
        time.sleep(0.1)
    started = time.monotonic()
    proc.send_signal(signal.SIGTERM)
    proc.wait(timeout=30)

    assert time.monotonic() - started < 10
    assert proc.returncode == 143
    assert _gone(int(marker.read_text()))
    assert "KILLED" in rig.notifications()[0]["message"]
    assert "status=[KILLED" in (rig.calls / "post").read_text()
    assert rig.called() == []


def test_a_failing_pre_run_skips_the_agent_and_the_night_exits_2(rig):
    rig.configure(PHASES="audit:60 remediate:60", PRE_RUN="hooks/pre.sh", POST_RUN="hooks/post.sh")
    rig.hook("pre.sh", 'if [ "$PHASE" = audit ]; then echo "refused=credential file present"; exit 2; fi\n')
    rig.hook("post.sh", 'echo "$PHASE refused=[$PHASE_REFUSED]" >> "$CALLS/post"\n')
    proc = rig.run()

    assert proc.returncode == 2
    assert rig.called() == ["grok"], "the refused phase ran no agent; the next phase still ran"
    post = (rig.calls / "post").read_text()
    assert "audit refused=[credential file present]" in post
    assert "remediate refused=[]" in post
    assert rig.notifications()[0]["message"].startswith("REFUSED")


def test_gh_guard_puts_the_root_owned_shim_first_on_the_agents_path(rig):
    rig.configure(GH_GUARD="1")
    rig.guard()
    rig.run()

    path = next(line for line in (rig.calls / "grok.env").read_text().splitlines() if line.startswith("PATH="))
    assert path.split("=", 1)[1].split(":")[0] == str(rig.install / "guard" / "doc")


def test_gh_guard_without_its_shim_is_refused(rig):
    rig.configure(GH_GUARD="1")
    proc = rig.run()

    assert proc.returncode == 2
    assert rig.called() == []


def test_pr_lookup_ignores_fork_prs(rig):
    rig.run()

    lookup = next(line for line in (rig.calls / "gh.argv").read_text().splitlines() if line.startswith("pr list"))
    assert "isCrossRepository" in lookup
    assert "select(.isCrossRepository==false)" in lookup


# --- reaping ----------------------------------------------------------------


DETACH = ("python3 -c \"import subprocess,sys; p=subprocess.Popen(['sleep','300'], start_new_session=True, "
          "cwd=sys.argv[1]); open(sys.argv[2],'w').write(str(p.pid))\" {cwd} {out}")


def _gone(pid):
    for _ in range(20):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.1)
    return False


def test_a_detached_process_working_in_the_clone_is_reaped(rig, tmp_path):
    pidfile = tmp_path / "detached.pid"
    rig.run(STUB_GROK=DETACH.format(cwd=".", out=pidfile))

    assert _gone(int(pidfile.read_text()))


def test_a_declared_detached_pid_outside_the_clone_is_reaped_and_an_undeclared_one_is_not(rig, tmp_path):
    declared, stranger = tmp_path / "declared.pid", tmp_path / "stranger.pid"
    rig.run(STUB_GROK=DETACH.format(cwd=tmp_path, out=declared) + ' && cat ' + str(declared)
            + ' >> "$RADON_RUNNER_PIDFILE" && echo >> "$RADON_RUNNER_PIDFILE"; '
            + DETACH.format(cwd=tmp_path, out=stranger))

    assert _gone(int(declared.read_text()))
    survivor = int(stranger.read_text())
    try:
        os.kill(survivor, 0)
    finally:
        os.kill(survivor, signal.SIGKILL)


# The runner's own PATH (run_loop.sh RUNNER_PATH and the root-owned plist) has
# no /usr/sbin, where macOS keeps lsof, so the sweep must resolve it itself.
NO_SBIN_PATH = f"/usr/bin:/bin:{Path(sys.executable).parent}"


def test_a_detached_process_is_reaped_with_the_runners_own_path(rig, tmp_path):
    pidfile = tmp_path / "detached.pid"
    rig.run(PATH_SUFFIX=NO_SBIN_PATH, STUB_GROK=DETACH.format(cwd=".", out=pidfile))

    assert _gone(int(pidfile.read_text()))


@pytest.mark.skipif(Path("/proc/self/cwd").exists(),
                    reason="the lsof fallback only runs where /proc is absent, as on the runner host")
def test_an_unavailable_cwd_enumerator_is_reported_not_swallowed(rig, tmp_path):
    pidfile = tmp_path / "detached.pid"
    rig.run(PATH_SUFFIX=NO_SBIN_PATH, RADON_RUNNER_LSOF=str(tmp_path / "absent"),
            STUB_GROK=DETACH.format(cwd=".", out=pidfile))

    survivor = int(pidfile.read_text())
    try:
        assert "cannot enumerate process working directories" in rig.log()
    finally:
        os.kill(survivor, signal.SIGKILL)


def test_a_declared_pid_of_another_loops_run_is_not_reaped(rig, tmp_path):
    other_pid = tmp_path / "other.pid"
    lock = rig.state / "other.lock"
    lock.mkdir(parents=True)
    rig.run(STUB_GROK=DETACH.format(cwd=tmp_path, out=other_pid) + f" && cp {other_pid} {lock}/pid"
            + f' && cat {other_pid} >> "$RADON_RUNNER_PIDFILE" && echo >> "$RADON_RUNNER_PIDFILE"')

    pid = int(other_pid.read_text())
    try:
        os.kill(pid, 0)
        assert f"not reaping declared pid {pid}" in rig.log()
    finally:
        os.kill(pid, signal.SIGKILL)


def test_sigterm_kills_the_agent_pages_killed_and_runs_post_run(rig, tmp_path):
    rig.configure(PHASES="audit:60", POST_RUN="hooks/post.sh")
    rig.hook("post.sh", 'echo "status=[$PHASE_STATUS]" >> "$CALLS/post"\n')
    marker = tmp_path / "agent.pid"
    proc = rig.start(STUB_GROK=f"echo $$ > {marker}; sleep 300")
    for _ in range(100):
        if marker.exists() and marker.read_text().strip():
            break
        time.sleep(0.1)
    proc.send_signal(signal.SIGTERM)
    proc.wait(timeout=30)

    assert proc.returncode == 143
    assert _gone(int(marker.read_text()))
    assert "KILLED" in rig.notifications()[0]["message"]
    assert "status=[KILLED" in (rig.calls / "post").read_text()
    assert not (rig.state / "doc.lock").exists()


def test_a_finished_session_posts_exit_0_and_the_audited_sha(rig):
    rig.configure(DEADMAN_LABEL="testing-nightly", DEADMAN_TITLE="Nightly testing runner")
    proc = rig.run()
    assert proc.returncode == 0, rig.log()
    sha = subprocess.run(["git", "-C", str(rig.work), "rev-parse", "HEAD"],
                         capture_output=True, text=True, check=True).stdout.strip()
    posted = _gh_argv(rig)
    assert f"loop=doc phase=audit exit=0 audited-through={sha}" in posted
    assert f"audited-through: {sha}" in posted


def test_a_nonzero_agent_exit_posts_exit_1_without_a_sha(rig):
    rig.configure(DEADMAN_LABEL="testing-nightly", DEADMAN_TITLE="Nightly testing runner")
    proc = rig.run(STUB_GROK="exit 3", STUB_CODEX="exit 5")
    assert proc.returncode == 1
    posted = _gh_argv(rig)
    assert "loop=doc phase=audit exit=1" in posted
    assert "audited-through" not in posted


def test_a_timeout_posts_exit_124(rig):
    rig.configure(DEADMAN_LABEL="testing-nightly", DEADMAN_TITLE="Nightly testing runner")
    proc = rig.run(STUB_GROK="exit 124")
    assert proc.returncode == 1
    assert "loop=doc phase=audit exit=124" in _gh_argv(rig)
    assert "audited-through" not in _gh_argv(rig)


def _deepsec_phase(rig, **extra):
    rig.configure(AGENTS="claude", PHASES="audit:60",
                  DEADMAN_LABEL="security-deepsec",
                  DEADMAN_TITLE="Nightly DeepSec runner", **extra)


def _claude_launches(rig) -> int:
    # claude -p takes the prompt inline, so argv is more than one line.
    path = rig.calls / "argv"
    if not path.exists():
        return 0
    return sum(1 for line in path.read_text().splitlines() if line.startswith("claude "))


def test_a_claude_exit_1_with_checkpointed_progress_retries_once_then_scores_75(rig):
    _deepsec_phase(rig)
    proc = rig.run(STUB_CLAUDE=(
        'rec="$RADON_RUNNER_LOOP_STATE/scratch/run1/run-record.md"\n'
        'mkdir -p "$(dirname "$rec")"\n'
        "printf '%s\\n' 'run_id: run1' 'phase: audit' 'stage 1: complete' > \"$rec\"\n"
        "exit 1\n"
    ))

    assert proc.returncode == 75, rig.log()
    assert _claude_launches(rig) == 2
    assert rig.notification()["message"].startswith("INCOMPLETE"), rig.notification()
    posted = _gh_argv(rig)
    assert "phase=audit exit=75" in posted
    assert "exit=1" not in posted and "exit=124" not in posted


def test_a_claude_exit_1_without_a_checkpoint_retries_once_and_stays_failed(rig):
    _deepsec_phase(rig)
    proc = rig.run(STUB_CLAUDE=(
        'rec="$RADON_RUNNER_LOOP_STATE/scratch/old/run-record.md"\n'
        'mkdir -p "$(dirname "$rec")"\n'
        "printf '%s\\n' 'stage 1: complete' > \"$rec\"\n"
        "python3 -c 'import os,sys; os.utime(sys.argv[1], (946684800, 946684800))' \"$rec\"\n"
        "exit 1\n"
    ))

    assert _claude_launches(rig) == 2, rig.log()
    assert proc.returncode == 75, "a phased night still exits 75 when a phase is not OK"
    assert rig.notification()["message"].startswith("FAILED"), rig.notification()
    posted = _gh_argv(rig)
    assert "phase=audit exit=1" in posted
    assert "exit=75" not in posted and "exit=124" not in posted


def test_a_claude_timeout_is_not_retried_and_stays_124_with_a_checkpoint(rig):
    _deepsec_phase(rig)
    proc = rig.run(STUB_CLAUDE=(
        'rec="$RADON_RUNNER_LOOP_STATE/scratch/run1/run-record.md"\n'
        'mkdir -p "$(dirname "$rec")"\n'
        "printf '%s\\n' 'status: INCOMPLETE' > \"$rec\"\n"
        "exit 124\n"
    ))

    assert _claude_launches(rig) == 1, rig.log() + proc.stderr
    assert rig.notification()["message"].startswith("TIMEOUT"), rig.notification()
    posted = _gh_argv(rig)
    assert "phase=audit exit=124" in posted
    assert "exit=75" not in posted


def test_a_missing_hook_status_posts_exit_1(rig):
    rig.configure(PHASES="audit:60", POST_RUN="hooks/post.sh",
                  DEADMAN_LABEL="testing-nightly", DEADMAN_TITLE="Nightly testing runner")
    rig.hook("post.sh", ":\n")
    proc = rig.run()
    assert proc.returncode == 75, rig.log()
    posted = _gh_argv(rig)
    assert "loop=doc phase=audit exit=1" in posted
    assert "audited-through" not in posted


def test_a_hook_that_already_posted_is_not_posted_again(rig):
    rig.configure(PHASES="audit:60", POST_RUN="hooks/post.sh",
                  DEADMAN_LABEL="testing-nightly", DEADMAN_TITLE="Nightly testing runner")
    rig.hook("post.sh", 'echo "status=OK"\necho "marker_posted=1"\n')
    proc = rig.run()
    assert proc.returncode == 0, rig.log()
    assert "issue comment" not in _gh_argv(rig)


def test_a_refused_phase_posts_exit_2(rig):
    rig.configure(AGENTS="claude grok", ALLOWED_AGENTS="claude",
                  DEADMAN_LABEL="security-nightly", DEADMAN_TITLE="Nightly security runner")
    proc = rig.run()
    assert proc.returncode == 2
    assert "loop=doc phase=audit exit=2" in _gh_argv(rig)


def test_a_clone_failure_posts_exit_70(rig, tmp_path):
    rig.configure(REPO_URL=str(tmp_path / "missing.git"),
                  DEADMAN_LABEL="testing-nightly", DEADMAN_TITLE="Nightly testing runner")
    proc = rig.run()
    assert proc.returncode == 70
    assert "loop=doc phase=audit exit=70" in _gh_argv(rig)
    assert "audited-through" not in _gh_argv(rig)


def test_sigterm_still_posts_exit_1(rig, tmp_path):
    rig.configure(PHASES="audit:60", POST_RUN="hooks/post.sh",
                  DEADMAN_LABEL="testing-nightly", DEADMAN_TITLE="Nightly testing runner")
    rig.hook("post.sh", 'echo "status=[$PHASE_STATUS]"\n')
    marker = tmp_path / "agent.pid"
    proc = rig.start(STUB_GROK=f"echo $$ > {marker}; sleep 300")
    for _ in range(100):
        if marker.exists() and marker.read_text().strip():
            break
        time.sleep(0.1)
    proc.send_signal(signal.SIGTERM)
    proc.wait(timeout=30)
    assert proc.returncode == 143
    assert "loop=doc phase=audit exit=1" in _gh_argv(rig)
    assert "audited-through" not in _gh_argv(rig)


# --- install.sh ---------------------------------------------------------------


def _plist(loop):
    import plistlib

    out = subprocess.run([BASH, str(REPO / "scripts" / "runner" / "install.sh"), "--print-plist", loop],
                         capture_output=True, check=True)
    return plistlib.loads(out.stdout)


def test_every_daemon_disables_auto_update_and_has_a_minute_to_page_on_stop():
    plist = _plist("documentation")
    assert plist["EnvironmentVariables"]["DISABLE_AUTOUPDATER"] == "1"
    assert plist["ExitTimeOut"] == 60


def test_the_daemon_path_holds_no_bot_writable_directory():
    assert _plist("security")["EnvironmentVariables"]["PATH"] == "/opt/homebrew/bin:/usr/bin:/bin"


def test_every_runner_git_reads_the_root_owned_gitconfig():
    out = subprocess.run([BASH, str(REPO / "scripts" / "runner" / "install.sh"), "--print-gitconfig"],
                         capture_output=True, text=True, check=True).stdout
    assert "helper = !/opt/homebrew/bin/gh auth git-credential" in out
    src = (REPO / "scripts" / "runner" / "install.sh").read_text()
    assert 'atomic_text "$PREFIX/gitconfig" 644 print_gitconfig' in src
    assert "git config --global" not in src


def test_install_copies_hooks_helpers_and_the_bot_state_dir():
    src = (REPO / "scripts" / "runner" / "install.sh").read_text()
    for helper in ("nightly_pr_guard.py", "nightly_publish.py", "nightly_issue_prune.py", "nightly_green_base.py",
                   "nightly_audit_context.py", "nightly_phase_status.py", "nightly_deliver.py",
                   "security_claude_ladder.py", "claude_cli_env_drift.py", "claude_cli_env_reviewed.txt",
                   "model_gateway/client.py", "model_gateway/cli.py", "model_gateway/cli_bridge.py", "model_gateway/__init__.py", "ci/check_pr_body.py"):
        assert helper in src, helper
        assert (REPO / "scripts" / helper).is_file(), helper
    assert '"$SRC/hooks/"*' in src
    assert 'atomic_install -o root -g wheel -m 644 "$SRC/phase_status.sh"' in src
    assert 'for dir in "$BOT_HOME/radon-runner" "$BOT_HOME/radon-runner/state" "$BOT_HOME/radon-runner/tmp"; do' in src
    assert 'as_bot /bin/mkdir -p -m 700 "$dir"' in src
    # Root never writes, chmods or chowns a path inside the bot's home.
    configure = src.split("configure_user() {", 1)[1].split("\n}\n", 1)[0]
    for line in configure.splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith(("local", "for ", "done", "sh ")):
            assert stripped.startswith("as_bot "), stripped


def test_the_gh_guard_shim_routes_pr_api_issue_and_alias_to_the_guard(tmp_path):
    calls = tmp_path / "calls"
    env = {**os.environ, "RADON_RUNNER_PREFIX": str(tmp_path / "prefix"),
           "RADON_RUNNER_GH": str(tmp_path / "gh-real"), "RADON_RUNNER_PYTHON": str(tmp_path / "py")}
    shim = subprocess.run([BASH, str(REPO / "scripts" / "runner" / "install.sh"), "--print-guard", "security"],
                          env=env, capture_output=True, text=True, check=True).stdout
    for name in ("gh-real", "py"):
        (tmp_path / name).write_text(f'#!/bin/bash\necho "{name} $*" >> {calls}\n')
        (tmp_path / name).chmod(0o755)
    (tmp_path / "gh").write_text(shim)
    (tmp_path / "gh").chmod(0o755)

    for argv in (["pr", "merge", "5"], ["-R", "o/r", "issue", "comment", "1"], ["api", "x"], ["alias", "set"],
                 ["run", "view", "7"]):
        subprocess.run([str(tmp_path / "gh"), *argv], env=env, check=True)

    lines = calls.read_text().splitlines()
    guard = f"-I {tmp_path / 'prefix'}/lib/nightly_pr_guard.py"
    assert lines[:4] == [f"py {guard} pr merge 5", f"py {guard} -R o/r issue comment 1",
                         f"py {guard} api x", f"py {guard} alias set"]
    assert lines[4] == "gh-real run view 7"
    assert "export RADON_NIGHTLY_LOOP=security" in shim
    assert f"export RADON_NIGHTLY_REAL_GH={tmp_path / 'gh-real'}" in shim


# --- the security loops -----------------------------------------------------


@pytest.mark.parametrize("loop,hour,minute,weekdays,marker,audit_secs,keep", [
    # 8h, like DeepSec: the monthly full-repository Claude Security refresh was
    # killed at the old 2h cap (2026-11-09, ~95 min in, no terminal summary).
    # Sunday (0) stays on security so that refresh still lands on this loop.
    ("security", 0, 40, (0, 2, 4, 6), "SECURITY-NIGHTLY PHASE COMPLETE:", 28800, "node_modules web/node_modules"),
    ("security-deepsec", 0, 50, (1, 3, 5), "SECURITY-DEEPSEC PHASE COMPLETE:", 28800, ".deepsec data/radon"),
])
def test_security_loops_run_on_the_runner_in_their_old_slots(loop, hour, minute, weekdays, marker, audit_secs, keep):
    plist = _plist(loop)
    assert plist["Label"] == f"com.radon.runner.{loop}"
    assert plist["UserName"] == "_radonbot"
    assert plist["StartCalendarInterval"] == [
        {"Weekday": day, "Hour": hour, "Minute": minute} for day in weekdays
    ]

    text = (REPO / "scripts" / "runner" / "loops" / f"{loop}.env").read_text()
    env = {}
    for line in text.splitlines():
        if line and not line.startswith("#"):
            key, value = line.split("=", 1)
            env[key] = value.strip('"')
    assert env["BRANCH_PREFIX"] == loop
    assert env["PROMPT"] == f".claude/runner-prompts/{loop}.md"
    assert env["ALLOWED_AGENTS"] == "claude"
    assert env["AGENTS_RESOLVER"] == "lib/security_claude_ladder.py"
    assert env["AGENTS"] == "claude:claude-opus-5 claude:claude-sonnet-5"
    assert env["PHASES"] == f"audit:{audit_secs} remediate:21600 deliver:10800"
    assert env["SCHEDULE_WEEKDAYS"] == ",".join(str(day) for day in weekdays)
    assert env["SUBSCRIPTION_LOCK"] == "claude"
    assert env["GH_GUARD"] == "1"
    assert env["PRE_RUN"] == "hooks/security_pre.sh" and env["POST_RUN"] == "hooks/security_post.sh"
    assert "RADON_LADDER_NO_AUTH_FILES=1" in env["AGENT_ENV"].split()
    unset = env["AGENT_UNSET"].split()
    for name in ("ANTHROPIC_API_KEY", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_PROVIDER_MANAGED_BY_HOST",
                 "OPENAI_API_KEY", "CODEX_API_KEY", "PW_TEST_CONNECT_WS_ENDPOINT"):
        assert name in unset, name
    assert env.get("KEEP_PATHS") == keep
    for hook in ("security_pre.sh", "security_post.sh"):
        assert (REPO / "scripts" / "runner" / "hooks" / hook).is_file()

    body = (REPO / ".claude" / "runner-prompts" / f"{loop}.md").read_text()
    assert marker in body and "RESULT: " in body
    assert "$RADON_RUNNER_LOOP_STATE/scratch" in body
    assert '--model "$RADON_RUNNER_MODEL"' in body or loop == "security-deepsec"
    assert "held.git" in body
    assert "~/radon-weekend" not in body
    retired = {"security": ("scripts/security_nightly.sh", "config/com.radon.security-daily.plist",
                            ".claude/skills/security-nightly"),
               "security-deepsec": ("scripts/security_deepsec_nightly.sh", "config/com.radon.security-deepsec.plist",
                                    ".claude/skills/security-deepsec")}[loop]
    for path in retired:
        assert not (REPO / path).exists(), path


@pytest.mark.parametrize("metadata", ["empty", "live-without-start", "unreadable-start"])
def test_rel291_uncertain_lock_never_replaces_an_active_clone(rig, metadata):
    """REL-291 / R-710: incomplete ownership is not evidence of a dead run."""
    lock = rig.state / "doc.lock"
    lock.mkdir(parents=True)
    if metadata != "empty":
        (lock / "pid").write_text(str(os.getpid()))
    if metadata == "unreadable-start":
        (lock / "start").write_text(_lstart(os.getpid()) + "\n")
        script = rig.install / "run_loop.sh"
        text = script.read_text()
        text = text.replace('proc_start() { ps ', 'proc_start() { return 1; ps ')
        script.write_text(text)
    rig.work.mkdir(parents=True)
    sentinel = rig.work / "uncommitted-work"
    sentinel.write_text("active agent's work")

    proc = rig.run()

    assert rig.called() == [], "uncertain ownership must refuse before fresh_clone"
    assert sentinel.read_text() == "active agent's work"
    assert lock.exists()
    assert proc.returncode != 0


def test_rel291_only_one_contender_can_reclaim_a_stale_lock(rig):
    """Another claimant may be between ownership recheck and replacement."""
    lock = rig.state / "doc.lock"
    (lock / "reaping").mkdir(parents=True)
    (lock / "pid").write_text("999999")
    rig.work.mkdir(parents=True)
    sentinel = rig.work / "uncommitted-work"
    sentinel.write_text("preserve")

    proc = rig.run()

    assert proc.returncode != 0
    assert rig.called() == []
    assert sentinel.read_text() == "preserve"
    assert (lock / "reaping").is_dir()


# --- install.sh: source-tree trust -----------------------------------------------

_LIB = ("nightly_pr_guard.py", "nightly_publish.py", "nightly_issue_prune.py", "nightly_green_base.py",
        "nightly_audit_context.py", "nightly_phase_status.py", "nightly_deliver.py",
        "credential_redaction.py", "security_claude_ladder.py",
        "claude_cli_env_drift.py", "claude_cli_env_reviewed.txt", "model_gateway/client.py", "model_gateway/cli.py", "model_gateway/cli_bridge.py", "model_gateway/__init__.py",
        "ci/check_pr_body.py", "nightly_toolchain_update.py", "utils/atomic_io.py",
        "codex_capability_probe.py")


def test_the_fixture_supplies_every_file_install_copies():
    """`_LIB` must cover `install.sh`'s `LIB_FILES`.

    `_source_tree` builds the tree install.sh reads from. When install.sh
    learns a new lib file and this tuple does not, install.sh aborts early on
    the missing path and ~30 unrelated trust-check cases fail with an empty
    stderr, which points nowhere near the cause. Asserted one way only: the
    fixture may stage more than install.sh copies.
    """
    src = (REPO / "scripts" / "runner" / "install.sh").read_text(encoding="utf-8")
    body = src[src.index('LIB_FILES="') + len('LIB_FILES="'):]
    declared = set(body[:body.index('"')].split())
    assert declared, "could not parse LIB_FILES out of install.sh"
    assert not declared - set(_LIB), sorted(declared - set(_LIB))


def _source_tree(tmp_path):
    """A private copy of the tree install.sh copies from: scripts/runner plus the lib helpers."""
    root = tmp_path / "clone"
    shutil.copytree(REPO / "scripts" / "runner", root / "scripts" / "runner")
    src = (REPO / "scripts" / "runner" / "install.sh").read_text(encoding="utf-8")
    body = src[src.index('GATEWAY_FILES="') + len('GATEWAY_FILES="'):]
    for name in (*_LIB, *body[:body.index('"')].split()):
        (root / "scripts" / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO / "scripts" / name, root / "scripts" / name)
    for path in [root, *root.rglob("*")]:
        path.chmod(0o755 if path.is_dir() or path.suffix == ".sh" else 0o644)
    return root


def _install(root, *args, **env):
    env = {**{k: v for k, v in os.environ.items() if k != "RADON_RUNNER_INSTALL_TRUSTED_UID"}, **env}
    return subprocess.run([BASH, str(root / "scripts" / "runner" / "install.sh"), *args],
                          env=env, capture_output=True, text=True)


@pytest.mark.skipif(os.geteuid() == 0, reason="the refusal path is exercised as an unprivileged user")
def test_install_proceeds_past_the_trust_check_on_a_private_operator_owned_tree(tmp_path):
    out = _install(_source_tree(tmp_path), "documentation")
    assert out.returncode == 1
    assert "untrusted" not in out.stderr
    assert "run with sudo" in out.stderr


@pytest.mark.skipif(os.geteuid() == 0, reason="the refusal path is exercised as an unprivileged user")
@pytest.mark.parametrize("rel", ["", "scripts", "scripts/runner", "scripts/runner/hooks",
                                 "scripts/runner/loops/documentation.env", "scripts/runner/run_loop.sh",
                                 "scripts/nightly_pr_guard.py", "scripts/ci", "scripts/ci/check_pr_body.py"])
@pytest.mark.parametrize("mode", [0o777, 0o775, 0o1777])
def test_install_refuses_a_group_or_world_writable_source_tree(tmp_path, rel, mode):
    root = _source_tree(tmp_path)
    target = root / rel
    target.chmod(mode if target.is_dir() else mode & 0o777)
    out = _install(root, "documentation")
    assert out.returncode != 0
    assert "untrusted" in out.stderr, out.stderr
    assert "run with sudo" not in out.stderr


@pytest.mark.skipif(os.geteuid() == 0, reason="the refusal path is exercised as an unprivileged user")
def test_install_refuses_a_group_writable_ancestor_of_the_source_tree(tmp_path):
    root = _source_tree(tmp_path / "parent")
    (tmp_path / "parent").chmod(0o777)
    out = _install(root, "documentation")
    assert out.returncode != 0
    assert "untrusted" in out.stderr and str((tmp_path / "parent").resolve()) in out.stderr, out.stderr


@pytest.mark.skipif(os.geteuid() == 0, reason="the refusal path is exercised as an unprivileged user")
def test_install_accepts_a_sticky_world_writable_ancestor(tmp_path):
    root = _source_tree(tmp_path / "shared")
    (tmp_path / "shared").chmod(0o1777)
    out = _install(root, "documentation")
    assert "untrusted" not in out.stderr, out.stderr
    assert "run with sudo" in out.stderr


@pytest.mark.skipif(os.geteuid() == 0, reason="the refusal path is exercised as an unprivileged user")
def test_install_refuses_a_source_tree_owned_by_another_user(tmp_path):
    # Files cannot be chowned without root, so narrow the trusted uid instead.
    out = _install(_source_tree(tmp_path), "documentation", RADON_RUNNER_INSTALL_TRUSTED_UID="424242")
    assert out.returncode != 0
    assert "untrusted" in out.stderr, out.stderr
    assert "run with sudo" not in out.stderr


def test_install_checks_the_source_before_any_install_action():
    src = (REPO / "scripts" / "runner" / "install.sh").read_text()
    main = src.split("main() {", 1)[1]
    assert main.index("check_source") < main.index("ensure_user")
    assert main.index("check_source") < main.index("install_runner")
    # The narrowing seam is ignored when running as root.
    check = src.split("check_source() {", 1)[1].split("\n}\n", 1)[0]
    assert "EUID" in check and "SUDO_UID" in check


def test_runner_docs_never_install_from_a_fixed_tmp_path():
    doc = (REPO / "docs" / "runner.md").read_text()
    assert "/tmp/radon-runner-install" not in doc
    assert "mktemp -d" in doc
    # Nothing root installs may pass through a shared fixed /tmp path either.
    for line in doc.splitlines():
        assert not ("sudo" in line and "/tmp/" in line), line


@pytest.mark.skipif(os.geteuid() == 0, reason="the refusal path is exercised as an unprivileged user")
def test_install_refuses_a_symlink_among_the_copied_files(tmp_path):
    root = _source_tree(tmp_path)
    elsewhere = tmp_path / "elsewhere.sh"
    elsewhere.write_text("#!/bin/bash\n")
    (root / "scripts" / "runner" / "hooks" / "security_pre.sh").unlink()
    (root / "scripts" / "runner" / "hooks" / "security_pre.sh").symlink_to(elsewhere)
    out = _install(root, "documentation")
    assert out.returncode != 0
    assert "untrusted" in out.stderr, out.stderr


def test_every_daemon_gives_the_bot_a_private_tmpdir():
    # Without TMPDIR the bot's mktemp and tools fall back to the shared,
    # world-writable /tmp (F20260928-B01). The directory lives under the bot's
    # mode-700 runner home and is created by the bot, never by root.
    for loop in ("security", "security-deepsec", "testing", "documentation"):
        assert _plist(loop)["EnvironmentVariables"]["TMPDIR"] == "/Users/_radonbot/radon-runner/tmp/"
    src = (REPO / "scripts" / "runner" / "install.sh").read_text()
    configure = src.split("configure_user() {", 1)[1].split("\n}\n", 1)[0]
    assert '"$BOT_HOME/radon-runner/tmp"' in configure


# --- claude.ai subscription token ---------------------------------------------
# A LaunchDaemon cannot read the bot's login keychain, so `claude` reports
# "Not logged in" there; the runner hands claude rungs CLAUDE_CODE_OAUTH_TOKEN
# from ~/.radon-runner.env (a `claude setup-token` value, subscription billed).


def _with_claude_token(rig, token="sk-ant-oat01-dummy"):
    env_file = Path(rig.env()["HOME"]) / ".radon-runner.env"
    env_file.write_text(env_file.read_text() + f"CLAUDE_CODE_OAUTH_TOKEN={token}\n")
    return token


def test_a_claude_rung_receives_only_private_bridge_auth(rig):
    token = _with_claude_token(rig)
    rig.configure(AGENTS="claude:claude-opus-5")
    proc = rig.run()

    assert proc.returncode == 0, proc.stderr + rig.log()
    env = (rig.calls / "claude.env").read_text().splitlines()
    assert not any(line.startswith("CLAUDE_CODE_OAUTH_TOKEN=") for line in env)
    assert any(line.startswith("ANTHROPIC_AUTH_TOKEN=") for line in env)
    log = rig.log()
    assert token not in "\n".join(env)
    assert token not in log


def test_non_claude_rungs_never_see_the_oauth_token(rig):
    token = _with_claude_token(rig)
    rig.configure(AGENTS="grok")
    rig.run(CLAUDE_CODE_OAUTH_TOKEN="inherited-dummy")

    env = (rig.calls / "grok.env").read_text()
    assert token not in env and "inherited-dummy" not in env
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in env


def test_the_resolver_gets_the_oauth_token_off_its_command_line(rig):
    token = _with_claude_token(rig)
    rig.configure(AGENTS="claude:safety-model", ALLOWED_AGENTS="claude", AGENTS_RESOLVER="lib/resolver.py")
    rig.resolver(
        "import os\n"
        "assert 'CLAUDE_CODE_OAUTH_TOKEN' not in os.environ\n"
        "print('claude:resolved-model')\n"
    )
    proc = rig.run()

    assert proc.returncode == 0, proc.stderr + rig.log()
    assert "--model resolved-model" in _claude_argv(rig)


def test_without_local_grants_claude_still_receives_private_bridge(rig):
    rig.configure(AGENTS="claude")
    rig.run()

    env = (rig.calls / "claude.env").read_text()
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in env
    assert "ANTHROPIC_BASE_URL=http://127.0.0.1:" in env


# --- loop configs refresh together (2026-10-25) ----------------------------------
#
# `install.sh performance` on 2026-10-19 refreshed run_loop.sh and phase_status.sh
# but only performance.env. The other six loop envs stayed at their 2026-10-17
# shape, which predates DEADMAN_LABEL, so reliability, testing, documentation and
# ci-performance ran a harness that posts phase markers with no label to post to.
# The runner files are shared; the loop envs must refresh with them.


_INSTALL_STUB = r"""#!/bin/bash
# Stand-in for /usr/bin/install. Honours -d and -m, ignores -o/-g, so
# install_runner can be driven without root.
set -e
mode=644
make_dirs=0
n=0
while [ $# -gt 0 ]; do
  case "$1" in
    -d) make_dirs=1; shift ;;
    -o|-g) shift; shift ;;
    -m) mode="$2"; shift; shift ;;
    --) shift; break ;;
    -*) echo "unhandled install flag: $1" >&2; exit 2 ;;
    *) eval "f_$n=\$1"; n=$((n + 1)); shift ;;
  esac
done
if [ "$make_dirs" -eq 1 ]; then
  i=0
  while [ "$i" -lt "$n" ]; do
    eval "mkdir -p \"\$f_$i\""
    i=$((i + 1))
  done
  exit 0
fi
if [ "$n" -lt 2 ]; then
  echo "install needs a source and a destination" >&2
  exit 2
fi
last=$((n - 1))
eval "dest=\$f_$last"
mkdir -p "$(dirname "$dest")"
i=0
while [ "$i" -lt "$last" ]; do
  eval "src=\$f_$i"
  if [ "$src" = /dev/null ]; then
    : > "$dest"
  else
    cp "$src" "$dest"
  fi
  chmod "$mode" "$dest"
  i=$((i + 1))
done
"""


def test_install_runner_copies_every_loop_env(tmp_path):
    """One loop install refreshes every sibling env, not only the named loop.

    A comment that still contains the for-loop text is not the copy. A stale
    sibling left behind is the 2026-10-19 failure: the harness moved and the
    other loops kept an env with no DEADMAN_LABEL.
    """
    root = _source_tree(tmp_path)
    runner = root / "scripts" / "runner"
    prefix = tmp_path / "prefix"
    stale = prefix / "loops" / "reliability.env"
    stale.parent.mkdir(parents=True)
    stale.write_text("STALE=1\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    install_bin = bindir / "install"
    install_bin.write_text(_INSTALL_STUB)
    chown_bin = bindir / "chown"
    chown_bin.write_text("#!/bin/bash\nexit 0\n")
    install_bin.chmod(0o755)
    chown_bin.chmod(0o755)
    body = (runner / "install.sh").read_text()
    assert body.endswith('main "$@"\n')
    nofinal = runner / "install-body.sh"
    nofinal.write_text(body[: body.rfind('main "$@"\n')])
    driver = tmp_path / "drive.sh"
    driver.write_text(
        "#!/bin/bash\n"
        "set -euo pipefail\n"
        f'export PATH="{bindir}:$PATH"\n'
        f'export RADON_RUNNER_PREFIX="{prefix}"\n'
        # CI has no Homebrew Python. atomic_replace uses this interpreter.
        f'export RADON_RUNNER_PYTHON="{sys.executable}"\n'
        f'source "{nofinal}"\n'
        "install_runner\n"
    )
    driver.chmod(0o755)
    out = subprocess.run([BASH, str(driver)], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr or out.stdout
    source_loops = sorted((runner / "loops").glob("*.env"))
    assert len(source_loops) >= 2
    for src in source_loops:
        copied = prefix / "loops" / src.name
        assert copied.is_file(), src.name
        assert copied.read_bytes() == src.read_bytes(), src.name
    assert (prefix / "loops" / "reliability.env").read_text() != "STALE=1\n"


FASTEMBED_WHEEL = "vendor/fastembed-0.8.0-py3-none-any.whl"
FASTEMBED_REQ = f"fastembed @ file:./{FASTEMBED_WHEEL}\n"
FASTEMBED_SCRIPT = """\
import os
from pathlib import Path

root = Path(__file__).resolve().parents[2]
dest = root / "vendor" / "fastembed-0.8.0-py3-none-any.whl"
if dest.is_symlink():
    raise SystemExit("refusing to write through a symlink")
dest.parent.mkdir(parents=True, exist_ok=True)
dest.write_text("patched-wheel\\n", encoding="utf-8")
calls = os.environ.get("CALLS")
if calls:
    with open(os.path.join(calls, "order"), "a", encoding="utf-8") as handle:
        handle.write("materialize\\n")
"""
WHEEL_READY = r"""
printf 'grok\n' >> "$CALLS/order"
wheel="vendor/fastembed-0.8.0-py3-none-any.whl"
[[ -L "$wheel" ]] && exit 1
[[ -f "$wheel" ]] || exit 1
grep -qx 'patched-wheel' "$wheel"
"""


def _publish(rig, files):
    for rel, text in files.items():
        path = rig.origin_src / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        _git("-c", "user.email=t@t", "-c", "user.name=t", "add", "--", rel, cwd=rig.origin_src)
    _git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "fixture", cwd=rig.origin_src)
    _git("fetch", "-q", str(rig.origin_src), "+main:main", cwd=rig.origin)


def test_fastembed_wheel_exists_before_the_first_package_install(rig):
    _publish(rig, {
        "requirements.txt": FASTEMBED_REQ,
        "scripts/deps/materialize_fastembed_pillow13.py": FASTEMBED_SCRIPT,
    })

    proc = rig.run(STUB_GROK=WHEEL_READY)

    assert proc.returncode == 0, proc.stderr + rig.log()
    assert (rig.calls / "order").read_text().splitlines() == ["materialize", "grok"]
    assert rig.called() == ["grok"]


def test_fastembed_wheel_is_rebuilt_after_each_pre_run_clean(rig):
    _publish(rig, {
        "requirements.txt": FASTEMBED_REQ,
        "scripts/deps/materialize_fastembed_pillow13.py": FASTEMBED_SCRIPT,
    })
    rig.configure(PHASES="audit:60 remediate:60", PRE_RUN="hooks/pre.sh")
    rig.hook("pre.sh", 'printf "pre\\n" >> "$CALLS/order"\nrm -rf vendor\n')

    proc = rig.run(STUB_GROK=WHEEL_READY)

    assert proc.returncode == 0, proc.stderr + rig.log()
    assert (rig.calls / "order").read_text().splitlines() == [
        "pre", "materialize", "grok", "pre", "materialize", "grok"]


def test_fastembed_wheel_symlink_is_replaced_before_install(rig):
    _publish(rig, {
        "requirements.txt": FASTEMBED_REQ,
        "scripts/deps/materialize_fastembed_pillow13.py": FASTEMBED_SCRIPT,
    })
    rig.configure(PHASES="audit:60", PRE_RUN="hooks/pre.sh")
    rig.hook("pre.sh", """
printf 'pre\\n' >> "$CALLS/order"
mkdir -p vendor
printf 'hijack\\n' > "$CALLS/hijack"
ln -sfn "$CALLS/hijack" vendor/fastembed-0.8.0-py3-none-any.whl
""")

    proc = rig.run(STUB_GROK=WHEEL_READY)

    assert proc.returncode == 0, proc.stderr + rig.log()
    assert (rig.calls / "order").read_text().splitlines() == ["pre", "materialize", "grok"]
    wheel = rig.work / FASTEMBED_WHEEL
    assert wheel.is_file() and not wheel.is_symlink()
    assert wheel.read_text() == "patched-wheel\n"
    assert (rig.calls / "hijack").read_text() == "hijack\n"


def test_fastembed_wheel_already_present_is_not_rewritten(rig):
    _publish(rig, {
        "requirements.txt": FASTEMBED_REQ,
        "scripts/deps/materialize_fastembed_pillow13.py": FASTEMBED_SCRIPT,
    })
    rig.configure(PHASES="audit:60", PRE_RUN="hooks/pre.sh")
    rig.hook("pre.sh", """
mkdir -p vendor
printf 'already\\n' > vendor/fastembed-0.8.0-py3-none-any.whl
""")

    proc = rig.run(STUB_GROK=r"""
wheel="vendor/fastembed-0.8.0-py3-none-any.whl"
[[ -L "$wheel" ]] && exit 1
grep -qx 'already' "$wheel"
""")

    assert proc.returncode == 0, proc.stderr + rig.log()
    assert not (rig.calls / "order").exists()


def test_fastembed_wheel_step_skips_a_tree_without_the_vendored_requirement(rig):
    _publish(rig, {
        "requirements.txt": "pytest==8.0.0\n",
        "scripts/deps/materialize_fastembed_pillow13.py": FASTEMBED_SCRIPT,
    })

    proc = rig.run()

    assert proc.returncode == 0, proc.stderr + rig.log()
    assert not (rig.calls / "order").exists()
    assert rig.called() == ["grok"]


def test_fastembed_wheel_materialize_failure_still_starts_the_agent(rig):
    _publish(rig, {
        "requirements.txt": FASTEMBED_REQ,
        "scripts/deps/materialize_fastembed_pillow13.py": "import sys\nsys.stderr.write('fastembed wheel: boom\\n')\nraise SystemExit(1)\n",
    })

    proc = rig.run()

    assert proc.returncode == 0, proc.stderr + rig.log()
    assert rig.called() == ["grok"]
    assert "fastembed wheel materialize failed" in rig.log()


def _phase_comments(rig):
    parts = _gh_argv(rig).split("issue comment ")
    return [part for part in parts if "radon-phase" in part]


def _one_phase(rig, phase):
    hits = [part for part in _phase_comments(rig) if f"phase={phase} " in part]
    assert len(hits) == 1, (phase, hits, _gh_argv(rig))
    return hits[0]


def test_a_clean_session_posts_every_phase(rig):
    rig.configure(AGENTS="grok", DEADMAN_LABEL="testing-nightly", DEADMAN_TITLE="Nightly testing runner")
    proc = rig.run(STUB_PR_URL="")
    assert proc.returncode == 0, rig.log()
    audit = _one_phase(rig, "audit")
    assert "exit=0" in audit and "state=ran-no-change" in audit and "audited-through=" in audit
    remediate = _one_phase(rig, "remediate")
    assert "exit=0" in remediate and "state=ran-no-change" in remediate
    deliver = _one_phase(rig, "deliver")  # pragma: allowlist secret
    assert "exit=0" in deliver and "state=skipped" in deliver and "reason=nothing-to-publish" in deliver  # pragma: allowlist secret


def test_a_published_pr_with_no_commit_marks_delivery_changed(rig):
    # find_pr returns a URL and the agent does not commit. Delivery is
    # ran-changed. Audit and the fix-up stay ran-no-change: a PR is not a
    # tree change. The no-PR case above stays green if the published
    # assignment drops, and then delivery is skipped as nothing-to-publish.
    rig.configure(AGENTS="grok", DEADMAN_LABEL="testing-nightly", DEADMAN_TITLE="Nightly testing runner")
    proc = rig.run(STUB_PR_URL="https://github.com/stub/radon/pull/7")
    assert proc.returncode == 0, rig.log()
    audit = _one_phase(rig, "audit")
    assert "exit=0" in audit and "state=ran-no-change" in audit, audit
    remediate = _one_phase(rig, "remediate")
    assert "exit=0" in remediate and "state=ran-no-change" in remediate, remediate
    deliver = _one_phase(rig, "deliver")  # pragma: allowlist secret
    assert "exit=0" in deliver and "state=ran-changed" in deliver, deliver  # pragma: allowlist secret
    assert "nothing-to-publish" not in deliver  # pragma: allowlist secret


def test_a_commit_without_a_pr_marks_the_fix_up_changed_and_delivery_failed(rig):  # pragma: allowlist secret
    rig.configure(AGENTS="grok", DEADMAN_LABEL="testing-nightly", DEADMAN_TITLE="Nightly testing runner")
    proc = rig.run(
        STUB_PR_URL="",
        STUB_GROK="git -c user.email=t@t -c user.name=t commit --allow-empty -qm fix\nexit 0\n",
    )
    assert proc.returncode == 0, rig.log()
    assert "state=ran-no-change" in _one_phase(rig, "audit")
    assert "state=ran-changed" in _one_phase(rig, "remediate")
    deliver = _one_phase(rig, "deliver")  # pragma: allowlist secret
    assert "exit=1" in deliver and "state=failed" in deliver and "reason=no-pr" in deliver  # pragma: allowlist secret


def test_a_failed_rungs_leftover_edits_never_score_the_next_rungs_clean_exit(rig):  # pragma: allowlist secret
    # 2026-12-22 ci-performance: grok edited two tracked files, died with exit 1,
    # then codex exited 0 without touching the tree. The runner scored grok's
    # leftovers as codex's remediation and posted deliver failed reason=no-pr.
    rig.configure(AGENTS="grok codex", DEADMAN_LABEL="testing-nightly", DEADMAN_TITLE="Nightly testing runner")
    proc = rig.run(
        STUB_PR_URL="",
        STUB_GROK=(
            "echo edited >> .claude/runner-prompts/doc.md\n"
            "echo scratch > leftover.txt\n"
            "git -c user.email=t@t -c user.name=t commit --allow-empty -qm partial\n"
            "exit 1\n"
        ),
        STUB_CODEX="git status --porcelain > \"$CALLS/codex.status\"; git log --format=%s -1 > \"$CALLS/codex.head\"; exit 0",
    )
    assert proc.returncode == 0, rig.log()
    assert rig.called() == ["grok", "codex"]
    assert (rig.calls / "codex.status").read_text() == ""
    assert (rig.calls / "codex.head").read_text().strip() == "init"
    assert "reset the clone after grok exited 1" in rig.log()
    assert "state=ran-no-change" in _one_phase(rig, "remediate")
    deliver = _one_phase(rig, "deliver")  # pragma: allowlist secret
    assert "state=skipped" in deliver and "reason=nothing-to-publish" in deliver  # pragma: allowlist secret


def test_a_clone_already_dirty_before_the_agent_is_never_reset(rig):
    rig.hook("pre.sh", "echo seeded > seeded.txt\n")
    rig.configure(AGENTS="grok codex", PRE_RUN="hooks/pre.sh")
    proc = rig.run(
        STUB_GROK="echo edited >> .claude/runner-prompts/doc.md\nexit 1\n",
        STUB_CODEX="git status --porcelain > \"$CALLS/codex.status\"; exit 0",
    )
    assert proc.returncode == 0, rig.log()
    status = (rig.calls / "codex.status").read_text()
    assert "seeded.txt" in status and "doc.md" in status
    assert "not resetting the clone" in rig.log()


def test_a_timeout_posts_failed_and_skips_the_phases_it_did_not_reach(rig):
    rig.configure(AGENTS="grok", DEADMAN_LABEL="testing-nightly", DEADMAN_TITLE="Nightly testing runner")
    proc = rig.run(STUB_GROK="exit 124", STUB_PR_URL="")
    assert proc.returncode == 1, rig.log()
    audit = _one_phase(rig, "audit")
    assert "exit=124" in audit and "state=failed" in audit
    assert "state=skipped" in _one_phase(rig, "remediate") and "reason=not-started" in _one_phase(rig, "remediate")
    assert "state=skipped" in _one_phase(rig, "deliver") and "reason=not-started" in _one_phase(rig, "deliver")  # pragma: allowlist secret


def test_killing_the_agent_child_still_posts_a_failed_marker(rig, tmp_path):
    rig.configure(AGENTS="grok", DEADMAN_LABEL="testing-nightly", DEADMAN_TITLE="Nightly testing runner")
    marker = tmp_path / "agent.pid"
    proc = rig.start(
        STUB_PR_URL="",
        STUB_GROK=(
            "git -c user.email=t@t -c user.name=t commit --allow-empty -qm fix\n"
            f"echo $$ > {marker}\n"
            "sleep 300\n"
        ),
    )
    try:
        for _ in range(100):
            if marker.exists() and marker.read_text().strip():
                break
            time.sleep(0.1)
        assert marker.exists() and marker.read_text().strip(), rig.log()
        os.kill(int(marker.read_text()), signal.SIGKILL)
        proc.wait(timeout=30)
    finally:
        if proc.poll() is None:
            proc.send_signal(signal.SIGKILL)
            proc.wait(timeout=10)
    assert proc.returncode not in (None, 0), rig.log()
    audit = _one_phase(rig, "audit")
    assert "exit=1" in audit and "state=failed" in audit
    remediate = _one_phase(rig, "remediate")
    assert "exit=1" in remediate and "state=failed" in remediate and "reason=session-incomplete" in remediate
    deliver = _one_phase(rig, "deliver")  # pragma: allowlist secret
    assert "state=skipped" in deliver and "reason=not-started" in deliver  # pragma: allowlist secret


def test_sigterm_during_audit_skips_the_phases_that_never_started(rig, tmp_path):
    rig.configure(
        AGENTS="grok",
        PHASES="audit:60 remediate:60 deliver:60",  # pragma: allowlist secret
        DEADMAN_LABEL="testing-nightly",
        DEADMAN_TITLE="Nightly testing runner",
    )
    marker = tmp_path / "agent.pid"
    proc = rig.start(STUB_GROK=f"echo $$ > {marker}; sleep 300", STUB_PR_URL="")
    try:
        for _ in range(100):
            if marker.exists() and marker.read_text().strip():
                break
            time.sleep(0.1)
        proc.send_signal(signal.SIGTERM)
        proc.wait(timeout=30)
    finally:
        if proc.poll() is None:
            proc.send_signal(signal.SIGKILL)
            proc.wait(timeout=10)
    assert proc.returncode == 143, rig.log()
    audit = _one_phase(rig, "audit")
    assert "exit=1" in audit and "state=failed" in audit
    assert "state=skipped" in _one_phase(rig, "remediate") and "reason=not-started" in _one_phase(rig, "remediate")
    assert "state=skipped" in _one_phase(rig, "deliver") and "reason=not-started" in _one_phase(rig, "deliver")  # pragma: allowlist secret
    assert rig.called() == ["grok"]


def test_a_missing_dead_man_label_is_logged_not_silent(rig):
    proc = rig.run()
    assert proc.returncode == 0, rig.log()
    assert "phase marker not posted: no DEADMAN_LABEL" in rig.log()
    assert "issue comment" not in _gh_argv(rig)


# --- single-session loops with a pre-run hook ---------------------------------


def test_a_single_session_loop_runs_its_pre_run_hook_and_gets_a_state_header(rig):
    rig.configure(PRE_RUN="hooks/pre.sh")
    rig.hook("pre.sh", 'echo "$LOOP $WORK $LOOP_STATE" > "$CALLS/pre.env"\nexit 0\n')
    proc = rig.run()

    assert proc.returncode == 0, proc.stderr + rig.log()
    assert (rig.calls / "pre.env").read_text().split() == ["doc", str(rig.work), str(rig.loop_state)]
    header = next((rig.state / "logs" / "doc").glob("*.prompt.md")).read_text().split("\n\n", 1)[0]
    assert f"State: {rig.loop_state}" in header and "create it from HEAD" in header
    assert rig.called() == ["grok"]


def test_a_single_session_loop_whose_hook_refuses_never_starts_an_agent(rig):
    rig.configure(PRE_RUN="hooks/pre.sh")
    rig.hook("pre.sh", 'echo "refused=the clone is not trusted"\nexit 2\n')
    proc = rig.run()

    assert proc.returncode == 2
    assert rig.called() == []
    assert rig.notification()["title"] == "radon doc: REFUSED"
    assert rig.notification()["message"] == "the clone is not trusted"


def test_a_missing_log_daemon_keeps_the_local_log_and_records_it(rig, tmp_path):
    secret = "ghp_" + "A" * 36
    proc = rig.run(
        RADON_RUNNER_LOGD_SOCKET=str(tmp_path / "missing.sock"),
        STUB_GROK=f'echo GH_TOKEN={secret}',
    )
    assert proc.returncode == 0, proc.stderr + rig.log()
    assert "grok" in rig.called()
    assert secret in rig.log()
    assert "runner-logd: streaming unavailable" in rig.log()
    assert rig.log().count("runner-logd: streaming unavailable") == 1


def test_a_live_log_socket_gets_each_line_with_secrets_removed(rig, tmp_path):
    secret = "ghp_" + "B" * 36
    # AF_UNIX paths are capped near 104 bytes on macOS; pytest tmp_path is too long.
    sock_root = Path(tempfile.mkdtemp(prefix="rr", dir="/tmp"))
    sock_path = sock_root / "s"
    got = tmp_path / "got"
    server = r"""
import socket, sys
path, dest = sys.argv[1:]
sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
sock.bind(path)
sock.settimeout(0.5)
with open(dest, "ab", buffering=0) as handle:
    while True:
        try:
            data, _addr = sock.recvfrom(8192)
        except socket.timeout:
            continue
        handle.write(data + b"\n")
"""
    proc_server = subprocess.Popen([sys.executable, "-c", server, str(sock_path), str(got)])
    try:
        for _ in range(50):
            if sock_path.exists():
                break
            time.sleep(0.02)
        assert sock_path.exists()
        proc = rig.run(
            RADON_RUNNER_LOGD_SOCKET=str(sock_path),
            STUB_GROK=f'echo GH_TOKEN={secret}',
        )
        assert proc.returncode == 0, proc.stderr + rig.log()
    finally:
        proc_server.kill()
        proc_server.wait(timeout=5)
        shutil.rmtree(sock_root, ignore_errors=True)
    body = got.read_text(encoding="utf-8", errors="replace")
    assert "starting grok" in body
    assert secret not in body
    assert "GH_TOKEN=[redacted]" in body
    assert "runner-logd: streaming unavailable" not in rig.log()
    assert secret in rig.log()
