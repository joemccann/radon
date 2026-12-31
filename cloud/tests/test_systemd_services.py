"""Tests for systemd unit files in services/."""

import configparser
from pathlib import Path

import pathlib
import re

import pytest

EXPECTED_SERVICE_FILES = [
    "radon-uw-stream.service",
    "radon-uw-research.service",
    "radon-uw-research.timer",
    "radon-aa-frontier-refresh.service",
    "radon-aa-frontier-refresh.timer",
    "radon-ai-cycle-backfill.service",
    "radon-ai-cycle-backfill.timer",
    "radon-ai-cycle.service",
    "radon-ai-cycle.timer",
    "radon-api.service",
    "radon-ib-gateway.service",
    "radon-ib-gateway-preheld-restart.service",
    "radon-ib-gateway-remote.service",
    "radon-monitor.service",
    "radon-newsfeed.service",
    "radon-nextjs.service",
    "radon-refresh.service",
    "radon-refresh.timer",
    "radon-relay.service",
    "radon-vcg-refresh.service",
    "radon-vcg-refresh.timer",
    "radon-cta-sync.service",
    "radon-cta-sync.timer",
    "radon-portfolio-sync.service",
    "radon-portfolio-sync.timer",
    "radon-watchdog-intraday.service",
    "radon-watchdog-intraday.timer",
    "radon-watchdog-continuous.service",
    "radon-watchdog-continuous.timer",
    "radon-watchdog-daily.service",
    "radon-watchdog-daily.timer",
    "radon-watchdog-error.service",
    "radon-watchdog-error.timer",
    "radon-db-backup.service",
    "radon-db-backup.timer",
    "radon-disk-cleanup.service",
    "radon-disk-cleanup.timer",
    "radon-portfolio-archive.service",
    "radon-portfolio-archive.timer",
    "radon-research-archive.service",
    "radon-research-archive.timer",
    "radon-research-asset-archive.service",
    "radon-research-asset-archive.timer",
    "radon-marketdesk.service",
    "radon-marketdesk.timer",
    "radon-marketdesk-pdf.service",
    "radon-marketdesk-pdf.timer",
    "radon-media-publish.service",
    "radon-media-publish.path",
    "radon-media-publish.timer",
    "radon-media-backup.service",
    "radon-media-backup.timer",
    "radon-db-retention.service",
    "radon-db-retention.timer",
    "radon-bpi.service",
    "radon-bpi.timer",
    "radon-breadth.service",
    "radon-breadth.timer",
    "radon-catalysts.service",
    "radon-catalysts.timer",
    "radon-drift-audit.service",
    "radon-drift-audit.timer",
    "radon-equibles-13f.service",
    "radon-equibles-13f.timer",
    "radon-equibles-ats.service",
    "radon-equibles-ats.timer",
    "radon-equibles-cot.service",
    "radon-equibles-cot.timer",
    "radon-equibles-filings.service",
    "radon-equibles-filings.timer",
    "radon-equibles-short-crowding.service",
    "radon-equibles-short-crowding.timer",
    "radon-forecast-nightly.service",
    "radon-forecast-nightly.timer",
    "radon-spool-eval.service",
    "radon-spool-eval.timer",
    "radon-garch.service",
    "radon-garch.timer",
    "radon-health.service",
    "radon-control.service",
    "radon-slm-tagger.service",
    "radon-slm-tagger-monitor.service",
    "radon-slm-tagger-monitor.timer",
    "radon-mcp.service",
    "radon-host-metrics.service",
    "radon-host-metrics.timer",
    "radon-tv-alerts.service",
    "radon-tv-alerts.timer",
    "radon-ib-watchdog.service",
    "radon-ib-watchdog.timer",
    "radon-incident-watchdog.service",
    "radon-incident-watchdog.timer",
    "radon-grok-page-responder.service",
    "radon-grok-page-responder.timer",
    "radon-grok-upgrade.service",
    "radon-grok-upgrade.timer",
    "radon-leap.service",
    "radon-leap.timer",
    "radon-liquidcompute.service",
    "radon-liquidcompute.timer",
    "radon-subscription-tokens.service",
    "radon-subscription-tokens.timer",
    "radon-subscription-vault.service",
    "radon-model-gateway.service",
    "radon-llm-index.service",
    "radon-llm-index.timer",
    "radon-nextjs-db-watchdog.service",
    "radon-nextjs-db-watchdog.timer",
    "radon-demo-mirror.service",
    "radon-demo-mirror.timer",
    "radon-margin-debt.service",
    "radon-margin-debt.timer",
    "radon-market-calendar.service",
    "radon-market-calendar.timer",
    "radon-mktnews.service",
    "radon-model-catalog.service",
    "radon-model-catalog.timer",
    "radon-oi-changes.service",
    "radon-oi-changes.timer",
    "radon-knowledge.service",
    "radon-knowledge.timer",
    "radon-knowledge-eval.service",
    "radon-knowledge-eval.timer",
    "radon-yield-curve.service",
    "radon-yield-curve.timer",
    "radon-straddle.service",
    "radon-straddle.timer",
    "radon-msr.service",
    "radon-msr.timer",
    "radon-cor.service",
    "radon-cor.timer",
    "radon-vixcor.service",
    "radon-vixcor.timer",
    "radon-skew.service",
    "radon-skew.timer",
    "radon-skew2d.service",
    "radon-skew2d.timer",
    "radon-signals-refresh.service",
    "radon-signals-refresh.timer",
    "radon-flow-refresh.service",
    "radon-flow-refresh.timer",
    "radon-vol-cone.service",
    "radon-vol-cone.timer",
    "radon-vol-cone-intraday.service",
    "radon-vol-cone-intraday.timer",
    "radon-perf-twr.service",
    "radon-perf-twr.timer",
    "radon-credit-spread.service",
    "radon-credit-spread.timer",
    "radon-ivrank.service",
    "radon-ivrank.timer",
    "radon-iv-spread.service",
    "radon-iv-spread.timer",
    "radon-iei-hyg.service",
    "radon-iei-hyg.timer",
    "radon-credit-vix.service",
    "radon-credit-vix.timer",
    "radon-trin.service",
    "radon-trin.timer",
    "radon-divyield.service",
    "radon-divyield.timer",
    "radon-ma-ratio.service",
    "radon-ma-ratio.timer",
    "radon-rsi-oversold.service",
    "radon-rsi-oversold.timer",
    "radon-record-high-breadth.service",
    "radon-record-high-breadth.timer",
    "radon-imbalance.service",
    "radon-imbalance.timer",
    "radon-calm-streak.service",
    "radon-calm-streak.timer",
    "radon-bounce-setup.service",
    "radon-bounce-setup.timer",
    "radon-quant-targets.service",
    "radon-quant-targets.timer",
    "radon-quant-execute.service",
    "radon-quant-execute.timer",
    "radon-hyad.service",
    "radon-hyad.timer",
    "radon-hhlev.service",
    "radon-hhlev.timer",
    "radon-vixts.service",
    "radon-vixts.timer",
    "radon-panic-index.service",
    "radon-panic-index.timer",
    "radon-dispersion.service",
    "radon-dispersion.timer",
    "radon-flex-pull.service",
    "radon-flex-pull.timer",
    "radon-vix-pc.service",
    "radon-vix-pc.timer",
    "radon-vix-model-spread.service",
    "radon-vix-model-spread.timer",
    "radon-asia-export-lead.service",
    "radon-asia-export-lead.timer",
    "radon-high-low-line.service",
    "radon-high-low-line.timer",
]

LONG_RUNNING_SERVICES = [
    "radon-api.service",
    "radon-nextjs.service",
    "radon-relay.service",
    "radon-monitor.service",
    "radon-newsfeed.service",
    "radon-slm-tagger.service",
]

IB_GATEWAY_DEPENDENTS = [
    "radon-api.service",
    "radon-monitor.service",
    "radon-refresh.service",
    "radon-relay.service",
    "radon-portfolio-sync.service",
]

ENV_FILE_PATH = "/etc/radon/env"
STRIPPED_ENV_SERVICES = {
    "radon-grok-page-responder.service": "/home/radon/radon-page-responder.env",
    "radon-grok-upgrade.service": "/home/radon/radon-page-responder.env",
    "radon-flex-pull.service": "/var/lib/radon/flex-secrets/env",
    "radon-mcp.service": "/etc/radon/mcp.env",
}
STATIC_SERVICES = {
    "radon-uw-research.service",
    "radon-media-publish.service",
    "radon-refresh.service",
    "radon-drift-audit.service",
    "radon-ib-gateway-preheld-restart.service",
}
# The drift audit must read 0440 root sudoers and run `docker inspect`, so it
# stays root -- but it executes a root-owned control-plane copy of the audit,
# never the radon-writable checkout (cloud/tests/test_root_execution_paths.py).
# The weekend disk sweep must talk to the root-only docker engine socket
# (radon is deliberately not in group docker) and vacuum journald -- so it
# stays root, and like the drift audit it executes a root-owned
# control-plane copy, never the radon-writable checkout.
ROOT_REQUIRED_SERVICES = {
    "radon-media-publish.service",
    "radon-drift-audit.service",
    "radon-disk-cleanup.service",
}


def parse_unit_file(path: Path) -> dict[str, dict[str, str]]:
    """Parse a systemd unit file into a nested dict of section -> key -> value.

    Uses configparser with strict=False to handle duplicate keys (e.g. After
    appearing with multiple values on the same line is fine, but truly
    duplicate keys need strict=False).  allow_no_value=True handles bare
    flags that systemd allows.
    """
    parser = configparser.ConfigParser(
        strict=False,
        allow_no_value=True,
        interpolation=None,
    )
    parser.read(path)
    return {section: dict(parser.items(section)) for section in parser.sections()}


@pytest.fixture
def all_units(services_dir):
    """Return a dict mapping filename -> parsed unit dict for every file."""
    return {f.name: parse_unit_file(f) for f in services_dir.iterdir()}


@pytest.fixture
def unit(services_dir):
    """Return a helper that loads a single unit file by name."""

    def _load(name: str) -> dict[str, dict[str, str]]:
        return parse_unit_file(services_dir / name)

    return _load


class TestAiCycleCredentials:
    FILENAME = "radon-ai-cycle.service"

    def test_snapshot_persist_fits_oneshot_budget(self, unit):
        assert unit(self.FILENAME)["Service"]["timeoutstartsec"] == "1200"

    def test_loads_profile_credential_store(self, unit, services_dir):
        svc = unit(self.FILENAME)["Service"]
        assert svc["loadcredentialencrypted"] == (
            "radon-secret-store-key:"
            "/etc/credstore.encrypted/radon-secret-store-key"
        )
        lines = (services_dir / self.FILENAME).read_text(
            encoding="utf-8"
        ).splitlines()
        assert (
            "Environment=RADON_SECRET_STORE_PATH="
            "/home/radon/radon/data/secret_store/secrets.db"
        ) in lines
        assert "scripts/secret_store.py" in svc["execstartpre"]

    def test_waits_for_frontier_refresh_without_requiring_success(self, unit):
        section = unit(self.FILENAME)["Unit"]
        assert section["wants"] == "radon-aa-frontier-refresh.service"
        assert "radon-aa-frontier-refresh.service" in section["after"].split()
        assert "requires" not in section


