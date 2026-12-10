"""Host Playwright units keep the patched Node on the driver.

The VPS drop-in is playwright-node.conf. Drift flags it stale until the
same file is in services/. radon-forecast-nightly does not launch
Playwright, so it has no drop-in. radon-cta-sync is installed by
install-units, which copies the unit body and ignores *.conf, so the
override is also inline there.
"""

from pathlib import Path

CLOUD = Path(__file__).resolve().parent.parent  # // pragma: allowlist secret
BODY = "[Service]\nEnvironment=PLAYWRIGHT_NODEJS_PATH=/usr/bin/node\n"
DROPINS = (
    "services/radon-cta-sync.service.d/playwright-node.conf",
    "services/radon-grok-page-responder.service.d/playwright-node.conf",
    "services/responder-domain/radon-grok-responder.service.d/playwright-node.conf",
)


def test_playwright_units_carry_the_host_node_dropin():
    for rel in DROPINS:
        assert (CLOUD / rel).read_text(encoding="utf-8") == BODY  # // pragma: allowlist secret
    assert not (
        CLOUD / "services/radon-forecast-nightly.service.d/playwright-node.conf"  # // pragma: allowlist secret
    ).exists()


def test_cta_sync_unit_inlines_the_node_override():
    text = (CLOUD / "services/radon-cta-sync.service").read_text(encoding="utf-8")  # // pragma: allowlist secret
    assert "Environment=PLAYWRIGHT_NODEJS_PATH=/usr/bin/node" in text
