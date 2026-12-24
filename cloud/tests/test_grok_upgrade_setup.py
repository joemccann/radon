"""Legacy mutable-upgrade units remain rollback artifacts, never new timers."""
from pathlib import Path
import os
import re
import subprocess

CLOUD = Path(__file__).resolve().parents[1]
SETUP = CLOUD / "scripts" / "setup-vps.sh"
OWNER = CLOUD.parent / ".claude" / "rules" / "cloud-systemd.md"
UNITS = (
    "radon-grok-upgrade.service",
    "radon-grok-upgrade.timer",
)


def test_setup_vps_inventories_but_does_not_enable_mutable_grok_upgrade(tmp_path):
    setup = SETUP.read_text(encoding="utf-8")
    inventory = re.search(r"readonly SERVICE_FILES=\(.*?\n\)", setup, re.S).group(0)
    for unit in UNITS:
        assert unit in inventory
    body = re.search(r"^enable_services\(\) \{\n(.*?)^\}", setup, re.M | re.S).group(0)
    for unit in UNITS:
        assert f'[[ "$svc" == "{unit}" ]] && continue' not in body
    log = tmp_path / "calls"
    stub = (
        "SERVICE_FILES=("
        + " ".join(UNITS)
        + " radon-api.service)\n"
        "log_info() { :; }\nlog_success() { :; }\n"
        'systemctl() { printf \'%s\\n\' "$*" >> "$CALLS"; }\n'
    )
    result = subprocess.run(
        ["bash", "-c", stub + body + "\nenable_services\n"],
        env={**os.environ, "CLOUD_DIR": str(tmp_path), "CALLS": str(log)},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    calls = log.read_text()
    assert "radon-api.service" in calls
    for unit in UNITS:
        assert f"enable {unit}" not in calls


def test_owner_doc_records_grok_upgrade_retirement():
    text = OWNER.read_text(encoding="utf-8")
    assert "radon-grok-upgrade.{service,timer}" in text
    assert "never enables the mutable updater" in text
    assert "test_grok_upgrade_setup.py" in text


def test_upgrade_timer_is_daily_0740_utc():
    timer = (CLOUD / "services" / "radon-grok-upgrade.timer").read_text()
    assert "OnCalendar=*-*-* 07:40:00 UTC" in timer
    assert "Persistent=true" in timer
    service = (CLOUD / "services" / "radon-grok-upgrade.service").read_text()
    assert "grok_upgrade.py" in service
    assert "/var/lib/radon/grok_lkg.json" in service
    assert "/var/lib/radon/grok-runtime/grok-runtime.lock" in service


def test_upgrade_unit_names_every_link_it_may_move():
    """grok_upgrade.py never derives ~/.grok from HOME (2026-09-29 incident).

    The unit must name both entries explicitly, and the alias must be the
    installer path the responder and subscription-token units put on PATH.
    """
    service = (CLOUD / "services" / "radon-grok-upgrade.service").read_text()
    exec_start = next(l for l in service.splitlines() if l.startswith("ExecStart="))
    assert "--live-bin /home/radon/.local/bin/grok" in exec_start
    assert "--alias-bin /home/radon/.grok/bin/grok" in exec_start
    assert "--scratch /var/lib/radon/grok-upgrade" in exec_start