class TestSubscriptionTokens:
    """The agent-CLI subscription token vault (docs/subscription-tokens.md).

    The unit reads and rewrites 0600 OAuth credential files under the radon
    home and seals them into the encrypted secret store, so its credential
    plumbing has to match the ai-cycle contract exactly and its UMask has to
    keep every file it writes private.
    """

    SERVICE = "radon-subscription-tokens.service"
    TIMER = "radon-subscription-tokens.timer"

    def test_runs_as_radon_with_private_umask(self, unit):
        svc = unit(self.SERVICE)["Service"]
        assert svc["type"] == "oneshot"
        assert svc["user"] == "radon"
        assert svc["umask"] == "0077"
        assert svc["workingdirectory"] == "/home/radon/radon"
        assert "environmentfile" not in svc

    def test_calls_the_gateway_without_credentials(self, unit, services_dir):
        svc = unit(self.SERVICE)["Service"]
        assert "loadcredentialencrypted" not in svc
        assert "execstartpre" not in svc
        lines = (services_dir / self.SERVICE).read_text().splitlines()
        assert "Environment=RADON_MODEL_CONTROL_SOCKET=/run/radon-model-control/control.sock" in lines
        section = unit(self.SERVICE)["Unit"]
        assert section["wants"] == "radon-model-gateway.service"
        assert "radon-model-gateway.service" in section["after"].split()

    def test_runs_the_once_mode_within_a_finite_budget(self, unit):
        svc = unit(self.SERVICE)["Service"]
        assert svc["execstart"].endswith(
            "/home/radon/radon/.venv/bin/python -m scripts.model_gateway.refresh_cli"
        )
        # A oneshot that outlives its own slot blocks every later refresh.
        assert int(svc["timeoutstartsec"]) < 1800

    def test_a_needs_reauth_exit_does_not_latch_the_unit_failed(self, unit):
        # --once exits 1 for the steady state this unit reports (needs_reauth /
        # error), which the module already pages for at normal priority. Without
        # SuccessExitStatus the oneshot sits ActiveState=failed, the watchdog's
        # oneshot exit-code latch never matches because every fire restamps
        # InactiveEnterTimestamp, and one revoked refresh token becomes an
        # hour-long P1 siren every day. 78 stays a failure on purpose.
        svc = unit(self.SERVICE)["Service"]
        assert svc["successexitstatus"] == "1"

    def test_rpc_client_has_no_local_subscription_state(self, unit):
        # The daemon owns the persistent sidecar through its narrow state bind.
        svc = unit(self.SERVICE)["Service"]
        assert "statedirectory" not in svc
        assert "scripts.model_gateway.refresh_cli" in svc["execstart"]

    def test_sandboxes_the_third_party_cli_runs(self, unit):
        # The timer is now a secret-free RPC client, and retains its host
        # privilege, temporary-directory and capability restrictions.
        svc = unit(self.SERVICE)["Service"]
        assert svc["nonewprivileges"] == "yes"
        assert svc["privatetmp"] == "yes"
        assert svc["restrictsuidsgid"] == "yes"
        assert svc["protectsystem"] == "full"
        assert svc["capabilityboundingset"] == ""

    def test_timer_refreshes_twice_an_hour_in_explicit_utc_with_catchup(
        self, services_dir
    ):
        raw = (services_dir / self.TIMER).read_text(encoding="utf-8")
        calendars = [
            line for line in raw.splitlines()
            if line.startswith("OnCalendar=")
        ]
        assert calendars == ["OnCalendar=*-*-* *:00,30:00 UTC"]
        assert all(line.endswith(" UTC") for line in calendars)
        assert "Persistent=true" in raw


class TestAaFrontierRefresh:
    SERVICE = "radon-aa-frontier-refresh.service"
    TIMER = "radon-aa-frontier-refresh.timer"

    def test_loads_encrypted_profile_store_and_is_bounded(self, unit, services_dir):
        svc = unit(self.SERVICE)["Service"]
        assert svc["type"] == "oneshot"
        assert svc["timeoutstartsec"] == "120"
        assert svc["loadcredentialencrypted"] == (
            "radon-secret-store-key:"
            "/etc/credstore.encrypted/radon-secret-store-key"
        )
        lines = (services_dir / self.SERVICE).read_text(encoding="utf-8").splitlines()
        assert (
            "Environment=RADON_SECRET_STORE_PATH="
            "/home/radon/radon/data/secret_store/secrets.db"
        ) in lines
        assert "scripts/secret_store.py" in svc["execstartpre"]
        assert svc["execstart"].endswith("-m scripts.aa_frontier_refresh")

    def test_runs_daily_before_ai_cycle_with_catchup(self, unit):
        timer = unit(self.TIMER)["Timer"]
        assert timer["oncalendar"] == "*-*-* 07:00:00 UTC"
        assert timer["persistent"] == "true"
        assert int(timer["randomizeddelaysec"]) <= 300


class TestLiquidCompute:
    SERVICE = "radon-liquidcompute.service"
    TIMER = "radon-liquidcompute.timer"

    def test_is_oneshot_daily_ticker_poll(self, unit):
        svc = unit(self.SERVICE)["Service"]
        assert svc["type"] == "oneshot"
        assert svc["timeoutstartsec"] == "180"
        assert svc["execstart"].endswith("-m scripts.ai_cycle.liquidcompute --record")

    def test_runs_daily_after_ai_cycle_with_catchup(self, unit):
        timer = unit(self.TIMER)["Timer"]
        assert timer["oncalendar"] == "*-*-* 07:30:00 UTC"
        assert timer["persistent"] == "true"
        assert int(timer["randomizeddelaysec"]) <= 300


class TestAiCycleBackfill:
    SERVICE = "radon-ai-cycle-backfill.service"
    TIMER = "radon-ai-cycle-backfill.timer"

    def test_is_resumable_bounded_and_loads_profile_store(self, unit, services_dir):
        svc = unit(self.SERVICE)["Service"]
        assert svc["type"] == "oneshot"
        assert svc["timeoutstartsec"] == "1200"
        assert svc["loadcredentialencrypted"].startswith("radon-secret-store-key:")
        command = svc["execstart"]
        assert "--backfill --start 2006-12-31" in command
        assert "--checkpoint /home/radon/.radon/ai-cycle/backfill-checkpoint.json" in command
        assert "--max-requests 400" in command
        assert "scripts/secret_store.py" in svc["execstartpre"]

    def test_runs_before_daily_collection_and_catches_up(self, unit):
        timer = unit(self.TIMER)["Timer"]
        assert timer["oncalendar"] == "*-*-* 05:30:00 UTC"
        assert timer["persistent"] == "true"
        assert int(timer["randomizeddelaysec"]) <= 300


# ---------------------------------------------------------------------------
# Structural tests (all services)
# ---------------------------------------------------------------------------


class TestStructure:
    """Every expected file exists and has the required sections."""

    def test_all_expected_files_exist(self, services_dir):
        actual = sorted(
            f.name for f in services_dir.iterdir()
            if f.suffix in {".service", ".timer", ".path"}
        )
        assert actual == sorted(EXPECTED_SERVICE_FILES)

    @pytest.mark.parametrize("filename", [
        f for f in EXPECTED_SERVICE_FILES if f.endswith(".service")
    ])
    def test_service_has_required_sections(self, unit, filename):
        cfg = unit(filename)
        for section in ("Unit", "Service", "Install"):
            if filename in STATIC_SERVICES and section == "Install":
                continue
            assert section in cfg, f"{filename} missing [{section}]"

    def test_timer_has_required_sections(self, unit):
        cfg = unit("radon-refresh.timer")
        for section in ("Unit", "Timer", "Install"):
            assert section in cfg, f"radon-refresh.timer missing [{section}]"

    def test_catalysts_refreshes_three_times_per_trading_day(self, services_dir):
        text = (services_dir / "radon-catalysts.timer").read_text()
        for wall_time in ("06:30:00", "10:00:00", "16:00:00"):
            assert f"OnCalendar=Mon..Fri *-*-* {wall_time} America/New_York" in text

    @pytest.mark.parametrize("filename", EXPECTED_SERVICE_FILES)
    def test_every_unit_has_description(self, unit, filename):
        cfg = unit(filename)
        assert "description" in cfg["Unit"]

    @pytest.mark.parametrize("filename", [
        f for f in EXPECTED_SERVICE_FILES if f.endswith(".service")
    ])
    def test_no_service_runs_as_root(self, unit, filename):
        cfg = unit(filename)
        expected_user = "root" if filename in ROOT_REQUIRED_SERVICES else "radon"
        assert cfg["Service"]["user"] == expected_user


class TestRecoveryBoundaries:
    """Every installed workload needs a finite recovery path.

    A timer-owned oneshot that never exits blocks all future timer slots. A
    long-running process that exits without a restart policy becomes a silent
    outage. This fleet-wide contract pressure-tests the systemd failure mode
    without invoking broker, provider, or production credentials.
    """

    @pytest.mark.parametrize("filename", [
        name for name in EXPECTED_SERVICE_FILES if name.endswith(".service")
    ])
    def test_every_service_has_a_finite_recovery_boundary(self, unit, filename):
        service = unit(filename)["Service"]
        service_type = service.get("type", "simple")
        if service_type == "oneshot":
            assert (
                service.get("timeoutstartsec") or service.get("runtimemaxsec")
            ), f"{filename} needs a finite execution cap"
        else:
            assert service.get("restart") in {"always", "on-failure", "on-abnormal"}, (
                f"{filename} needs a restart policy"
            )


# ---------------------------------------------------------------------------
# radon-ib-gateway.service
# ---------------------------------------------------------------------------


class TestIBGateway:
    FILENAME = "radon-ib-gateway.service"

    def test_type_oneshot_remain_after_exit(self, unit):
        svc = unit(self.FILENAME)["Service"]
        assert svc["type"] == "oneshot"
        assert svc["remainafterexit"] == "yes"

    def test_after_and_requires_docker(self, unit):
        u = unit(self.FILENAME)["Unit"]
        assert "docker.service" in u["after"]
        assert "docker.service" in u["requires"]

    def test_working_directory(self, unit):
        svc = unit(self.FILENAME)["Service"]
        assert svc["workingdirectory"] == "/home/radon/radon/cloud"

    def test_boot_under_operator_hold_is_not_a_failure(self, unit):
        # The helper exits 73 while `radon ib release` holds the Gateway out.
        # A failed unit would page and burn the DUR-02 start-limit brake.
        svc = unit(self.FILENAME)["Service"]
        assert svc["successexitstatus"] == "73"

    def test_exec_start_uses_gateway_control_helper(self, unit):
        svc = unit(self.FILENAME)["Service"]
        assert svc["execstart"] == "/usr/local/bin/radon-ib-gateway-control start"

    def test_exec_stop_uses_gateway_control_helper(self, unit):
        svc = unit(self.FILENAME)["Service"]
        assert svc["execstop"] == "/usr/local/bin/radon-ib-gateway-control stop"


