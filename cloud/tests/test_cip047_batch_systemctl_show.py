"""CIP-047: stop-clean must not spawn systemctl show once per inventory unit.

Runs 50502018511 and 50501055321 spent 17.1s between the last
``captured_pacing_sources`` line and ``HEAD is now``, with no log line in
between. That window is ``snapshot_active_units`` plus ``stop_release_consumers``.
Both walk the inventory with one ``systemctl show`` per unit. Promote-in-place
runs have no such gap, so the git reset itself is not the 17s.

A missing unit in a batched show is a probe failure. A unit that is not yet
inactive still uses ``wait_for_unit_state``, including the research stop budget.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "scripts" / "deploy-root-helper.sh"

CORE = (
    "radon-model-gateway.service",
    "radon-nextjs.service",
    "radon-api.service",
    "radon-relay.service",
    "radon-monitor.service",
    "radon-newsfeed.service",
)
EXTRA_SERVICES = tuple(f"radon-cip047-{index}.service" for index in range(30))
EXTRA_TIMERS = tuple(f"radon-cip047-{index}.timer" for index in range(8))
UNITS = CORE + EXTRA_SERVICES + EXTRA_TIMERS


def _write_executable(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)


def _fixture(tmp_path: Path, *, omit: str = "", slow: str = "") -> tuple[dict[str, str], Path, Path]:
    state = {
        "omit": omit,
        "slow": slow,
        "slow_seen": False,
        "units": {
            name: {
                "state": "active",
                "type": "timer" if name.endswith(".timer") else "simple",
            }
            for name in UNITS
        },
    }
    state_path = tmp_path / "systemctl-state.json"
    state_path.write_text(json.dumps(state), encoding="utf-8")
    show_log = tmp_path / "shows.log"
    stop_log = tmp_path / "stops.log"
    fake = tmp_path / "systemctl"
    _write_executable(
        fake,
        f"""#!{sys.executable}
import json
import sys
from pathlib import Path

state_path = Path({str(state_path)!r})
show_log = Path({str(show_log)!r})
stop_log = Path({str(stop_log)!r})
data = json.loads(state_path.read_text())
args = sys.argv[1:]
if args and args[0] == "--no-block":
    args = args[1:]
command = args[0]
if command in {{"list-unit-files", "list-units"}}:
    for name in sorted(data["units"]):
        print(name, "enabled")
    raise SystemExit(0)
if command == "is-enabled":
    raise SystemExit(1)
if command == "show":
    with show_log.open("a", encoding="utf-8") as handle:
        handle.write(" ".join(args) + "\\n")
    if "--" in args:
        props = ""
        for arg in args:
            if arg.startswith("--property="):
                props = arg.split("=", 1)[1]
        fields = props.split(",")
        units = args[args.index("--") + 1:]
        blocks = []
        for unit in units:
            if unit == data.get("omit"):
                continue
            info = data["units"].get(unit, {{}})
            state = info.get("state", "inactive")
            if unit == data.get("slow") and not data.get("slow_seen"):
                state = "deactivating"
                data["slow_seen"] = True
                state_path.write_text(json.dumps(data))
            lines = []
            if "Id" in fields:
                lines.append(f"Id={{unit}}")
            if "Transient" in fields:
                lines.append("Transient=no")
            if "ActiveState" in fields:
                lines.append(f"ActiveState={{state}}")
            if "Type" in fields:
                lines.append("Type=" + info.get("type", "simple"))
            blocks.append("\\n".join(lines))
        sys.stdout.write("\\n\\n".join(blocks))
        if blocks:
            sys.stdout.write("\\n")
        raise SystemExit(0)
    unit = args[1]
    info = data["units"].get(unit, {{}})
    state = info.get("state", "inactive")
    if unit == data.get("slow") and not data.get("slow_seen"):
        state = "deactivating"
        data["slow_seen"] = True
        state_path.write_text(json.dumps(data))
    elif unit == data.get("slow"):
        state = "inactive"
    if "--property=LoadState" in args:
        print(info.get("load", "loaded"))
    elif "--property=FragmentPath" in args:
        print(info.get("fragment", ""))
    elif "--property=Type" in args:
        print(info.get("type", "simple"))
    else:
        print(state)
    raise SystemExit(0)
if command == "stop":
    with stop_log.open("a", encoding="utf-8") as handle:
        handle.write("stop " + " ".join(args[1:]) + "\\n")
    for unit in args[1:]:
        if unit in data["units"] and data["units"][unit]["state"] != "failed":
            data["units"][unit]["state"] = "inactive"
    state_path.write_text(json.dumps(data))
    raise SystemExit(0)
raise SystemExit(2)
""",
    )
    rm_log = tmp_path / "rm.log"
    _write_executable(
        tmp_path / "rm",
        f"""#!{sys.executable}
import sys
from pathlib import Path
paths = [Path(value) for value in sys.argv[1:] if value != "-f" and value != "--"]
if any("replica.db" in str(path) for path in paths):
    Path({str(rm_log)!r}).write_text("replica-clean\\n", encoding="utf-8")
for path in paths:
    path.unlink(missing_ok=True)
""",
    )
    _write_executable(tmp_path / "sync", "#!/bin/bash\nexit 0\n")
    active = tmp_path / "active-units"
    env = {
        "PATH": "/usr/bin:/bin",
        "RADON_DEPLOY_HELPER_TEST_MODE": "1",
        "RADON_TEST_SYSTEMCTL": str(fake),
        "RADON_TEST_RM": str(tmp_path / "rm"),
        "RADON_TEST_SYNC": str(tmp_path / "sync"),
        "RADON_TEST_ACTIVE_STATE_FILE": str(active),
        "RADON_TEST_REPLICA_PREFIX": str(tmp_path / "replica.db"),
        "RADON_TEST_STATE_WAIT_SECONDS": "0",
        "RADON_TEST_SLEEP": "/bin/echo",
    }
    return env, show_log, rm_log


def _shows(show_log: Path) -> list[str]:
    if not show_log.exists():
        return []
    return [line for line in show_log.read_text(encoding="utf-8").splitlines() if line]


def test_stop_clean_batches_active_state_probes(tmp_path: Path) -> None:
    env, show_log, rm_log = _fixture(tmp_path)
    result = subprocess.run(
        ["bash", str(HELPER), "stop-clean"],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert rm_log.read_text(encoding="utf-8").strip() == "replica-clean"
    shows = _shows(show_log)
    state_shows = [line for line in shows if "Transient" not in line]
    # One snapshot batch, one timer-wait batch, one service-wait batch, and
    # the two preheld probes. A per-unit walk of this inventory is far larger.
    assert len(state_shows) <= 8, state_shows
    assert len(state_shows) < len(UNITS)


def test_missing_batched_active_state_refuses_before_teardown(tmp_path: Path) -> None:
    env, show_log, rm_log = _fixture(tmp_path, omit="radon-cip047-3.service")
    result = subprocess.run(
        ["bash", str(HELPER), "stop-clean"],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 69, result.stdout + result.stderr
    assert not rm_log.exists()
    stops = tmp_path / "stops.log"
    assert not stops.exists()


def test_deactivating_unit_still_uses_the_per_unit_waiter(tmp_path: Path) -> None:
    slow = "radon-cip047-1.service"
    env, show_log, rm_log = _fixture(tmp_path, slow=slow)
    result = subprocess.run(
        ["bash", str(HELPER), "stop-clean"],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert rm_log.exists()
    mentions = [line for line in _shows(show_log) if slow in line]
    assert len(mentions) >= 2, mentions
