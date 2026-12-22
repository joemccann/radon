"""CVE-2026-133245 (parse5) and CVE-2026-145808 (transformers) floors."""
from __future__ import annotations

import json
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
PARSE5_RE = re.compile(r'"parse5": \["parse5@([^"]+)"')
PIN_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?==([^\s;#\\]+)", re.M)


def _pins(path: Path) -> dict[str, str]:
    return {
        m.group(1).lower().replace("_", "-"): m.group(2)
        for m in PIN_RE.finditer(path.read_text(encoding="utf-8"))
    }


def _version_tuple(version: str) -> tuple[int, ...]:
    parts = []
    for piece in version.split("."):
        digits = "".join(ch for ch in piece if ch.isdigit())
        parts.append(int(digits or 0))
    return tuple(parts)


def test_parse5_lock_is_at_least_8_1_1() -> None:
    lock = (REPO / "bun.lock").read_text(encoding="utf-8")
    match = PARSE5_RE.search(lock)
    assert match, "parse5 missing from bun.lock"
    assert _version_tuple(match.group(1)) >= (8, 1, 1)
    pkg = json.loads((REPO / "package.json").read_text(encoding="utf-8"))
    assert pkg["overrides"]["parse5"] == "8.1.1"


def test_slm_transformers_is_at_least_5_25_0() -> None:
    pins = _pins(REPO / "scripts" / "newsfeed" / "slm" / "requirements-slm.txt")
    assert _version_tuple(pins["transformers"]) >= (5, 25, 0)
    assert _version_tuple(pins["huggingface-hub"]) >= (2, 4, 0)
    assert "kernels" in pins
    assert "gradio" not in pins


def test_gateway_transformers_cannot_pass_5_25_while_fleet_hub_is_1x() -> None:
    """transformers>=5.25.0 requires huggingface-hub>=2.4.0.

    The gateway lock must match fleet huggingface-hub==1.24.0 (fastembed
    caps hub<2). Until that fleet pin moves, the gateway stays on 5.17.0.
    """
    gateway = _pins(REPO / "docker" / "app" / "requirements-model-gateway.txt")
    fleet = _pins(REPO / "requirements.txt")
    assert fleet["huggingface-hub"] == "1.24.0"
    assert gateway["huggingface-hub"] == fleet["huggingface-hub"]
    if _version_tuple(gateway["transformers"]) >= (5, 25, 0):
        assert _version_tuple(gateway["huggingface-hub"]) >= (2, 4, 0)
    else:
        assert gateway["transformers"] == "5.17.0"
        text = (REPO / "docker" / "app" / "requirements-model-gateway.txt").read_text(
            encoding="utf-8"
        )
        assert "CVE-2026-145808" in text
        assert "huggingface-hub>=2.4.0" in text