class TestIBGatewayRemote:
    FILENAME = "radon-ib-gateway-remote.service"

    def test_bind_is_private_nic(self, unit, services_dir):
        text = (services_dir / self.FILENAME).read_text()
        svc = unit(self.FILENAME)["Service"]
        assert "RADON_IB_REMOTE_BIND=10.0.0.4" in text
        assert "RADON_IB_REMOTE_PORT=8340" in text
        assert "RADON_IB_REMOTE_ALLOW=10.0.0.2" in text
        assert "0.0.0.0" not in text
        assert "python -m scripts.ib_gateway_remote.serve" in svc["execstart"]

    def test_not_part_of_gateway(self, unit):
        u = unit(self.FILENAME)["Unit"]
        assert "radon-ib-gateway.service" not in u.get("partof", "")
        assert "radon-ib-gateway.service" not in u.get("requires", "")

    def test_network_exposed_daemon_is_sandboxed(self, unit):
        """REL-168 (R-497): the daemon execs a Docker-mutating helper on a
        private-net port; it keeps the filesystem sandbox of the other radon
        units."""
        svc = unit(self.FILENAME)["Service"]
        assert svc.get("protectsystem") == "strict"
        assert svc.get("privatetmp") == "yes"
        # The helper writes the 2FA lease, control guard and transition file
        # under /var/lib/radon and the deploy lock under /home/radon.
        rw = svc.get("readwritepaths", "")
        assert "/var/lib/radon" in rw
        assert "/home/radon" in rw

    def test_gateway_env_dir_is_the_only_new_writable_path(self, unit):
        """The password rotation writer runs as a sudo child of this daemon and
        inherits ProtectSystem=strict, so /etc is read-only to it. Only the
        dedicated root-owned Gateway env directory is opened, optional (`-`)
        so the unit still starts before `migrate` created it."""
        svc = unit(self.FILENAME)["Service"]
        paths = svc.get("readwritepaths", "").split()
        assert paths == ["/var/lib/radon", "/home/radon", "-/etc/radon/ib-gateway"]
        assert "/etc/radon" not in paths and "-/etc/radon" not in paths

    def test_daemon_can_take_the_helper_sudo_hop(self, unit, services_dir):
        """`radon` left group docker (2026-09-04), so ib-gateway-control.sh
        reaches the container only through `sudo -n radon-docker-gw`. Under
        NoNewPrivileges=yes or an empty CapabilityBoundingSet= that setuid hop
        is refused, the helper answers `unknown` rc=2 for every verb, the API
        row reads `active_state=unknown`, and the operator UI disables every
        Gateway control (2026-10-22, reproduced with systemd-run)."""
        svc = unit(self.FILENAME)["Service"]
        assert svc.get("nonewprivileges") != "yes"
        assert "capabilityboundingset" not in svc
        helper = (services_dir.parent / "scripts" / "ib-gateway-control.sh").read_text()
        assert "sudo" in helper and "radon-docker-gw" in helper


# ---------------------------------------------------------------------------
# radon-api.service
# ---------------------------------------------------------------------------


class TestPortfolioArchive:
    """R1: nightly portfolio_snapshots cold-archive before db-backup."""

    def test_oneshot_with_timeout(self, unit):
        svc = unit("radon-portfolio-archive.service")["Service"]
        assert svc["type"] == "oneshot"
        assert int(svc["timeoutstartsec"]) >= 8000
        assert "archive_portfolio_snapshots.py" in svc["execstart"]
        # Fails closed without RADON_ARCHIVE_S3_* — no allow-delete-without-upload.
        assert "--allow-delete-without-upload" not in svc["execstart"]

    def test_timer_alone_before_retention(self, unit):
        timer = unit("radon-portfolio-archive.timer")["Timer"]
        assert "05:40" in timer["oncalendar"]
        assert timer.get("persistent") == "true"


class TestResearchArchive:
    """Monthly research evidence archive to B2, verify-before-prune."""

    def test_oneshot_runs_the_archive_with_a_bounded_budget(self, unit):
        svc = unit("radon-research-archive.service")["Service"]
        assert svc["type"] == "oneshot"
        assert svc["execstart"].endswith("/home/radon/radon/scripts/research/archive.py")
        assert "--no-prune" not in svc["execstart"] and "--dry-run" not in svc["execstart"]
        assert 3600 <= int(svc["timeoutstartsec"]) <= 6 * 3600

    def test_timer_fires_weekly_after_disk_cleanup(self, unit):
        # Weekly with a rolling cutoff: monthly let a month of evidence pile
        # up on the app host disk. 04:20 UTC Sunday sits after the 03:20
        # disk-cleanup pass and ahead of the 05:40 portfolio archive.
        timer = unit("radon-research-archive.timer")["Timer"]
        assert timer["oncalendar"] == "Sun *-*-* 04:20:00 UTC"
        assert timer["persistent"] == "true"
        assert int(timer["randomizeddelaysec"]) > 0

    def test_runs_in_the_container_that_owns_the_private_bind(self, services_dir):
        dropin = (services_dir / "radon-research-archive.service.d" / "runtime-container.conf").read_text()
        assert "Type=oneshot" in dropin.splitlines()
        assert "ExecStart=/usr/local/sbin/radon-app-runtime run %n" in dropin.splitlines()


class TestResearchAssetArchive:
    """Daily research asset/download archive to B2, confirm-before-prune."""

    def test_oneshot_runs_the_asset_archive_with_a_bounded_budget(self, unit):
        svc = unit("radon-research-asset-archive.service")["Service"]
        assert svc["type"] == "oneshot"
        assert svc["user"] == "radon" and svc["umask"] == "0077"
        assert svc["environmentfile"] == "/etc/radon/env"
        assert svc["execstart"] == (
            "/home/radon/radon/.venv/bin/python "
            "/home/radon/radon/scripts/research/asset_archive.py"
        )
        assert 3600 <= int(svc["timeoutstartsec"]) <= 4 * 3600

    def test_timer_fires_daily_after_disk_cleanup_before_the_evidence_run(self, unit):
        timer = unit("radon-research-asset-archive.timer")["Timer"]
        assert timer["oncalendar"] == "*-*-* 03:40:00 UTC"
        assert timer["persistent"] == "true"
        assert 0 < int(timer["randomizeddelaysec"]) <= 900

    def test_runs_in_the_container_that_owns_the_private_bind(self, services_dir):
        dropin = (services_dir / "radon-research-asset-archive.service.d" / "runtime-container.conf").read_text()
        assert dropin == (services_dir / "radon-research-archive.service.d" / "runtime-container.conf").read_text()


class TestMarketDeskResearch:
    """5-minute marketdesk.ai research ingest that replaced the shared-folder
    Dropbox watcher (docs/marketdesk-research.md)."""

    def test_oneshot_runs_the_job_by_path_inside_the_cadence(self, unit):
        u = unit("radon-marketdesk.service")
        svc = u["Service"]
        assert svc["type"] == "oneshot"
        assert svc["user"] == "radon"
        assert svc["umask"] == "0077"
        assert svc["environmentfile"] == "/etc/radon/env"
        # By path, so the env-parity and catalog-parity walkers resolve it.
        assert svc["execstart"] == (
            "/home/radon/radon/.venv/bin/python "
            "/home/radon/radon/scripts/research/marketdesk_job.py"
        )
        # Bounded under the 300s cadence so a hung cycle cannot freeze its timer.
        assert int(svc["timeoutstartsec"]) == 270

    def test_unit_declares_research_env(self, services_dir):
        lines = (services_dir / "radon-marketdesk.service").read_text().splitlines()
        assert "Environment=PYTHONPATH=/home/radon/radon/scripts" in lines
        assert "Environment=RADON_RESEARCH_DIR=/var/lib/radon/research" in lines

    def test_start_limit_counts_healthy_five_minute_starts(self, unit):
        u = unit("radon-marketdesk.service")["Unit"]
        assert int(u["startlimitintervalsec"]) == 1800
        assert int(u["startlimitburst"]) == 10

    def test_timer_fires_every_five_minutes_off_the_herd(self, unit):
        timer = unit("radon-marketdesk.timer")["Timer"]
        assert timer["oncalendar"] == "*:04/5:41"
        assert timer["accuracysec"] == "1s"
        assert timer["persistent"] == "false"
        assert timer.get("unit", "radon-marketdesk.service") == "radon-marketdesk.service"

    def test_runs_in_the_container_that_owns_the_private_bind(self, services_dir):
        dropin = (services_dir / "radon-marketdesk.service.d" / "runtime-container.conf").read_text()
        lines = dropin.splitlines()
        assert "Type=oneshot" in lines
        assert "User=root" in lines
        assert "Environment=RADON_RUNTIME=container" in lines
        assert "ExecStart=" in lines
        assert "ExecStart=/usr/local/sbin/radon-app-runtime run %n" in lines
        assert "ExecStop=/usr/local/sbin/radon-app-runtime halt %n 30" in lines
        assert "ExecStopPost=/usr/local/sbin/radon-app-runtime stop %n" in lines


class TestDbRetention:
    """R2: keep-latest sweep for append-only scan tables."""

    def test_oneshot_with_timeout(self, unit):
        svc = unit("radon-db-retention.service")["Service"]
        assert svc["type"] == "oneshot"
        assert int(svc["timeoutstartsec"]) >= 10000
        assert "db_retention_sweep.py" in svc["execstart"]

    def test_timer_after_archive_window(self, unit):
        timer = unit("radon-db-retention.timer")["Timer"]
        assert "08:10" in timer["oncalendar"]
        assert timer.get("persistent") == "true"


class TestOiChanges:
    """P3: market-wide OI-changes oneshot 3x per RTH day."""

    def test_oneshot_with_timeout_and_env(self, unit, services_dir):
        svc = unit("radon-oi-changes.service")["Service"]
        assert svc["type"] == "oneshot"
        assert svc["user"] == "radon"
        assert svc["timeoutstartsec"] == "180"
        assert svc["environmentfile"] == ENV_FILE_PATH
        assert svc["workingdirectory"] == "/home/radon/radon"
        assert "run_oi_changes_refresh.sh" in svc["execstart"]

    def test_timer_three_rth_slots(self, unit, services_dir):
        timer = unit("radon-oi-changes.timer")["Timer"]
        assert timer.get("persistent") == "true"
        assert "Mon..Fri" in timer.get("oncalendar", "")
        raw = (services_dir / "radon-oi-changes.timer").read_text()
        assert "14:00:00 UTC" in raw
        assert "17:00:00 UTC" in raw
        assert "20:00:00 UTC" in raw


class TestSignalsRefresh:
    """The dashboard's "Top candidates" scans need an RTH cadence of their own.

    Both scans shipped with a FastAPI endpoint and no caller, so the panel
    served whatever snapshot a human had last triggered by hand.
    """

    def test_oneshot_with_timeout(self, unit):
        svc = unit("radon-signals-refresh.service")["Service"]
        assert svc["type"] == "oneshot"
        assert svc["environmentfile"] == ENV_FILE_PATH
        assert svc["workingdirectory"] == "/home/radon/radon"
        assert "run_signals_refresh.sh" in svc["execstart"]
        assert "RADON_SIGNALS_SCAN_TIMEOUT=490" in svc.get("environment", "")
        # Sequential POSTs must outlive FastAPI's theta 420s + strength 480s
        # children (curl -m 490 each). A 450s unit cap SIGTERMs a live
        # first scan and pages; the hourly timer gap is 3600s.
        budget = int(svc["timeoutstartsec"])
        assert budget >= 980
        assert budget <= 1800

    def test_timer_covers_et_trading_hours_only(self, unit, services_dir):
        timer = unit("radon-signals-refresh.timer")["Timer"]
        raw = (services_dir / "radon-signals-refresh.timer").read_text()
        oncalendar = timer.get("oncalendar", "")
        assert "Mon..Fri" in oncalendar
        # R-170: minute :05, not :00 — radon-garch (14:00 UTC) and radon-leap
        # (10:00 ET) both land in the 14:00 UTC minute and each hold one of
        # the three general-lane subprocess slots for up to an hour, so two
        # signals scans deterministically contended for the last one.
        assert "09..16:05:00 America/New_York" in raw
        assert ":00,15,30,45" not in raw
        assert "America/New_York" in raw
        assert timer.get("persistent") == "false"


