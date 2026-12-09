"""Playwright 1.65.3 must run its driver on PLAYWRIGHT_NODEJS_PATH.

The wheel bundles Node 26.14.0. That build is behind the December 2026
fix (26.15.0+). compute_driver_executable returns the env path when set.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

pytest.importorskip("playwright")


def test_driver_executable_follows_playwright_nodejs_path(monkeypatch):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    monkeypatch.setenv("PLAYWRIGHT_NODEJS_PATH", node)
    from playwright._impl._driver import compute_driver_executable

    selected, cli = compute_driver_executable()
    assert selected == node
    assert cli.endswith("cli.js")


def test_headless_launch_runs_on_the_selected_node(monkeypatch):
    node = shutil.which("node")
    cache = Path(
        os.environ.get("PLAYWRIGHT_BROWSERS_PATH", Path.home() / ".cache/ms-playwright")
    )
    if node is None or not any(cache.glob("chromium_headless_shell-*")):
        pytest.skip("headless shell is not installed")
    monkeypatch.setenv("PLAYWRIGHT_NODEJS_PATH", node)
    from playwright.sync_api import sync_playwright

    expected = Path(node).resolve()
    playwright = sync_playwright().start()
    try:
        drivers = []
        for pid in Path("/proc").iterdir():
            if not pid.name.isdigit():
                continue
            try:
                cmd = (pid / "cmdline").read_bytes()
                exe = Path(os.readlink(pid / "exe")).resolve()
            except OSError:
                continue
            if b"cli.js" in cmd and b"run-driver" in cmd:
                drivers.append(exe)
        assert drivers == [expected]
        browser = playwright.chromium.launch(headless=True)  # // pragma: allowlist secret
        page = browser.new_page()
        page.set_content("<title>radon-browser-smoke</title>")
        assert page.title() == "radon-browser-smoke"
        browser.close()
    finally:
        playwright.stop()
