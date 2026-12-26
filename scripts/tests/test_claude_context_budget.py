"""Instruction files that load into every session stay small.

Limits are bytes, not lines: these files carry very long lines, so a line cap
can be met while the loaded size doubles.
"""
from __future__ import annotations

from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
LESSONS = ".claude/rules/lessons.md"
BYTE_LIMITS = {
    "CLAUDE.md": 17_000,
    "web/CLAUDE.md": 33_000,
    "cloud/CLAUDE.md": 27_000,
    LESSONS: 4_500,
}


@pytest.mark.parametrize("name,limit", BYTE_LIMITS.items())
def test_instruction_file_stays_under_its_byte_limit(name: str, limit: int) -> None:
    size = len((REPO / name).read_bytes())
    assert size <= limit, (
        f"{name} is {size} bytes, limit {limit}. Move detail into its owner doc "
        "under docs/ and leave a one-line rule with a link."
    )


def test_lessons_digest_is_not_path_scoped() -> None:
    """Frontmatter with `paths` would stop the digest loading in every session."""
    assert not (REPO / LESSONS).read_text(encoding="utf-8").startswith("---")