class TestFlowRefresh:
    """Laptop data-refresh is unloaded. These tabs need a VPS hourly producer."""

    def test_oneshot_with_timeout(self, unit, services_dir):
        svc = unit("radon-flow-refresh.service")["Service"]
        raw = (services_dir / "radon-flow-refresh.service").read_text()
        assert svc["type"] == "oneshot"
        assert svc["environmentfile"] == ENV_FILE_PATH
        assert "run_flow_refresh.sh" in svc["execstart"]
        assert int(svc["timeoutstartsec"]) <= 600
        assert "RADON_UW_CALLER=flow-refresh" in raw
        # R-265: the SuccessExitStatus mapping is deliberately GONE. Its
        # stated purpose — keeping a leaked SHED_EXIT=75 out of `failed` —
        # was already covered by the wrapper remapping an all-shed run to
        # exit 0, and 75 is EX_TEMPFAIL generally, so the mapping also made a
        # permanently shedding unit (itself the incident) indistinguishable
        # from a clean run in `systemctl is-failed`. The wrapper writes a
        # `flow-refresh` service_health row on the shed path instead. The
        # original intent is still asserted, one line down.
        assert svc.get("successexitstatus") is None
        assert "exit 0" in (
            pathlib.Path(__file__).resolve().parents[2]
            / "scripts" / "run_flow_refresh.sh"
        ).read_text(encoding="utf-8"), "the wrapper must still remap an all-shed run"

    def test_timer_is_hourly_et(self, unit, services_dir):
        raw = (services_dir / "radon-flow-refresh.timer").read_text()
        assert "Mon..Fri" in raw
        assert "09..16:00:00 America/New_York" in raw
        assert ":00,15,30,45" not in raw
        timer = unit("radon-flow-refresh.timer")["Timer"]
        assert timer.get("persistent") == "false"


class TestNoPrivilegedExecPrefixes:
    def test_no_exec_line_uses_full_privilege_prefix(self, services_dir):
        # An Exec*=+/! prefix runs the command as full root outside the unit's
        # sandbox; directory provisioning belongs to StateDirectory= or a
        # root-side installer that refuses symlinks.
        import re

        for path in sorted(services_dir.glob("*.service")):
            for line in path.read_text(encoding="utf-8").splitlines():
                if re.match(r"^Exec[A-Za-z]+=\s*[+!]", line):
                    raise AssertionError(f"{path.name}: privileged Exec prefix forbidden: {line}")


class TestSecurityRemediationSchedules:
    def test_api_migration_timeout_requires_verified_current_schema(self, services_dir):
        raw = (services_dir / "radon-api.service").read_text()
        pre = next(line for line in raw.splitlines() if line.startswith("ExecStartPre="))
        assert "timeout 30" in pre
        assert '"$rc" -eq 124' not in pre

    def test_cta_timer_is_explicit_utc(self, services_dir):
        raw = (services_dir / "radon-cta-sync.timer").read_text()
        calendars = [line for line in raw.splitlines() if line.startswith("OnCalendar=")]
        assert calendars and all(line.endswith(" UTC") for line in calendars)

    def test_leap_timer_runs_at_ten_et_across_dst(self, services_dir):
        raw = (services_dir / "radon-leap.timer").read_text()
        assert "10:00:00 America/New_York" in raw

    def test_signals_timer_has_explicit_timezone(self, services_dir):
        raw = (services_dir / "radon-signals-refresh.timer").read_text()
        assert "America/New_York" in raw

    def test_database_maintenance_units_share_serialization_lock(self, services_dir):
        names = (
            "radon-portfolio-archive.service",
            "radon-db-retention.service",
            "radon-db-backup.service",
        )
        execs = [parse_unit_file(services_dir / name)["Service"]["execstart"] for name in names]
        assert all("flock" in value for value in execs)
        lock_paths = [value.split("flock", 1)[1].split()[1] for value in execs]
        assert len(set(lock_paths)) == 1

    def test_db_maintenance_flock_loser_defers_instead_of_failing(self, unit):
        """R-067: the /run/lock/radon-db-maintenance.lock loser must defer to
        its next timer slot, not enter failed.

        Every peer's TimeoutStartSec exceeds the 7500s flock wait, so a
        long-holding peer used to time the waiter's flock out -> exit 1 ->
        Result=failed -> P1 page for pure lock contention. flock -E 75
        (EX_TEMPFAIL) + SuccessExitStatus=75 turns the lock-timeout into a
        clean deferral; the job's own service_health window (48h) still
        surfaces persistent deferral.
        """
        for name in (
            "radon-db-backup.service",
            "radon-db-retention.service",
            "radon-portfolio-archive.service",
        ):
            svc = unit(name)["Service"]
            assert "-E 75" in svc["execstart"], (
                f"{name}: flock needs -E 75 so a lock timeout is "
                "distinguishable from the job's own failure"
            )
            assert svc.get("successexitstatus") == "75", (
                f"{name}: SuccessExitStatus=75 must mark the lock-timeout "
                "deferral as success (unit ends inactive, not failed)"
            )

    def test_db_maintenance_lock_wait_leaves_full_work_budget(self, unit):
        """R-067: acquiring the lock late must not eat the work budget.

        TimeoutStartSec has to cover the full flock wait PLUS the job's own
        work ceiling, otherwise a waiter that wins the lock near the end of
        its wait is killed mid-work.
        """
        work_budgets = {
            "radon-db-backup.service": 12000,
            "radon-db-retention.service": 10000,
            "radon-portfolio-archive.service": 8000,
        }
        for name, work in work_budgets.items():
            svc = unit(name)["Service"]
            wait = int(svc["execstart"].split("-w", 1)[1].split()[0])
            assert int(svc["timeoutstartsec"]) >= wait + work, (
                f"{name}: TimeoutStartSec must be >= flock wait ({wait}s) "
                f"+ work budget ({work}s)"
            )

    def test_one_minute_skew_timer_does_not_trip_start_limit(self, unit):
        assert int(unit("radon-skew.service")["Unit"]["startlimitburst"]) >= 10

    def test_private_services_use_restrictive_umask(self, unit):
        for name in ("radon-db-backup.service", "radon-monitor.service", "radon-newsfeed.service"):
            assert unit(name)["Service"]["umask"] == "0077"

    def test_health_service_has_resource_ceilings(self, unit):
        service = unit("radon-health.service")["Service"]
        assert int(service["tasksmax"]) <= 64
        assert service["memorymax"]

    def test_nextjs_db_watchdog_has_no_recursive_root_chown(self, services_dir):
        raw = (services_dir / "radon-nextjs-db-watchdog.service").read_text()
        assert "chown -R" not in raw
        assert "StateDirectory=" in raw

    def test_cta_timeout_covers_retry_envelope(self, unit):
        # 2 * FETCH_TIMEOUT_S(720) + 120s backoff = 1560; 240s cleanup slack.
        assert int(unit("radon-cta-sync.service")["Service"]["timeoutstartsec"]) >= 1800

    def test_cta_sync_documents_vision_cascade_order(self, services_dir):
        raw = (services_dir / "radon-cta-sync.service").read_text()
        assert (
            "antigravity -> anthropic -> grok -> cursor -> codex -> nvidia -> cerebras"
            in raw
        )

    def test_leap_fallback_uses_venv_and_has_time_budget(self, unit):
        service = unit("radon-leap.service")["Service"]
        assert "/home/radon/radon/.venv/bin/python" in service.get("environment", "")
        assert int(service["timeoutstartsec"]) >= 660


class TestSkew:
    """SKEW publishes provisional intraday snapshots during RTH."""

    def test_timer_runs_every_five_minutes_across_both_et_dst_windows(self, unit, services_dir):
        timer = unit("radon-skew.timer")["Timer"]
        raw = (services_dir / "radon-skew.timer").read_text()
        rth = next(
            line.split("=", 1)[1].strip()
            for line in raw.splitlines()
            if line.strip().startswith("OnCalendar=") and "13..21" in line
        )
        assert "Mon..Fri *-*-* 13..21:00,05,10,15,20,25,30,35,40,45,50,55" in rth
        assert "UTC" in rth
        assert ":*:00" not in rth
        assert not any(
            part.count(":") == 2 and part.split(":")[1] == "*"
            for part in rth.split()
        )
        assert "*-*-* 21:45:00 UTC" in raw
        assert timer.get("persistent") == "false"



class TestSkew2d:
    """R-066: the derived skew2d job must survive a parked parent.

    Requires=radon-skew.service makes a parent parked by its own
    StartLimitBurst brake fail every 21:50 UTC skew2d fire with a
    dependency error. Wants= keeps the start-attempt ordering without
    hard-failing the child when the parent cannot be started.
    """

    def test_parent_dependency_is_wants_not_requires(self, unit):
        u = unit("radon-skew2d.service")["Unit"]
        assert "radon-skew.service" in u.get("wants", ""), (
            "radon-skew2d.service must Wants= its parent so a parked "
            "radon-skew cannot dependency-fail the derived job"
        )
        assert "radon-skew.service" not in u.get("requires", "")
        assert "radon-skew.service" in u["after"]


class TestMediaBackup:
    """Nightly media.radon.run tree backup to B2 (prefix media/)."""

    def test_oneshot_with_timeout(self, unit):
        svc = unit("radon-media-backup.service")["Service"]
        assert svc["type"] == "oneshot"
        assert svc["timeoutstartsec"] == "3600"
        assert "media_backup.py" in svc["execstart"]
        assert svc["user"] == "radon"
        assert "/etc/radon/env" in svc["environmentfile"]
        assert "RADON_MEDIA_DIR" in svc.get("environment", "")

    def test_timer_after_db_backup(self, unit):
        timer = unit("radon-media-backup.timer")["Timer"]
        assert "10:15" in timer["oncalendar"]
        assert timer.get("persistent") == "true"


