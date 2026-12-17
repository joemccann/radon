"""`wipe-vps.sh` must actually clear the surfaces `setup-vps.sh` creates.

The script advertises a destructive reset ("Removes: all radon services,
repos, packages, user data") and closes by declaring the machine ready for a
fresh setup. Anything it silently keeps is a credential or privilege surface
left behind on a host the operator believes is clean -- typically one about to
be handed back to the provider, re-imaged, or re-bootstrapped from a different
account.

These assertions are deliberately path-level and read the two scripts as text:
the wipe path cannot be exercised anywhere but a disposable host.
"""

from __future__ import annotations

import fnmatch
import os
import pathlib
import re
import subprocess

CLOUD_ROOT = pathlib.Path(__file__).resolve().parents[1]
WIPE = CLOUD_ROOT / "scripts" / "wipe-vps.sh"
SETUP = CLOUD_ROOT / "scripts" / "setup-vps.sh"
BOOTSTRAP = CLOUD_ROOT / "scripts" / "bootstrap-control-plane.sh"


def _body(path: pathlib.Path) -> str:
    """The script's executable lines, without comments or banner echoes."""
    lines = []
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if re.match(r"^echo\b", stripped):
            continue
        lines.append(stripped)
    return "\n".join(lines)


def _token_covers(token: str, target: str) -> bool:
    """`token` (a literal path or shell glob) is `target` or a parent of it."""
    token = token.rstrip("/")
    if fnmatch.fnmatchcase(target, token):
        return True
    parent = target
    while "/" in parent.lstrip("/"):
        parent = parent.rsplit("/", 1)[0]
        if fnmatch.fnmatchcase(parent, token):
            return True
    return False


def _removal_lines(body: str, target: str) -> list[str]:
    """The `rm` / `shred` / `find ... -delete|shred` lines that reach `target`, in order."""
    hits = []
    for line in body.splitlines():
        if not re.match(r"^(rm|shred|find)\b", line):
            continue
        if line.startswith("find") and not re.search(r"-delete|shred", line):
            continue
        for token in line.split():
            token = token.strip("\"'")
            if token.startswith("/") and _token_covers(token, target):
                hits.append(line)
                break
    return hits


def _removes(body: str, target: str) -> bool:
    """True when the script removes `target` (or a directory containing it)."""
    return bool(_removal_lines(body, target))


def test_wipe_removes_the_secret_directories_setup_creates():
    """/etc/radon holds every production credential the units load."""
    body = _body(WIPE)
    missing = [
        target
        # Not /etc/credstore.encrypted itself: that store is systemd-wide and
        # may hold credentials this deployment did not put there.
        for target in (
            "/etc/radon",
            "/var/lib/radon",
            "/etc/credstore.encrypted/radon-secret-store-key",
        )
        if not _removes(body, target)
    ]
    assert not missing, (
        "wipe-vps.sh advertises a destructive reset but leaves these credential "
        f"and state surfaces on disk: {missing}"
    )


def test_wipe_removes_every_privilege_grant_setup_installs():
    """A leftover sudoers or polkit grant survives the account it was for."""
    body = _body(WIPE)
    grants = [
        f"/etc/sudoers.d/{path.name}"
        for path in sorted((CLOUD_ROOT / "config" / "sudoers.d").glob("radon-*"))
    ]
    grants += [
        f"/etc/polkit-1/rules.d/{path.name}"
        for path in sorted((CLOUD_ROOT / "config" / "polkit").glob("*.rules"))
    ]
    missing = [target for target in grants if not _removes(body, target)]
    assert not missing, (
        "wipe-vps.sh leaves privilege grants installed by setup-vps.sh in "
        f"place: {missing}"
    )


def test_setup_has_not_added_a_secret_path_the_wipe_does_not_know_about():
    """Catches the next /etc/radon-shaped path before it outlives a wipe."""
    setup = SETUP.read_text(encoding="utf-8")
    body = _body(WIPE)
    referenced = {
        match
        for match in re.findall(r"/etc/(?:radon|credstore\.encrypted)[\w./-]*", setup)
    }
    # /etc/credstore.encrypted is the SHARED systemd credential store, not ours:
    # the wipe removes this deployment's key from inside it and rmdirs the
    # directory only if that left it empty. A path is therefore also covered
    # when the wipe removes something beneath it.
    def _covered(target: str) -> bool:
        if _removes(body, target):
            return True
        return any(
            other.startswith(target.rstrip("/") + "/") and _removes(body, other)
            for other in referenced
        )

    unwiped = sorted(target for target in referenced if not _covered(target))
    assert not unwiped, (
        "setup-vps.sh creates or reads these secret paths and wipe-vps.sh does "
        f"not remove them: {unwiped}"
    )


