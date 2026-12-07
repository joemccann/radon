"""External runner logs: scrub before store, flag gate, push key, stream fallback."""
from __future__ import annotations

import importlib.util
import os
import plistlib
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
LOGD = ROOT / "scripts" / "runner" / "runner_logd.py"
INSTALL = ROOT / "scripts" / "runner" / "install.sh"
DOC = ROOT / "docs" / "runner.md"
BASH = "bash"
SECRET = "ghp_" + "C" * 36


def _load():
    spec = importlib.util.spec_from_file_location("runner_logd", LOGD)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def logd():
    return _load()


def _flag(path: Path, mode: int) -> None:
    if path.exists():
        os.chmod(path, 0o644)
    path.write_text("on\n")
    os.chmod(path, mode)


def test_scrub_drops_assignments_shapes_and_env_values_and_keeps_prose(logd):
    env = {"UW_TOKEN": "uw-secret-value-0123456789", "PATH": "/usr/bin", "HOME": "/Users/example"}
    text = "\n".join((
        f"GH_TOKEN={SECRET}",
        "PUSHOVER_USER=operator-key",
        "password=hunter2",
        "bearer abcdefghijklmnop",
        "saw uw-secret-value-0123456789 in the trace",
        "token of appreciation",
        'primary_key = "id"',
        "PATH stays /usr/bin",
    ))
    cleaned = logd.scrub_line(text, env)
    assert SECRET not in cleaned
    assert "hunter2" not in cleaned
    assert "operator-key" not in cleaned
    assert "abcdefghijklmnop" not in cleaned
    assert "uw-secret-value-0123456789" not in cleaned
    assert "GH_TOKEN=[redacted]" in cleaned
    assert "token of appreciation" in cleaned
    assert 'primary_key = "id"' in cleaned
    assert "/usr/bin" in cleaned


def test_scrub_removes_a_private_key_block(logd):
    text = "-----BEGIN OPENSSH PRIVATE KEY-----\nAAAA\n-----END OPENSSH PRIVATE KEY-----\n"
    cleaned = logd.scrub_line(text, {})
    assert "AAAA" not in cleaned
    assert "redacted" in cleaned


def test_flag_requires_a_regular_unwritable_root_owned_file(logd, tmp_path):
    missing = tmp_path / "missing"
    assert logd.flag_enabled(missing, root_uid=os.getuid()) is False
    flag = tmp_path / "enable-runner-logd"
    _flag(flag, 0o644)
    assert logd.flag_enabled(flag, root_uid=os.getuid()) is True
    _flag(flag, 0o444)
    assert logd.flag_enabled(flag, root_uid=os.getuid()) is True
    for mode in (0o664, 0o646, 0o666, 0o777):
        _flag(flag, mode)
        assert logd.flag_enabled(flag, root_uid=os.getuid()) is False, oct(mode)
    _flag(flag, 0o644)
    assert logd.flag_enabled(flag, root_uid=0) is False
    link = tmp_path / "linked"
    link.symlink_to(flag)
    assert logd.flag_enabled(link, root_uid=os.getuid()) is False
    directory = tmp_path / "dir"
    directory.mkdir()
    assert logd.flag_enabled(directory, root_uid=os.getuid()) is False


def test_flag_status_cli_ignores_a_non_root_override_when_root(logd, tmp_path, monkeypatch):
    flag = tmp_path / "enable-runner-logd"
    _flag(flag, 0o644)
    monkeypatch.setenv("RADON_RUNNER_LOGD_EXPECT_UID", str(os.getuid()))
    if os.geteuid() == 0:
        assert logd.flag_enabled(flag) is False
    else:
        assert logd.flag_enabled(flag) is True
    out = subprocess.run(
        [sys.executable, "-I", str(LOGD), "flag-status", "--flag", str(flag)],
        capture_output=True, text=True, check=True,
        env={**os.environ, "RADON_RUNNER_LOGD_EXPECT_UID": str(os.getuid())},
    )
    assert out.stdout.strip() == ("disabled" if os.geteuid() == 0 else "enabled")


def test_ingest_stores_a_scrubbed_line_and_drops_a_bad_loop(logd, tmp_path):
    root = tmp_path / "runner-logs"
    (root / "repo").mkdir(parents=True)
    logd.ingest_payload(f"security\tGH_TOKEN={SECRET}\n".encode(), root)
    stored = list((root / "repo" / "logs").rglob("*.log"))
    assert len(stored) == 1
    assert SECRET not in stored[0].read_text()
    assert "[redacted]" in stored[0].read_text()
    assert stat.S_IMODE(stored[0].stat().st_mode) == 0o600
    before = list((root / "repo" / "logs").rglob("*"))
    logd.ingest_payload(b"../etc\tnope\n", root)
    logd.ingest_payload(b"Security\tnope\n", root)
    assert list((root / "repo" / "logs").rglob("*")) == before


def test_push_refuses_a_readable_key_a_bad_repo_and_a_foreign_remote(logd, tmp_path):
    root = _store(tmp_path)
    calls = []

    def run(cmd, env):
        calls.append((cmd, env))
        if "get-url" in cmd:
            return 0, "git@github.com:other/name.git\n"
        return 0, ""

    assert logd.push_repo(root, "joemccann/radon-runner-logs", run=run) == "skipped"
    assert not any("push" in cmd for cmd, _env in calls)

    calls.clear()
    os.chmod(root / "keys" / "id_ed25519", 0o640)
    assert logd.push_repo(root, "joemccann/radon-runner-logs", run=run) == "skipped"
    assert calls == []
    os.chmod(root / "keys" / "id_ed25519", 0o600)
    assert logd.push_repo(root, "../radon-runner-logs", run=run) == "skipped"
    assert calls == []