class TestAPI:
    FILENAME = "radon-api.service"

    def test_type_simple_restart_always(self, unit):
        svc = unit(self.FILENAME)["Service"]
        assert svc["type"] == "simple"
        assert svc["restart"] == "always"
        assert svc["restartsec"] == "5"

    def test_depends_on_ib_gateway(self, unit):
        u = unit(self.FILENAME)["Unit"]
        # Ordering only: Wants/Requires would pull Gateway under the deploy
        # lock or cascade-stop the control plane when Gateway is deliberately
        # stopped for 2FA recovery.
        assert "radon-ib-gateway.service" in u["after"]
        assert "radon-ib-gateway.service" not in u.get("wants", "")
        assert "radon-ib-gateway.service" not in u.get("requires", "")

    def test_exec_start_uvicorn_host_port(self, unit):
        svc = unit(self.FILENAME)["Service"]
        assert "uvicorn" in svc["execstart"]
        assert "--host 0.0.0.0" in svc["execstart"]
        assert "--forwarded-allow-ips 127.0.0.1" in svc["execstart"]
        assert "--port 8321" in svc["execstart"]

    def test_environment_file(self, unit):
        svc = unit(self.FILENAME)["Service"]
        assert svc["environmentfile"] == ENV_FILE_PATH

    def test_loads_encrypted_secret_store_key(self, unit):
        svc = unit(self.FILENAME)["Service"]
        assert svc["loadcredentialencrypted"] == (
            "radon-secret-store-key:"
            "/etc/credstore.encrypted/radon-secret-store-key"
        )

    def test_host_and_container_modes_share_persistent_store_path(
        self, services_dir
    ):
        lines = (services_dir / self.FILENAME).read_text(encoding="utf-8").splitlines()
        assert (
            "Environment=RADON_SECRET_STORE_PATH="
            "/home/radon/radon/data/secret_store/secrets.db"
        ) in lines


# ---------------------------------------------------------------------------
# radon-nextjs.service
# ---------------------------------------------------------------------------


class TestNextJS:
    FILENAME = "radon-nextjs.service"

    def test_working_directory(self, unit):
        svc = unit(self.FILENAME)["Service"]
        assert svc["workingdirectory"] == "/home/radon/radon/web"

    def test_exec_start_npm_run_start(self, unit):
        svc = unit(self.FILENAME)["Service"]
        assert "npm run start" in svc["execstart"]

    def test_restart_always(self, unit):
        svc = unit(self.FILENAME)["Service"]
        assert svc["restart"] == "always"


# ---------------------------------------------------------------------------
# radon-relay.service
# ---------------------------------------------------------------------------


class TestRelay:
    FILENAME = "radon-relay.service"

    def test_depends_on_ib_gateway(self, unit):
        u = unit(self.FILENAME)["Unit"]
        assert "radon-ib-gateway.service" in u["after"]
        assert "partof" not in u
        assert "radon-ib-gateway.service" not in u.get("requires", "")
        assert "radon-ib-gateway.service" not in u.get("wants", "")

    def test_exec_start_node_relay(self, unit):
        svc = unit(self.FILENAME)["Service"]
        assert "node" in svc["execstart"]
        assert "scripts/ib_realtime_server.js" in svc["execstart"]


# ---------------------------------------------------------------------------
# radon-monitor.service
# ---------------------------------------------------------------------------


class TestMonitor:
    FILENAME = "radon-monitor.service"

    def test_depends_on_ib_gateway_and_api(self, unit):
        u = unit(self.FILENAME)["Unit"]
        assert "radon-ib-gateway.service" in u["after"]
        assert "radon-api.service" in u["after"]
        assert "partof" not in u

    def test_restart_sec_longer(self, unit):
        svc = unit(self.FILENAME)["Service"]
        assert svc["restartsec"] == "10"

    def test_exec_start_monitor_daemon(self, unit):
        svc = unit(self.FILENAME)["Service"]
        assert "python -m scripts.monitor_daemon.run" in svc["execstart"]


# ---------------------------------------------------------------------------
# radon-refresh.service
# ---------------------------------------------------------------------------


class TestTimerOneshotExecutionBounds:
    """Timer-owned scans need a terminal systemd boundary.

    The breadth and VCG endpoints each cap their scan child at 120 seconds;
    their wrapper has a 130-second HTTP deadline plus a direct fallback, so a
    240-second service ceiling leaves normal-path room while releasing the
    five-minute timer before its next slot. ``data_refresh`` runs cri at
    180s plus vcg/gex at 120s each (sum 420s), so 480 seconds preserves that
    documented budget and still leaves seven minutes for the next 15-minute
    cadence.
    """

    EXECUTION_CAPS = {
        "radon-breadth.service": (240, 300),
        "radon-vcg-refresh.service": (240, 300),
        "radon-refresh.service": (480, 900),
    }

    @pytest.mark.parametrize(("filename", "cap_seconds", "period_seconds"), [
        (filename, cap_seconds, period_seconds)
        for filename, (cap_seconds, period_seconds) in EXECUTION_CAPS.items()
    ])
    def test_timer_oneshot_has_finite_execution_cap(
        self, unit, filename, cap_seconds, period_seconds
    ):
        svc = unit(filename)["Service"]
        assert svc["type"] == "oneshot"
        assert svc["timeoutstartsec"] == str(cap_seconds)
        assert cap_seconds < period_seconds, (
            f"{filename} timeout must release before its next timer slot"
        )


class TestRefresh:
    FILENAME = "radon-refresh.service"

    def test_type_oneshot(self, unit):
        svc = unit(self.FILENAME)["Service"]
        assert svc["type"] == "oneshot"

    def test_no_restart(self, unit):
        svc = unit(self.FILENAME)["Service"]
        assert "restart" not in svc

    def test_no_install_section(self, unit):
        cfg = unit(self.FILENAME)
        assert "Install" not in cfg


# ---------------------------------------------------------------------------
# radon-refresh.timer
# ---------------------------------------------------------------------------


class TestRefreshTimer:
    FILENAME = "radon-refresh.timer"

    def test_on_calendar_market_hours(self, unit):
        timer = unit(self.FILENAME)["Timer"]
        value = timer["oncalendar"]
        assert "Mon..Fri" in value
        # Must be restricted to the ET trading-hours UTC window (13..21), not
        # firing 24h overnight (the old `Mon..Fri *:0/15` churned data_refresh
        # all night). Guard against a regression back to all-day.
        assert "13..21" in value, f"radon-refresh.timer must gate to trading hours, got: {value}"

    def test_persistent(self, unit):
        timer = unit(self.FILENAME)["Timer"]
        # High-frequency timers stay non-persistent so a reboot or deploy does
        # not stampede a backlog of catch-up runs.
        assert timer["persistent"] == "false"

    def test_wanted_by_timers_target(self, unit):
        install = unit(self.FILENAME)["Install"]
        assert install["wantedby"] == "timers.target"


# ---------------------------------------------------------------------------
# radon-watchdog-* units
# ---------------------------------------------------------------------------


WATCHDOG_BUCKETS = ["intraday", "continuous", "daily", "error"]


class TestWatchdogServices:
    """Each bucket has a matching .service + .timer pair."""

    @pytest.mark.parametrize("bucket", WATCHDOG_BUCKETS)
    def test_service_type_oneshot(self, unit, bucket):
        svc = unit(f"radon-watchdog-{bucket}.service")["Service"]
        assert svc["type"] == "oneshot"

    @pytest.mark.parametrize("bucket", WATCHDOG_BUCKETS)
    def test_service_runs_as_radon(self, unit, bucket):
        svc = unit(f"radon-watchdog-{bucket}.service")["Service"]
        assert svc["user"] == "radon"

    @pytest.mark.parametrize("bucket", WATCHDOG_BUCKETS)
    def test_service_uses_project_venv(self, unit, bucket):
        svc = unit(f"radon-watchdog-{bucket}.service")["Service"]
        assert "/home/radon/radon/.venv/bin/python" in svc["execstart"]

    @pytest.mark.parametrize("bucket", WATCHDOG_BUCKETS)
    def test_service_invokes_watchdog_module(self, unit, bucket):
        svc = unit(f"radon-watchdog-{bucket}.service")["Service"]
        assert "scripts.watchdog" in svc["execstart"]
        assert f"--bucket {bucket}" in svc["execstart"]

    @pytest.mark.parametrize("bucket", WATCHDOG_BUCKETS)
    def test_service_uses_shared_env_file(self, unit, bucket):
        svc = unit(f"radon-watchdog-{bucket}.service")["Service"]
        assert svc["environmentfile"] == ENV_FILE_PATH

    @pytest.mark.parametrize("bucket", WATCHDOG_BUCKETS)
    def test_timer_requires_matching_service(self, unit, bucket):
        # Timers associate by basename with their matching service unit; an
        # explicit Requires would cascade-stop the timer when a oneshot fails.
        timer_unit = unit(f"radon-watchdog-{bucket}.timer")
        assert "Timer" in timer_unit
        assert unit(f"radon-watchdog-{bucket}.service")["Service"]["type"] == "oneshot"
        assert f"radon-watchdog-{bucket}.service" not in timer_unit["Unit"].get("requires", "")

    @pytest.mark.parametrize("bucket", WATCHDOG_BUCKETS)
    def test_timer_persistent(self, unit, bucket):
        timer = unit(f"radon-watchdog-{bucket}.timer")["Timer"]
        assert timer["persistent"] == "false"

    def test_intraday_timer_gated_to_weekday_trading_hours(self, unit):
        timer = unit("radon-watchdog-intraday.timer")["Timer"]
        # 13..21:00 UTC mirrors radon-vcg-refresh.timer.
        assert "Mon..Fri" in timer["oncalendar"]
        assert "13..21" in timer["oncalendar"]

    def test_continuous_timer_runs_every_5min_24_7(self, unit):
        timer = unit("radon-watchdog-continuous.timer")["Timer"]
        # No Mon..Fri gate, fires around the clock.
        assert "Mon..Fri" not in timer["oncalendar"]
        assert "00,05,10,15,20,25,30,35,40,45,50,55" in timer["oncalendar"]

    def test_daily_timer_runs_hourly(self, unit):
        timer = unit("radon-watchdog-daily.timer")["Timer"]
        assert timer["oncalendar"] == "*-*-* *:00"

    def test_error_timer_runs_every_5min_24_7(self, unit):
        timer = unit("radon-watchdog-error.timer")["Timer"]
        assert "Mon..Fri" not in timer["oncalendar"]
        assert "00,05,10,15,20,25,30,35,40,45,50,55" in timer["oncalendar"]


# ---------------------------------------------------------------------------
# Cross-cutting tests
# ---------------------------------------------------------------------------


class TestCrossCutting:

    @pytest.mark.parametrize("filename", LONG_RUNNING_SERVICES)
    def test_long_running_services_restart_always(self, unit, filename):
        svc = unit(filename)["Service"]
        # `always` for the core daemons; `on-failure` is the deliberate
        # choice for radon-newsfeed (CLAUDE.md: "RestartSec=30" prevents
        # rapid login-throttle loops on themarketear after auth failure).
        assert svc["restart"] in {"always", "on-failure"}, (
            f"{filename} has Restart={svc['restart']}; expected always or on-failure"
        )

    def test_all_environment_files_point_to_same_path(self, all_units):
        for name, cfg in all_units.items():
            if "Service" not in cfg:
                continue
            env_file = cfg["Service"].get("environmentfile")
            if env_file is None:
                continue
            if name in STRIPPED_ENV_SERVICES:
                assert env_file.lstrip("-") == STRIPPED_ENV_SERVICES[name], (
                    f"{name} must not load production secrets; "
                    f"got EnvironmentFile={env_file}"
                )
                continue
            assert env_file == ENV_FILE_PATH, (
                f"{name} has EnvironmentFile={env_file}, expected {ENV_FILE_PATH}"
            )

    @pytest.mark.parametrize("filename", IB_GATEWAY_DEPENDENTS)
    def test_ib_gateway_dependents_use_ordering_and_intentional_strength(self, unit, filename):
        u = unit(filename)["Unit"]
        assert "radon-ib-gateway.service" in u.get("after", "")
        # Deploy-lock safety: no Wants/Requires on Gateway from app units.
        # Pulling Gateway during a locked deploy restarts the container under
        # contention; cascading stops black out recovery surfaces.
        assert "radon-ib-gateway.service" not in u.get("wants", "")
        assert "radon-ib-gateway.service" not in u.get("requires", "")
