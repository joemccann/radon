#!/usr/bin/env python3
"""Validate the production dotenv contract without expanding or printing values."""

from __future__ import annotations

import argparse
import ipaddress
import re
import stat
from pathlib import Path


KEY_PATTERN = re.compile(r"[A-Z][A-Z0-9_]*")
DOLLAR_REFERENCE = re.compile(r"\$\{?[A-Za-z_][A-Za-z0-9_]*\}?")
GATEWAY_PORT_BY_MODE = {"live": "4001", "paper": "4002"}
PRODUCTION_INVARIANTS = {
    # cloud = FastAPI must not own Compose lifecycle; the installed helper does.
    "IB_GATEWAY_MODE": "cloud",
    # Monorepo Hetzner host topology (schedulers on VPS). Not "local".
    "RADON_MODE": "hetzner",
    "NODE_ENV": "production",
    # Fail-closed allowlist interlock: every enforcement point compares the
    # value exactly to "1", so a typo'd "true" would pass required-env
    # presence while silently disabling the gate.
    "RADON_REQUIRE_OPERATOR_ALLOWLIST": "1",
}
HOST_ROLES = frozenset({"combined", "app", "broker"})


def required_keys(path: Path) -> list[str]:
    keys = [
        line.strip()
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    invalid = [key for key in keys if KEY_PATTERN.fullmatch(key) is None]
    duplicates = sorted({key for key in keys if keys.count(key) > 1})
    if invalid or duplicates:
        details = []
        if invalid:
            details.append("invalid keys: " + " ".join(invalid))
        if duplicates:
            details.append("duplicate keys: " + " ".join(duplicates))
        raise ValueError("; ".join(details))
    return keys


def dotenv_assignments(path: Path) -> tuple[dict[str, str], list[int]]:
    assignments: dict[str, str] = {}
    invalid_lines: list[int] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        key, separator, raw_value = stripped.partition("=")
        if not separator or KEY_PATTERN.fullmatch(key) is None:
            invalid_lines.append(number)
            continue
        assignments[key] = raw_value.strip()
    return assignments, invalid_lines


def literal_value(raw_value: str) -> str:
    if len(raw_value) >= 2 and raw_value[0] == raw_value[-1] and raw_value[0] in {"'", '"'}:
        return raw_value[1:-1]
    return raw_value


def gateway_contract_errors(assignments: dict[str, str]) -> list[str]:
    raw_mode = assignments.get("TRADING_MODE")
    raw_port = assignments.get("IB_GATEWAY_PORT")
    missing = [
        key
        for key, raw_value in (("TRADING_MODE", raw_mode), ("IB_GATEWAY_PORT", raw_port))
        if raw_value is None or literal_value(raw_value) == ""
    ]
    if missing:
        return ["missing gateway safety vars: " + " ".join(missing)]

    trading_mode = literal_value(raw_mode)
    gateway_port = literal_value(raw_port)
    expected_port = GATEWAY_PORT_BY_MODE.get(trading_mode)
    if expected_port is None:
        return ["TRADING_MODE must be live or paper; IB_GATEWAY_PORT cannot be validated"]
    if gateway_port != expected_port:
        return [
            "IB_GATEWAY_PORT does not match TRADING_MODE "
            "(live requires 4001; paper requires 4002)"
        ]
    return []


# Keys that belong to the DEMO deployment only and must never be set on a
# production host. RADON_SERVICE_TOKEN is the demo frontend's shared machine
# credential: it authenticates without a per-user identity, so it also skips
# the operator allowlist. Prod gates on loopback trust plus a Clerk JWT and
# leaves it unset; this refuses the env drift that would quietly widen that.
# Same interlock shape as the web side's RADON_AUTHLESS_TEST assertion (R-666).
# RADON_API_TEST_MODE stubs every broker path with synthetic fills (the demo
# VM's contract) and RADON_AUTH_DISABLED is the local-only auth escape hatch;
# neither has a production meaning, so a set value is env drift, not a knob.
# An explicitly blank value leaves each lane inert and is not a failure.
FORBIDDEN_PRODUCTION_KEYS = (
    "RADON_SERVICE_TOKEN",
    "RADON_API_TEST_MODE",
    "RADON_AUTH_DISABLED",
)


def forbidden_key_errors(assignments: dict[str, str]) -> list[str]:
    return [
        f"{key} is demo- or dev-only and must not be set on a production host"
        for key in FORBIDDEN_PRODUCTION_KEYS
        if key in assignments and literal_value(assignments[key]) != ""
    ]


def _literal_host_role(assignments: dict[str, str]) -> str:
    raw = assignments.get("RADON_HOST_ROLE")
    if raw is None or literal_value(raw) == "":
        return "combined"
    return literal_value(raw)


def _gateway_host_ok(role: str, host: str) -> bool:
    """Loopback on combined/broker. RFC1918 only on app. Never public, CGNAT, or DNS."""
    if role in {"combined", "broker"}:
        return host == "127.0.0.1"
    if role != "app":
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return bool(ip.version == 4 and ip.is_private and not ip.is_loopback)


def production_invariant_errors(assignments: dict[str, str]) -> list[str]:
    errors = [
        f"{key} must match the production safety invariant"
        for key, expected in PRODUCTION_INVARIANTS.items()
        if key not in assignments or literal_value(assignments[key]) != expected
    ]
    errors.extend(forbidden_key_errors(assignments))
    role = _literal_host_role(assignments)
    if role not in HOST_ROLES:
        errors.append("RADON_HOST_ROLE must be combined, app, or broker")
        return errors
    host = (
        literal_value(assignments["IB_GATEWAY_HOST"])
        if "IB_GATEWAY_HOST" in assignments
        else ""
    )
    if not _gateway_host_ok(role, host):
        if role == "app":
            errors.append(
                "IB_GATEWAY_HOST must be an RFC1918 address on the app host"
            )
        else:
            errors.append("IB_GATEWAY_HOST must match the production safety invariant")
    return errors


def validate(env_file: Path, contract: Path, *, skip_required: bool) -> list[str]:
    errors: list[str] = []
    if not env_file.is_file():
        return [f"env file not found: {env_file}"]
    if not contract.is_file():
        return [f"required-key contract not found: {contract}"]

    mode = stat.S_IMODE(env_file.stat().st_mode)
    if mode not in {0o600, 0o640}:
        errors.append(f"env file permissions must be 0600 or 0640 (found {mode:04o})")

    try:
        keys = required_keys(contract)
    except ValueError as exc:
        return [f"invalid required-key contract: {exc}"]
    assignments, invalid_lines = dotenv_assignments(env_file)
    if invalid_lines:
        errors.append("invalid dotenv assignments at lines: " + " ".join(map(str, invalid_lines)))

    if not skip_required:
        missing = [key for key in keys if key not in assignments]
        empty = [
            key
            for key in keys
            if key in assignments and assignments[key] in {"", "''", '\"\"'}
        ]
        if missing:
            errors.append("missing required vars: " + " ".join(missing))
        if empty:
            errors.append("empty required vars: " + " ".join(empty))

    unsafe = sorted(
        key
        for key, raw_value in assignments.items()
        if DOLLAR_REFERENCE.search(raw_value)
        and not (raw_value.startswith("'") and raw_value.endswith("'"))
    )
    if unsafe:
        errors.append("dollar-containing values must be single-quoted: " + " ".join(unsafe))
    errors.extend(production_invariant_errors(assignments))
    errors.extend(gateway_contract_errors(assignments))
    return errors


def main() -> int:
    default_contract = Path(__file__).resolve().parents[1] / "config" / "required-env.txt"
    parser = argparse.ArgumentParser()
    parser.add_argument("env_file", type=Path)
    parser.add_argument("contract", type=Path, nargs="?", default=default_contract)
    parser.add_argument("--skip-required", action="store_true")
    args = parser.parse_args()

    errors = validate(args.env_file, args.contract, skip_required=args.skip_required)
    if errors:
        for error in errors:
            print(f"[env-check] FAIL: {error}")
        return 1
    count = len(required_keys(args.contract))
    qualifier = "required-key checks skipped; " if args.skip_required else ""
    print(f"[env-check] ok ({qualifier}{count} contract keys)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
