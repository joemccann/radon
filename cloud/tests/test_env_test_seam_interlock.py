"""A production host env file must not arm the dev/demo execution seams.

`RADON_API_TEST_MODE` makes FastAPI answer order placement with synthetic
fills instead of calling the broker (the demo VM runs that way on purpose),
and `RADON_AUTH_DISABLED=1` is the local-only auth escape hatch. Neither has
any production meaning: set on the app host, the first silently turns live
orders into fake journal rows and the second is one `RADON_MODE` drift away
from an open middleware. Same interlock shape as `RADON_SERVICE_TOKEN` and
the web side's `RADON_AUTHLESS_TEST` assertion: the flag that is safe in one
deployment fails the OTHER deployment's preflight instead of relying on an
operator remembering which file it belongs in. Only the production hosts run
`check-env.py`; the demo VM has its own gates in `deploy-demo-vm-remote.sh`
and requires `RADON_API_TEST_MODE=1` there, so it is unaffected.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

CLOUD = Path(__file__).resolve().parents[1]
CHECK_ENV = CLOUD / "scripts" / "check-env.py"
REQUIRED_ENV = CLOUD / "config" / "required-env.txt"

SEAM_KEYS = ("RADON_API_TEST_MODE", "RADON_AUTH_DISABLED")


def _valid_assignments() -> dict[str, str]:
    keys = [
        line.strip()
        for line in REQUIRED_ENV.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    assignments = {key: f"value_{key}" for key in keys}
    assignments.update(
        {
            "IB_GATEWAY_MODE": "cloud",
            "IB_GATEWAY_HOST": "127.0.0.1",
            "RADON_MODE": "hetzner",
            "NODE_ENV": "production",
            "RADON_REQUIRE_OPERATOR_ALLOWLIST": "1",
            "TRADING_MODE": "live",
            "IB_GATEWAY_PORT": "4001",
        }
    )
    return assignments


def _run_check_env(tmp_path: Path, assignments: dict[str, str]) -> subprocess.CompletedProcess[str]:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "".join(f"{key}={value}\n" for key, value in assignments.items()),
        encoding="utf-8",
    )
    env_file.chmod(0o600)
    return subprocess.run(
        [sys.executable, str(CHECK_ENV), str(env_file), str(REQUIRED_ENV)],
        capture_output=True,
        text=True,
        timeout=30,
    )


class TestExecutionSeamProductionInterlock:
    def test_baseline_production_env_passes(self, tmp_path: Path) -> None:
        result = _run_check_env(tmp_path, _valid_assignments())
        assert result.returncode == 0, result.stdout + result.stderr

    # T-625: server.py treats RADON_API_TEST_MODE "on" / "ON" as armed.
    # A check that only refuses the original 1/true/yes list stays green
    # and leaves that spelling set on a production host.
    @pytest.mark.parametrize("key", SEAM_KEYS)
    @pytest.mark.parametrize("value", ["1", "true", "yes", "on", "ON"])
    def test_armed_seam_fails_production_preflight(
        self, tmp_path: Path, key: str, value: str
    ) -> None:
        assignments = _valid_assignments()
        assignments[key] = value
        result = _run_check_env(tmp_path, assignments)
        assert result.returncode == 1, result.stdout + result.stderr
        assert key in result.stdout

    @pytest.mark.parametrize("key", SEAM_KEYS)
    def test_blank_seam_is_not_a_failure(self, tmp_path: Path, key: str) -> None:
        """An explicitly blank assignment is the unset state for both flags
        (`""` is falsy for test_mode and is not `"1"` for the auth bypass)."""
        for blank in ("", "''", '""'):
            assignments = _valid_assignments()
            assignments[key] = blank
            result = _run_check_env(tmp_path, assignments)
            assert result.returncode == 0, (
                f"blank {blank!r} for {key} must pass; got {result.stdout + result.stderr}"
            )

    def test_example_env_keeps_the_seams_commented(self) -> None:
        text = (CLOUD / ".env.example").read_text(encoding="utf-8")
        live = [
            line
            for line in text.splitlines()
            if line.strip().split("=", 1)[0] in SEAM_KEYS
        ]
        assert live == [], live
