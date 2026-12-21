"""Certificate verification stays on in every hand-rolled stdlib HTTPS client.

Four modules now build their own TLS client (`scripts/db/hrana_transport.py`,
`scripts/health_service/turso_http.py`, `scripts/research/dropbox_writer.py`,
`scripts/runner/update_installed.py`) and the count grows. Two server-side
mTLS paths switch hostname checking off on purpose and pin the peer by CA;
nothing else may.
"""
from __future__ import annotations

import ast
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
ROOTS = ("scripts", "cloud")

# Pinned-certificate / mTLS paths: the peer is bound by `load_verify_locations`
# or an explicit `cafile`, so the hostname of the tunnel endpoint is not the
# identity being checked. Each has its own test.
PINNED_PEER_ALLOWLIST = {
    "scripts/api/services.py",
    "scripts/ib_gateway_remote/serve.py",
}

CLIENT_CONSTRUCTORS = {"HTTPSConnection", "HTTPSHandler"}


def _sources():
    for root in ROOTS:
        for path in (REPO_ROOT / root).rglob("*.py"):
            rel = path.relative_to(REPO_ROOT).as_posix()
            if "/tests/" in f"/{rel}" or path.name.startswith("test_"):
                continue
            yield rel, ast.parse(path.read_text(encoding="utf-8"), filename=rel)


def _disables_verification(node: ast.AST) -> bool:
    if isinstance(node, ast.Assign) or isinstance(node, ast.AnnAssign):
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        names = {t.attr for t in targets if isinstance(t, ast.Attribute)}
        names |= {t.id for t in targets if isinstance(t, ast.Name)}
        value = node.value
        if "check_hostname" in names and isinstance(value, ast.Constant) and value.value is False:
            return True
        if "verify_mode" in names and isinstance(value, ast.Attribute) and value.attr == "CERT_NONE":
            return True
    if isinstance(node, ast.Call):
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr == "_create_unverified_context":
            return True
    return False


def test_only_the_pinned_peer_paths_disable_certificate_verification():
    offenders = sorted(
        rel
        for rel, tree in _sources()
        if rel not in PINNED_PEER_ALLOWLIST
        and any(_disables_verification(node) for node in ast.walk(tree))
    )
    assert offenders == []


def test_hand_rolled_https_clients_use_the_verifying_default_context():
    offenders = []
    for rel, tree in _sources():
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if name not in CLIENT_CONSTRUCTORS:
                continue
            context = next((kw.value for kw in node.keywords if kw.arg == "context"), None)
            if context is None:
                continue  # stdlib default context, which verifies
            ok = (
                isinstance(context, ast.Call)
                and isinstance(context.func, ast.Attribute)
                and context.func.attr == "create_default_context"
            )
            if not ok:
                offenders.append(f"{rel}:{node.lineno}")
    assert sorted(offenders) == []