def test_wipe_shreds_secret_files_before_unlinking_them():
    """An unlink leaves the bytes on disk; a shred after an unlink is dead code."""
    body = _body(WIPE)
    wrong = []
    for target in (
        "/etc/radon",
        "/etc/credstore.encrypted/radon-secret-store-key",
    ):
        lines = _removal_lines(body, target)
        if not lines or "shred" not in lines[0]:
            wrong.append((target, lines[:1]))
    assert not wrong, (
        "wipe-vps.sh must shred these secret surfaces BEFORE unlinking them; "
        f"first removal seen: {wrong}"
    )


def test_wipe_removes_the_control_plane_bootstrap_installs():
    """Root helpers and drop-ins outlive the account; a wiped host must not run stale root code."""
    body = _body(WIPE)
    bootstrap = BOOTSTRAP.read_text(encoding="utf-8")
    installed = sorted(
        set(
            re.findall(
                r"/(?:usr/local/(?:s?bin|lib)|etc/systemd/system)/radon[\w./-]*",
                bootstrap,
            )
        )
    )
    assert installed, "bootstrap-control-plane.sh no longer lists installed artifacts"
    targets = installed + [
        "/etc/systemd/system/radon-.service.d",
        "/etc/systemd/journald.conf.d/radon.conf",
        "/etc/systemd/journald.conf.d/zz-radon.conf",
    ]
    missing = [target for target in targets if not _removes(body, target)]
    assert not missing, (
        "wipe-vps.sh leaves control-plane artifacts installed by "
        f"bootstrap-control-plane.sh in place: {missing}"
    )
    assert re.search(r"^groupdel\b.*\bradon-secrets\b", body, re.M), (
        "wipe-vps.sh leaves the radon-secrets system group behind"
    )


def test_wipe_removes_host_state_and_private_corpus():
    body = _body(WIPE)
    missing = [
        target
        for target in (
            "/var/lib/radon",
            "/var/lib/radon-private",
            "/run/radon-app-runtime",
            "/run/radon-deploy-root.lock",
        )
        if not _removes(body, target)
    ]
    assert not missing, f"wipe-vps.sh leaves host state on disk: {missing}"


GATEWAY_SHIM = CLOUD_ROOT / "scripts" / "radon-docker-gw.sh"
RESPONDER = CLOUD_ROOT / "scripts" / "grok_responder_account.py"


def _compose_project() -> str:
    """The Compose project the Gateway shim pins; it names every Gateway volume."""
    match = re.search(r"^readonly PROJECT=(\S+)", GATEWAY_SHIM.read_text(encoding="utf-8"), re.M)
    assert match, "radon-docker-gw.sh no longer pins a Compose project name"
    return match[1].strip("\"'")


