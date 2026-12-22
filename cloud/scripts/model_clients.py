#!/usr/bin/env python3
"""Promote only CI-pinned operator CLIs exported from the exact gateway image.

Root-owned control-plane code; no application imports, vendor installers,
provider authentication, user-selected destination, or shell interpolation.
"""
from __future__ import annotations

import hashlib
import errno
import json
import os
from pathlib import Path
import re
import select
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time

ROOT = Path("/opt/radon-model-clients")
EXPORT_ROOT = Path("/var/lib/radon-model-export")
MODEL_CACHE_ROOT = Path("/var/lib/radon-private/model-gateway")
RECOVERY_ROOT = Path("/home/radon/radon")
# Pinned per-release payload bounds. Admission charges exactly these and the
# export/extraction code refuses anything larger, so the two cannot diverge.
# app-images.yml runs scripts/ci/check_model_client_bounds.py against the
# exact built gateway image: a bigger real bundle fails CI, not production.
# Observed for 38154af (2026-10-31): Linux payload 1621817729 bytes in ~148
# members (tar stream 1621964800); Darwin bundle.tar 700866560. ~+25% headroom.
LINUX_MAX_PAYLOAD_BYTES = 2_030_000_000
LINUX_MAX_MEMBERS = 1024
# Per member: header, data padding, GNU long-name header and name block.
LINUX_MAX_STREAM_BYTES = LINUX_MAX_PAYLOAD_BYTES + LINUX_MAX_MEMBERS * 2048 + 10240
DARWIN_MAX_EXPORT_BYTES = 1_120_000_000
DARWIN_MAX_MEMBERS = 32
# Root-owned admission authority, contract-tested against the exact image's
# model-artifacts.json. Never import or trust a mutable application manifest.
# Paths are relative to MODEL_CACHE_ROOT (HF_HOME=huggingface,
# FASTEMBED_CACHE_PATH=fastembed inside the gateway container).
_CHRONOS = "huggingface/hub/models--amazon--chronos-2/snapshots/29ec3766d36d6f73f0696f85560a422f50e8498c/"
_EMBEDDING = "fastembed/models--qdrant--bge-small-en-v1.5-onnx-q/snapshots/52398278842ec682c6f32300af41344b1c0b0bb2/"
PINNED_MODEL_FILES = (
    (_CHRONOS + "config.json", 1067, "ef1143bfdc9c0376d9a056eefca46cb4b1ec3d0ffacd541ff56feb40fb708031"),
    (_CHRONOS + "model.safetensors", 477930472, "ddcda3c7508bf2528087723e98a20707cc04b7f370ae275a9fd88078ddba4f42"),
    (_EMBEDDING + "config.json", 706, "13582bcf2effc85b7bf3d3f5532e686bc1c9ce86bb009d10f0ec33cbe92299dd"),
    (_EMBEDDING + "model_optimized.onnx", 66465124, "51f1bd0addd6e859e42c2c8021a5e5461385bb676a649f4b269aa445449f2431"),
    (_EMBEDDING + "special_tokens_map.json", 695, "5d5b662e421ea9fac075174bb0688ee0d9431699900b90662acd44b2a350503a"),
    (_EMBEDDING + "tokenizer.json", 711396, "d241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66"),
    (_EMBEDDING + "tokenizer_config.json", 1242, "0b29c7bfc889e53b36d9dd3e686dd4300f6525110eaa98c76a5dafceb2029f53"),
)
PINNED_MODEL_FILE_BYTES = tuple(size for _path, size, _digest in PINNED_MODEL_FILES)
# Explicit operational margin beyond the bounded preparation allocations:
# journal/log growth, runtime writes and the previous release's recovery.
RUNTIME_RESERVE_BYTES = 1024 * 1024 * 1024
RUNTIME_RESERVE_INODES = 1024
EXPORT_NAME = "radon-model-client-export"
# Production wall-clock budget for one image export. CI measures on shared
# runners with cold layer reads, so the bounds checker passes a larger budget;
# byte and member bounds are enforced identically either way.
EXPORT_DEADLINE_SECONDS = 60
HELPERS = ("__init__.py", "client.py", "cli.py", "cli_bridge.py")
PACKAGES = {"claude": "@anthropic-ai/claude-code", "codex": "@openai/codex", "grok": "@xai-official/grok"}


