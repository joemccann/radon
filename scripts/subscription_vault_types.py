"""Shared vault types and provider slot names for subscription token storage."""

from __future__ import annotations

from typing import Optional

SERVICE_NAME = "subscription-tokens"

# Canonical CLI subscription provider slots served by the vault broker.
PROVIDER_NAMES: frozenset[str] = frozenset({"anthropic", "codex", "grok", "antigravity"})

# old name -> current name. State written under the old name (sidecar rows,
# the sealed vault slot) stays readable; the next write lands under the new one.
RENAMED_PROVIDERS: dict[str, str] = {"gemini": "antigravity"}


def _secret_name(provider_name: str) -> str:
    # The store validates ^[A-Z][A-Z0-9_]{0,63}$, so the registry names are
    # the spec's identifiers upper-cased.
    return f"SUBSCRIPTION_TOKEN_{provider_name.upper()}"


def _former_names(provider_name: str) -> list[str]:
    return [old for old, new in RENAMED_PROVIDERS.items() if new == provider_name]


class VaultUnavailable(RuntimeError):
    """The encrypted store could not be OPENED.

    R-621: distinct from an empty store. An empty store means nobody has sealed
    a credential yet; an unopenable store means we know nothing at all.
    """


class Vault:
    """Thin adapter over the existing encrypted secret store."""

    def __init__(self, store) -> None:
        self._store = store

    def get(self, provider: str) -> Optional[str]:
        if provider not in PROVIDER_NAMES:
            raise KeyError(provider)
        secret = self._store.get_secret(_secret_name(provider))
        if secret is not None:
            return secret
        for former in _former_names(provider):
            secret = self._store.get_secret(_secret_name(former))
            if secret is not None:
                return secret
        return None

    def model_key(self, provider: str) -> Optional[str]:
        fields = {
            "nvidia": "NVIDIA_API_KEY",
            "cerebras": "CEREBRAS_API_KEY",
            "cloudflare-token": "CLOUDFLARE_API_TOKEN",
            "cloudflare-account": "CLOUDFLARE_ACCOUNT_ID",
        }
        if provider not in fields:
            raise ValueError("unknown model credential provider")
        return self._store.get_secret(fields[provider])

    def seal(self, provider: str, value: str) -> None:
        if provider not in PROVIDER_NAMES:
            raise KeyError(provider)
        self._store.set_secret(_secret_name(provider), value, SERVICE_NAME)