def _compose_volumes() -> list[str]:
    compose = (CLOUD_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    declared = compose.split("\nvolumes:\n", 1)
    assert len(declared) == 2, "docker-compose.yml no longer declares named volumes"
    return re.findall(r"^  ([\w.-]+):", declared[1], re.M)


def test_wipe_removes_the_gateway_named_volume_compose_actually_creates():
    """The Jts tree holds the Gateway's settings and 2FA state.

    `docker system prune --volumes` reclaims unused ANONYMOUS volumes, so a
    named volume survives it; the wipe must name the volume the pinned Compose
    project actually creates, not a historical project prefix.
    """
    body = _body(WIPE)
    project = _compose_project()
    missing = [
        f"{project}_{volume}"
        for volume in _compose_volumes()
        if not re.search(rf"^docker volume rm\b.*(?<![\w-]){re.escape(project)}_{re.escape(volume)}(?![\w-])", body, re.M)
    ]
    assert not missing, (
        "wipe-vps.sh leaves the Gateway's brokerage state in named Docker "
        f"volumes a prune does not reclaim: {missing}"
    )


def test_wipe_removes_the_separately_provisioned_responder_account():
    """The responder is its own account with its own home and loaded credentials."""
    source = RESPONDER.read_text(encoding="utf-8")
    account = re.search(r'^ACCOUNT = "([\w-]+)"', source, re.M)
    home = re.search(r'^ACCOUNT_HOME = Path\("([\w./-]+)"\)', source, re.M)
    assert account and home, "grok_responder_account.py no longer names its account and home"
    body = _body(WIPE)
    assert re.search(rf"^userdel\b.*(?<![\w-]){re.escape(account[1])}(?![\w-])", body, re.M), (
        f"wipe-vps.sh leaves the {account[1]} account on a host it reports clean"
    )
    assert _removes(body, home[1]), (
        f"wipe-vps.sh leaves {home[1]} on disk; it holds the responder's own state"
    )


def _fleet_stop_block() -> str:
    """The enumeration and disable, without the rest of the destructive wipe."""
    body = WIPE.read_text(encoding="utf-8")
    start = body.index("units=()")
    end = body.index('log_info "Stopping radon services..."')
    return body[start:end]


def test_wipe_fleet_stop_disables_every_unit_it_enumerates(tmp_path):
    """A systemctl line that never receives the enumerated names does not stop the fleet."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "systemctl.log"
    units = tmp_path / "units"
    units.write_text("radon-secret.service\nradon-unlisted.timer\n", encoding="utf-8")
    systemctl = bindir / "systemctl"
    systemctl.write_text(
        "#!/bin/bash\n"
        'printf "%s\\n" "$@" >> "$SYSTEMCTL_LOG"\n'
        'if [[ "$1" == list-unit-files ]]; then\n'
        '  cat "$SYSTEMCTL_UNITS"\n'
        "fi\n"
        "exit 0\n",
        encoding="utf-8",
    )
    systemctl.chmod(0o755)
    env = os.environ.copy()
    env["PATH"] = f"{bindir}:/usr/bin:/bin"
    env["SYSTEMCTL_LOG"] = str(log)
    env["SYSTEMCTL_UNITS"] = str(units)
    result = subprocess.run(
        ["bash", "-c", _fleet_stop_block()],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    recorded = log.read_text(encoding="utf-8").splitlines()
    # list-unit-files records the pattern, not the names. The names appear
    # only when disable --now is invoked with the enumerated array.
    assert "disable" in recorded, recorded
    disabled = recorded[recorded.index("disable"):]
    assert disabled[1] == "--now", recorded
    assert "radon-secret.service" in disabled, recorded
    assert "radon-unlisted.timer" in disabled, recorded


def test_wipe_stops_the_whole_unit_fleet_before_deleting_its_unit_files():
    """Deleting a unit file and reloading systemd does not stop a running workload."""
    body = _body(WIPE)
    stop_all = re.search(r"^systemctl (?:disable --now|stop)\b.*\$\{?units", body, re.M)
    assert stop_all, (
        "wipe-vps.sh stops only a hand-written list of units; a unit the list "
        "does not name keeps running with its credentials loaded while the "
        "wipe removes them"
    )
    enumerate_line = re.search(r"^.*list-unit-files.*$", body, re.M)
    assert enumerate_line and "radon-" in enumerate_line[0], (
        "the fleet stop must enumerate the installed radon units, not a literal list"
    )
    removal = re.search(r"^rm -f /etc/systemd/system/radon-\*\.service", body, re.M)
    assert removal and body.index(stop_all[0]) < body.index(removal[0]), (
        "the fleet must be stopped BEFORE its unit files are removed"
    )


def test_wipe_removes_every_transition_path_bootstrap_refuses_to_start_on():
    """A wiped host must be bootstrappable.

    bootstrap-control-plane.sh exits 75 when a pending-transition marker
    survives. One left behind by an interrupted deploy outlives a wipe that
    reports the machine ready for a fresh setup, and the next bootstrap
    refuses on state whose installation is already gone.
    """
    bootstrap = BOOTSTRAP.read_text(encoding="utf-8")
    block = bootstrap.split("for transition_path in", 1)
    assert len(block) == 2, "bootstrap-control-plane.sh no longer enumerates transition paths"
    names = re.findall(r'"\$\{?(\w+)', block[1].split("done", 1)[0])
    targets = set()
    for name in names:
        value = re.search(rf'^readonly {name}="\$\(root_path ([\w./-]+)\)"', bootstrap, re.M)
        if value:
            targets.add(value[1])
    assert targets, "no transition paths resolved from bootstrap-control-plane.sh"
    body = _body(WIPE)
    missing = sorted(target for target in targets if not _removes(body, target))
    assert not missing, (
        "wipe-vps.sh leaves pending-transition state that makes the next "
        f"bootstrap refuse with exit 75: {missing}"
    )


def test_wipe_removes_caddy_and_the_apt_sources_setup_adds():
    body = _body(WIPE)
    setup = SETUP.read_text(encoding="utf-8")
    sources = sorted(
        set(
            re.findall(
                r"/(?:etc/apt/keyrings|usr/share/keyrings|etc/apt/sources\.list\.d)/[\w.-]+",
                setup,
            )
        )
    )
    assert sources, "setup-vps.sh no longer adds apt keyrings or sources"
    targets = sources + ["/etc/caddy", "/var/lib/caddy"]
    missing = [target for target in targets if not _removes(body, target)]
    assert not missing, f"wipe-vps.sh leaves package sources or Caddy state behind: {missing}"
