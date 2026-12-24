#!/usr/bin/env python3
"""Claude Code PreToolUse hook: scan what a `git commit` would record.

Reads the hook payload on stdin, finds literal `git commit` commands, and
runs gitleaks over the staged diff. Exit 2 blocks the tool call, which is
the only exit code Claude Code treats as a block; exit 1 lets it through.

`git add X && git commit` stages after this hook has run, so earlier
`git add` commands and `commit -a` / `commit <path>` are replayed on a copy
of the index. The real index is never touched.

This is a convenience guard. Shell aliases, functions, substitutions and
scripts that commit are not modelled. The CI secret scan is the enforcement
point. When gitleaks is not installed the commit goes ahead with a warning.

Neither the diff nor the scanner output is ever printed.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SCAN_TIMEOUT_SECS = 30
CONFIGS = ("cloud/.gitleaks.toml", ".gitleaks.toml")
# git options that take a separate value before the subcommand.
GIT_VALUE_OPTIONS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace"}
# commit options that take a separate value, so it is not read as a path.
COMMIT_VALUE_OPTIONS = {
    "-m", "--message", "-F", "--file", "-C", "--reuse-message", "-c",
    "--reedit-message", "-t", "--template", "--author", "--date", "--fixup",
    "--squash", "--trailer", "--cleanup",
}


def split_commands(command: str) -> list[list[str]]:
    """Literal commands in a shell line. Raises ValueError on odd quoting."""
    lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|\n")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    lexer.commenters = ""
    found: list[list[str]] = [[]]
    for token in lexer:
        if token and set(token) <= set(";&|\n"):
            found.append([])
        else:
            found[-1].append(token.strip("()") if token in {"(", ")"} else token)
    return [tokens for tokens in found if tokens]


def git_call(tokens: list[str], cwd: Path) -> tuple[Path, str, list[str]] | None:
    """(directory, subcommand, arguments) for a git command, else None."""
    while tokens and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", tokens[0], re.S):
        tokens = tokens[1:]
    if tokens[:1] == ["rtk"]:
        tokens = tokens[2:] if tokens[1:2] == ["proxy"] else tokens[1:]
    if not tokens or Path(tokens[0]).name != "git":
        return None
    index = 1
    while index < len(tokens) and tokens[index].startswith("-"):
        if tokens[index] == "-C" and index + 1 < len(tokens):
            cwd = cwd / tokens[index + 1]
        index += 2 if tokens[index] in GIT_VALUE_OPTIONS else 1
    if index >= len(tokens):
        return None
    return cwd, tokens[index], tokens[index + 1:]


def commit_stages(args: list[str]) -> list[list[str]]:
    """`git add` argument lists equal to what `git commit <args>` stages."""
    staged: list[list[str]] = []
    paths: list[str] = []
    index = 0
    while index < len(args):
        arg = args[index]
        if arg == "--":
            paths += args[index + 1:]
            break
        if arg in COMMIT_VALUE_OPTIONS:
            index += 2
            continue
        if arg == "--all" or re.fullmatch(r"-[a-zA-Z]*a[a-zA-Z]*", arg):
            staged.append(["-u"])
        if re.fullmatch(r"-[a-zA-Z]+[mFCct]", arg):
            index += 2
            continue
        if not arg.startswith("-"):
            paths.append(arg)
        index += 1
    if paths:
        staged.append(["--", *paths])
    return staged


def commits(command: str, cwd: Path) -> list[tuple[Path, list[tuple[Path, list[str]]]]]:
    """Each commit's directory with the `git add` calls to replay before it."""
    found = []
    adds: list[tuple[Path, list[str]]] = []
    for tokens in split_commands(command):
        if tokens[0] == "cd" and len(tokens) == 2:
            cwd = cwd / Path(tokens[1]).expanduser()
            continue
        call = git_call(tokens, cwd)
        if call is None:
            continue
        root, subcommand, args = call
        if subcommand in {"add", "stage"}:
            adds.append((root, args))
        elif subcommand == "commit":
            found.append((root, [*adds, *((root, extra) for extra in commit_stages(args))]))
    return found


def git(root: Path, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args], cwd=root, env=env, capture_output=True, text=True,
        timeout=SCAN_TIMEOUT_SECS, check=False,
    )


def staged_is_clean(root: Path, adds: list[tuple[Path, list[str]]]) -> bool:
    top = git(root, "rev-parse", "--show-toplevel")
    if top.returncode != 0:
        return True  # Not a repository: git refuses the commit itself.
    repo = Path(top.stdout.strip())
    index = root / git(root, "rev-parse", "--git-path", "index").stdout.strip()
    with tempfile.TemporaryDirectory(prefix="staged-secrets-") as scratch:
        copy = Path(scratch) / "index"
        if index.is_file():
            shutil.copy2(index, copy)
        env = {**os.environ, "GIT_INDEX_FILE": str(copy)}
        for where, args in adds:
            git(where, "add", *args, env=env)
        config = next((repo / name for name in CONFIGS if (repo / name).is_file()), None)
        scan = subprocess.run(
            ["gitleaks", "git", "--pre-commit", "--staged", "--redact=100",
             "--no-banner", "--no-color", "--timeout", str(SCAN_TIMEOUT_SECS),
             *(["--config", str(config)] if config else []), str(repo)],
            cwd=repo, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=SCAN_TIMEOUT_SECS + 5, check=False,
        )
    return scan.returncode == 0


def main() -> int:
    try:
        payload = json.load(sys.stdin)
        command = payload["tool_input"]["command"]
        cwd = Path(payload.get("cwd") or os.getcwd())
        if not isinstance(command, str):
            return 0
    except (ValueError, KeyError, TypeError):
        return 0
    if not re.search(r"\bgit\b[\s\S]*\bcommit\b", command):
        return 0
    try:
        targets = commits(command, cwd)
    except ValueError:
        targets = [(cwd, [])]  # Unparseable quoting: scan the index as it is.
    if not targets:
        return 0
    if shutil.which("gitleaks") is None:
        print(json.dumps({"systemMessage":
            "Staged secret scan skipped: gitleaks is not installed "
            "(brew install gitleaks). CI still scans after the push."}))
        return 0
    try:
        clean = all(staged_is_clean(root, adds) for root, adds in targets)
    except (OSError, subprocess.TimeoutExpired):
        clean = False
    if clean:
        return 0
    print("Commit blocked: the staged secret scan found a credential or could not "
          "finish. Run `gitleaks git --pre-commit --staged --redact=100 --verbose` "
          "to see where. Remove the value, do not bypass the hook.", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
