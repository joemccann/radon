"""CIP-046: install-units must not spawn basename once per unit per target.

Run 50012063527 spent 15.0s between the first malformed-manifest line and
`installed=0` (44.8s to 59.8s of Deploy via SSH). The same gap is 16.4s on
50027147481 and 15.1s on 50040188067. `control_plane_unit_name` ran
`basename --` for every control-plane target on every manifest unit. That
loop is on the deploy critical path, before the 40-second stability window.
"""

from __future__ import annotations

import os
import pathlib
import re
import shlex

from test_install_units import TIMER_BODY, Sandbox

ROOT = pathlib.Path(__file__).resolve().parent.parent
HELPER = ROOT / "scripts" / "deploy-root-helper.sh"

# Enough non-control-plane units that the old per-target spawn is obvious,
# and few enough that one validation basename per new unit still passes.
UNIT_COUNT = 12


def _function_body(name: str) -> str:
    text = HELPER.read_text(encoding="utf-8")
    match = re.search(
        rf"^{re.escape(name)}\(\) \{{(.*?)^\}}\n",
        text,
        re.M | re.S,
    )
    assert match, name
    return match.group(1)


def test_control_plane_classification_does_not_spawn_basename(tmp_path):
    body = _function_body("control_plane_unit_name")
    assert "basename" not in body

    counter = tmp_path / "basename-calls"
    fake = tmp_path / "basename"
    fake.write_text(
        "#!/bin/bash\n"
        f"printf '%s\\n' \"$*\" >> {shlex.quote(str(counter))}\n"
        "exec /usr/bin/basename \"$@\"\n",
        encoding="utf-8",
    )
    fake.chmod(0o755)

    box = Sandbox(tmp_path / "sandbox")
    for index in range(UNIT_COUNT):
        box.source(f"radon-cip046-{index}.timer", TIMER_BODY)
    # The timer rule must still skip a control-plane scheduler.
    box.source("radon-drift-audit.timer", TIMER_BODY)
    box.env["PATH"] = str(tmp_path) + os.pathsep + box.env["PATH"]

    result = box.run()

    assert result.returncode == 0, result.stdout + result.stderr
    assert not (box.unit_dir / "radon-drift-audit.timer").exists()
    assert (box.unit_dir / "radon-cip046-0.timer").is_file()
    calls = counter.read_text(encoding="utf-8").splitlines() if counter.exists() else []
    # One spawn per changed unit (systemd validation) is the remaining
    # basename. The old classifier spawned one per control-plane target.
    assert len(calls) <= UNIT_COUNT, calls[:8]