def test_api_migration_transport_stall_is_bounded_without_masking_errors(services_dir):
    service = (services_dir / "radon-api.service").read_text()
    command = next(line for line in service.splitlines() if line.startswith("ExecStartPre="))
    assert "/usr/bin/timeout 30" in command
    assert '"$rc" -eq 124' not in command
    assert "migrate.py --boot" in command


class TestBpiScanBudget:
    """Weekday evenings the entire ~2,600-member universe is one session
    stale, so radon-bpi's "incremental" run is a full-universe refetch
    (~35-45 min with Yahoo courtesy sleeps). TimeoutStartSec=1200 killed
    the 2026-07-27 run mid-SPX (Result=timeout, watchdog paged); the
    budget must cover a full sweep with headroom. 2026-08-24: 6900s still
    SIGTERM'd a tarpitted RUT spark — the process now self-limits at
    SWEEP_BUDGET_S=6600; this TimeoutStartSec must not rise (R-071)."""

    def test_service_start_budget_covers_full_universe_sweep(self, unit):
        svc = unit("radon-bpi.service")["Service"]
        assert int(svc["timeoutstartsec"]) >= 3600

    def test_timer_has_evening_and_catchup_passes(self, unit, services_dir):
        raw = (services_dir / "radon-bpi.timer").read_text()
        assert "Mon..Fri *-*-* 21:30:00 UTC" in raw
        assert "Mon..Fri *-*-* 23:30:00 UTC" in raw
        assert "Tue..Sat *-*-* 11:00:00 UTC" in raw

    def test_start_budget_ends_before_the_2330_catchup_fire(self, unit):
        """R-071: a still-activating oneshot swallows its own timer fires.

        The 23:30 UTC catch-up exists precisely to recover a lagging 21:30
        run, but TimeoutStartSec=9000 (150 min) let a slow/tarpitted 21:30
        run still be activating at 23:30, so systemd dropped the catch-up
        fire on the floor. The budget must end before the 7200s inter-fire
        gap, worst-compressed by RandomizedDelaySec=120 on the first fire
        (7200 - 120 = 7080s), while still covering the worst measured
        tarpitted sweep (105 min = 6300s from the 2026-07-27 follow-up).
        """
        svc = unit("radon-bpi.service")["Service"]
        budget = int(svc["timeoutstartsec"])
        assert budget <= 7200 - 120, (
            "radon-bpi TimeoutStartSec must end before the 23:30 UTC "
            "catch-up fire (21:30 fire delayed up to RandomizedDelaySec=120)"
        )
        assert budget >= 6300, (
            "budget must still cover the worst measured tarpitted sweep"
        )


class TestDivyieldScanBudget:
    """Daily 22:40 UTC Yahoo constituent sweep. TimeoutStartSec=900 killed
    the 2026-08-24 run (Result=timeout, NRestarts=0) while Yahoo v8 was
    ~20s/chart: 503 tickers / 6 workers needs ~28 min. The start budget
    must cover that tarpit plus one in-flight FETCH_TIMEOUT_S, and still
    end long before the next calendar fire (24h)."""

    def test_service_start_budget_covers_tarpitted_yahoo_sweep(self, unit):
        svc = unit("radon-divyield.service")["Service"]
        assert svc["type"] == "oneshot"
        assert int(svc["timeoutstartsec"]) >= 2100

    def test_start_budget_ends_before_the_next_calendar_fire(self, unit):
        svc = unit("radon-divyield.service")["Service"]
        assert int(svc["timeoutstartsec"]) <= 3600


class TestMaRatioScanBudget:
    """Daily 16:20 ET SPX member-close sweep for the MA RATIO tab. The
    script self-limits at SWEEP_BUDGET_S=1500 (an SPX-only universe, one
    fifth of bpi's), so the start budget covers that plus one in-flight
    FETCH_TIMEOUT_S and persist slack — the divyield precedent, not bpi's
    three-index 6900s budget. Nesting is pinned in
    scripts/tests/test_ma_ratio.py::TestSweepBudget."""

    def test_service_start_budget_covers_the_spx_sweep(self, unit):
        svc = unit("radon-ma-ratio.service")["Service"]
        assert svc["type"] == "oneshot"
        assert int(svc["timeoutstartsec"]) >= 2100

    def test_start_budget_ends_before_the_next_calendar_fire(self, unit):
        svc = unit("radon-ma-ratio.service")["Service"]
        assert int(svc["timeoutstartsec"]) <= 3600


class TestRsiOversoldScanBudget:
    """Daily 16:40 ET SPX member-close sweep for the RSI OVERSOLD tab.
    Same SPX-only budget as ma-ratio. Nesting is pinned in
    scripts/tests/test_rsi_oversold.py::TestSweepBudget."""

    def test_service_start_budget_covers_the_spx_sweep(self, unit):
        svc = unit("radon-rsi-oversold.service")["Service"]
        assert svc["type"] == "oneshot"
        assert int(svc["timeoutstartsec"]) >= 2100

    def test_start_budget_ends_before_the_next_calendar_fire(self, unit):
        svc = unit("radon-rsi-oversold.service")["Service"]
        assert int(svc["timeoutstartsec"]) <= 3600


class TestEquiblesAtsScanBudget:
    """Weekly Tue 09:15 UTC Equibles ATS venue-share walk. TimeoutStartSec=900
    killed the 2026-09-01 run (Result=timeout, NRestarts=0, CPU 734ms) while
    Equibles HTTPS tarpitted the Session. The process now self-limits the
    walk at SWEEP_BUDGET_S=780 and the following Turso persist at
    PERSIST_BUDGET_S (hrana, not sync libsql: 2026-09-22 the sweep budget
    fired and the GIL-holding upsert was still running at SIGTERM). This
    TimeoutStartSec must cover that sweep plus one in-flight
    TICKER_FETCH_BUDGET_S=90 and still end long before the next calendar
    fire (7d). Nesting is pinned in
    test_equibles_ats_venue_share.py::TestSweepBudget and TestPersistBudget."""

    def test_service_is_oneshot_with_start_timeout(self, unit):
        svc = unit("radon-equibles-ats.service")["Service"]
        assert svc["type"] == "oneshot"
        assert int(svc["timeoutstartsec"]) == 900

    def test_start_budget_ends_before_the_next_calendar_fire(self, unit):
        svc = unit("radon-equibles-ats.service")["Service"]
        # Next fire is seven days out; keep the oneshot well under a day so a
        # hung run cannot swallow the following Tuesday.
        assert int(svc["timeoutstartsec"]) <= 3600


class TestEquiblesFilingsScanBudget:
    """Daily 10:00 UTC Equibles filing-forensics walk. TimeoutStartSec=900
    killed the 2026-09-01 run (Result=timeout, NRestarts=0, ExecMainStatus=15,
    10:03:53Z → 10:18:54Z) while Equibles HTTPS tarpitted the Session. The
    process now self-limits at SWEEP_BUDGET_S=780; this TimeoutStartSec must
    cover that budget plus one in-flight TICKER_FETCH_BUDGET_S=90 and still
    end long before the next calendar fire (24h). Nesting is pinned in
    test_equibles_filing_forensics.py::TestSweepBudget."""

    def test_service_is_oneshot_with_start_timeout(self, unit):
        svc = unit("radon-equibles-filings.service")["Service"]
        assert svc["type"] == "oneshot"
        assert int(svc["timeoutstartsec"]) == 900

    def test_start_budget_ends_before_the_next_calendar_fire(self, unit):
        svc = unit("radon-equibles-filings.service")["Service"]
        # Next fire is a day out; keep the oneshot well under a day so a
        # hung run cannot swallow tomorrow's 10:00 UTC slot.
        assert int(svc["timeoutstartsec"]) <= 3600


class TestLeapGarchScanBudget:
    """Index-universe LEAP/GARCH scans need an hour-scale FastAPI budget
    (3600s) plus systemd headroom so TimeoutStartSec does not kill the
    oneshot mid-sweep."""

    @pytest.mark.parametrize("unit_name", ["radon-leap.service", "radon-garch.service"])
    def test_service_start_budget_covers_index_universe_scan(self, unit, unit_name):
        svc = unit(unit_name)["Service"]
        assert int(svc["timeoutstartsec"]) >= 3900


class TestFlexPull:
    """sFTP puller. Empty outgoing is ok skip, not a page."""

    def test_oneshot_stripped_env_and_timeout(self, unit):
        svc = unit("radon-flex-pull.service")["Service"]
        assert svc["type"] == "oneshot"
        assert int(svc["timeoutstartsec"]) >= 900
        assert svc["environmentfile"].lstrip("-") == STRIPPED_ENV_SERVICES["radon-flex-pull.service"]
        assert "/etc/radon/env" not in svc["environmentfile"]
        assert "flex_sftp_pull.py" in svc["execstart"]
        hidden = svc.get("inaccessiblepaths", "")
        assert "/etc/radon/env" in hidden
        assert svc.get("protecthome") == "read-only"
        assert svc.get("statedirectory") == "radon/flex-inbox"
        assert svc.get("statedirectorymode") == "0700"
        rw = svc.get("readwritepaths", "")
        assert "/var/lib/radon/flex-inbox" in rw
        assert "/var/lib/radon/flex-secrets" in rw
        assert "/home/radon/radon/data" in rw

    def test_journal_and_portfolio_stay_read_only(self, unit):
        # F20260913-D03: ingest legitimately atomic-writes sibling caches in
        # data/ (performance.json, cash_flows.json, nav caches), so the dir
        # grant stays -- but this unit must never be able to rewrite the
        # append-only journal or the portfolio file.
        svc = unit("radon-flex-pull.service")["Service"]
        ro = svc.get("readonlypaths", "")
        assert "/home/radon/radon/data/trade_log.json" in ro
        assert "/home/radon/radon/data/portfolio.json" in ro

    def test_timer_is_morning_after_with_empty_dir_retry(self, services_dir):
        text = (services_dir / "radon-flex-pull.timer").read_text()
        assert "OnCalendar=Tue..Sat *-*-* 07:30:00 America/New_York" in text
        assert "OnCalendar=Tue..Sat *-*-* 08:30:00 America/New_York" in text

    def test_on_auto_sync_allowlist(self):
        allowlist = Path(__file__).resolve().parent.parent / "config" / "auto-sync-units.txt"
        text = allowlist.read_text()
        assert "radon-flex-pull.service" in text
        assert "radon-flex-pull.timer" in text


class TestFlexPullScanBudget:
    """Tue..Sat 07:30 ET sFTP pull. TimeoutStartSec=120 killed the 2026-09-15
    run (Result=timeout, NRestarts=0, 11:30:01Z → 11:32:01Z) while ingesting
    a multi-statement catch-up (24 remote files, perf_twr ~60s each). The
    process now self-limits at SWEEP_BUDGET_S=780; this TimeoutStartSec must
    cover that budget plus one in-flight INGEST_HEADROOM_S and still end
    before the 08:30 ET retry. Nesting is pinned in
    test_flex_pull_ingest_timeout.py::TestSweepBudget."""

    def test_service_is_oneshot_with_start_timeout(self, unit):
        svc = unit("radon-flex-pull.service")["Service"]
        assert svc["type"] == "oneshot"
        assert int(svc["timeoutstartsec"]) == 900

    def test_start_budget_ends_before_the_retry_fire(self, unit):
        svc = unit("radon-flex-pull.service")["Service"]
        assert int(svc["timeoutstartsec"]) < 3600


