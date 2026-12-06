"""CIP-042: reuse clients when pulled gateway tags share a registry digest.

Runs 47011883865 and 47015554454 both skipped the gateway build (ihash
retag of the same manifest) and still printed "model clients staged from
exact CI image". Image-id reuse did not fire, so podman ``{{.Id}}`` is not
a stable identity across those pulls. ``image_matches_registry`` already
treats ``RepoDigests`` as the digest the pull recorded. A shared digest is
the same registry object. A missing, foreign, or different digest still
exports. A present donor image does not fall back to its receipt.
"""
from __future__ import annotations

import json
import os

import pytest

from test_model_clients_darwin import payload as darwin_payload
from test_model_clients_install import SHA, module, payload
from test_model_clients_reuse import DONOR, IMAGE_ID, NEW, installed

DIGEST = "sha256:" + ("ab" * 32)
OTHER = "sha256:" + ("cd" * 32)
REQUESTED_ID = "sha256:" + ("ef" * 32)
DONOR_ID = "sha256:" + ("11" * 32)


def _names(digest):
    return [
        f"ghcr.io/joemccann/radon-model-gateway@{digest}",
        f"localhost/ghcr.io/joemccann/radon-model-gateway@{digest}",
    ]


def _stamp(folder, digests):
    manifest = folder / "manifest.json"
    manifest.chmod(0o644)
    proof = json.loads(manifest.read_text())
    proof["repo_digests"] = digests
    manifest.write_text(json.dumps(proof, sort_keys=True) + "\n")
    manifest.chmod(0o444)


def _seed(tmp_path, digests=None):
    api, root, exports = installed(tmp_path)
    api.install_from_tar(payload(), root, DONOR, owner_uid=os.getuid(), image_id=IMAGE_ID)
    api.publish_darwin_bundle(darwin_payload(), exports / "releases", DONOR, owner_uid=os.getuid())
    if digests is not None:
        _stamp(root / DONOR, digests)
    return api, root, exports


def _engine(*, donor_present=True, requested=DIGEST, donor=DIGEST, requested_raw=None, donor_raw=None, donor_inspect_fails=False):
    """Different image ids. RepoDigests decide. No payload label."""

    def run(argv, **_kwargs):
        assert argv[0] in ("/usr/bin/podman", "/usr/bin/docker")

        class Result:
            returncode = 1
            stdout = ""
            stderr = ""

        image = argv[-1]
        tag = image.rsplit(":", 1)[-1]
        if argv[1:4] == ["image", "inspect", "--format"] and "{{.Id}}" in argv[4]:
            if tag == NEW:
                Result.returncode = 0
                Result.stdout = REQUESTED_ID + "\n"
            elif donor_present and tag == DONOR and not image.startswith("localhost/"):
                Result.returncode = 0
                Result.stdout = DONOR_ID + "\n"
            return Result()
        if argv[1:4] == ["image", "inspect", "--format"] and ".RepoDigests" in argv[4]:
            if tag == NEW:
                Result.returncode = 0
                Result.stdout = requested_raw if requested_raw is not None else json.dumps(_names(requested))
            elif tag == DONOR and donor_present and not donor_inspect_fails:
                Result.returncode = 0
                Result.stdout = donor_raw if donor_raw is not None else json.dumps(_names(donor))
            elif tag == DONOR and donor_present and donor_inspect_fails and image.startswith("localhost/"):
                Result.returncode = 0
                Result.stdout = donor_raw if donor_raw is not None else json.dumps(_names(donor))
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


def test_same_repo_digest_reuses_when_image_ids_differ(tmp_path, monkeypatch):
    api, root, exports = _seed(tmp_path)
    monkeypatch.setattr(api.subprocess, "run", _engine())
    monkeypatch.setattr(api, "export_from_image", lambda *args, **kwargs: pytest.fail("export"))
    assert _reuse(api, root, exports) is True
    proof = json.loads((root / NEW / "manifest.json").read_text())
    donor = json.loads((root / DONOR / "manifest.json").read_text())
    assert proof["release_sha"] == NEW
    assert proof["sha256"] == donor["sha256"]
    assert proof["image_id"] == REQUESTED_ID
    assert DIGEST in proof["repo_digests"]
    assert (root / "current").resolve() == root / NEW


