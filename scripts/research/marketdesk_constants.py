"""Shared MarketDesk identifiers, paths, and error taxonomy.

Single owner for constants previously duplicated across marketdesk_auth,
marketdesk_pdf_job, and marketdesk_pdf_store.
"""

from __future__ import annotations

import re

DEFAULT_RESEARCH_DIR = "/var/lib/radon/research"
ASSET_PREFIX = "/api/newsfeed/research/files/"

ID = re.compile(r"[A-Za-z0-9]{8,16}\Z")
HASH = re.compile(r"[a-f0-9]{64}\Z")
PROVIDER_5XX = re.compile(r"http_5\d\d\Z")

PREVIEW_QUOTA = "preview_quota"
FILE_MISSING = "file_missing"

ALLOWANCE_DEFERRALS = frozenset({PREVIEW_QUOTA, "download_quota"})
QUIET_DEFERRALS = ALLOWANCE_DEFERRALS | {"http_429", "http_transport"}

QUOTA_ERRORS = frozenset({PREVIEW_QUOTA, "download_quota", "http_429"})
# Account suspension. Each one doubles the interval and resets the batch to 1.
SUSPENSION_CODES = frozenset({"http_401", "http_402", "http_403", "unauthenticated"})
SOFT_ERRORS = frozenset({"http_transport"})
# The provider has no bytes for this file. Retrying cannot help and is not an account signal.
TERMINAL_ERRORS = frozenset({FILE_MISSING})