class TestGrokPageResponder:
    """Dedicated clone + stripped env. Never the live checkout."""

    def test_oneshot_budget_covers_grok(self, unit):
        svc = unit("radon-grok-page-responder.service")["Service"]
        assert svc["type"] == "oneshot"
        assert int(svc["timeoutstartsec"]) >= 3900
        assert svc["workingdirectory"] == "/home/radon/radon-page-responder"
        assert svc["environmentfile"] == STRIPPED_ENV_SERVICES["radon-grok-page-responder.service"]
        assert "radon-cloud/.env" not in svc["environmentfile"]
        assert "grok_page_responder.py" in svc["execstart"]
        assert "/home/radon/radon/.venv" not in svc["execstart"]

    def test_cannot_reach_docker_or_deploy_root(self, unit):
        svc = unit("radon-grok-page-responder.service")["Service"]
        hidden = svc.get("inaccessiblepaths", "")
        assert "docker.sock" in hidden
        assert "radon-deploy-root" in hidden

    def test_timer_fires_after_idle(self, unit):
        timer = unit("radon-grok-page-responder.timer")["Timer"]
        assert timer["onunitinactivesec"] == "30"
        assert timer["persistent"] == "false"


class TestIncidentWatchdog:
    """Endpoint/body/deploy prober writing data/incidents artifacts.

    Alert/restart policy stays with scripts/watchdog and the tier-3 external
    probe — this unit only collects evidence, so an open P1 (exit 2) must not
    park it as failed on every 5-minute cycle."""

    def test_oneshot_with_timeout_and_env(self, unit):
        svc = unit("radon-incident-watchdog.service")["Service"]
        assert svc["type"] == "oneshot"
        assert int(svc["timeoutstartsec"]) <= 240
        assert svc["environmentfile"] == ENV_FILE_PATH
        assert svc["workingdirectory"] == "/home/radon/radon"
        assert "scripts.incident_watchdog --once" in svc["execstart"]

    def test_open_p1_exit_code_is_success(self, unit):
        svc = unit("radon-incident-watchdog.service")["Service"]
        assert svc["successexitstatus"] == "2"

    def test_timer_every_five_minutes(self, unit):
        timer = unit("radon-incident-watchdog.timer")["Timer"]
        assert timer["oncalendar"].endswith("*:00,05,10,15,20,25,30,35,40,45,50,55")
        assert timer["persistent"] == "false"


class TestPerMinuteStartLimits:
    """A per-minute oneshot must not sit on its own start-limit boundary.

    radon-skew.timer historically fired every minute through RTH while
    radon-skew.service carried StartLimitBurst=5 per 300s. Five starts per
    300 seconds IS one per minute, so the unit ran exactly at the ceiling and
    any jitter (RandomizedDelaySec, a run crossing a second boundary) tripped
    start-limit-hit. systemd then PARKS the unit -- it does not auto-recover,
    it needs a manual `systemctl reset-failed`, and the watchdog pages.

    The script itself was healthy throughout (70 successful runs in 40
    minutes), which is what makes this shape dangerous: nothing is broken, so
    nothing points at the unit file.
    """

    @staticmethod
    def _fires_every_minute(oncalendar: str) -> bool:
        # "*-*-* *:*:00" or "Mon..Fri *-*-* 13..21:*:00" - a wildcard MINUTE
        # field is what makes it per-minute.
        return any(
            part.count(":") == 2 and part.split(":")[1] == "*"
            for part in oncalendar.split()
        )

    def test_every_per_minute_timer_has_headroom(self, services_dir, all_units):
        offenders = []
        for path in sorted(services_dir.iterdir()):
            name = path.name
            if not name.endswith(".timer"):
                continue

            # Read the raw lines: a timer may carry SEVERAL OnCalendar entries
            # and configparser keeps only the last, which is how the per-minute
            # schedule on radon-skew.timer hid behind a trailing 21:45 entry.
            schedules = [
                line.split("=", 1)[1].strip()
                for line in path.read_text().splitlines()
                if line.strip().startswith("OnCalendar=")
            ]
            if not any(self._fires_every_minute(s) for s in schedules):
                continue

            service = all_units.get(name[: -len(".timer")] + ".service")
            if service is None:
                continue

            burst = int(service.get("Unit", {}).get("startlimitburst", "5"))
            interval = int(service.get("Unit", {}).get("startlimitintervalsec", "0"))
            if interval == 0:
                continue

            # starts the timer will actually attempt inside one interval
            attempts = interval // 60
            if burst <= attempts:
                offenders.append(
                    f"{name}: burst={burst} but the timer attempts ~{attempts} "
                    f"starts per {interval}s window"
                )

        assert offenders == [], "; ".join(offenders)

    def test_skew_specifically_has_the_raised_burst(self, unit):
        svc = unit("radon-skew.service")["Unit"]
        assert int(svc["startlimitburst"]) >= 10


class TestRepeatingTimerStartLimitHeadroom:
    """systemd StartLimit counts successful oneshot starts, not just failures.

    2026-09-19 page 8750de94: radon-tv-alerts.timer fires every 5 minutes
    (OnCalendar=*:02/5:23) while the service had StartLimitBurst=5 per
    1800s. Six healthy starts fit in 1800s, so the 6th was refused, the
    unit parked Result=start-limit-hit, and the watchdog paged P1. Journal
    showed five `processed: 0` successes then two skipped slots, repeating.
    TestPerMinuteStartLimits only watches a wildcard MINUTE field, so the
    `/5` calendar slipped through.
    """

    @staticmethod
    def _oncalendar_period_seconds(oncalendar: str) -> int | None:
        tod = next((part for part in oncalendar.split() if ":" in part), None)
        if tod is None:
            return None
        bits = tod.split(":")
        if len(bits) < 2:
            return None
        hour, minute = bits[0], bits[1]
        if minute == "*":
            return 60
        if "/" in minute:
            try:
                return int(minute.split("/", 1)[1]) * 60
            except ValueError:
                return None
        if "," in minute:
            vals = [int(tok) for tok in minute.split(",") if tok.isdigit()]
            diffs = [b - a for a, b in zip(vals, vals[1:])]
            if diffs and min(diffs) > 0:
                return min(diffs) * 60
            return None
        if hour in {"*", ""} or ".." in hour:
            return 3600
        return None

    def test_every_repeating_timer_has_start_limit_headroom(
        self, services_dir, all_units
    ):
        offenders = []
        for path in sorted(services_dir.iterdir()):
            name = path.name
            if not name.endswith(".timer"):
                continue
            schedules = [
                line.split("=", 1)[1].strip()
                for line in path.read_text().splitlines()
                if line.strip().startswith("OnCalendar=")
            ]
            periods = [
                period
                for schedule in schedules
                if (period := self._oncalendar_period_seconds(schedule))
            ]
            if not periods:
                continue

            service = all_units.get(name[: -len(".timer")] + ".service")
            if service is None:
                continue

            burst = int(service.get("Unit", {}).get("startlimitburst", "5"))
            interval = int(service.get("Unit", {}).get("startlimitintervalsec", "0"))
            if interval == 0:
                continue

            period = min(periods)
            attempts = interval // period
            if burst <= attempts:
                offenders.append(
                    f"{name}: burst={burst} but the timer attempts ~{attempts} "
                    f"starts per {interval}s window (period={period}s)"
                )

        assert offenders == [], "; ".join(offenders)

    def test_tv_alerts_five_minute_cadence_has_headroom(self, unit):
        """Pin the 2026-09-19 topology: 6 starts / 1800s must not equal Burst=5."""
        svc = unit("radon-tv-alerts.service")["Unit"]
        burst = int(svc["startlimitburst"])
        interval = int(svc["startlimitintervalsec"])
        attempts = interval // 300
        assert burst > attempts, (
            f"radon-tv-alerts.service burst={burst} parks a healthy 5-minute "
            f"drain after {attempts} starts in {interval}s"
        )


class TestMarketdeskStopFitsTheDeployWait:
    """2026-10-27 18:39-18:45: a deploy took production down for ~6 minutes.

    The MarketDesk timer started a fresh cycle mid-deploy; its SIGTERM was not
    honoured, and systemd's default 90s TimeoutStopSec only SIGKILLed it at
    18:42:29, after the deploy helper's 60s STATE_WAIT_SECONDS had expired for
    both the stop and the recovery pass. The helper exited 71 with every radon
    service stopped. The stop bound must end before the helper stops waiting,
    leaving room for ExecStopPost's container cleanup.
    """

    UNITS = ("radon-marketdesk.service", "radon-marketdesk-pdf.service")
    CLEANUP_MARGIN_SECS = 15

    @staticmethod
    def _deploy_state_wait(root) -> int:
        helper = (root / "scripts" / "deploy-root-helper.sh").read_text()
        match = re.search(r"^\s*readonly STATE_WAIT_SECONDS=(\d+)\s*$", helper, re.M)
        assert match, "deploy-root-helper.sh must pin a numeric production STATE_WAIT_SECONDS"
        return int(match.group(1))

    @pytest.mark.parametrize("unit", UNITS)
    def test_stop_timeout_ends_before_the_deploy_stops_waiting(self, services_dir, unit):
        texts = [(services_dir / unit).read_text()]
        dropins = services_dir / f"{unit}.d"
        if dropins.is_dir():
            texts += [p.read_text() for p in sorted(dropins.glob("*.conf"))]
        values = [m.group(1) for t in texts for m in re.finditer(r"^TimeoutStopSec=(\d+)s?\s*$", t, re.M)]
        assert values, f"{unit} must set TimeoutStopSec (systemd's 90s default outlives the deploy wait)"
        wait = self._deploy_state_wait(services_dir.parent)
        assert int(values[-1]) + self.CLEANUP_MARGIN_SECS <= wait