def test_different_repo_digest_does_not_reuse(tmp_path, monkeypatch):
    api, root, exports = _seed(tmp_path, digests=[DIGEST])
    monkeypatch.setattr(api.subprocess, "run", _engine(donor=OTHER))
    assert _reuse(api, root, exports) is False
    assert not (root / NEW).exists()


def test_missing_repo_digest_does_not_reuse(tmp_path, monkeypatch):
    api, root, exports = _seed(tmp_path, digests=[DIGEST])
    monkeypatch.setattr(api.subprocess, "run", _engine(requested_raw="null", donor_raw="null"))
    assert _reuse(api, root, exports) is False
    assert not (root / NEW).exists()


def test_foreign_repo_digest_is_not_a_donor(tmp_path, monkeypatch):
    api, root, exports = _seed(tmp_path)
    foreign = json.dumps([f"docker.io/library/alpine@{DIGEST}"])
    monkeypatch.setattr(api.subprocess, "run", _engine(requested_raw=foreign, donor_raw=foreign))
    assert _reuse(api, root, exports) is False
    assert not (root / NEW).exists()


def test_present_donor_with_a_different_live_digest_ignores_the_receipt(tmp_path, monkeypatch):
    api, root, exports = _seed(tmp_path, digests=[DIGEST])
    monkeypatch.setattr(api.subprocess, "run", _engine(donor=OTHER))
    assert _reuse(api, root, exports) is False
    assert not (root / NEW).exists()


def test_pruned_donor_reuses_a_stored_repo_digest(tmp_path, monkeypatch):
    api, root, exports = _seed(tmp_path, digests=[DIGEST])
    monkeypatch.setattr(api.subprocess, "run", _engine(donor_present=False))
    monkeypatch.setattr(api, "export_from_image", lambda *args, **kwargs: pytest.fail("export"))
    assert _reuse(api, root, exports) is True
    proof = json.loads((root / NEW / "manifest.json").read_text())
    assert proof["sha256"] == json.loads((root / DONOR / "manifest.json").read_text())["sha256"]
    assert DIGEST in proof["repo_digests"]


def test_pruned_donor_without_a_stored_digest_still_misses(tmp_path, monkeypatch):
    api, root, exports = _seed(tmp_path)
    monkeypatch.setattr(api.subprocess, "run", _engine(donor_present=False))
    assert _reuse(api, root, exports) is False
    assert not (root / NEW).exists()


def test_localhost_prefixed_donor_digest_still_matches(tmp_path, monkeypatch):
    api, root, exports = _seed(tmp_path)
    monkeypatch.setattr(api.subprocess, "run", _engine(donor_inspect_fails=True))
    monkeypatch.setattr(api, "export_from_image", lambda *args, **kwargs: pytest.fail("export"))
    assert _reuse(api, root, exports) is True


def test_malformed_repo_digest_on_a_present_donor_does_not_use_the_receipt(tmp_path, monkeypatch):
    """T-624: a present donor with a malformed RepoDigests list is a miss.

    The except branch must return an empty set, not None. None is "tag
    absent" and falls back to the stored digest. The other cases in this
    file feed null or a well-formed list, so that swap stays green.
    """
    api, root, exports = _seed(tmp_path, digests=[DIGEST])
    monkeypatch.setattr(api.subprocess, "run", _engine(donor_raw="{not-json"))
    monkeypatch.setattr(api, "export_from_image", lambda *args, **kwargs: pytest.fail("export"))
    assert _reuse(api, root, exports) is False
    assert not (root / NEW).exists()


def test_install_records_inspected_repo_digests(tmp_path):
    api = module()
    root = tmp_path / "clients"
    older = "sha256:" + ("11" * 32)
    installed_tree = api.install_from_tar(
        payload(), root, SHA, owner_uid=os.getuid(), repo_digests=[DIGEST, older],
    )
    proof = json.loads((installed_tree / "manifest.json").read_text())
    assert proof["repo_digests"] == [older, DIGEST]
