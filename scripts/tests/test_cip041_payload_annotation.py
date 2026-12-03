"""CIP-041: the gateway publish must stamp the payload hash as a manifest annotation.

Host podman inspect can miss a Dockerfile LABEL that buildx stored only in
the image config. The same hash already passed as MODEL_CLIENTS_PAYLOAD_SHA256
must also be an OCI manifest annotation so deploy can read it from
Annotations. An empty hash step still fails closed in the reader.
"""
from __future__ import annotations

from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
WORKFLOW = REPO / ".github" / "workflows" / "app-images.yml"
LABEL = "radon.model-clients.payload-sha256"
PAYLOAD_OUTPUT = "${{ steps.pyimage.outputs.payload }}"


def test_gateway_build_sets_the_payload_manifest_annotation() -> None:
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    steps = workflow["jobs"]["gateway-image"]["steps"]
    build = next(
        step
        for step in steps
        if step.get("with", {}).get("target") == "model-gateway"
    )
    annotations = build["with"].get("annotations") or ""
    assert f"manifest:{LABEL}={PAYLOAD_OUTPUT}" in annotations
    # The python image is not a client donor. Do not stamp it.
    python_build = next(
        step
        for step in workflow["jobs"]["python-image"]["steps"]
        if step.get("name") == "Build and publish python image"
    )
    assert LABEL not in (python_build["with"].get("annotations") or "")
    assert LABEL not in (python_build["with"].get("build-args") or "")