def _space_probe(path: Path) -> tuple[int, int, int, int]:
    """Read the destination filesystem without creating installation paths."""
    anchor = path
    while True:
        try:
            descriptor = os.open(anchor, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            break
        except FileNotFoundError:
            if anchor == anchor.parent:
                raise
            anchor = anchor.parent
    try:
        info = os.fstat(descriptor)
        volume = os.fstatvfs(descriptor)
        block = volume.f_frsize or volume.f_bsize
        if block <= 0 or volume.f_bavail < 0:
            raise ValueError("unknown model filesystem capacity")
        # The supported production ext4 volumes report finite inode counts.
        # f_files=0 or f_favail=-1 may mean an unbounded/unknown filesystem;
        # neither is proof of usable inodes, so unsupported metadata refuses.
        if volume.f_files <= 0 or volume.f_favail < 0:
            raise ValueError("unknown model filesystem inode capacity")
        # f_bfree includes the root-only reserved pool. The model process runs
        # as UID1000, so only f_bavail is admission evidence even in this helper.
        return info.st_dev, block, volume.f_bavail * block, volume.f_favail
    finally:
        os.close(descriptor)


def _model_file_present(relative: str, size: int, sha256: str) -> bool:
    """A pinned model file already at its exact digest is never rewritten."""
    try:
        # UID1000 owns this tree: never follow a link or block on a FIFO.
        descriptor = os.open(MODEL_CACHE_ROOT / relative, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return False
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_size != size:
            return False
        with os.fdopen(os.dup(descriptor), "rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest() == sha256
    except OSError:
        return False
    finally:
        os.close(descriptor)


def _round(size: int, block: int) -> int:
    return -(-size // block) * block


def check_model_space() -> dict:
    """Admit the peak of the fixed sequential preparation stages per device."""
    paths = (ROOT, EXPORT_ROOT, MODEL_CACHE_ROOT, RECOVERY_ROOT)
    probes = {path: _space_probe(path) for path in paths}
    volumes = {}
    for device, block, available, inodes in probes.values():
        previous = volumes.setdefault(device, {"block": block, "available": available, "inodes": inodes, "stages": [0, 0], "inode_stages": [0, 0]})
        if block <= 0 or available < 0 or inodes < 0 or previous["block"] != block:
            raise ValueError("inconsistent model filesystem capacity")
        previous["available"] = min(previous["available"], available)
        previous["inodes"] = min(previous["inodes"], inodes)

    def add(path, first, second, first_inodes, second_inodes):
        volume = volumes[probes[path][0]]
        volume["stages"][0] += first
        volume["stages"][1] += second
        volume["inode_stages"][0] += first_inodes
        volume["inode_stages"][1] += second_inodes

    linux_block = probes[ROOT][1]
    # Each bounded member gets a padding block plus a directory/metadata block;
    # reserve additional blocks for our generated manifest and stage parents.
    linux_tree = LINUX_MAX_PAYLOAD_BYTES + (2 * LINUX_MAX_MEMBERS + 32) * linux_block
    linux_inodes = 2 * LINUX_MAX_MEMBERS + 32
    # Stage 0: the exported stream file and the extracted tree coexist.
    linux_stream = _round(LINUX_MAX_STREAM_BYTES, linux_block) + 32 * linux_block
    add(ROOT, linux_stream + linux_tree, linux_tree, linux_inodes, linux_inodes)
    # Linux's stream is closed before Darwin's stream and published copy coexist.
    # Dedupe against an identical previous release is decided only after the
    # export, so admission never discounts it.
    export_block = probes[EXPORT_ROOT][1]
    add(EXPORT_ROOT, 0, 2 * _round(DARWIN_MAX_EXPORT_BYTES, export_block) + 32 * export_block, 0, 32)
    cache_block = probes[MODEL_CACHE_ROOT][1]
    model_bytes = sum(_round(size, cache_block) for path, size, digest in PINNED_MODEL_FILES if not _model_file_present(path, size, digest))
    # Fixed cache parents/refs plus bounded pacing state and import receipts.
    model_bytes += 64 * cache_block + 2 * 65536
    model_inodes = 64 + len(PINNED_MODEL_FILE_BYTES) + 2
    add(MODEL_CACHE_ROOT, model_bytes, model_bytes, model_inodes, model_inodes)
    add(RECOVERY_ROOT, RUNTIME_RESERVE_BYTES, RUNTIME_RESERVE_BYTES, RUNTIME_RESERVE_INODES, RUNTIME_RESERVE_INODES)
    rows = []
    for device, volume in sorted(volumes.items()):
        required = max(volume["stages"])
        required_inodes = max(volume["inode_stages"])
        if volume["available"] < required or volume["inodes"] < required_inodes:
            raise OSError(errno.ENOSPC, "model preparation capacity insufficient")
        rows.append({"device": device, "available_bytes": volume["available"], "required_bytes": required, "available_inodes": volume["inodes"], "required_inodes": required_inodes})
    return {"filesystems": rows, "runtime_reserve_bytes": RUNTIME_RESERVE_BYTES, "runtime_reserve_inodes": RUNTIME_RESERVE_INODES}


def _trusted_root(root: Path, owner_uid: int) -> None:
    if not root.is_absolute() or ".." in root.parts:
        raise ValueError("non-canonical installation root")
    for parent in reversed(root.parents):
        info = parent.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid not in (0, owner_uid):
            raise ValueError("untrusted installation ancestor")
        if info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX:
            raise ValueError("writable installation ancestor")
    root.mkdir(mode=0o755, exist_ok=True)
    info = root.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != owner_uid or info.st_mode & 0o022:
        raise ValueError("untrusted installation root")


def _immutable_tree(root: Path, owner_uid: int) -> None:
    """Verify internal ancestors before trusting an existing immutable receipt."""
    for folder, dirs, files in os.walk(root, followlinks=False):
        parent=Path(folder);info=parent.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid!=owner_uid or info.st_mode&0o222:
            raise ValueError("untrusted existing client directory")
        for name in dirs:
            info=(parent/name).lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid!=owner_uid or info.st_mode&0o222:
                raise ValueError("untrusted existing client ancestor")
        for name in files:
            path=parent/name;info=path.lstat()
            if info.st_uid!=owner_uid:raise ValueError("untrusted existing client owner")
            if stat.S_ISLNK(info.st_mode):
                resolved=path.resolve(strict=True)
                if not resolved.is_relative_to(root):raise ValueError("existing client link escapes release")
                info=resolved.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_uid!=owner_uid or info.st_mode&0o222:
                raise ValueError("untrusted existing client file")


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _remove_stage(path: Path) -> None:
    if not path.exists():
        return
    for folder, _dirs, _files in os.walk(path, followlinks=False):
        os.chmod(folder, 0o700)
    shutil.rmtree(path)


def _activate(root: Path, release: str) -> None:
    current = root / "current"
    if current.exists() and not current.is_symlink():
        raise ValueError("current client selector is not a symlink")
    if current.is_symlink():
        previous=os.readlink(current)
        if not re.fullmatch(r"[0-9a-f]{40}",previous):raise ValueError("invalid previous client selector")
        if previous!=release:
            old=root/previous
            _immutable_tree(old,root.stat().st_uid)
            # Native sessions may still call the old auth helper. Start their
            # retention window at demotion, not at the original build date.
            os.utime(old,None)
    temporary = root / (".current-" + os.urandom(8).hex())
    try:
        temporary.symlink_to(release, target_is_directory=True)
        os.replace(temporary, current)
        descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    finally:
        temporary.unlink(missing_ok=True)


def _prune_releases(root: Path, release: str, owner_uid: int) -> None:
    candidates=[]
    for entry in root.iterdir():
        if re.fullmatch(r"[0-9a-f]{40}",entry.name) and entry.name!=release:
            if entry.is_symlink() or not entry.is_dir():raise ValueError("unsafe stale client release")
            candidates.append(entry)
    _prune_stale(candidates,owner_uid)


def _prune_stale(candidates: list[Path], owner_uid: int) -> None:
    """Keep the selected release plus the newest demoted one (the rollback
    target). Older ones go once demoted for two hours: native sessions may
    still resolve modules under a just-demoted tree."""
    cutoff=time.time()-7200
    for stale in sorted(candidates,key=lambda item:item.stat().st_mtime,reverse=True)[1:]:
        if stale.stat().st_mtime>=cutoff:continue
        _immutable_tree(stale,owner_uid)
        _remove_stage(stale)


def _tree_entries(root: Path) -> dict:
    """Relative path -> (kind, permission bits, size or link target)."""
    entries={}
    for folder, dirs, files in os.walk(root, followlinks=False):
        parent=Path(folder)
        for name in (*dirs,*files):
            path=parent/name;info=path.lstat();relative=path.relative_to(root).as_posix()
            if stat.S_ISLNK(info.st_mode):entries[relative]=("link",0,os.readlink(path))
            elif stat.S_ISDIR(info.st_mode):entries[relative]=("dir",0,0)
            elif stat.S_ISREG(info.st_mode):entries[relative]=("file",stat.S_IMODE(info.st_mode),info.st_size)
            else:raise ValueError("unsupported client tree entry")
    return entries


def _same_bytes(left: Path, right: Path) -> bool:
    with left.open("rb") as one, right.open("rb") as two:
        while True:
            first=one.read(1048576);second=two.read(1048576)
            if first!=second:return False
            if not first:return True


def _link_identical_release(root: Path, stage: Path, release: str, owner_uid: int) -> bool:
    """Swap staged files for hardlinks into the selected release when every
    entry except our receipt is byte-identical. Files are root-owned 0444/0555
    inodes inside 0555 trees; a link is a second name for an immutable inode,
    so removing either release never alters the other. Never a symlink."""
    current=root/"current"
    if not current.is_symlink():return False
    donor_name=os.readlink(current)
    if not re.fullmatch(r"[0-9a-f]{40}",donor_name) or donor_name==release:return False
    donor=root/donor_name
    try:
        _verify_linux_release(root,donor_name,owner_uid)
        staged=_tree_entries(stage);previous=_tree_entries(donor)
        staged.pop("manifest.json",None);previous.pop("manifest.json",None)
        if staged!=previous:return False
        files=[name for name,(kind,_mode,_size) in staged.items() if kind=="file"]
        if not all(_same_bytes(stage/name,donor/name) for name in files):return False
    except (OSError,ValueError,json.JSONDecodeError,KeyError,TypeError):
        return False
    for name in files:
        temporary=(stage/name).with_name(".link-"+os.urandom(8).hex())
        os.link(donor/name,temporary)
        os.replace(temporary,stage/name)
    return True


def install_from_tar(stream, root: Path, release: str, *, owner_uid: int = 0, image_id: str | None = None, payload_sha256: str | None = None, repo_digests: list[str] | None = None, activate: bool = True) -> Path:
    """Validate a bounded payload completely before selecting the new release."""
    if not isinstance(release, str) or not re.fullmatch(r"[0-9a-f]{40}", release):
        raise ValueError("exact release SHA required")
    root = Path(root)
    _trusted_root(root, owner_uid)
    stage = Path(tempfile.mkdtemp(prefix=".stage-", dir=root))
    target = root / release
    try:
        size = count = 0
        with tarfile.open(fileobj=stream, mode="r|") as archive:
            for member in archive:
                count += 1
                size += max(0, member.size)
                name = Path(member.name)
                if count > LINUX_MAX_MEMBERS or size > LINUX_MAX_PAYLOAD_BYTES:
                    raise ValueError("client archive exceeds bounds")
                if name.is_absolute() or ".." in name.parts or not (member.isdir() or member.isfile() or member.issym()):
                    raise ValueError("unsafe client archive member")
                if name.parts and name.parts[0] == "model_gateway" and name.as_posix() not in {"model_gateway", *("model_gateway/" + file for file in HELPERS)}:
                    raise ValueError("native gateway code is forbidden on client hosts")
                if name.parts and name.parts[0] == "lib":
                    raise ValueError("reserved client helper directory")
                if name.as_posix() == "manifest.json":
                    raise ValueError("reserved client manifest")
                if member.issym():
                    if os.path.isabs(member.linkname):
                        raise ValueError("absolute client archive link")
                    resolved = (stage / name.parent / member.linkname).resolve()
                    if not resolved.is_relative_to(stage):
                        raise ValueError("client archive link escapes release")
                archive.extract(member, stage, filter="data")
        package = json.loads((stage / "package.json").read_text())
        versions = {name: package["dependencies"][package_name] for name, package_name in PACKAGES.items()}
        versions["agy"] = json.loads((stage / "antigravity.json").read_text())["version"]
        if any(not isinstance(value, str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", value) for value in versions.values()):
            raise ValueError("client package version is not pinned")
        node = stage / "node"
        if not node.is_file() or node.is_symlink():
            raise ValueError("pinned Node payload missing")
        os.replace(node, stage / "bin/node")
        helper_hashes = {}
        for name in HELPERS:
            source = stage / "model_gateway" / name
            if not source.is_file() or source.is_symlink():
                raise ValueError("missing trusted client helper")
            helper_hashes["model_gateway/" + name] = _digest(source)
        (stage / "lib").mkdir()
        os.rename(stage / "model_gateway", stage / "lib/model_gateway")
        hashes = {}
        for name in (*PACKAGES, "agy", "node"):
            path = (stage / "bin" / name).resolve()
            if not path.is_relative_to(stage) or not path.is_file():
                raise ValueError("missing or escaping client executable")
            hashes[name] = _digest(path)
        proof = {"version": 1, "release_sha": release, "cli_versions": versions, "sha256": hashes, "helper_sha256": helper_hashes}
        if image_id is not None:
            proof["image_id"] = _normalize_image_id(image_id)
        # Only the image's inspected label belongs here. Callers must not pass an argv hash.
        if payload_sha256 is not None:
            proof["payload_sha256"] = _normalize_payload_sha256(payload_sha256)
        stamped = _stamp_repo_digests(repo_digests)
        if stamped is not None:
            proof["repo_digests"] = stamped
        manifest = stage / "manifest.json"
        with manifest.open("w") as output:
            json.dump(proof, output, sort_keys=True)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        for folder, _dirs, files in os.walk(stage, followlinks=False):
            for name in files:
                path = Path(folder, name)
                if not path.is_symlink():
                    mode = path.stat().st_mode
                    os.chmod(path, 0o555 if mode & 0o111 else 0o444)
        existing = target.exists() or target.is_symlink()
        if not existing:
            # Content-addressed: an unchanged payload costs a receipt, not 1.6G.
            _link_identical_release(root, stage, release, owner_uid)
        for folder, _dirs, _files in os.walk(stage, followlinks=False):
            os.chmod(folder, 0o555)
        if existing:
            info = target.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != owner_uid or info.st_mode & 0o222:
                raise ValueError("untrusted existing client release")
            _immutable_tree(target, owner_uid)
            existing_proof = json.loads((target / "manifest.json").read_text())
            existing_proof.pop("image_id", None)
            existing_proof.pop("payload_sha256", None)
            existing_proof.pop("repo_digests", None)
            compare = dict(proof)
            compare.pop("image_id", None)
            compare.pop("payload_sha256", None)
            compare.pop("repo_digests", None)
            if existing_proof != compare:
                raise ValueError("existing release differs from CI payload")
            for name, digest in hashes.items():
                if _digest(target / "bin" / name) != digest:
                    raise ValueError("existing client payload changed")
            for name, digest in helper_hashes.items():
                if _digest(target / "lib" / name) != digest:
                    raise ValueError("existing client helper changed")
        else:
            os.rename(stage, target)
        if activate:
            _activate(root, release)
            _prune_releases(root, release, owner_uid)
        return target
    finally:
        _remove_stage(stage)


def export_from_image(
    engine: str,
    image: str,
    target,
    *,
    darwin: bool = False,
    deadline_seconds: float = EXPORT_DEADLINE_SECONDS,
) -> None:
    """An isolated unprivileged container exports bytes; nothing runs on root."""
    # --log-driver=none: the host default is journald, which copied this whole
    # tar stream into the journal (~79 MB per 8h, 2026-11-14). stdout still
    # reaches this pipe.
    command = [engine, "run", "--rm", "--read-only", "--log-driver=none", "--name", EXPORT_NAME, "--pull=never", "--network", "none", "--user", "1000:1000", "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--entrypoint", "tar", image, "--sort=name", "--mtime=@0", "--owner=0", "--group=0", "--numeric-owner", "-cf", "-"]
    if darwin:
        command += ["-C", "/opt/radon-darwin", "."]
    else:
        command += ["-C", "/opt/radon-clis", ".", "-C", "/usr/local/bin", "node", "-C", "/home/radon/radon/scripts", *("model_gateway/" + name for name in HELPERS)]
    subprocess.run([engine, "rm", "-f", EXPORT_NAME], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10, check=False)
    # Export is preparation, never the systemd service's main process. Podman
    # otherwise adopts the inherited socket and publishes its conmon MAINPID.
    export_env = os.environ.copy()
    export_env.pop("NOTIFY_SOCKET", None)
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=export_env)
    deadline = time.monotonic() + deadline_seconds
    received = 0
    try:
        assert process.stdout is not None
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("client export deadline")
            if not select.select([process.stdout], [], [], min(remaining, 1))[0]:
                continue
            chunk = os.read(process.stdout.fileno(), 65536)
            if not chunk:
                break
            received += len(chunk)
            if received > (DARWIN_MAX_EXPORT_BYTES if darwin else LINUX_MAX_STREAM_BYTES):
                raise ValueError("client export exceeds bounds")
            target.write(chunk)
        if process.wait(timeout=5) != 0:
            raise ValueError("client export failed")
        target.flush()
        target.seek(0)
    finally:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=5)
        if process.stdout:
            process.stdout.close()
        subprocess.run([engine, "rm", "-f", EXPORT_NAME], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10, check=False)


# codex-code-mode-host: Codex >= 0.179 runs every tool call through it.
DARWIN_COMMANDS = (*PACKAGES, "rg", "codex-code-mode-host")
DARWIN_FILES = {"package.json", *("bin/"+name for name in DARWIN_COMMANDS), *("model_gateway/"+name for name in HELPERS)}


def _darwin_payload(stream):
    files = {}
    package = None
    total = count = 0
    stream.seek(0)
    with tarfile.open(fileobj=stream,mode="r|") as archive:
        for member in archive:
            count += 1
            if count > DARWIN_MAX_MEMBERS: raise ValueError("Darwin client archive exceeds bounds")
            name = Path(member.name).as_posix().removeprefix("./")
            if member.isdir() and name in {".","bin","model_gateway"}:
                continue
            if name not in DARWIN_FILES or name in files or not member.isfile():
                raise ValueError("Darwin archive contains an unrecognized member")
            total += member.size
            if total > DARWIN_MAX_EXPORT_BYTES or member.size <= 0:
                raise ValueError("Darwin client archive exceeds bounds")
            source = archive.extractfile(member)
            if source is None: raise ValueError("Darwin client payload is missing")
            digest = hashlib.sha256()
            data = bytearray()
            while raw := source.read(65536):
                digest.update(raw)
                if name == "package.json":
                    if len(data)+len(raw) > 65536: raise ValueError("Darwin package metadata exceeds bounds")
                    data.extend(raw)
            files[name] = {"sha256":digest.hexdigest(),"size":member.size}
            if name == "package.json": package=json.loads(data)
    if set(files) != DARWIN_FILES or not isinstance(package,dict):
        raise ValueError("Darwin archive is incomplete")
    versions={name:package["dependencies"][provider] for name,provider in PACKAGES.items()}
    if any(not isinstance(value,str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+",value) for value in versions.values()):
        raise ValueError("Darwin CLI versions must be pinned")
    return files,versions


def publish_darwin_bundle(stream, root: Path, release: str, *, owner_uid: int = 0) -> Path:
    if not isinstance(release,str) or not re.fullmatch(r"[0-9a-f]{40}",release):
        raise ValueError("exact Darwin release SHA required")
    root=Path(root);_trusted_root(root,owner_uid)
    files,versions=_darwin_payload(stream)
    size=stream.seek(0,os.SEEK_END)
    if size>DARWIN_MAX_EXPORT_BYTES:raise ValueError("Darwin export exceeds bounds")
    stream.seek(0)
    digest=hashlib.file_digest(stream,"sha256").hexdigest()
    stream.seek(0)
    stage=Path(tempfile.mkdtemp(prefix=".darwin-",dir=root));target=root/release
    try:
        bundle=stage/"bundle.tar"
        received=0
        donor=None if (target.exists() or target.is_symlink()) else _identical_darwin_donor(root,release,digest,size,owner_uid)
        if donor is not None:
            # Content-addressed: the same bytes keep one immutable inode.
            os.link(donor/"bundle.tar",bundle);received=size
        else:
            with bundle.open("xb") as output:
                while raw:=stream.read(65536):
                    received+=len(raw)
                    if received>DARWIN_MAX_EXPORT_BYTES:raise ValueError("Darwin export exceeds bounds")
                    output.write(raw)
                output.flush();os.fsync(output.fileno())
        proof={"version":1,"platform":"darwin-arm64","release_sha":release,"sha256":_digest(bundle),"size":received,"files":files,"cli_versions":versions}
        manifest=stage/"manifest.json"
        with manifest.open("x") as output:
            json.dump(proof,output,sort_keys=True);output.write("\n");output.flush();os.fsync(output.fileno())
        bundle.chmod(0o444);manifest.chmod(0o444);stage.chmod(0o555)
        if target.exists() or target.is_symlink():
            info=target.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid!=owner_uid or info.st_mode&0o222:
                raise ValueError("unsafe existing Darwin export")
            if json.loads((target/"manifest.json").read_text())!=proof or _digest(target/"bundle.tar")!=proof["sha256"]:
                raise ValueError("Darwin release differs from CI payload")
        else:
            os.rename(stage,target)
        return target
    finally:
        _remove_stage(stage)


def _identical_darwin_donor(root: Path, release: str, digest: str, size: int, owner_uid: int) -> Path | None:
    """A verified export whose receipt proves the same bundle bytes."""
    names=[]
    current=root/"current"
    if current.is_symlink():names.append(os.readlink(current))
    names+=sorted(entry.name for entry in root.iterdir() if entry.name not in names)
    for name in names:
        if name==release or not re.fullmatch(r"[0-9a-f]{40}",name):continue
        folder=root/name
        try:
            if folder.is_symlink() or not folder.is_dir():continue
            proof=json.loads((folder/"manifest.json").read_text())
            if not isinstance(proof,dict) or proof.get("sha256")!=digest or proof.get("size")!=size:continue
            _verify_darwin_export(root,name,owner_uid)
            return folder
        except (OSError,ValueError,json.JSONDecodeError):
            continue
    return None


def activate_darwin_export(root: Path, release: str, *, owner_uid: int = 0) -> None:
    root=Path(root);_trusted_root(root,owner_uid)
    _verify_darwin_export(root,release,owner_uid)
    _activate(root,release)
    candidates=[]
    for entry in root.iterdir():
        if re.fullmatch(r"[0-9a-f]{40}",entry.name) and entry.name!=release and entry.is_dir() and not entry.is_symlink():
            info=entry.lstat()
            if info.st_uid!=owner_uid or info.st_mode&0o222:raise ValueError("unsafe stale Darwin export")
            candidates.append(entry)
    _prune_stale(candidates,owner_uid)


def _verify_darwin_export(root: Path, release: str, owner_uid: int) -> None:
    if not isinstance(release,str) or not re.fullmatch(r"[0-9a-f]{40}",release):raise ValueError("invalid Darwin release")
    folder=root/release
    _immutable_tree(folder,owner_uid)
    for path in (folder,folder/"manifest.json",folder/"bundle.tar"):
        info=path.lstat()
        if info.st_uid!=owner_uid or stat.S_ISLNK(info.st_mode) or info.st_mode&0o222:
            raise ValueError("Darwin export is not immutable and root-owned")
    proof=json.loads((folder/"manifest.json").read_text())
    if proof.get("release_sha")!=release or proof.get("platform")!="darwin-arm64" or proof.get("sha256")!=_digest(folder/"bundle.tar") or proof.get("size")!=(folder/"bundle.tar").stat().st_size:
        raise ValueError("Darwin export proof mismatch")


def _verify_linux_release(root: Path, release: str, owner_uid: int) -> None:
    if not isinstance(release,str) or not re.fullmatch(r"[0-9a-f]{40}",release):
        raise ValueError("invalid recovery release")
    folder=root/release
    _immutable_tree(folder,owner_uid)
    receipt=folder/"manifest.json"
    if receipt.is_symlink():raise ValueError("unsafe recovery receipt")
    proof=json.loads(receipt.read_text())
    required={"version","release_sha","cli_versions","sha256","helper_sha256"}
    optional={"image_id","payload_sha256","repo_digests"}
    if not isinstance(proof,dict) or not required<=set(proof) or set(proof)-required-optional or type(proof["version"]) is not int or proof["version"]!=1 or proof["release_sha"]!=release:
        raise ValueError("recovery client receipt mismatch")
    if "image_id" in proof:
        _normalize_image_id(proof["image_id"])
    if "payload_sha256" in proof:
        _normalize_payload_sha256(proof["payload_sha256"])
    if "repo_digests" in proof:
        _require_repo_digests(proof["repo_digests"])
    versions=proof["cli_versions"]
    if not isinstance(versions,dict) or set(versions)!={*PACKAGES,"agy"} or any(not isinstance(value,str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+",value) for value in versions.values()):
        raise ValueError("recovery client versions are not pinned")
    binaries=proof["sha256"];helpers=proof["helper_sha256"]
    if not isinstance(binaries,dict) or set(binaries)!={*PACKAGES,"agy","node"} or not isinstance(helpers,dict) or set(helpers)!={"model_gateway/"+name for name in HELPERS}:
        raise ValueError("recovery client hash inventory mismatch")
    for hashes,parent in ((binaries,folder/"bin"),(helpers,folder/"lib")):
        for name,expected in hashes.items():
            if not isinstance(expected,str) or not re.fullmatch(r"[0-9a-f]{64}",expected) or _digest(parent/name)!=expected:
                raise ValueError("recovery client digest mismatch")


PAYLOAD_LABEL = "radon.model-clients.payload-sha256"


def _normalize_payload_sha256(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("client payload hash is not a sha256 digest")
    value = value.strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", value):
        raise ValueError("client payload hash is not a sha256 digest")
    return value


def _normalize_image_id(image_id: str) -> str:
    if not isinstance(image_id,str):
        raise ValueError("gateway image id is not a sha256 digest")
    image_id=image_id.strip().lower()
    if re.fullmatch(r"[0-9a-f]{64}",image_id):
        image_id="sha256:"+image_id
    if not re.fullmatch(r"sha256:[0-9a-f]{64}",image_id):
        raise ValueError("gateway image id is not a sha256 digest")
    return image_id


def _image_id(engine: str, image: str) -> str:
    if engine not in ("/usr/bin/podman","/usr/bin/docker"):
        raise ValueError("unsupported container engine")
    if not re.fullmatch(r"ghcr\.io/joemccann/radon-model-gateway:[0-9a-f]{40}",image):
        raise ValueError("refusing an image that is not an exact gateway SHA")
    result=subprocess.run([engine,"image","inspect","--format","{{.Id}}",image],capture_output=True,text=True,timeout=20,check=False)
    if result.returncode!=0:
        raise ValueError("gateway image id unavailable")
    return _normalize_image_id(result.stdout.strip())


def _gateway_sha_from_names(repository: str, tag: str) -> str | None:
    if not isinstance(repository,str) or not isinstance(tag,str) or not re.fullmatch(r"[0-9a-f]{40}",tag):
        return None
    # Podman may prefix a pulled GHCR name with localhost/. ihash and moving tags are not donors.
    if re.fullmatch(r"(?:localhost/)?ghcr\.io/joemccann/radon-model-gateway",repository):
        return tag
    return None


def _local_gateway_shas_with_id(engine: str, image_id: str) -> set[str]:
    """SHA tags whose local image id matches, including names inspect-by-tag misses."""
    if engine not in ("/usr/bin/podman","/usr/bin/docker"):
        return set()
    result=subprocess.run(
        [engine,"images","--no-trunc","--format","{{.ID}}\t{{.Repository}}\t{{.Tag}}"],
        capture_output=True,text=True,timeout=20,check=False,
    )
    if result.returncode!=0:
        return set()
    donors=set()
    for line in result.stdout.splitlines():
        parts=line.split("\t")
        if len(parts)!=3:
            continue
        try:
            if _normalize_image_id(parts[0])!=image_id:
                continue
        except ValueError:
            continue
        sha=_gateway_sha_from_names(parts[1],parts[2])
        if sha is not None:
            donors.add(sha)
    return donors


def _receipt_payload_sha256(folder: Path) -> str | None:
    try:
        proof=json.loads((folder/"manifest.json").read_text())
        if not isinstance(proof,dict) or "payload_sha256" not in proof:
            return None
        return _normalize_payload_sha256(proof["payload_sha256"])
    except (OSError,ValueError,TypeError,json.JSONDecodeError):
        return None


def _receipt_image_id(folder: Path) -> str | None:
    try:
        proof=json.loads((folder/"manifest.json").read_text())
        if not isinstance(proof,dict) or "image_id" not in proof:
            return None
        return _normalize_image_id(proof["image_id"])
    except (OSError,ValueError,TypeError,json.JSONDecodeError):
        return None


# Same identity image_matches_registry already trusts: a pulled gateway tag's
# RepoDigests entry. ihash retags copy one manifest, so two SHA tags share it
# even when podman {{.Id}} does not. Foreign names are ignored. A caller cannot
# supply this value; stage and reuse read it from inspect.
_GATEWAY_REPO_DIGEST = re.compile(
    r"^(?:localhost/)?ghcr\.io/joemccann/radon-model-gateway@sha256:[0-9a-f]{64}$"
)


def _require_repo_digests(digests) -> list[str]:
    if not isinstance(digests, list) or not digests or len(digests) > 8 or digests != sorted(set(digests)):
        raise ValueError("gateway repo digest is not a sha256 digest")
    for item in digests:
        _normalize_image_id(item)
    return digests


def _stamp_repo_digests(digests: list[str] | None) -> list[str] | None:
    if not digests:
        return None
    stamped = sorted({_normalize_image_id(item) for item in digests})
    return _require_repo_digests(stamped)


def _parse_repo_digests(raw: str) -> set[str]:
    text = raw.strip()
    if not text or text == "<no value>" or text == "null":
        return set()
    payload = json.loads(text)
    if payload is None:
        return set()
    if not isinstance(payload, list):
        raise ValueError("gateway repo digests unavailable")
    found = set()
    for item in payload:
        if not isinstance(item, str):
            raise ValueError("gateway repo digests unavailable")
        item = item.strip().lower()
        if not _GATEWAY_REPO_DIGEST.fullmatch(item):
            continue
        found.add(_normalize_image_id(item.rsplit("@", 1)[-1]))
    return found


def _repo_digest_state(engine: str, image: str) -> set[str] | None:
    """Digests of a local exact SHA tag, or None when that tag is not local.

    An empty set means the tag is present and has no usable gateway repo
    digest. A present image stays authoritative: the receipt is not a substitute.
    """
    if engine not in ("/usr/bin/podman", "/usr/bin/docker"):
        return None
    if not re.fullmatch(r"ghcr\.io/joemccann/radon-model-gateway:[0-9a-f]{40}", image):
        return None
    saw = False
    for name in (image, "localhost/" + image):
        result = subprocess.run(
            [engine, "image", "inspect", "--format", "{{json .RepoDigests}}", name],
            capture_output=True, text=True, timeout=20, check=False,
        )
        if result.returncode != 0:
            continue
        saw = True
        try:
            found = _parse_repo_digests(result.stdout)
        except (ValueError, json.JSONDecodeError):
            return set()
        if found:
            return found
        # The canonical name resolved. Do not keep looking, and do not use a receipt.
        if name == image:
            return set()
    return set() if saw else None


def _optional_repo_digests(engine: str, image: str) -> list[str] | None:
    """Inspected repo digests, or None. Never a caller-supplied hash."""
    try:
        found = _repo_digest_state(engine, image)
    except (OSError, subprocess.SubprocessError):
        return None
    if not found:
        return None
    return sorted(found)


def _receipt_repo_digests(folder: Path) -> set[str]:
    try:
        proof = json.loads((folder / "manifest.json").read_text())
        if not isinstance(proof, dict) or "repo_digests" not in proof:
            return set()
        return set(_require_repo_digests(proof["repo_digests"]))
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return set()


def _payload_sources(payload: dict) -> tuple:
    """Label maps podman inspect can fill from different image parts.

    Config.Labels is the OCI image config (Dockerfile LABEL). Top-level
    Labels comes from containers/image inspect. Annotations comes from the
    OCI manifest. An empty Config.Labels map is not proof the others miss.
    """
    config=payload.get("Config")
    config_labels=config.get("Labels") if isinstance(config, dict) else None
    return (config_labels, payload.get("Labels"), payload.get("Annotations"))


def _label_from_inspect_json(raw: str) -> str:
    """Read PAYLOAD_LABEL from docker-compatible image inspect JSON.

    Podman `image inspect --format '{{index .Config.Labels "..."}}'` prints
    `<no value>` when the OCI config label is set (CIP-039). Default JSON
    inspect can carry the same hash under Config.Labels, top-level Labels,
    or manifest Annotations. An empty Config.Labels map does not hide the
    other two (CIP-041). A missing hash is a miss. A present value that is
    not a sha256 digest is a miss. Two sources that disagree are a miss.
    """
    try:
        payload=json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError("gateway payload label unavailable") from exc
    if isinstance(payload, list):
        if len(payload)!=1 or not isinstance(payload[0], dict):
            raise ValueError("gateway payload label unavailable")
        payload=payload[0]
    if not isinstance(payload, dict):
        raise ValueError("gateway payload label unavailable")
    found=None
    for labels in _payload_sources(payload):
        if not isinstance(labels, dict) or PAYLOAD_LABEL not in labels:
            continue
        value=labels[PAYLOAD_LABEL]
        if not isinstance(value, str):
            raise ValueError("gateway payload label is not a sha256 digest")
        value=value.strip().lower()
        if not re.fullmatch(r"[0-9a-f]{64}",value):
            raise ValueError("gateway payload label is not a sha256 digest")
        if found is None:
            found=value
        elif found!=value:
            raise ValueError("gateway payload labels disagree")
    if found is None:
        raise ValueError("gateway payload label is not a sha256 digest")
    return found


def _optional_payload_label(engine: str, image: str) -> str | None:
    """Inspected label, or None. Never a caller-supplied hash."""
    try:
        return _payload_label(engine, image)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _donor_payload_for_reuse(engine: str, image: str, folder: Path) -> str | None:
    """Live label when the donor tag exists. Receipt hash only when the tag is gone.

    A present image with a missing or malformed label is not a donor. The
    receipt is not a substitute for that live label, so a rebuilt tag cannot
    reuse clients recorded for an older payload.
    """
    if engine not in ("/usr/bin/podman","/usr/bin/docker"):
        return None
    if not re.fullmatch(r"ghcr\.io/joemccann/radon-model-gateway:[0-9a-f]{40}",image):
        return None
    result=subprocess.run([engine,"image","inspect",image],capture_output=True,text=True,timeout=20,check=False)
    if result.returncode==0:
        try:
            return _label_from_inspect_json(result.stdout)
        except ValueError:
            return None
    return _receipt_payload_sha256(folder)


def _payload_label(engine: str, image: str) -> str:
    """Read the CIP-024 client-payload label. Missing or malformed is a miss."""
    if engine not in ("/usr/bin/podman","/usr/bin/docker"):
        raise ValueError("unsupported container engine")
    if not re.fullmatch(r"ghcr\.io/joemccann/radon-model-gateway:[0-9a-f]{40}",image):
        raise ValueError("refusing an image that is not an exact gateway SHA")
    result=subprocess.run([engine,"image","inspect",image],capture_output=True,text=True,timeout=20,check=False)
    if result.returncode!=0:
        raise ValueError("gateway payload label unavailable")
    return _label_from_inspect_json(result.stdout)


def _copy_verified_tree(source: Path, stage: Path) -> None:
    for folder, dirnames, filenames in os.walk(source, followlinks=False):
        parent=Path(folder)
        relative=parent.relative_to(source)
        target=stage/relative
        target.mkdir(parents=True, exist_ok=True)
        for name in dirnames:
            info=(parent/name).lstat()
            if not stat.S_ISDIR(info.st_mode):
                raise ValueError("client directory is not reusable")
        for name in filenames:
            path=parent/name
            info=path.lstat()
            if not stat.S_ISREG(info.st_mode):
                raise ValueError("client file is not reusable")
            destination=target/name
            if relative==Path(".") and name=="manifest.json":
                # The receipt is rewritten for the new SHA: never share it.
                destination.write_bytes(path.read_bytes())
                os.chmod(destination,0o555 if info.st_mode&0o111 else 0o444)
            else:
                # Verified immutable payload: a second name, not a second copy.
                os.link(path,destination)
    for folder, _dirnames, _filenames in os.walk(stage, followlinks=False):
        os.chmod(folder,0o555)


def _clone_verified_release(root: Path, exports: Path, donor: str, release: str, owner_uid: int, image_id: str | None = None, payload_sha256: str | None = None, repo_digests: list[str] | None = None, activate: bool = True) -> None:
    """Copy one verified image's receipts onto a new exact SHA without exporting."""
    _verify_linux_release(root,donor,owner_uid)
    _verify_darwin_export(exports,donor,owner_uid)
    if (root/release).exists() or (exports/release).exists():
        raise ValueError("release clients already exist")
    linux_parent=darwin_parent=None
    linux_moved=darwin_moved=False
    try:
        linux_parent=Path(tempfile.mkdtemp(prefix=".reuse-",dir=root))
        darwin_parent=Path(tempfile.mkdtemp(prefix=".reuse-",dir=exports))
        linux_stage=linux_parent/release
        _copy_verified_tree(root/donor,linux_stage)
        proof=json.loads((linux_stage/"manifest.json").read_text())
        proof["release_sha"]=release
        if image_id is not None:
            proof["image_id"]=_normalize_image_id(image_id)
        # The live hash, never a caller argv. A donor receipt that predates
        # the field still records it so the next pruned tag can match.
        if payload_sha256 is not None:
            proof["payload_sha256"]=_normalize_payload_sha256(payload_sha256)
        # Live digests of this image, never the donor receipt and never argv.
        proof.pop("repo_digests", None)
        stamped=_stamp_repo_digests(repo_digests)
        if stamped is not None:
            proof["repo_digests"]=stamped
        manifest=linux_stage/"manifest.json"
        manifest.chmod(0o644)
        with manifest.open("w") as output:
            json.dump(proof,output,sort_keys=True)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        manifest.chmod(0o444)
        os.chmod(linux_stage,0o555)
        _verify_linux_release(linux_parent,release,owner_uid)
        # macOS refuses to rename a directory that is not owner-writable.
        os.chmod(linux_stage,0o700)
        darwin_stage=darwin_parent/release
        _copy_verified_tree(exports/donor,darwin_stage)
        darwin_proof=json.loads((darwin_stage/"manifest.json").read_text())
        darwin_proof["release_sha"]=release
        bundle=darwin_stage/"bundle.tar"
        if _digest(bundle)!=darwin_proof["sha256"] or bundle.stat().st_size!=darwin_proof["size"]:
            raise ValueError("cloned Darwin bundle does not match its receipt")
        darwin_manifest=darwin_stage/"manifest.json"
        darwin_manifest.chmod(0o644)
        with darwin_manifest.open("w") as output:
            json.dump(darwin_proof,output,sort_keys=True)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        darwin_manifest.chmod(0o444)
        os.chmod(darwin_stage,0o555)
        _verify_darwin_export(darwin_parent,release,owner_uid)
        os.chmod(darwin_stage,0o700)
        os.rename(linux_stage,root/release)
        linux_moved=True
        os.chmod(root/release,0o555)
        os.rename(darwin_stage,exports/release)
        darwin_moved=True
        os.chmod(exports/release,0o555)
        _verify_linux_release(root,release,owner_uid)
        _verify_darwin_export(exports,release,owner_uid)
        if activate:
            _activate(root,release)
            _prune_releases(root,release,owner_uid)
    except Exception:
        # A half-moved tree would make the export fallback refuse the release.
        # Leave a tree alone once current already names it.
        if linux_moved and not ((root/"current").is_symlink() and os.readlink(root/"current")==release):
            _remove_stage(root/release)
        if darwin_moved and not ((exports/"current").is_symlink() and os.readlink(exports/"current")==release):
            _remove_stage(exports/release)
        raise
    finally:
        for path in (linux_parent,darwin_parent):
            if path is not None:
                try:
                    _remove_stage(path)
                except OSError:
                    pass


def reuse_identical_image_clients(engine: str, image: str, release: str, *, root: Path | None = None, exports: Path | None = None, owner_uid: int = 0, activate: bool = True) -> bool:
    """Reuse clients already verified for this image id. A miss exports as before."""
    root=ROOT if root is None else Path(root)
    exports=EXPORT_ROOT/"releases" if exports is None else Path(exports)
    try:
        if not re.fullmatch(r"[0-9a-f]{40}",release) or image!="ghcr.io/joemccann/radon-model-gateway:"+release:
            return False
        _trusted_root(root,owner_uid)
        _trusted_root(exports,owner_uid)
        # An existing tree for this SHA is not proof. The registry tag is
        # mutable, so a rebuilt image must fall through to export and compare.
        if (root/release).exists() or (exports/release).exists():
            return False
        requested=_image_id(engine,image)
        donors=[]
        seen=set()
        def consider(name: str) -> None:
            if name in seen or name==release or not re.fullmatch(r"[0-9a-f]{40}",name):
                return
            folder=root/name
            if not folder.is_dir() or folder.is_symlink():
                return
            seen.add(name)
            donors.append(name)
        for entry in root.iterdir():
            if entry.name==release or not re.fullmatch(r"[0-9a-f]{40}",entry.name) or not entry.is_dir() or entry.is_symlink():
                continue
            donor_image="ghcr.io/joemccann/radon-model-gateway:"+entry.name
            try:
                if _image_id(engine,donor_image)==requested:
                    consider(entry.name)
            except (OSError,ValueError,subprocess.SubprocessError):
                continue
        if not donors:
            for name in _local_gateway_shas_with_id(engine,requested):
                consider(name)
            for entry in root.iterdir():
                if entry.name==release or not re.fullmatch(r"[0-9a-f]{40}",entry.name) or not entry.is_dir() or entry.is_symlink():
                    continue
                if _receipt_image_id(entry)==requested:
                    consider(entry.name)
        if not donors:
            # CIP-042: {{.Id}} missed two consecutive ihash retags. The pull
            # already records the shared registry digest in RepoDigests.
            try:
                requested_digests=set(_optional_repo_digests(engine,image) or [])
            except (OSError,ValueError,subprocess.SubprocessError):
                requested_digests=set()
            if requested_digests:
                for entry in root.iterdir():
                    if entry.name in seen or entry.name==release or not re.fullmatch(r"[0-9a-f]{40}",entry.name) or not entry.is_dir() or entry.is_symlink():
                        continue
                    donor_image="ghcr.io/joemccann/radon-model-gateway:"+entry.name
                    try:
                        live=_repo_digest_state(engine,donor_image)
                    except (OSError,ValueError,subprocess.SubprocessError):
                        continue
                    if live is None:
                        if _receipt_repo_digests(entry) & requested_digests:
                            consider(entry.name)
                    elif live & requested_digests:
                        consider(entry.name)
        if not donors:
            try:
                requested_payload=_payload_label(engine,image)
            except (OSError,ValueError,subprocess.SubprocessError):
                requested_payload=None
            if requested_payload:
                for entry in root.iterdir():
                    if entry.name in seen or entry.name==release or not re.fullmatch(r"[0-9a-f]{40}",entry.name) or not entry.is_dir() or entry.is_symlink():
                        continue
                    donor_image="ghcr.io/joemccann/radon-model-gateway:"+entry.name
                    try:
                        if _donor_payload_for_reuse(engine,donor_image,entry)==requested_payload:
                            consider(entry.name)
                    except (OSError,ValueError,subprocess.SubprocessError):
                        continue
        try:
            stamp_payload=_payload_label(engine,image)
        except (OSError,ValueError,subprocess.SubprocessError):
            stamp_payload=None
        try:
            stamp_digests=_optional_repo_digests(engine,image)
        except (OSError,ValueError,subprocess.SubprocessError):
            stamp_digests=None
        for donor in sorted(donors):
            try:
                _clone_verified_release(root,exports,donor,release,owner_uid,image_id=requested,payload_sha256=stamp_payload,repo_digests=stamp_digests,activate=activate)
                return True
            except (OSError,ValueError,subprocess.SubprocessError,json.JSONDecodeError):
                continue
        return False
    except (OSError,ValueError,subprocess.SubprocessError,json.JSONDecodeError):
        return False


def activate_staged_clients(engine: str, image: str, release: str, *, root: Path | None = None, exports: Path | None = None, owner_uid: int = 0) -> bool:
    """Select a tree staged before teardown when its receipt names this exact local image id.

    Tree existence alone is not proof (a rebuilt tag must still export), so the
    receipt's image id must equal the image id inspected now. Any miss returns
    False and promotion falls through to reuse/export exactly as before.
    """
    root=ROOT if root is None else Path(root)
    exports=EXPORT_ROOT/"releases" if exports is None else Path(exports)
    try:
        if not re.fullmatch(r"[0-9a-f]{40}",release) or image!="ghcr.io/joemccann/radon-model-gateway:"+release:
            return False
        _trusted_root(root,owner_uid)
        _trusted_root(exports,owner_uid)
        if not (root/release).is_dir() or (root/release).is_symlink() or not (exports/release).is_dir():
            return False
        recorded=_receipt_image_id(root/release)
        if recorded is None or recorded!=_image_id(engine,image):
            return False
        _verify_linux_release(root,release,owner_uid)
        _verify_darwin_export(exports,release,owner_uid)
        _activate(root,release)
        _prune_releases(root,release,owner_uid)
        return True
    except (OSError,ValueError,subprocess.SubprocessError,json.JSONDecodeError):
        return False


def stage_clients(engine: str, image: str, release: str) -> str:
    """Prepare (never select) the exact release's clients while the old release serves."""
    check_model_space()
    _trusted_root(ROOT, 0)
    _trusted_root(EXPORT_ROOT, 0)
    if (ROOT/release).exists() or (EXPORT_ROOT/"releases"/release).exists():
        return "model clients already present for release; promotion verifies them"
    if reuse_identical_image_clients(engine, image, release, activate=False):
        return "model clients staged from verified identical image"
    image_id=_image_id(engine,image)
    payload_sha256=_optional_payload_label(engine,image)
    repo_digests=_optional_repo_digests(engine,image)
    with tempfile.TemporaryFile(dir=ROOT) as stream:
        export_from_image(engine, image, stream)
        install_from_tar(stream, ROOT, release, image_id=image_id, payload_sha256=payload_sha256, repo_digests=repo_digests, activate=False)
    with tempfile.TemporaryFile(dir=EXPORT_ROOT) as stream:
        export_from_image(engine,image,stream,darwin=True)
        publish_darwin_bundle(stream,EXPORT_ROOT/"releases",release)
    return "model clients staged from exact CI image"


def recover_clients(release: str, *, root: Path | None = None, exports: Path | None = None, owner_uid: int = 0) -> None:
    """Reuse a verified release; recovery never allocates another native bundle."""
    if not isinstance(release,str) or not re.fullmatch(r"[0-9a-f]{40}",release):
        raise ValueError("invalid recovery release")
    root=ROOT if root is None else Path(root)
    exports=EXPORT_ROOT if exports is None else Path(exports)
    # These roots must already exist: no mkdir/export/retention during recovery.
    for parent in (root,exports,exports/"releases"):
        if not parent.is_dir() or parent.is_symlink():raise ValueError("missing recovery client root")
        _trusted_root(parent,owner_uid)
    _verify_linux_release(root,release,owner_uid)
    _verify_darwin_export(exports/"releases",release,owner_uid)
    if not (root/"current").is_symlink() or os.readlink(root/"current")!=release:
        _activate(root,release)


def main(args: list[str]) -> int:
    if os.geteuid() != 0:
        return 64
    if args == ["check-space"]:
        try:
            print(json.dumps(check_model_space(), sort_keys=True))
        except Exception as exc:
            reason = errno.errorcode.get(exc.errno) if isinstance(exc, OSError) else None
            print("model disk admission failed: " + type(exc).__name__ + (" errno=" + reason if reason else ""), file=sys.stderr)
            return 78
        return 0
    if len(args)==2 and args[0]=="recover":
        try:
            recover_clients(args[1])
        except Exception as exc:
            print("model client recovery verification failed: "+type(exc).__name__,file=sys.stderr)
            return 78
        print("model clients recovered from exact immutable receipts")
        return 0
    if len(args)==2 and args[0]=="commit":
        try:
            activate_darwin_export(EXPORT_ROOT/"releases",args[1])
        except Exception as exc:
            print("Darwin export activation failed: "+type(exc).__name__,file=sys.stderr)
            return 78
        return 0
    if len(args)==4 and args[0]=="stage":
        engine, image, release = args[1:]
        if engine not in ("/usr/bin/podman", "/usr/bin/docker") or image != "ghcr.io/joemccann/radon-model-gateway:" + release or not re.fullmatch(r"[0-9a-f]{40}", release):
            return 64
        try:
            print(stage_clients(engine, image, release))
        except Exception as exc:
            print(f"model client staging failed: {type(exc).__name__}", file=sys.stderr)
            return 78
        return 0
    if len(args) != 3:
        return 64
    engine, image, release = args
    if engine not in ("/usr/bin/podman", "/usr/bin/docker") or image != "ghcr.io/joemccann/radon-model-gateway:" + release or not re.fullmatch(r"[0-9a-f]{40}", release):
        return 64
    try:
        check_model_space()
        _trusted_root(ROOT, 0)
        _trusted_root(EXPORT_ROOT, 0)
        # Staged before teardown (stage-model-clients): selection only, no export.
        if activate_staged_clients(engine, image, release):
            print("activated model clients staged before teardown")
            print("model clients promoted from exact CI image")
            return 0
        # A retagged image still has the clients exported for its previous SHA.
        # Reusing those verified bytes avoids two cold starts of the gateway
        # image during the deploy outage. Any miss keeps the export below.
        if reuse_identical_image_clients(engine, image, release):
            print("reused verified model clients for identical image")
            print("model clients promoted from exact CI image")
            return 0
        try:
            image_id=_image_id(engine,image)
        except (OSError,ValueError,subprocess.SubprocessError):
            image_id=None
        payload_sha256=_optional_payload_label(engine,image)
        repo_digests=_optional_repo_digests(engine,image)
        with tempfile.TemporaryFile(dir=ROOT) as stream:
            export_from_image(engine, image, stream)
            install_from_tar(stream, ROOT, release, image_id=image_id, payload_sha256=payload_sha256, repo_digests=repo_digests)
        with tempfile.TemporaryFile(dir=EXPORT_ROOT) as stream:
            export_from_image(engine,image,stream,darwin=True)
            publish_darwin_bundle(stream,EXPORT_ROOT/"releases",release)
    except Exception as exc:
        print(f"model client promotion failed: {type(exc).__name__}", file=sys.stderr)
        return 78
    print("model clients promoted from exact CI image")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