def test_push_uses_the_private_key_and_drops_parent_secrets(logd, tmp_path, monkeypatch):
    root = _store(tmp_path)
    monkeypatch.setenv("GH_TOKEN", SECRET)
    monkeypatch.setenv("PUSHOVER_TOKEN", "pushover-token-value")
    calls = []

    def run(cmd, env):
        calls.append((cmd, dict(env)))
        if "get-url" in cmd:
            return 1, ""
        if "diff" in cmd and "--quiet" in cmd:
            return 1, ""
        return 0, ""

    assert logd.push_repo(root, "joemccann/radon-runner-logs", run=run) == "pushed"
    env = calls[0][1]
    assert "GH_TOKEN" not in env and "PUSHOVER_TOKEN" not in env
    assert SECRET not in env["GIT_SSH_COMMAND"]
    assert "IdentitiesOnly=yes" in env["GIT_SSH_COMMAND"]
    assert "IdentityAgent=none" in env["GIT_SSH_COMMAND"]
    assert str(root / "keys" / "id_ed25519") in env["GIT_SSH_COMMAND"]
    added = [cmd for cmd, _env in calls if "remote" in cmd and "add" in cmd][0]
    assert "git@github.com:joemccann/radon-runner-logs.git" in added
    assert not any(re.search(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", " ".join(cmd)) for cmd, _env in calls)


def test_socket_is_group_writable_only_and_not_a_symlink(logd, tmp_path):
    # AF_UNIX paths are capped near 104 bytes on macOS; pytest tmp_path is too long.
    root = Path(tempfile.mkdtemp(prefix="rl", dir="/tmp"))
    path = root / "s"
    try:
        sock = logd.bind_ingest_socket(path)
        try:
            assert stat.S_ISSOCK(path.lstat().st_mode)
            assert stat.S_IMODE(path.stat().st_mode) & 0o007 == 0
            assert stat.S_IMODE(path.stat().st_mode) & 0o020
        finally:
            sock.close()
        path.unlink()
        outside = tmp_path / "elsewhere.sock"
        outside.touch()
        link = root / "s"
        link.symlink_to(outside)
        with pytest.raises(OSError):
            logd.bind_ingest_socket(link)
        assert outside.read_text() == ""
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_install_creates_nothing_without_a_root_owned_flag(tmp_path):
    prefix = tmp_path / "prefix"
    prefix.mkdir()
    root = tmp_path / "runner-logs"
    env = {
        **os.environ,
        "RADON_RUNNER_PREFIX": str(prefix),
        "RADON_RUNNER_LOGD_ROOT": str(root),
        "RADON_RUNNER_PYTHON": sys.executable,
        "RADON_RUNNER_LOGD_EXPECT_UID": str(os.getuid()),
    }
    out = subprocess.run([BASH, str(INSTALL), "--install-logd"], capture_output=True, text=True, env=env)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "runner-logd disabled"
    assert not root.exists()
    assert "ssh-keygen" not in out.stderr
    assert "dscl" not in out.stderr

    flag = prefix / "enable-runner-logd"
    flag.write_text("on\n")
    os.chmod(flag, 0o666)
    out = subprocess.run([BASH, str(INSTALL), "--install-logd"], capture_output=True, text=True, env=env)
    assert out.returncode == 0, out.stderr
    assert "runner-logd disabled" in out.stdout
    assert not root.exists()

    link = tmp_path / "flag-link"
    real = tmp_path / "real-flag"
    real.write_text("on\n")
    os.chmod(real, 0o644)
    link.symlink_to(real)
    env["RADON_RUNNER_LOGD_FLAG"] = str(link)
    out = subprocess.run([BASH, str(INSTALL), "--install-logd"], capture_output=True, text=True, env=env)
    assert "runner-logd disabled" in out.stdout
    assert not root.exists()


def test_install_reaches_sudo_only_after_an_enabled_flag_and_creates_nothing(tmp_path):
    prefix = tmp_path / "prefix"
    prefix.mkdir()
    flag = prefix / "enable-runner-logd"
    flag.write_text("on\n")
    os.chmod(flag, 0o644)
    root = tmp_path / "runner-logs"
    env = {
        **os.environ,
        "RADON_RUNNER_PREFIX": str(prefix),
        "RADON_RUNNER_LOGD_ROOT": str(root),
        "RADON_RUNNER_PYTHON": sys.executable,
        "RADON_RUNNER_LOGD_EXPECT_UID": str(os.getuid()),
    }
    out = subprocess.run([BASH, str(INSTALL), "--install-logd"], capture_output=True, text=True, env=env)
    if os.geteuid() == 0:
        pytest.skip("root can pass the sudo gate on this host")
    assert out.returncode != 0
    assert "run with sudo" in out.stderr
    assert "runner-logd disabled" not in out.stdout
    assert not root.exists()
    assert not (prefix / "runner-logd.conf").exists()


def test_logd_install_is_gated_before_any_account_key_or_daemon():
    src = INSTALL.read_text()
    body = src.split("install_log_daemon() {", 1)[1].split("\n}\n", 1)[0]
    assert body.index("flag-status") < body.index("ensure_logd_user")
    assert body.index("ensure_logd_user") < body.index("ssh-keygen")
    assert body.index("ssh-keygen") < body.index("launchctl bootstrap")
    assert src.count("ensure_logd_user") == 2
    assert "install_log_daemon" in src.split("main() {", 1)[1]
    runner = src.split("install_runner() {", 1)[1].split("\n}\n", 1)[0]
    assert "ensure_logd_user" not in runner
    assert "enable-runner-logd" not in runner
    assert "> \"$LOGD_FLAG\"" not in src
    assert ">> \"$LOGD_FLAG\"" not in src


def test_logd_key_paths_refuse_a_symlink_and_root_only_touches_a_fresh_key():
    # install.sh re-runs as root every refresh. The keys/ directory belongs
    # to the daemon account, so a chown/chmod by path name there must only
    # ever land on a key root just generated, never on a planted link.
    src = INSTALL.read_text()
    body = src.split("install_log_daemon() {", 1)[1].split("\n}\n", 1)[0]
    keygen = body.index("ssh-keygen")
    for leaf in ("keys/id_ed25519\"", "keys/id_ed25519.pub\""):
        refusal = body.index(f'[[ ! -L "$LOGD_ROOT/{leaf}')
        assert refusal < keygen
    block = body[body.index("if [[ ! -e \"$LOGD_ROOT/keys/id_ed25519\" ]]"):]
    block = block[: block.index("\n  fi\n")]
    assert "ssh-keygen" in block
    assert 'sudo -u "$LOGD_USER"' in block
    # The keygen runs as the daemon account and already leaves 600/644 files
    # it owns. Root never chowns or chmods a keys/ name afterwards: the
    # check-by-path above and a later root chown are two steps a link swap
    # fits between.
    for line in body.splitlines():
        if "keys/" in line and not line.lstrip().startswith("#"):
            assert "chown" not in line and "chmod" not in line, line


def test_fresh_key_is_generated_as_the_daemon_and_root_never_chowns_it(tmp_path):
    # A chown of the key through a variable shares no source line with
    # "keys/", so the grep above stays green. Run the key block. Root chown
    # and chmod fail here even after the path is expanded.
    body = INSTALL.read_text().split("install_log_daemon() {", 1)[1].split("\n}\n", 1)[0]
    start = body.index('[[ ! -L "$LOGD_ROOT/keys/id_ed25519" ]]')
    end = body.index("\n  write_logd_config\n", start)
    block = body[start:end]
    root = tmp_path / "runner-logs"
    (root / "keys").mkdir(parents=True)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    trace = tmp_path / "trace"
    sudo = bindir / "sudo"
    sudo.write_text(
        "#!/bin/bash\n"
        'echo "sudo $*" >> "$TRACE"\n'
        'if [[ "$1" == "-u" && "$3" == "/usr/bin/ssh-keygen" ]]; then\n'
        '  prev=""\n'
        '  key=""\n'
        '  for arg in "$@"; do\n'
        '    if [[ "$prev" == "-f" ]]; then key="$arg"; fi\n'
        '    prev="$arg"\n'
        '  done\n'
        '  [[ -n "$key" ]] || exit 98\n'
        '  : > "$key"\n'
        '  : > "$key.pub"\n'
        '  exit 0\n'
        "fi\n"
        'echo "unexpected sudo $*" >> "$TRACE"\n'
        "exit 97\n"
    )
    sudo.chmod(0o755)
    script = "set -u\nset -x\nrun_key_block() {\n" + block + "\n}\nrun_key_block\n"
    env = os.environ.copy()
    env["PATH"] = f"{bindir}{os.pathsep}{env.get('PATH', '')}"
    env["TRACE"] = str(trace)
    env["LOGD_ROOT"] = str(root)
    env["LOGD_USER"] = "daemonacct"
    env["LOGD_GROUP"] = "daemonacct"
    out = subprocess.run([BASH, "-c", script], capture_output=True, text=True, env=env, timeout=10)
    key = root / "keys" / "id_ed25519"
    assert key.is_file(), out.stderr
    assert "sudo -u daemonacct /usr/bin/ssh-keygen" in trace.read_text()
    for line in out.stderr.splitlines():
        if not line.startswith("+"):
            continue
        stripped = line.lstrip("+").strip()
        if stripped.startswith("sudo "):
            continue
        assert not re.search(r"(^|/)(chown|chmod)\b", stripped), line
    assert out.returncode == 0, out.stderr


def test_follow_drops_the_body_of_a_key_block_split_across_lines(logd):
    # follow() scrubs one readline fragment at a time. A key printed as
    # separate lines never shows BEGIN and END to the same scrub call, so
    # the block state must live across lines.
    scrubber = logd.LineScrubber({})
    marker = "-----{} OPENSSH PRIVATE KEY-----\n"
    out = [scrubber.feed(line) for line in (
        "before\n",
        marker.format("BEGIN"),
        "synthetic-body-line-one\n",
        "synthetic-body-line-two\n",
        marker.format("END"),
        "after\n",
    )]
    joined = "\n".join(line for line in out if line is not None)
    assert "synthetic-body" not in joined
    assert "before" in joined and "after" in joined
    assert "redacted" in joined
    assert scrubber.feed("GH_TOKEN=ghp_abcdefghijklmnopqrstuvwxyz0123456789\n") == "GH_TOKEN=[redacted]"


def test_follow_scrubs_a_line_only_once_it_is_complete(logd):
    # readline on a growing file returns the bytes written so far. A value
    # split across two reads must be assembled before it is scrubbed, or the
    # first fragment leaves as a bare prefix the rules never saw whole.
    scrubber = logd.LineScrubber({})
    assert scrubber.feed("GH_TOKEN=ghp_abcdefghijk") is None
    assert scrubber.feed("lmnopqrstuvwxyz0123456789\n") == "GH_TOKEN=[redacted]"
    assert scrubber.feed("plain") is None
    assert scrubber.flush() == "plain"
    assert scrubber.flush() is None
    assert scrubber.feed("x=1\n") == "x=1"


def test_named_assignment_redaction_is_linear_on_a_long_word(logd):
    # One datagram is at most 8 KiB. A word made of repeated credential
    # names with no separator must not stall the daemon or the follower.
    import time

    word = ("a_token" * 1200)[:8192]
    started = time.perf_counter()
    assert logd.scrub_line(word, {}) == word
    assert time.perf_counter() - started < 1.0
    assert logd.scrub_line("GH_TOKEN=ghp_abcdefghijklmnopqrstuvwxyz0123456789", {}) == "GH_TOKEN=[redacted]"
    assert logd.scrub_line("fooAPI_KEY: abcdefgh", {}) == "fooAPI_KEY: [redacted]"
    assert logd.scrub_line("token of appreciation", {}) == "token of appreciation"


def test_follow_scrubs_a_block_scalar_body_across_lines(logd):
    # The canonical scrubber consumes a YAML block body only when it sees
    # the header. The follower gives it the recent lines as context.
    scrubber = logd.LineScrubber({})
    out = [scrubber.feed(line) for line in ("password: |\n", "  opaquevalue123\n", "  opaquevalue456\n", "next: ok\n")]
    joined = "\n".join(line for line in out if line is not None)
    assert "opaquevalue" not in joined
    assert "next: ok" in joined


def test_root_never_chowns_or_chmods_the_daemon_log_by_path():
    # daemon.log lives in the daemon account's directory: a check then a
    # root chown by path name can be raced with a link. The file is created
    # and tightened as the daemon account, which gains nothing from a swap.
    src = INSTALL.read_text()
    body = src.split("install_log_daemon() {", 1)[1].split("\n}\n", 1)[0]
    for line in body.splitlines():
        if "daemon.log" in line and ("chown" in line or "chmod" in line):
            assert 'sudo -u "$LOGD_USER"' in line, line
            assert "chown" not in line


def test_standalone_logd_install_validates_the_source_before_running_it():
    # --install-logd returns before main() reaches check_source, and the
    # flag probe runs $SRC/runner_logd.py with the caller's privileges.
    src = INSTALL.read_text()
    body = src.split("install_log_daemon() {", 1)[1].split("\n}\n", 1)[0]
    assert body.index("check_source") < body.index("flag-status")
    assert body.count("check_source") == 1


def test_follow_context_outlives_a_long_block_body(logd):
    scrubber = logd.LineScrubber({})
    lines = ["password: |\n"] + ["\n"] * 40 + ["  opaquevalue123\n", "next: ok\n"]
    out = [scrubber.feed(line) for line in lines]
    joined = "\n".join(line for line in out if line is not None)
    assert "opaquevalue" not in joined
    assert "next: ok" in joined
    assert logd.LineScrubber.CONTEXT_LINES >= 64


def test_follow_keeps_the_header_while_a_value_is_still_being_absorbed(logd):
    # The header of a block scalar must not age out of the context while
    # its body is still open: the body lines after the window would scrub
    # as plain text. The header is pinned until a line leaves the value.
    scrubber = logd.LineScrubber({})
    padding = logd.LineScrubber.CONTEXT_LINES + 8
    lines = ["password: |\n"] + ["\n"] * padding + ["  opaquevalue123\n", "next: ok\n"]
    out = [scrubber.feed(line) for line in lines]
    joined = "\n".join(line for line in out if line is not None)
    assert "opaquevalue" not in joined
    assert "next: ok" in joined
    assert len(scrubber.recent) <= logd.LineScrubber.CONTEXT_LINES


def test_follow_pinned_context_is_bounded_in_bytes(logd):
    # Pinning must not turn an endless body into unbounded memory: the
    # oldest body lines are dropped, the header stays, the value never
    # leaks.
    scrubber = logd.LineScrubber({})
    filler = "  " + "x" * 4000 + "\n"
    lines = ["password: |\n"] + [filler] * 200 + ["  opaquevalue123\n", "next: ok\n"]
    out = []
    for line in lines:
        out.append(scrubber.feed(line))
        assert sum(len(entry) for entry in scrubber.recent) <= logd.LineScrubber.CONTEXT_BYTES + len(filler)
    joined = "\n".join(line for line in out if line is not None)
    assert "opaquevalue" not in joined
    assert "xxxx" not in joined
    assert "next: ok" in joined
def _shell_function(name: str) -> str:
    src = INSTALL.read_text()
    start = src.index(f"{name}() {{")
    end = src.index("\n}\n", start)
    return src[start:end + 2]


def _inline_symlink_refusals() -> list[str]:
    # Match the check, not the exit status. A line that still says
    # `[[ ! -L` and returns 0 must fail here, not drop out of the list.
    lines = [
        line.strip()
        for line in INSTALL.read_text().splitlines()
        if '[[ ! -L "$LOGD_ROOT/' in line
    ]
    assert len(lines) == 3, lines
    return lines


def test_a_planted_symlink_is_refused_with_exit_77(tmp_path):
    # The source greps accept a refusal that notices the link and returns
    # success. Run the function and each inline check against a real link.
    planted = tmp_path / "planted"
    planted.symlink_to(tmp_path)
    real = tmp_path / "real"
    real.mkdir()
    missing = tmp_path / "missing"
    fn = _shell_function("refuse_link")
    refused = subprocess.run(
        [BASH, "-c", fn + "\nrefuse_link \"$1\" \"$2\" \"$3\"\n", "refuse", str(real), str(missing), str(planted)],
        capture_output=True, text=True, timeout=10,
    )
    assert refused.returncode == 77, refused.stderr
    assert "symlink" in refused.stderr
    clear = subprocess.run(
        [BASH, "-c", fn + "\nrefuse_link \"$1\" \"$2\"\n", "refuse", str(real), str(missing)],
        capture_output=True, text=True, timeout=10,
    )
    assert clear.returncode == 0, clear.stderr

    for line in _inline_symlink_refusals():
        rel = re.search(r'\$LOGD_ROOT/([^"]+)', line).group(1)
        root = tmp_path / rel.replace("/", "-")
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.symlink_to(tmp_path)
        script = "check() {\n  " + line + "\n}\ncheck\n"
        hit = subprocess.run(
            [BASH, "-c", script],
            capture_output=True, text=True, timeout=10,
            env={"LOGD_ROOT": str(root)},
        )
        assert hit.returncode == 77, (line, hit.returncode, hit.stderr)
        target.unlink()
        target.write_text("regular\n")
        miss = subprocess.run(
            [BASH, "-c", script],
            capture_output=True, text=True, timeout=10,
            env={"LOGD_ROOT": str(root)},
        )
        assert miss.returncode == 0, (line, miss.returncode, miss.stderr)


def test_service_owned_children_refuse_a_symlink_before_root_installs_them():
    # install -d by root follows a link planted by the service account that
    # owns the parent (keys/ repo/ under the log daemon, secrets/ log/ tmp/
    # run/ under the publisher). Each child is refused as a link first.
    src = INSTALL.read_text()
    assert "refuse_link() {" in src
    helper = src.split("refuse_link() {", 1)[1].split("\n}\n", 1)[0]
    assert "-L" in helper
    logd_body = src.split("install_log_daemon() {", 1)[1].split("\n}\n", 1)[0]
    pub_body = src.split("install_publisher() {", 1)[1].split("\n}\n", 1)[0]
    for body, owner, children in (
        (logd_body, "$LOGD_USER", ('"$LOGD_ROOT/keys"', '"$LOGD_ROOT/repo"')),
        (pub_body, "$PUB_USER", ('"$PUB_ROOT/secrets"', '"$PUB_ROOT/log"', '"$PUB_ROOT/tmp"', '"$PUB_ROOT/run"')),
    ):
        guard = body.index("refuse_link ")
        first_install = body.index(f'install -d -o "{owner}"')
        assert guard < first_install
        guard_line = body[guard:].split("\n", 1)[0]
        for child in children:
            assert child in guard_line
        assert "|| return 77" in guard_line


def test_logd_plist_runs_as_its_own_account_without_secrets():
    out = subprocess.run([BASH, str(INSTALL), "--print-logd-plist"], capture_output=True, check=True)
    plist = plistlib.loads(out.stdout)
    assert plist["Label"] == "com.radon.runner-logd"
    assert plist["UserName"] == "_radonlog"
    assert plist["ProgramArguments"][-4:] == [
        "--root", "/Library/Radon/runner-logs",
        "--config", "/usr/local/radon-runner/runner-logd.conf",
    ]
    assert any(arg.endswith("runner_logd.py") for arg in plist["ProgramArguments"])
    assert "serve" in plist["ProgramArguments"]
    assert plist["RunAtLoad"] is True and plist["KeepAlive"] is True
    assert "EnvironmentVariables" not in plist
    assert b"GH_TOKEN" not in out.stdout and b"BEGIN " not in out.stdout


def test_public_logd_text_has_no_address_or_key_material():
    src = INSTALL.read_text()
    section = DOC.read_text().split("## External run logs", 1)[1].split("\n## ", 1)[0]
    follow = (ROOT / "scripts" / "runner" / "run_loop.sh").read_text().split("start_log_follow() {", 1)[1].split("\n}\n", 1)[0]
    blob = "\n".join((
        LOGD.read_text(),
        section,
        src.split("install_log_daemon() {", 1)[1].split("\n}\n", 1)[0],
        follow,
    ))
    assert not re.search(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", blob)
    assert "BEGIN OPENSSH PRIVATE KEY" not in blob
    assert "BEGIN PRIVATE KEY" not in blob
    for line in section.splitlines():
        assert not ("sudo" in line and "/tmp/" in line)


def _store(tmp_path: Path) -> Path:
    root = tmp_path / "runner-logs"
    keys = root / "keys"
    logs = root / "repo" / "logs" / "security"
    logs.mkdir(parents=True)
    keys.mkdir()
    key = keys / "id_ed25519"
    key.write_text("synthetic-private-key\n")
    os.chmod(key, 0o600)
    known = keys / "known_hosts"
    known.write_text("forge-pin\n")
    os.chmod(known, 0o600)
    (logs / "2026-01-01.log").write_text("plain line\n")
    return root


def test_ingest_keeps_an_embedded_line_break_from_forging_a_second_line(logd, tmp_path):
    # The store is append-only evidence of what the agent printed. A payload
    # carrying its own line breaks must land as ONE line, not as extra
    # timestamped entries nobody emitted.
    root = tmp_path / "runner-logs"
    (root / "repo").mkdir(parents=True)
    logd.ingest_payload(b"security\tfirst\n2026-01-01T00:00:00Z forged\r\nmore\n", root)
    stored = list((root / "repo" / "logs").rglob("*.log"))
    assert len(stored) == 1
    lines = stored[0].read_text().splitlines()
    assert len(lines) == 1
    assert "first" in lines[0] and "forged" in lines[0] and "more" in lines[0]


@pytest.mark.parametrize("quote", ['"', "'", "`"])
def test_follow_hides_a_quoted_value_continued_on_unindented_lines(logd, quote):
    # The whole-text scrubber hides a quoted value that closes on a later
    # line. The follower sees the lines one at a time: the opener is
    # redacted through its line end, and while the quote stays open the
    # interior lines are held back instead of streamed as plain text.
    scrubber = logd.LineScrubber({})
    lines = ["x=1\n", f"API_TOKEN={quote}opaquevalue111\n", "opaquevalue222\n", "opaquevalue333\n", "opaquevalue444\n", f"opaquevalue555{quote}\n", "next harmless\n"]
    out = [scrubber.feed(line) for line in lines]
    joined = "\n".join(line for line in out if line is not None)
    assert "opaquevalue" not in joined
    assert "x=1" in joined
    assert "next harmless" in joined


def test_follow_releases_lines_after_an_unclosed_quote_within_the_bound(logd):
    # A quote that never closes must not swallow the log for good: after
    # the context window the follower stops holding lines.
    scrubber = logd.LineScrubber({})
    lines = ['API_TOKEN="opaquevalue111\n'] + [f"filler {i}\n" for i in range(logd.LineScrubber.CONTEXT_LINES + 8)] + ["next harmless\n"]
    out = [scrubber.feed(line) for line in lines]
    joined = "\n".join(line for line in out if line is not None)
    assert "opaquevalue" not in joined
    assert "next harmless" in joined


def test_follow_quote_inside_a_redacted_closed_value_does_not_hold_lines(logd):
    # A value closed on its own line opens nothing: the next line streams.
    scrubber = logd.LineScrubber({})
    out = [scrubber.feed(line) for line in ('API_TOKEN="opaquevalue111"\n', "next harmless\n", "also fine\n")]
    assert "opaquevalue" not in (out[0] or "")
    assert out[1] == "next harmless"
    assert out[2] == "also fine"


def test_follow_tracks_the_last_open_assignment_quote_on_a_line(logd):
    # A line can carry several quoted assignments. The quote that matters
    # is the one still open at the line end, not the first one seen: a
    # closed harmless field ahead of the opener must not unhold the value.
    scrubber = logd.LineScrubber({})
    lines = ['level="info" API_TOKEN=\'opaquevalue111\n', "opaquevalue222\n", "opaquevalue333'\n", "next harmless\n"]
    out = [scrubber.feed(line) for line in lines]
    joined = "\n".join(line for line in out if line is not None)
    assert "opaquevalue" not in joined
    assert "next harmless" in joined


def test_follow_keeps_holding_a_long_quoted_value_past_the_line_bound(logd):
    # The context window bounds how long prose is held for a stray quote.
    # A value whose bare tokens run past that bound is still a value: its
    # tail and its closing line stay held until the quote closes.
    scrubber = logd.LineScrubber({})
    padding = logd.LineScrubber.CONTEXT_LINES + 8
    lines = ["GITHUB_TOKEN='opaquevalue111\n"] + [f"opaquevalue{i}\n" for i in range(padding)] + ["opaquevalue999'\n", "next harmless\n"]
    out = [scrubber.feed(line) for line in lines]
    joined = "\n".join(line for line in out if line is not None)
    assert "opaquevalue" not in joined
    assert "next harmless" in joined


def test_follow_releases_a_token_stream_after_an_unclosed_quote_at_the_byte_bound(logd):
    # Bare tokens past the line bound are held as a value tail, but never
    # for good: the byte bound releases the stream.
    scrubber = logd.LineScrubber({})
    token = "x" * 1024
    count = logd.LineScrubber.CONTEXT_BYTES // len(token) + 8
    lines = ["API_TOKEN='opaquevalue111\n"] + [f"{token}\n" for _ in range(count)] + ["next harmless\n"]
    out = [scrubber.feed(line) for line in lines]
    joined = "\n".join(line for line in out if line is not None)
    assert "opaquevalue" not in joined
    assert "next harmless" in joined


@pytest.mark.parametrize("prefix", ["$", "b", "rb", "f"])
@pytest.mark.parametrize("quote", ['"', "'"])
def test_follow_hides_a_prefixed_quoted_value_continued_on_later_lines(logd, prefix, quote):
    # The canonical tokenizer accepts a string prefix (`b"`, `$'`) ahead of
    # the opening quote; the follower must track the same openers.
    scrubber = logd.LineScrubber({})
    lines = [f"API_TOKEN={prefix}{quote}opaquevalue111\n", "opaquevalue222\n", "opaquevalue333\n", f"opaquevalue444{quote}\n", "next harmless\n"]
    out = [scrubber.feed(line) for line in lines]
    joined = "\n".join(line for line in out if line is not None)
    assert "opaquevalue" not in joined
    assert "next harmless" in joined


@pytest.mark.parametrize("opener", ['PASSWORD=pre"opaquevalue111', "PASSWORD='abc'\"opaquevalue111", "PASSWORD=abc'opaquevalue111"])
def test_follow_hides_a_value_whose_quote_opens_inside_the_word(logd, opener):
    # A shell word may start unquoted and only then open a quote, or chain
    # a closed literal into an open one; the tokenizer reads the quoted part
    # to its real close, so the follower must hold those lines too.
    quote = opener[-15]
    scrubber = logd.LineScrubber({})
    lines = [opener + "\n", "opaquevalue222\n", "opaquevalue333\n", f"opaquevalue444{quote}\n", "next harmless\n"]
    out = [scrubber.feed(line) for line in lines]
    joined = "\n".join(line for line in out if line is not None)
    assert "opaquevalue" not in joined
    assert "next harmless" in joined


def test_follow_apostrophe_in_prose_after_a_redacted_line_holds_nothing(logd):
    # Prose after a colon is not a shell word: an apostrophe there must not
    # hold the lines that follow a redacted line.
    scrubber = logd.LineScrubber({})
    out = [scrubber.feed(line) for line in ("API_TOKEN=opaquevalue111 note: don't forget\n", "next harmless\n", "also fine\n")]
    assert "opaquevalue" not in (out[0] or "")
    assert out[1] == "next harmless"
    assert out[2] == "also fine"


@pytest.mark.parametrize("header", ['note: password: prefix"opaquevalue111', 'Password: abc\'opaquevalue111', '"api_key": pre`opaquevalue111'])
def test_follow_hides_a_colon_separated_value_whose_quote_opens_inside_the_word(logd, header):
    # A credential header may use a colon, and its value may start unquoted
    # before opening a quote. The tokenizer reads that quoted part to its
    # real close across lines, so the follower holds the same lines; the
    # key's name, not the separator, decides that the word is a value.
    quote = header[-15]
    scrubber = logd.LineScrubber({})
    lines = [header + "\n", "opaquevalue222\n", "opaquevalue333\n", f"opaquevalue444{quote}\n", "next harmless\n"]
    out = [scrubber.feed(line) for line in lines]
    joined = "\n".join(line for line in out if line is not None)
    assert "opaquevalue" not in joined
    assert "next harmless" in joined


def test_follow_apostrophe_after_a_prose_colon_on_a_redacted_line_holds_nothing(logd):
    # The same colon shape under a name that is not a credential is prose:
    # a redacted credential earlier on the line does not make `error: can't`
    # a value.
    scrubber = logd.LineScrubber({})
    out = [scrubber.feed(line) for line in ("password: opaquevalue111 error: can't open\n", "next harmless\n", "also fine\n")]
    assert "opaquevalue" not in (out[0] or "")
    assert out[1] == "next harmless"
    assert out[2] == "also fine"


@pytest.mark.parametrize("quote", ['"', "'"])
def test_follow_doubled_quote_inside_a_held_value_is_not_its_close(logd, quote):
    # The tokenizer reads a doubled quote as an escaped quote (SQL, TOML
    # literal), so the value is still open after it; the follower must not
    # release the continuation there and stream it as plain text.
    scrubber = logd.LineScrubber({})
    lines = [f"API_TOKEN={quote}opaquevalue111\n", f"opaque{quote}{quote}value222\n", f"{quote}{quote}opaquevalue333\n", f"opaquevalue444{quote}\n", "next harmless\n"]
    out = [scrubber.feed(line) for line in lines]
    joined = "\n".join(line for line in out if line is not None)
    assert "opaque" not in joined
    assert "next harmless" in joined


@pytest.mark.parametrize("quote", ['"', "'"])
def test_follow_empty_literal_after_a_redacted_name_holds_nothing(logd, quote):
    # An empty literal is a closed value, not a doubled escape.
    scrubber = logd.LineScrubber({})
    out = [scrubber.feed(line) for line in (f"API_TOKEN=opaquevalue111 note={quote}{quote}\n", "next harmless\n", "also fine\n")]
    assert "opaquevalue" not in (out[0] or "")
    assert out[1] == "next harmless"
    assert out[2] == "also fine"


@pytest.mark.parametrize("header, opener", [("const token =", "`"), ("password:", '  "'), ("API_TOKEN=", "'")])
def test_follow_holds_a_quoted_value_that_opens_on_the_line_after_its_header(logd, header, opener):
    # The tokenizer lets the value start on the line after its separator
    # (a JavaScript initializer broken before the literal, a YAML value on
    # its own line). The opening line carries no separator of its own, so
    # the quote it opens must be tracked from the header's separator.
    quote = opener[-1]
    scrubber = logd.LineScrubber({})
    lines = [header + "\n", f"{opener}opaquevalue111\n", "opaquevalue222\n", "opaquevalue333\n", f"opaquevalue444{quote}\n", "next harmless\n"]
    out = [scrubber.feed(line) for line in lines]
    joined = "\n".join(line for line in out if line is not None)
    assert "opaquevalue" not in joined
    assert "next harmless" in joined


def test_follow_prose_after_a_bare_separator_line_holds_nothing(logd):
    # A line ending in a separator followed by prose with an apostrophe is
    # not a value: nothing is held.
    scrubber = logd.LineScrubber({})
    out = [scrubber.feed(line) for line in ("API_TOKEN=opaquevalue111 then:\n", "we can't continue\n", "next harmless\n")]
    assert "opaquevalue" not in (out[0] or "")
    assert out[1] == "we can't continue"
    assert out[2] == "next harmless"


def test_follow_key_block_ends_only_at_its_own_end_marker(logd):
    # An armored block may carry a comment naming another END marker; only
    # the END of the label that opened the block releases suppression.
    scrubber = logd.LineScrubber({})
    marker = "-----{} PGP PRIVATE KEY BLOCK-----\n"
    lines = [marker.format("BEGIN"), "Comment: -----END CERTIFICATE-----\n", "\n", "opaquebody111\n", "opaquebody222\n", marker.format("END"), "next harmless\n"]
    out = [scrubber.feed(line) for line in lines]
    joined = "\n".join(line for line in out if line is not None)
    assert "opaquebody" not in joined
    assert "CERTIFICATE" not in joined
    assert "next harmless" in joined


def test_follow_drops_key_material_after_an_inline_begin_marker(logd):
    # Serialized output may carry the BEGIN marker and the start of the key
    # body on one line. Only the text before the marker may stream; the
    # marker and everything after it is the block.
    scrubber = logd.LineScrubber({})
    marker = "-----{} RSA PRIVATE KEY-----"
    lines = ["key=" + marker.format("BEGIN") + "MIIEopaquebody111\n", "opaquebody222\n", marker.format("END") + "\n", "next harmless\n"]
    out = [scrubber.feed(line) for line in lines]
    joined = "\n".join(line for line in out if line is not None)
    assert "opaquebody" not in joined
    assert "MIIE" not in joined
    assert out[0] == "key=[redacted key block]"
    assert "next harmless" in joined


def test_follow_line_that_closes_one_value_and_opens_another_holds_the_second(logd):
    # The closing line of a held value is absorbed by the context; when
    # that same line opens another quoted value, its quote must still be
    # tracked so the second value's continuation is held too.
    scrubber = logd.LineScrubber({})
    lines = ["API_TOKEN='opaquevalue111\n", "opaquevalue222\n", "opaquevalue333' GH_TOKEN='opaquevalue444\n", "opaquevalue555\n", "opaquevalue666'\n", "next harmless\n"]
    out = [scrubber.feed(line) for line in lines]
    joined = "\n".join(line for line in out if line is not None)
    assert "opaquevalue" not in joined
    assert "next harmless" in joined


@pytest.mark.parametrize("header, opener", [('token = "opaquevalue000" +', '    "'), ('token = "" + ', "`"), ("token = ''", "    + '")])
def test_follow_holds_a_concatenated_literal_that_continues_the_value(logd, header, opener):
    # The tokenizer joins literals concatenated with `+`, on one line or
    # across a line break; the follower must track the open quote of the
    # literal the concatenation introduces.
    quote = opener[-1]
    scrubber = logd.LineScrubber({})
    inline = header.endswith(" ")
    lines = ([header + opener + "opaquevalue111\n"] if inline else [header + "\n", f"{opener}opaquevalue111\n"]) + ["opaquevalue222\n", "opaquevalue333\n", f"opaquevalue444{quote}\n", "next harmless\n"]
    out = [scrubber.feed(line) for line in lines]
    joined = "\n".join(line for line in out if line is not None)
    assert "opaquevalue" not in joined
    assert "next harmless" in joined


def test_follow_begin_marker_inside_a_held_value_does_not_release_its_prefix(logd):
    # A key block may start on a line inside a held quoted value; the text
    # before the marker is still the value and stays held.
    scrubber = logd.LineScrubber({})
    marker = "-----{} CERTIFICATE-----\n"
    lines = ["API_TOKEN='opaquevalue111\n", "opaquevalue222 " + marker.format("BEGIN"), "opaquevalue333\n", marker.format("END"), "opaquevalue444'\n", "next harmless\n"]
    out = [scrubber.feed(line) for line in lines]
    joined = "\n".join(line for line in out if line is not None)
    assert "opaquevalue" not in joined
    assert "next harmless" in joined


@pytest.mark.parametrize("header", ["password: |\n", "password:\n"])
def test_follow_begin_marker_inside_an_absorbed_value_does_not_release_its_prefix(logd, header):
    # A key block may also start on an indented continuation line of a
    # block-scalar or next-line value the context is absorbing. The text
    # before the marker is still the value and stays dropped, as it does
    # inside a held quoted value.
    scrubber = logd.LineScrubber({})
    marker = "-----{} CERTIFICATE-----\n"
    lines = [header, "  opaquevalue111\n", "  opaquevalue222 " + marker.format("BEGIN"), "  opaquevalue333\n", marker.format("END"), "next harmless\n"]
    out = [scrubber.feed(line) for line in lines]
    joined = "\n".join(line for line in out if line is not None)
    assert "opaquevalue" not in joined
    assert "next harmless" in joined


def test_follow_prose_before_an_inline_begin_marker_still_streams(logd):
    # Outside a value, the text before an inline marker is log text and
    # streams; only the block itself is redacted.
    scrubber = logd.LineScrubber({})
    marker = "-----{} CERTIFICATE-----\n"
    lines = ["step one ok\n", "loading cert " + marker.format("BEGIN"), "opaquebody111\n", marker.format("END"), "next harmless\n"]
    out = [scrubber.feed(line) for line in lines]
    joined = "\n".join(line for line in out if line is not None)
    assert "loading cert" in joined
    assert "opaquebody" not in joined
    assert "next harmless" in joined


@pytest.mark.parametrize(
    "gap",
    [
        ('password = "head"\n', "+ /* note */ `opaquevalue111\n"),
        ('password = "head"\n', '+ /* note */ "opaquevalue111\n'),
        ('password = "head"\n', '+ /* one */ /* two */ "opaquevalue111\n'),
        ('password = "head" +\n', "/* note */ `opaquevalue111\n"),
        ('password = "head"\n+ // note\n', "`opaquevalue111\n"),
    ],
)
def test_follow_holds_a_literal_opened_after_a_comment_in_a_continuation_gap(logd, gap):
    # The canonical rules join a literal that continues the value on the
    # next line through a `+`, with block or line comments in the gap. The
    # follower must track that quote too, or the body on the lines after
    # it streams.
    scrubber = logd.LineScrubber({})
    header, opener = gap
    lines = header.splitlines(keepends=True) + [opener, "opaquevalue222\n", "tail`\n" if "`" in opener else 'tail"\n', "next harmless\n"]
    out = [scrubber.feed(line) for line in lines]
    joined = "\n".join(line for line in out if line is not None)
    assert "opaquevalue" not in joined
    assert "next harmless" in joined


def test_follow_comment_in_a_continuation_gap_does_not_hold_prose(logd):
    # A `+` line whose literal closes, or that has no literal, is log text.
    scrubber = logd.LineScrubber({})
    lines = ["count = 1\n", '+ /* note */ "done" fine\n', "plain token here\n", "total = 2\n", "+ /* note */ 3\n", "next harmless\n"]
    out = [scrubber.feed(line) for line in lines]
    assert [line for line in out if line is not None] == [line.rstrip("\n") for line in lines]


def test_follow_reads_a_line_without_its_nul_bytes_like_the_scrub_does(logd):
    # scrub_line drops NUL bytes before matching. The follower's own block
    # and quote detection must see the same text, or a marker split by a
    # NUL is redacted on its line while its body streams.
    scrubber = logd.LineScrubber({})
    marker = "-----{} RSA PRIVATE KEY-----\n"
    lines = [marker.format("BEG\x00IN"), "opaquebody111\n", "opaquebody222\n", marker.format("END"), "next harmless\n"]
    out = [scrubber.feed(line) for line in lines]
    joined = "\n".join(line for line in out if line is not None)
    assert "opaquebody" not in joined
    assert "next harmless" in joined


def test_follow_tracks_a_value_opened_after_a_key_block_end_marker(logd):
    # Text after the END marker on its line is ordinary log text again: a
    # quoted value opened there is held like any other.
    scrubber = logd.LineScrubber({})
    marker = "-----{} RSA PRIVATE KEY-----"
    lines = [marker.format("BEGIN") + "\n", "opaquebody111\n", marker.format("END") + " API_TOKEN='opaquevalue111\n", "opaquevalue222\n", "opaquevalue333'\n", "next harmless\n"]
    out = [scrubber.feed(line) for line in lines]
    joined = "\n".join(line for line in out if line is not None)
    assert "opaquebody" not in joined
    assert "opaquevalue" not in joined
    assert "next harmless" in joined


@pytest.mark.parametrize(
    "header",
    [
        'token = "" /* note */ + "',
        'token = "" + /* note */ "',
        'token = "" /* note */ "',
        "password: '' /* note */ + '",
        'token = "" /* say "hi" */ + "',
        "token = '' /* a */ + /* b */ `",
        'API_TOKEN="" /* note */ + r"',
    ],
)
def test_follow_holds_a_quote_opened_after_a_block_comment_in_the_gap(logd, header):
    # The canonical tokenizer joins a literal after a block comment in the
    # concatenation gap. The follower must track that quote, or the body on
    # the next lines streams while the comment-free concat cases stay green.
    quote = header[-1]
    scrubber = logd.LineScrubber({})
    lines = [header + "\n", "opaquevalue111\n", "opaquevalue222\n", f"opaquevalue333{quote}\n", "next harmless\n"]
    out = [scrubber.feed(line) for line in lines]
    joined = "\n".join(line for line in out if line is not None)
    assert "opaquevalue" not in joined
    assert "next harmless" in joined


def test_follow_closed_quote_after_a_block_comment_does_not_hold_prose(logd):
    # A quote that closes on the header, comment or not, is not an open
    # value. The next line is prose and must stream, apostrophe included.
    scrubber = logd.LineScrubber({})
    out = [scrubber.feed(line) for line in (
        'token = "" /* note */ + "opaquevalue111"\n',
        "we can't continue\n",
        "next harmless\n",
    )]
    assert "opaquevalue" not in (out[0] or "")
    assert out[1] == "we can't continue"
    assert out[2] == "next harmless"


def test_follow_releases_the_log_after_an_unclosed_key_block_at_the_byte_bound(logd):
    # A BEGIN without its own END must not swallow the run log for good.
    # The body that fits in the window stays dropped; the next line after
    # the byte bound is ordinary log text again. R-751 / REL-340.
    scrubber = logd.LineScrubber({})
    token = "M" * 1024
    unit = len(token) + 1
    count = (logd.LineScrubber.CONTEXT_BYTES + unit - 1) // unit
    lines = ["-----BEGIN RSA PRIVATE KEY-----\n"] + [f"{token}\n" for _ in range(count)] + ["next harmless\n"]
    out = [scrubber.feed(line) for line in lines]
    joined = "\n".join(line for line in out if line is not None)
    assert out[0] == "[redacted key block]"
    assert token not in joined
    assert "BEGIN" not in joined
    assert "next harmless" in joined