class TestDemoMirrorSchemaGate:
    """2026-08-26 P1: mirror wrote equibles tables the demo DB did not have
    because nothing ran scripts/db/migrations against TURSO_DEMO_*. The unit
    must migrate the demo schema before the Node mirror runs."""

    def test_demo_mirror_migrates_demo_schema_before_mirror(self, services_dir):
        raw = (services_dir / "radon-demo-mirror.service").read_text()
        pre = next(
            (line for line in raw.splitlines() if line.startswith("ExecStartPre=")),
            "",
        )
        assert pre, "radon-demo-mirror.service needs ExecStartPre=migrate --demo"
        assert "migrate.py" in pre
        assert "--demo" in pre
        assert "TimeoutStartSec=300" in raw

    def test_demo_mirror_reseeds_synthetic_book_after_migrate(self, services_dir):
        """2026-10-18: the synthetic book was seeded once (2026-09-04) and its
        SPY legs expired on 2026-10-16 while demo.radon.run kept serving them.
        demo_seed.py anchors expiries to the run date, so re-running it on the
        mirror cadence keeps the book current."""
        raw = (services_dir / "radon-demo-mirror.service").read_text()
        pres = [line for line in raw.splitlines() if line.startswith("ExecStartPre=")]
        assert len(pres) == 2, pres
        assert "migrate.py" in pres[0] and "--demo" in pres[0]
        assert "demo_seed.py" in pres[1]
        # A failed reseed must fail the unit (and page), never be ignored.
        assert not pres[1].startswith("ExecStartPre=-")

    def test_demo_mirror_timer_runs_daily_with_a_retry_slot(self, services_dir):
        """2026-10-18: a Mon..Fri timer left demo snapshots ~72h old every
        weekend, past the 48h stale budget the regime routes enforce, and a
        run killed by a deploy (Fri 21:45 UTC) was never retried."""
        raw = (services_dir / "radon-demo-mirror.timer").read_text()
        calendars = [
            line.split("=", 1)[1].strip()
            for line in raw.splitlines()
            if line.startswith("OnCalendar=")
        ]
        assert calendars, raw
        assert not any(c.startswith("Mon..Fri") for c in calendars), calendars
        assert len(calendars) >= 2, "needs a second daily slot to retry a killed run"


# ---------------------------------------------------------------------------
# radon-newsfeed.service
# ---------------------------------------------------------------------------


class TestNewsfeedShutdownExitStatus:
    """T-229: exit 75 on a mid-cycle SIGTERM must not read as `failed`.

    scripts/newsfeed/scheduler.js:86 exits 75 when the shutdown grace expires
    with a scrape cycle still in flight (R-262 — the truncated-cycle signal).
    The scraper loops every 120 s, so an ordinary `systemctl stop` during a
    deploy lands mid-cycle most of the time. Without SuccessExitStatus=75 that
    deliberate signal leaves the unit in `failed`, which
    scripts/watchdog/units.py pages on, and Restart=on-failure then restarts it
    5 x 30 s = 150 s < StartLimitIntervalSec=300 straight into
    Result=start-limit-hit: a parked newsfeed nobody restarts.

    75 is the repo's established EX_TEMPFAIL convention, already paired with
    SuccessExitStatus=75 in radon-db-retention.service and
    radon-db-backup.service.
    """

    FILENAME = "radon-newsfeed.service"

    def test_truncated_cycle_exit_is_not_a_unit_failure(self, unit):
        svc = unit(self.FILENAME)["Service"]
        assert svc.get("successexitstatus") == "75", (
            "radon-newsfeed.service must declare SuccessExitStatus=75: the "
            "scheduler exits 75 on a SIGTERM that lands mid-cycle, so without "
            "it an ordinary deploy stop parks the unit failed and the watchdog "
            "pages for a routine restart"
        )

    def test_restart_ladder_would_otherwise_park_the_unit(self, unit):
        """The blast radius, pinned: the ladder cannot outlast the window, so
        a repeated exit-75 without the mapping ends at start-limit-hit."""
        cfg = unit(self.FILENAME)
        burst = int(cfg["Unit"]["startlimitburst"])
        interval = int(cfg["Unit"]["startlimitintervalsec"])
        restart_sec = int(cfg["Service"]["restartsec"])
        assert cfg["Service"]["restart"] == "on-failure"
        assert burst * restart_sec < interval, (
            "if this ever stops holding, re-derive the reason "
            "SuccessExitStatus=75 is load-bearing here"
        )


class TestMarketdeskStopExitStatus:
    """marketdesk_job.py exits 143 when SIGTERM stops a cycle. Every deploy's stop-clean lands on the
    5-minute oneshot often; without the mapping a routine stop latches `failed` and the watchdog pages
    (2026-10-27 14:14 UTC). A hung cycle still fails as Result=timeout. Not 75: radon-app-runtime run
    exits 75 for a surviving orphan container, and that must stay a failure."""

    def test_sigterm_exit_is_not_a_unit_failure(self, unit):
        assert unit("radon-marketdesk.service")["Service"].get("successexitstatus") == "143"


class TestHostedMcp:
    """radon-mcp.service is the only unit terminating anonymous internet
    traffic (Caddy /mcp* -> 127.0.0.1:8334). It gets a stripped env and a
    sandbox, never the full production secret set."""

    FILENAME = "radon-mcp.service"

    def test_loads_stripped_env_not_production_secrets(self, unit, services_dir):
        svc = unit(self.FILENAME)["Service"]
        assert svc["environmentfile"] == STRIPPED_ENV_SERVICES[self.FILENAME]
        text = (services_dir / self.FILENAME).read_text(encoding="utf-8")
        for line in text.splitlines():
            if line.startswith("EnvironmentFile="):
                assert ENV_FILE_PATH not in line, line
        # The stripped env is pointless if the process can read the real
        # secrets off disk as user radon.
        assert f"-{ENV_FILE_PATH}" in svc.get("inaccessiblepaths", "")

    def test_is_sandboxed(self, unit):
        svc = unit(self.FILENAME)["Service"]
        assert svc.get("nonewprivileges") == "yes"
        assert svc.get("protectsystem") == "strict"
        # The venv and checkout it executes live under /home/radon.
        assert svc.get("protecthome") == "read-only"
        assert svc.get("privatetmp") == "yes"


class TestTradingViewAlertsDrain:
    """Issue #457: 5-minute drain of TradingView alerts (docs/tradingview-integration.md)."""

    SCRIPT = "/home/radon/radon/scripts/tv_alerts_drain.py"

    def test_oneshot_runs_the_drain_as_radon(self, unit):
        u = unit("radon-tv-alerts.service")
        svc = u["Service"]
        assert svc["type"] == "oneshot"
        assert svc["user"] == "radon"
        assert svc["workingdirectory"] == "/home/radon/radon"
        assert svc["environmentfile"] == ENV_FILE_PATH
        assert svc["execcondition"] == f"/usr/bin/test -f {self.SCRIPT}"
        assert svc["execstart"] == f"/home/radon/radon/.venv/bin/python {self.SCRIPT}"
        assert svc["standardoutput"] == "journal"
        assert svc["standarderror"] == "journal"
        assert svc["timeoutstartsec"] == "120"
        assert "startlimitburst" in u["Unit"]
        assert "startlimitintervalsec" in u["Unit"]

    def test_timer_every_five_minutes_off_the_herd(self, unit):
        timer = unit("radon-tv-alerts.timer")["Timer"]
        assert timer["oncalendar"] == "*:02/5:23"
        assert timer["persistent"] == "false"
        assert timer.get("unit", "radon-tv-alerts.service") == "radon-tv-alerts.service"


def test_vix_model_spread_timer_install_and_source_contract():
    """A merged indicator installs automatically with the exact UI countdown slot."""
    import hashlib

    cloud = Path(__file__).parents[1]
    timer = (cloud / 'services/radon-vix-model-spread.timer').read_text()
    service = (cloud / 'services/radon-vix-model-spread.service').read_text()
    assert 'OnCalendar=*-*-* 16:01:00 America/New_York' in timer
    assert ('OnCalendar=Mon..Fri *-*-* 09..16:00,05,10,15,20,25,30,35,40,45,50,55 '
            'America/New_York') in timer
    assert '02:50' not in timer
    assert 'RandomizedDelaySec=0' in timer
    assert 'Persistent=true' in timer
    assert 'User=radon' in service
    assert 'scripts/fetch_vix_model_spread.py' in service
    manifest = (cloud / 'config/installed-units.sha256').read_text()
    setup = (cloud / 'scripts/setup-vps.sh').read_text()
    for suffix in ('service', 'timer'):
        name = f'radon-vix-model-spread.{suffix}'
        digest = hashlib.sha256((cloud / 'services' / name).read_bytes()).hexdigest()
        assert f'{digest}  {name}' in manifest
        assert f'  {name}\n' in setup


def test_asia_export_lead_install_schedule_and_watchdog_contract():
    import hashlib
    from scripts.watchdog.services import SCHEDULED_SERVICES, BUCKETS

    cloud = Path(__file__).parents[1]
    timer = (cloud / 'services/radon-asia-export-lead.timer').read_text()
    service = (cloud / 'services/radon-asia-export-lead.service').read_text()
    assert 'OnCalendar=*-*-* 09:40:00 UTC' in timer
    assert 'RandomizedDelaySec=0' in timer and 'Persistent=true' in timer
    assert 'TimeoutStartSec=300' in service
    assert 'User=radon' in service
    assert 'scripts/fetch_asia_export_lead.py' in service
    for suffix in ('service', 'timer'):
        name = f'radon-asia-export-lead.{suffix}'
        digest = hashlib.sha256((cloud / 'services' / name).read_bytes()).hexdigest()
        assert f'{digest}  {name}' in (cloud / 'config/installed-units.sha256').read_text()
        assert f'  {name}\n' in (cloud / 'scripts/setup-vps.sh').read_text()
    assert SCHEDULED_SERVICES['asia-export-lead'] == {
        'open': 26 * 3600, 'closed': 26 * 3600, 'requires_ib': False,
    }
    assert 'asia-export-lead' in BUCKETS['daily']


def test_high_low_line_install_schedule_and_watchdog_contract():
    import hashlib
    from scripts.watchdog.services import SCHEDULED_SERVICES, BUCKETS

    cloud = Path(__file__).parents[1]
    timer = (cloud / 'services/radon-high-low-line.timer').read_text()
    service = (cloud / 'services/radon-high-low-line.service').read_text()
    assert 'OnCalendar=*-*-* 00:30:00 UTC' in timer
    assert 'RandomizedDelaySec=0' in timer and 'Persistent=true' in timer
    assert 'TimeoutStartSec=300' in service
    assert 'User=radon' in service
    assert 'scripts/fetch_high_low_line.py' in service
    assert 'ib-gateway' not in service
    for suffix in ('service', 'timer'):
        name = f'radon-high-low-line.{suffix}'
        digest = hashlib.sha256((cloud / 'services' / name).read_bytes()).hexdigest()
        assert f'{digest}  {name}' in (cloud / 'config/installed-units.sha256').read_text()
        assert f'  {name}\n' in (cloud / 'scripts/setup-vps.sh').read_text()
    assert SCHEDULED_SERVICES['high-low-line'] == {
        'open': 26 * 3600, 'closed': 26 * 3600, 'requires_ib': False,
    }
    assert 'high-low-line' in BUCKETS['daily']


class TestStraddleTimerClearsCboePublication:
    """Cboe stamps SPX_History.csv as late as 02:31 UTC in EST (observed
    2026-11-05, 11-14, 11-20). The old 02:15 UTC slot raced it, so most
    November nights missed the prior session and the tab sat one close
    behind, with LIVE dividing a two-session move by a one-day straddle."""

    LATEST_OBSERVED_SPX_PUBLISH_MIN = 2 * 60 + 31
    REQUIRED_SLACK_MIN = 45

    def test_straddle_fires_well_after_latest_spx_publication(self, services_dir):
        raw = (services_dir / "radon-straddle.timer").read_text()
        calendar = next(line for line in raw.splitlines() if line.startswith("OnCalendar="))
        hh, mm = calendar.split()[-2].split(":")[:2]
        assert calendar.endswith(" UTC")
        fire_min = int(hh) * 60 + int(mm)
        assert fire_min >= self.LATEST_OBSERVED_SPX_PUBLISH_MIN + self.REQUIRED_SLACK_MIN
