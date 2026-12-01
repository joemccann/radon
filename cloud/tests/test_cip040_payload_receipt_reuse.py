"""CIP-040: a pruned donor tag can still reuse a stored payload hash.

Post-CIP-039 deploys (46099802029, 46101115277, 46101745659, 46103923321)
still printed "model clients staged from exact CI image" with an ~18s gap.
The payload hash was unchanged. Prepull prune removes donor SHA tags, so
inspecting the donor image cannot read its label. A receipt that stored
that label at export is the remaining proof. A present donor image stays
authoritative: its live label, not the receipt, decides.
"""
from __future__ import annotations

import json
import os

import pytest

from test_model_clients_darwin import payload as darwin_payload
from test_model_clients_install import SHA, module, payload
from test_model_clients_reuse import DONOR, IMAGE_ID, NEW, installed

LABEL = "radon.model-clients.payload-sha256"
PAYLOAD = "3f3f55460fb82516a1576d0fac60859a55940646c89029bc39776904ef394567"
OTHER = "cd" * 32
REQUESTED_ID = "sha256:" + ("ef" * 32)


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


def _engine(*, donor_present=False, donor_label=OTHER, requested_label=PAYLOAD, requested_malformed=False):
    """New tag is local. Donor tag is gone unless donor_present."""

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
            elif donor_present and tag == DONOR:
                Result.returncode = 0
                Result.stdout = "sha256:" + ("11" * 32) + "\n"
            return Result()
        if argv[1:3] == ["image", "inspect"] and "--format" not in argv:
            if tag == NEW:
                Result.returncode = 0
                labels = {} if requested_malformed else {LABEL: requested_label}
                Result.stdout = json.dumps([{"Id": REQUESTED_ID, "Config": {"Labels": labels}}])
            elif donor_present and tag == DONOR:
                Result.returncode = 0
                labels = {} if donor_label is None else {LABEL: donor_label}
                Result.stdout = json.dumps(
                    [{"Id": "sha256:" + ("11" * 32), "Config": {"Labels": labels}}]
                )
            return Result()
        if argv[1] == "images":
            Result.returncode = 0
            Result.stdout = f"{REQUESTED_ID}\tghcr.io/joemccann/radon-model-gateway\t{NEW}\n"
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


def test_pruned_donor_reuses_when_receipt_payload_matches(tmp_path, monkeypatch):
    api, root, exports = _seed(tmp_path)
    monkeypatch.setattr(api.subprocess, "run", _engine())
    monkeypatch.setattr(api, "export_from_image", lambda *args, **kwargs: pytest.fail("export"))
    assert _reuse(api, root, exports) is True
    proof = json.loads((root / NEW / "manifest.json").read_text())
    donor = json.loads((root / DONOR / "manifest.json").read_text())
    assert proof["release_sha"] == NEW
    assert proof["sha256"] == donor["sha256"]
    assert proof["payload_sha256"] == PAYLOAD
    assert proof["image_id"] == REQUESTED_ID
    assert (root / "current").resolve() == root / NEW
    assert not (root / NEW).is_symlink()


def test_pruned_donor_without_receipt_payload_still_misses(tmp_path, monkeypatch):
    api, root, exports = _seed(tmp_path, digest=None)
    monkeypatch.setattr(api.subprocess, "run", _engine())
    assert _reuse(api, root, exports) is False
    assert not (root / NEW).exists()


def test_pruned_donor_receipt_mismatch_does_not_reuse(tmp_path, monkeypatch):
    api, root, exports = _seed(tmp_path, digest=OTHER)
    monkeypatch.setattr(api.subprocess, "run", _engine())
    assert _reuse(api, root, exports) is False
    assert not (root / NEW).exists()


def test_malformed_requested_label_does_not_reuse_a_receipt(tmp_path, monkeypatch):
    api, root, exports = _seed(tmp_path)
    monkeypatch.setattr(api.subprocess, "run", _engine(requested_malformed=True))
    assert _reuse(api, root, exports) is False
    assert not (root / NEW).exists()


def test_live_donor_label_mismatch_does_not_fall_back_to_receipt(tmp_path, monkeypatch):
    api, root, exports = _seed(tmp_path)
    monkeypatch.setattr(
        api.subprocess,
        "run",
        _engine(donor_present=True, donor_label=OTHER, requested_label=PAYLOAD),
    )
    assert _reuse(api, root, exports) is False
    assert not (root / NEW).exists()


def test_install_records_payload_sha256_and_reinstall_keeps_older_receipt(tmp_path):
    api = module()
    root = tmp_path / "clients"
    first = api.install_from_tar(payload(), root, SHA, owner_uid=os.getuid())
    assert "payload_sha256" not in json.loads((first / "manifest.json").read_text())
    second = api.install_from_tar(
        payload(), root, SHA, owner_uid=os.getuid(), payload_sha256=PAYLOAD,
    )
    assert second == first
    assert "payload_sha256" not in json.loads((first / "manifest.json").read_text())
    other = api.install_from_tar(
        payload(), root, DONOR, owner_uid=os.getuid(), payload_sha256=PAYLOAD,
    )
    assert json.loads((other / "manifest.json").read_text())["payload_sha256"] == PAYLOAD


def test_stage_records_the_inspected_label_and_not_an_argv_hash(tmp_path, monkeypatch):
    """The field is the image label. A missing label omits it and still exports."""
    api = module()
    root = tmp_path / "clients"
    exports = tmp_path / "exports"
    root.mkdir()
    (exports / "releases").mkdir(parents=True)
    monkeypatch.setattr(api, "ROOT", root)
    monkeypatch.setattr(api, "EXPORT_ROOT", exports)
    monkeypatch.setattr(api, "check_model_space", lambda: {"filesystems": []})
    monkeypatch.setattr(api, "_trusted_root", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(api, "reuse_identical_image_clients", lambda *args, **kwargs: False)

    def export(engine, image, stream, darwin=False):
        stream.write((darwin_payload() if darwin else payload()).read())
        stream.seek(0)

    monkeypatch.setattr(api, "export_from_image", export)
    monkeypatch.setattr(
        api.subprocess,
        "run",
        _engine(requested_label=PAYLOAD),
    )
    # _engine keys off NEW. Stage the NEW release so the mock answers.
    image = "ghcr.io/joemccann/radon-model-gateway:" + NEW
    assert "exact CI image" in api.stage_clients("/usr/bin/podman", image, NEW)
    proof = json.loads((root / NEW / "manifest.json").read_text())
    assert proof["payload_sha256"] == PAYLOAD
    assert proof["image_id"] == REQUESTED_ID
    assert not (root / "current").exists()


def test_install_rejects_a_caller_supplied_malformed_payload_hash(tmp_path):
    api = module()
    root = tmp_path / "clients"
    with pytest.raises(ValueError):
        api.install_from_tar(
            payload(), root, SHA, owner_uid=os.getuid(), payload_sha256="not-a-digest",
        )
    assert not (root / SHA).exists()
