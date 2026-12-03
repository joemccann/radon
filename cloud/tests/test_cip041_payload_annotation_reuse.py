"""CIP-041: an empty Config.Labels map must not hide the payload hash.

Seven successful main deploys after CIP-040 (46574736921 through
46799456884) still printed "model clients staged from exact CI image".
The gap from "exact release image set already local" to that line is the
export (p50 26.8s). Gateway builds passed the same payload hash. Podman
image inspect JSON carries Config.Labels, top-level Labels, and
Annotations as separate maps. CIP-039 stops at Config.Labels whenever
that map is a dict, so an empty Config.Labels hides a hash that the
other two maps already hold. A present donor with no live hash still
does not fall back to the receipt.
"""
from __future__ import annotations

import json
import os

import pytest

from test_model_clients_darwin import payload as darwin_payload
from test_model_clients_install import module, payload
from test_model_clients_reuse import DONOR, IMAGE_ID, NEW, installed

LABEL = "radon.model-clients.payload-sha256"
PAYLOAD = "3f3f55460fb82516a1576d0fac60859a55940646c89029bc39776904ef394567"
OTHER = "cd" * 32
REQUESTED_ID = "sha256:" + ("ef" * 32)
DONOR_ID = "sha256:" + ("11" * 32)


def _stamp(folder, digest):
    manifest = folder / "manifest.json"
    manifest.chmod(0o644)
    proof = json.loads(manifest.read_text())
    proof["payload_sha256"] = digest
    manifest.write_text(json.dumps(proof, sort_keys=True) + "\n")
    manifest.chmod(0o444)


def _seed(tmp_path, digest=PAYLOAD):
    api, root, exports = installed(tmp_path)
    api.install_from_tar(payload(), root, DONOR, owner_uid=os.getuid(), image_id=IMAGE_ID)
    api.publish_darwin_bundle(darwin_payload(), exports / "releases", DONOR, owner_uid=os.getuid())
    if digest is not None:
        _stamp(root / DONOR, digest)
    return api, root, exports


def _body(*, config_labels, labels=None, annotations=None, image_id):
    body = {"Id": image_id, "Config": {"Labels": config_labels}}
    if labels is not None:
        body["Labels"] = labels
    if annotations is not None:
        body["Annotations"] = annotations
    return body


def _engine(requested, donor):
    """Both SHA tags are local and have different image ids."""

    def run(argv, **_kwargs):
        assert argv[0] in ("/usr/bin/podman", "/usr/bin/docker")

        class Result:
            returncode = 1
            stdout = ""
            stderr = ""

        tag = argv[-1].rsplit(":", 1)[-1]
        if argv[1:4] == ["image", "inspect", "--format"] and "{{.Id}}" in argv[4]:
            if tag == NEW:
                Result.returncode = 0
                Result.stdout = REQUESTED_ID + "\n"
            elif tag == DONOR:
                Result.returncode = 0
                Result.stdout = DONOR_ID + "\n"
            return Result()
        if argv[1:3] == ["image", "inspect"] and "--format" not in argv:
            body = {NEW: requested, DONOR: donor}.get(tag)
            if body is None:
                return Result()
            Result.returncode = 0
            Result.stdout = json.dumps([body])
            return Result()
        if argv[1] == "images":
            Result.returncode = 0
            Result.stdout = ""
            return Result()
        return Result()

    return run


def _reuse(api, root, exports):
    return api.reuse_identical_image_clients(
        "/usr/bin/podman",
        "ghcr.io/joemccann/radon-model-gateway:" + NEW,
        NEW,
        root=root,
        exports=exports / "releases",
        owner_uid=os.getuid(),
    )


def test_empty_config_labels_do_not_hide_a_top_level_payload_label(tmp_path, monkeypatch):
    api, root, exports = _seed(tmp_path, digest=None)
    body = _body(
        config_labels={},
        labels={LABEL: PAYLOAD},
        image_id=REQUESTED_ID,
    )
    donor = _body(
        config_labels={},
        labels={LABEL: PAYLOAD},
        image_id=DONOR_ID,
    )
    monkeypatch.setattr(api.subprocess, "run", _engine(body, donor))
    monkeypatch.setattr(api, "export_from_image", lambda *args, **kwargs: pytest.fail("export"))
    assert _reuse(api, root, exports) is True
    proof = json.loads((root / NEW / "manifest.json").read_text())
    assert proof["payload_sha256"] == PAYLOAD
    assert proof["image_id"] == REQUESTED_ID
    assert not (root / NEW).is_symlink()


def test_annotation_only_payload_hash_reuses(tmp_path, monkeypatch):
    api, root, exports = _seed(tmp_path, digest=None)
    requested = _body(
        config_labels={},
        annotations={LABEL: PAYLOAD},
        image_id=REQUESTED_ID,
    )
    donor = _body(
        config_labels={},
        annotations={LABEL: PAYLOAD},
        image_id=DONOR_ID,
    )
    monkeypatch.setattr(api.subprocess, "run", _engine(requested, donor))
    monkeypatch.setattr(api, "export_from_image", lambda *args, **kwargs: pytest.fail("export"))
    assert _reuse(api, root, exports) is True


def test_disagreeing_label_and_annotation_does_not_reuse(tmp_path, monkeypatch):
    api, root, exports = _seed(tmp_path)
    requested = _body(
        config_labels={LABEL: PAYLOAD},
        annotations={LABEL: OTHER},
        image_id=REQUESTED_ID,
    )
    donor = _body(
        config_labels={LABEL: PAYLOAD},
        annotations={LABEL: PAYLOAD},
        image_id=DONOR_ID,
    )
    monkeypatch.setattr(api.subprocess, "run", _engine(requested, donor))
    assert _reuse(api, root, exports) is False
    assert not (root / NEW).exists()


def test_malformed_annotation_does_not_reuse_a_valid_config_label(tmp_path, monkeypatch):
    api, root, exports = _seed(tmp_path)
    requested = _body(
        config_labels={LABEL: PAYLOAD},
        annotations={LABEL: "not-a-hash"},
        image_id=REQUESTED_ID,
    )
    donor = _body(
        config_labels={LABEL: PAYLOAD},
        image_id=DONOR_ID,
    )
    monkeypatch.setattr(api.subprocess, "run", _engine(requested, donor))
    assert _reuse(api, root, exports) is False
    assert not (root / NEW).exists()


def test_present_donor_without_a_live_hash_does_not_use_the_receipt(tmp_path, monkeypatch):
    api, root, exports = _seed(tmp_path, digest=PAYLOAD)
    requested = _body(
        config_labels={},
        annotations={LABEL: PAYLOAD},
        image_id=REQUESTED_ID,
    )
    donor = _body(config_labels={}, annotations={}, image_id=DONOR_ID)
    monkeypatch.setattr(api.subprocess, "run", _engine(requested, donor))
    assert _reuse(api, root, exports) is False
    assert not (root / NEW).exists()


def test_label_reader_accepts_annotation_when_config_labels_are_empty():
    api = module()
    raw = json.dumps(
        [
            {
                "Id": REQUESTED_ID,
                "Config": {"Labels": {}},
                "Annotations": {LABEL: PAYLOAD},
            }
        ]
    )
    assert api._label_from_inspect_json(raw) == PAYLOAD
