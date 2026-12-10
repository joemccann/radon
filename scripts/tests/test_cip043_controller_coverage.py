"""CIP-043: the xdist controller must not trace coverage during collection.

Run 48150393320, job 147775876341 (`pytest (scripts-npsz)`): the pytest step
was 137s and the session banner flushed 62s after the step started, before
any test ran. `pytest (scripts-rs)` spent 53s the same way (job 147775875890,
step 20:09:44.697Z to banner 20:10:38.020Z).
pytest-cov starts DistMaster coverage in pytest_load_initial_conftests, so
that silent window traces every test-module import on one core. Workers
start their own coverage and own the data the ratchet combines. A worker
and a serial run keep tracing.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

from ci.coverage_controller import pause_controller_coverage

REPO = Path(__file__).resolve().parents[2]


class _Controller:
    def __init__(self, started: bool = True) -> None:
        self.started = started
        self.paused = 0

    def pause(self) -> None:
        self.paused += 1
        self.started = False


def _config(*, worker: bool = False, numprocesses=None, dist: str = "no", plugin=None):
    option = SimpleNamespace(numprocesses=numprocesses, dist=dist, tx=[])
    pluginmanager = SimpleNamespace(get_plugin=lambda name: plugin if name == "_cov" else None)
    config = SimpleNamespace(option=option, pluginmanager=pluginmanager)
    if worker:
        config.workerinput = {"workerid": "gw0"}
    return config


def test_xdist_controller_pauses_coverage_before_collection():
    controller = _Controller()
    plugin = SimpleNamespace(cov_controller=controller)
    config = _config(numprocesses="auto", dist="loadfile", plugin=plugin)
    assert pause_controller_coverage(config) is True
    assert controller.paused == 1
    assert controller.started is False


def test_distmaster_traces_without_setting_started():
    """DistMaster.start() calls cov.start() and leaves controller.started false."""
    controller = _Controller(started=False)
    controller.cov = SimpleNamespace(_started=True)
    plugin = SimpleNamespace(cov_controller=controller)
    config = _config(numprocesses=4, dist="loadfile", plugin=plugin)
    assert pause_controller_coverage(config) is True
    assert controller.paused == 1


def test_worker_keeps_tracing():
    controller = _Controller()
    plugin = SimpleNamespace(cov_controller=controller)
    config = _config(worker=True, numprocesses=4, dist="loadfile", plugin=plugin)
    assert pause_controller_coverage(config) is False
    assert controller.paused == 0


def test_serial_run_keeps_tracing():
    controller = _Controller()
    plugin = SimpleNamespace(cov_controller=controller)
    config = _config(plugin=plugin)
    assert pause_controller_coverage(config) is False
    assert controller.paused == 0


def test_missing_plugin_is_a_no_op():
    config = _config(numprocesses=4, dist="loadfile", plugin=None)
    assert pause_controller_coverage(config) is False


def test_root_conftest_pauses_before_collection():
    text = (REPO / "conftest.py").read_text(encoding="utf-8")
    assert "pause_controller_coverage" in text
    configure = text.split("def pytest_configure", 1)[1]
    assert "pause_controller_coverage(config)" in configure


def test_worker_still_measures_the_helper(tmp_path: Path):
    """A worker executes the helper, so the ratchet still sees those lines."""
    env = os.environ.copy()
    env["CI"] = "true"
    env.pop("PYTEST_ADDOPTS", None)
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "scripts/tests/test_cip043_controller_coverage.py::test_xdist_controller_pauses_coverage_before_collection",
            "-n",
            "2",
            "--dist",
            "loadfile",
            "--cov=scripts/ci",
            "--cov-report=term-missing",
            "-p",
            "no:cacheprovider",
            "-q",
        ],
        cwd=REPO,
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    row = next(line for line in output.splitlines() if "coverage_controller.py" in line)
    assert " 0%" not in row, row
