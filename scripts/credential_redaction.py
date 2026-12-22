#!/usr/bin/env python3
"""Redact credential-shaped fragments from validator messages (REL-190)."""

from __future__ import annotations

import re
from typing import Any, Optional

# `_pass` / `_pwd` need the underscore so prose ("tests pass: 3") survives.
_SECRET_KEY = (
    r"(?:api[_-]?key|access[_-]?key|secret[_-]?key|access[_-]?token"
    r"|client[_-]?secret|password|passwd|secret|token|_pass|_pwd"
    # Named key aliases the structural rules already knew; a plain quoted or
    # bare assignment under them survived (DS-2026-11-18). A generic `_key`
    # stays off the single-line rules so `primary_key = "id"` is prose.
    r"|credential|(?:signing|webhook|private|encryption|service)[_-]?key"
    # `cookie` belongs in the KEY alternation, not only in the line-oriented
    # header rule below: a serialized header (`{"Cookie": "..."}`) has no colon
    # directly after the name, so the header rule missed it and no generic
    # assignment rule carried the name at all. Prose needs no guard here; every
    # use of this alternation requires an assignment separator.
    r"|cookie"
    # DS-2026-10-25-12: the header rules below leave a QUOTED value to the
    # tokenizer, which follows it across lines, so the names are keys here.
    r"|authorization|bearer"
    r"|sess(?:ion)?[-_]?id|_session|csrf|xsrf)"
)

# A bounded suffix run. find_secret_assignments has accepted one all along
# (`SECRET_KEY_PROD`), but the generic REDACTION patterns required the
# credential word to be followed immediately by quoting or the delimiter, so
# an ordinary suffixed name was detected and then published. Bounded, because
# this module is scanned over text an outside contributor shapes.
_KEY_SUFFIX = r"[A-Za-z0-9_-]{0,64}"

# Execution identifiers: private, but not credential-shaped. Defined here, the
# canonical scrubber, so the publication gate (scripts/ir_push_gate.py) and the
# public issue sanitizer (scripts/nightly_issue_format.py) cannot drift apart
# again. Shapes only; no real id is recorded anywhere.
EXECUTION_ID_PATTERNS: tuple[tuple[str, "re.Pattern[str]"], ...] = (
    (
        "ib_exec_id",
        re.compile(
            r"(?<![0-9A-Za-z.])[0-9a-f]{8}\.[0-9a-f]{8}\.\d{2}\.\d{2}(?![0-9A-Za-z])",
            re.IGNORECASE,
        ),
    ),
    # GitHub Actions run/job ids (11 digits) are exempt only inside a full CI
    # URL; callers strip those before matching.
    ("flex_exec_id", re.compile(r"(?<![0-9A-Za-z.])\d{10,}(?![0-9A-Za-z])")),
)

def build_triple_quoted_assignment_re(key_pattern: str) -> "re.Pattern[str]":
    """An assignment whose value is TRIPLE-delimited and spans lines.

    `TOKEN = \"\"\"` then the value on the following lines (Python, TOML). Every
    other quoted-value rule in this module and in the public sanitizer handles
    ONE delimiter character, so a triple delimiter was matched as an EMPTY
    two-quote value: the assignment was rewritten, the real credential on the
    following lines was published untouched, and an opaque password carries no
    provider prefix for the literal rules to catch. The block-scalar rule
    covers YAML `|` and `>` only.

    Shared with the public-text sanitizer (``scripts/nightly_issue_format.py``)
    the same way the block-scalar structure is: only the STRUCTURE is shared,
    each caller keeps its own key alphabet and its own redaction label. That
    module already imports this one and this one imports nothing but the
    standard library, so there is no cycle and no dependency weight.

    Group 1 is the key and separator, so a caller can keep the header and
    replace the whole value. The delimiter is captured and back-referenced, so
    the value runs to its REAL close: a lone `'''` inside a `\"\"\"` value does
    not end it. The body is lazy, which costs one scan to the close per
    credential word and adds no new match start.

    An UNTERMINATED assignment runs to the end of the input, the same way
    a private-key block cut off before its END line does. A log or report
    excerpt is routinely truncated mid-value, and requiring the real close
    left the body in place while the single-line rule rewrote the opening
    delimiter pair as an empty value, so the credential survived both.
    """
    return re.compile(
        # A string prefix may open the value (`r"""`, DS-2026-10-26-19).
        rf"([\"']?{key_pattern}[\"']?[ \t]*[:=][ \t]*(?:[rRbBuUfF]{{1,2}})?)(\"\"\"|''')"
        # A backslash escape consumes the next character, so an escaped first
        # quote of the closer does not end the value and leave the rest
        # published (DS-2026-10-22-11). Each position takes exactly one branch
        # - an escape pair, or a character that cannot start the closer - so
        # the body stays linear and unambiguous.
        r"(?s:(?:\\.|(?!\2).)*)(?:\2|\Z)",
        re.IGNORECASE,
    )


def build_block_scalar_re(key_pattern: str) -> "re.Pattern[str]":
    """A YAML block-scalar header whose value lives on the FOLLOWING lines.

    `key: |` then an indented block. Shared with the public-text sanitizer
    (``scripts/nightly_issue_format.py``), which keeps its own key alphabet:
    only the STRUCTURE is shared, because that is the part that drifted. A
    report excerpt usually arrives commented, bulleted or quoted and may carry
    a trailing comment after the indicator, and either one used to stop the
    rule from matching while a line-oriented assignment rule rewrote the
    header and left the whole body in place. Continuation lines must be
    indented past the header, so a sibling key at the same indentation ends
    the block and survives.

    Groups: `indent`, `lead` (comment or bullet prefix) and `key`, so a caller
    can preserve the header and replace only the value.
    """
    # The lead is ONE bounded run of a single character class. A nested
    # `(?:[#>*+-]+[ \t]*)*` is ambiguous about where each repetition ends, so
    # a long marker run backtracks catastrophically: measured 0.03s, 0.51s and
    # 8.3s for 16, 20 and 24 repetitions of `#- `, which is the same
    # availability failure this module was just hardened against.
    #
    # A quoted (`> `) or commented (`# `) excerpt repeats its lead on EVERY
    # line, so a continuation line may repeat the header's lead before its
    # indentation, and a blank line may carry the bare marker run (`>`).
    # The marker run ends on a marker character and the padding is spaces
    # only, so the split between them is unambiguous and both stay bounded.
    return re.compile(
        rf"^(?P<indent>[ \t]*)"
        rf"(?P<lead>(?:(?P<mark>[#>*+\-](?:[#>*+\- \t]{{0,22}}[#>*+\-])?)[ \t]{{0,23}})?)"
        rf"(?P<key>[\"']?{key_pattern}[\"']?[ \t]*:[ \t]*)"
        # A YAML tag or anchor may precede the indicator (DS-2026-10-25-09).
        r"(?:[!&][^\s]{0,64}[ \t]+){0,2}"
        r"[|>][0-9+-]*[ \t]*(?:\#[^\r\n]*)?\r?\n"
        r"(?:[ \t]*\r?\n|(?P=indent)(?P=mark)[ \t]*\r?\n"
        r"|(?P=indent)(?:(?P=lead))?[ \t]+[^\r\n]*\r?\n?)+",
        re.I | re.M,
    )


def build_next_line_scalar_re(key_pattern: str) -> "re.Pattern[str]":
    """A credential key whose PLAIN value sits on the following line(s).

    `key:` (or `key =`) then an indented value, with no block indicator. The single-line
    alphabet deliberately keeps the supplemental names (a bare `pass` / `auth`
    and a generic `[_-]key`) off its rules so prose survives, but prose is a
    SAME-LINE shape: `tests pass: 3`. A value carried on the next line is the
    same structure the block-scalar rule above already redacts, minus the `|`
    indicator, and it published the value under those names (DS-2026-11-18-05).

    The body is the run of MORE-indented lines that are plain scalars. A
    nested mapping (`path: /x`), a sequence item and a blank line end it, so
    report structure survives and each child key is judged by its own name.

    Groups: `indent`, `lead` (comment or bullet prefix) and `key`, matching
    ``build_block_scalar_re`` so a caller can keep the header. Every lookahead
    is anchored at a line start and bounded, so the scan stays linear.
    """
    return re.compile(
        rf"^(?P<indent>[ \t]*)"
        rf"(?P<lead>(?:(?P<mark>[#>*+\-](?:[#>*+\- \t]{{0,22}}[#>*+\-])?)[ \t]{{0,23}})?)"
        rf"(?P<key>[\"']?{key_pattern}[\"']?[ \t]*[:=])"
        # Nothing but an optional trailing comment may follow on the header
        # line; a value there is the single-line rules' business.
        r"[ \t]*(?:(?<=[ \t])\#[^\r\n]*)?\r?\n"
        # Whole comment lines may sit between the header and the value, the
        # same gap the value tokenizer walks for a quoted one. Bounded, so a
        # long comment run cannot drive a quadratic scan.
        # A gap line that is itself a credential KEY is not prose: absorbing
        # it put a credential nested in the gap inside this match, which is
        # rewritten with its gap verbatim and is not matched again, so the
        # nested value was neither redacted nor reported. Refusing the line
        # ends the gap, and the nested key is then judged on its own.
        r"(?P<gap>(?:(?P=indent)(?:(?P=lead))?[ \t]+\#"
        rf"(?![ \t]*[\"']?{key_pattern}[\"']?[ \t]*[:=])"
        r"[^\r\n]*\r?\n){0,8})"
        r"(?P<body>(?:(?P=indent)(?:(?P=lead))?[ \t]+(?![ \t])"
        # Not a sequence item, a comment or a repeated quote/bullet lead.
        r"(?![#>*+-])"
        # Not a QUOTED value: a literal opening here may close lines below,
        # and the value tokenizer already follows it across the head gap.
        # Eating its opening line alone would publish the continuation.
        r"(?![\"'`]|(?:[rRbBuUfF]{1,2}|\$)[\"'])"
        # Not a nested mapping or a fresh assignment: each carries its own
        # key, and its own verdict.
        r"(?![\"']?[A-Za-z0-9_.-]{1,64}[\"']?[ \t]*[:=](?:[ \t]|\r?\n|$))"
        r"[^\r\n]*\r?\n?)+)",
        re.I | re.M,
    )

# The hook's line alphabet also names `credential` and a bare `[-_]key`.
# Those stay off the single-line rules (`author` must survive). Multiline
# values are the gap: a block or triple-quoted body is not on the header
# line the hook rewrites. `[_-]key` matches `signing_key` and `webhook-key`.
# `authorization` is here for the same reason: its single-line rule below read
# a triple delimiter as the whole value and left the body in place. A bare
# `pass` / `auth` is in the hook's line alphabet too; the block and
# triple-quote shapes that follow carry no prose risk (`tests pass: 3` has
# no indicator), so both names belong here even though the single-line
# rules keep the underscore form. `author` and `passage` are prose, not keys.
_MULTILINE_KEY = (
    rf"(?:{_SECRET_KEY}|pass(?!age|ing|ed)|auth(?!or)|authorization|credential|[_-]key)"
)

# The key alternation carries no prefix or suffix run of its own, and the
# block rule is line-anchored, so an ordinary `db_password` or `UW_TOKEN`
# would not match it at all. Bounded runs: the anchor already limits this to
# one start per line, and a bound keeps it that way.
_SECRET_BLOCK_SCALAR_RE = build_block_scalar_re(
    rf"[A-Za-z0-9_-]{{0,64}}{_MULTILINE_KEY}[A-Za-z0-9_-]{{0,64}}"
)

_BLOCK_SCALAR_LABEL = "[redacted-secret]"

# Same key wrapper as the block rule: prefixed and suffixed spellings
# (`deploy_key`, `db_password`) are the ordinary ones and the rule is
# line-anchored, so without the runs it would match neither.
_SECRET_NEXT_LINE_SCALAR_RE = build_next_line_scalar_re(
    rf"[A-Za-z0-9_-]{{0,64}}{_MULTILINE_KEY}[A-Za-z0-9_-]{{0,64}}"
)

# No leading identifier run, for the same reason the literal-assignment
# scanner below has none: the search is unanchored, so a prefixed name still
# matches from its credential word.
_TRIPLE_QUOTED_ASSIGNMENT_RE = build_triple_quoted_assignment_re(
    rf"{_MULTILINE_KEY}{_KEY_SUFFIX}"
)


def _next_line_label(match: "re.Match[str]") -> str:
    """The header, its comment gap and the label at the value's own indent.

    The label keeps the value's line rather than joining the header: a
    collapsed header made the assignment tokenizer read the comment gap as a
    continuation of an already-redacted value and drop it, and a rotation
    note is not the credential.
    """
    indent, lead, key = match.group("indent"), match.group("lead"), match.group("key")
    first = match.group("body").split("\n", 1)[0]
    measured = first[len(indent) + (len(lead) if first.startswith(indent + lead) else 0) :]
    pad = measured[: len(measured) - len(measured.lstrip(" \t"))] or "  "
    return f"{indent}{lead}{key}\n{match.group('gap')}{indent}{lead}{pad}{_BLOCK_SCALAR_LABEL}\n"


def _redact_next_line_scalar(text: str) -> str:
    """Remove a plain next-line value BEFORE any line-oriented rule runs."""
    return _SECRET_NEXT_LINE_SCALAR_RE.sub(_next_line_label, text)


def _redact_triple_quoted(text: str) -> str:
    """Drop triple-delimited values BEFORE any single-line rule runs.

    Ahead of the specific shapes too: `authorization = \"\"\"` would otherwise
    have its own rule treat the opening delimiter as the whole value.
    """
    # The delimiters stay, so the tokenizer still reads a literal concatenated
    # after this one as part of the same value.
    return _TRIPLE_QUOTED_ASSIGNMENT_RE.sub(r"\1\2[redacted-secret]\2", text)


def _redact_block_scalar(text: str) -> str:
    """Remove block-scalar bodies BEFORE any line-oriented rule runs.

    Kept out of ``_SPECIFIC_SCRUB_PATTERNS`` deliberately: every entry there
    must carry a STRING replacement, because ``find_credential_shapes``
    derives its label from it with ``re.sub``, which raises on a callable.
    """
    return _SECRET_BLOCK_SCALAR_RE.sub(
        lambda m: f"{m.group('indent')}{m.group('lead')}{m.group('key')}"
        f"{_BLOCK_SCALAR_LABEL}\n",
        text,
    )


_SPECIFIC_SCRUB_PATTERNS = [
    # PEM / OpenSSH / PGP private-key blocks span lines; a block cut off
    # before its END line is redacted to the end of the text. The block
    # closes only at the END marker carrying its own label (the streaming
    # scrubber's rule): an END line with another label is body text, and
    # closing there left the body lines after it in the output.
    (
        re.compile(
            r"-----BEGIN (?P<pem_label>(?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?)-----"
            r"(?:.*?-----END (?P=pem_label)-----|.*)",
            re.S,
        ),
        "[redacted-private-key]",
    ),
    # The URL runs stop at a quote AND at the backslash escaping one, like the
    # bearer rule below: eating the `\\` of `PASS="libsql://h/db\\" tail"` left
    # the quote as the value's terminator and `tail` outside every span.
    (re.compile(r"libsql://(?:[^\s'\"\\]|\\(?![\s'\"]))+", re.IGNORECASE), "[redacted-db-url]"),
    (re.compile(r"https://[a-z0-9.-]+\.turso\.io(?:[^\s'\"\\]|\\(?![\s'\"]))*", re.IGNORECASE), "[redacted-db-url]"),
    # "Bearer <token>" is the literal HTTP header value shape (space, not an
    # "=" / ":" assignment) and must run before the assignment pattern below,
    # which would otherwise treat the word "Bearer" itself as the value and
    # leave the real token in "authorization: bearer <token>" untouched.
    # The token stops at a quote: eating a closing quote misaligned the
    # tokenizer, so `"Bearer " "<token>"` kept the token. It stops at an
    # escaping backslash for the same reason: consuming the `\\` of
    # `PASS="bearer \\" tail"` turned the escaped quote into the value's
    # terminator and left `tail` outside every credential span. A backslash
    # that is not escaping a quote or whitespace stays part of the token.
    (
        re.compile(r"\bbearer\s+(?:[^\s\"'\\]|\\(?![\s\"']))+", re.IGNORECASE),
        "bearer [redacted]",
    ),
    (
        re.compile(
            r"(auth[_-]?token|authorization|bearer)([\"']?\s*[=:]\s*)"
            # The whole rest of the line: a fixed scheme list redacted
            # `ApiKey` and kept the credential after it, and one token kept
            # a Digest header's later fields (DS-2026-10-25-08). A quoted
            # value may continue on later lines; the tokenizer owns it.
            # Prefixed (`b"`, `$'`) and template literals too (DS-2026-10-27-07).
            r"(?!(?:[rRbBuUfF]{1,2}|\$)?[\"'`]|\s)[^\r\n]+",
            re.IGNORECASE,
        ),
        r"\1\2[redacted]",
    ),
    # The prefix must start a token. Without that anchor the rule matched from
    # any position, so a run of overlapping prefixes gave one start per three
    # characters and each one scanned the whole run: quadratic on text an
    # outside contributor shapes, which the publication gate scans.
    (
        re.compile(r"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]*"),
        "[redacted-jwt]",
    ),
    (re.compile(r"\b(?:D?U|F)\d{6,}\b"), "[redacted-account]"),
    # The username run is optional: password-only userinfo (`://:secret@`)
    # is valid and used to escape this rule entirely (DS-2026-10-22-13).
    # Through the LAST `@` of the authority, where a URL parser splits the
    # host off: a password may itself hold `@` (DS-2026-10-27-15).
    (re.compile(r"(://[^\s/:@]*:)[^\s/]+@"), r"\1[redacted]@"),
    (re.compile(r"sk-ant-[A-Za-z0-9_-]{6,}"), "[redacted-key]"),
    (re.compile(r"\bsk_(?:live|test)_[A-Za-z0-9]{6,}\b"), "[redacted-key]"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"), "[redacted-key]"),
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{16,}\b"), "[redacted-key]"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"), "[redacted-key]"),
    (re.compile(r"\bxai-[A-Za-z0-9_-]{16,}\b"), "[redacted-key]"),
    (re.compile(r"\bnvapi-[A-Za-z0-9_-]{16,}"), "[redacted-key]"),
    (re.compile(r"(?<![A-Za-z0-9])csk-[A-Za-z0-9_-]{16,}"), "[redacted-key]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[redacted-key]"),
    # Every credential-named parameter, prefixed names included, not three:
    # the assignment pass skips a value that starts with this label, so a
    # later `&client_secret=` or `&refresh_token=` in the same query was never
    # inspected (DS-2026-10-25-10).
    (
        re.compile(
            # Stops at the backslash escaping a quote, like the bearer rule.
            rf"([?&](?:t|[A-Za-z0-9_.-]{{0,32}}?{_SECRET_KEY}{_KEY_SUFFIX})=)(?:[^\s&'\"\\]|\\(?![\s'\"]))+",
            re.IGNORECASE,
        ),
        r"\1[redacted]",
    ),
]

# DS-2026-10-22-10 .. -15: the value of a credential assignment used to be
# matched by a family of single-purpose regexes, each modelling part of a
# quoted literal. Every one of them had an edge the others did not cover, and
# each gap published a credential or its tail: a value spanning more than one
# newline kept its continuation lines, an escaped quote before a triple-quote
# closer ended the value early, a Python `r`/`b`/`u`/`f` prefix hid the value
# from every quoted rule, and punctuation truncated an unquoted value. The
# value is now tokenized ONCE, by a hand-written scanner, and both the
# scrubber and the detector read the same span.
#
# The scanner is linear by construction: it visits each character of a value
# at most once and never backtracks, which matters because the publication
# gate runs over text an outside contributor shapes.

# Only a prefix that is actually followed by a quote is a string prefix; `rb`
# at the start of an unquoted value is part of the value. `$` opens shell
# ANSI-C (`$'...'`) and locale (`$"..."`) quoting (DS-2026-10-27-01).
_STRING_PREFIX = re.compile(r"(?:[rRbBuUfF]{1,2}|\$)(?=[\"'])")

# DS-2026-10-26-18: an unquoted run touching a closed literal is the same
# shell word (`'abc'<v>`): it runs to whitespace or a shell metacharacter
# (DS-2026-10-27-08/-10). `,`, `]` and `}` end it too, so a JSON separator
# after a quoted value is not read as part of it.
_UNQUOTED_SEGMENT = re.compile(r"[^\s\"'`;&|()<>,\]}]+")

# DS-2026-10-27-01: a command substitution whose heredoc carries the value on
# the following lines. The window to the operator is bounded, so a long line
# of `$(` values costs at most that much each.
_HEREDOC_OPERATOR = re.compile(
    # A quoted word may hold any character but its quote (DS-2026-10-27-16).
    r"[^\r\n]{0,256}?<<(?P<dash>-?)[ \t]*"
    r"(?:(?P<quote>[\"'])(?P<quoted>[^\"'\r\n]{1,64})(?P=quote)|(?P<word>[A-Za-z0-9_.@%+-]{1,64}))"
)

# One line break plus indentation may sit between the key and its value: a
# YAML `password:` with the value on the next line kept it (DS-2026-10-24-04).
# A YAML comment may end that header line, and whole comment lines may sit
# before the value (DS-2026-10-25-11); a trailing comment needs the whitespace
# YAML requires before `#`, so an env value starting `#` stays the value.
# Whitespace, a trailing comment and one or more blank/comment lines may
# sit between an assignment's punctuation and its value.
_HEAD_GAP = r"(?:(?:(?<=[ \t])\#[^\r\n]*)?\r?\n[ \t]*(?:\#[^\r\n]*\r?\n[ \t]*)*)?"


_ASSIGNMENT_HEAD = re.compile(
    # `\]?`: a subscript target, `os.environ['UW_TOKEN'] = ...`.
    # An optional backslash before the closing quote: JSON serialized inside
    # another string escapes the key's quote, and the key then never met its
    # separator (DS-2026-11-18).
    rf"[\"']?{_SECRET_KEY}{_KEY_SUFFIX}(?:\\?[\"'])?\]?"
    # A type annotation before the initializer, `NAME: str = ...`
    # (DS-2026-10-26-20); bounded, and only when an `=` follows it.
    # A string annotation (`NAME: "str" = ...`) is one too (DS-2026-10-27-11).
    # A union (`str | None`, DS-2026-10-27-17) is up to four more members.
    r"(?::[ \t]*(?P<annotation_quote>[\"']?)[A-Za-z_][A-Za-z0-9_.]{0,64}"
    r"(?:\[[A-Za-z0-9_., \t\r\n\[\]()]{0,96}\])?"
    r"(?:[ \t]*\|[ \t]*[A-Za-z_][A-Za-z0-9_.]{0,64}(?:\[[A-Za-z0-9_., \t\r\n\[\]()]{0,96}\])?){0,4}"
    r"(?P=annotation_quote)[ \t]*(?==))?"
    r"[ \t]*[:=][ \t]*",
    re.IGNORECASE,
)
_HEAD_GAP_RE = re.compile(_HEAD_GAP)
# The gap's first line break only: the trailing comment and one newline plus
# indentation, no comment lines.
_HEAD_GAP_LINE_RE = re.compile(r"(?:(?<=[ \t])\#[^\r\n]*)?\r?\n[ \t]*")


def _scan_value(text: str, pos: int, *, heredoc: bool = True) -> tuple[int, int, str]:
    """``(body_start, body_end, delimiter)`` of the value starting at ``pos``.

    The delimiter is ``""`` for an unquoted value, which runs to the next
    whitespace: `,`, `;` and `&` used to end it, so the tail of an env-style
    value survived (DS-2026-10-22-14), while whitespace keeps the rest of a
    prose sentence that merely quotes a key. A quoted value
    runs to its REAL close, honouring a backslash escape and a doubled quote,
    and may span lines. A single-delimited value with no close falls back to
    the end of the line rather than swallowing the rest of the report; a
    triple-delimited one runs to the end of the input, which is what the
    triple-quote rule above already documents for a truncated excerpt.
    """
    length = len(text)
    index = pos
    prefix = _STRING_PREFIX.match(text, index)
    if prefix is not None:
        index = prefix.end()

    # A JavaScript template literal is quoted too (rescan of DS-2026-10-25-15).
    if index < length and text[index] in "\"'`":
        body, end, delimiter = _scan_quoted(text, index)
        # Adjacent literals on the line are one Python constant: `"" "<v>"`
        # kept its second literal (rescan of DS-2026-10-25-15). A loop, not
        # recursion, so a long run of literals cannot exhaust the stack.
        while delimiter:
            following = end + len(delimiter)
            # A `+` that TOUCHES its left literal is still explicit
            # concatenation, so it belongs to the gap walk below, which is the
            # only branch that crosses a line break. The segment match claims
            # it otherwise, and the value on the next line escaped.
            segment = (
                None
                if following < length and text[following] == "+"
                else _UNQUOTED_SEGMENT.match(text, following)
            )
            if segment is not None:
                following = segment.end()
                prefix = _STRING_PREFIX.match(text, following)
                if prefix is not None:
                    following = prefix.end()
                if following < length and text[following] in "\"'`":
                    _, end, delimiter = _scan_quoted(text, following)
                    continue
                return body, following, ""
            joined = False
            while following < length:
                if text[following] in " \t":
                    following += 1
                elif text.startswith("/*", following):
                    # A block comment between concatenated literals is not
                    # the end of the value; an unclosed one runs to the end.
                    closing = text.find("*/", following + 2)
                    following = length if closing == -1 else closing + 2
                elif text.startswith("//", following):
                    # A line comment ends at its line; the continuation rule
                    # below then decides whether a `+` carries on.
                    following = _end_of_line(text, following)
                elif text[following] == "+" and not joined:
                    # Explicit concatenation, `"" + "<v>"`; one per gap.
                    joined = True
                    following += 1
                elif joined and text[following] in "\r\n":
                    # A `+` carries the expression onto the next line
                    # (DS-2026-10-27-13).
                    following += 1
                elif text[following] in "\r\n":
                    # The operator may instead OPEN the continuation line
                    # (DS-2026-10-29-02). Cross the break only when one really
                    # follows, so an unrelated next statement still ends the
                    # value here.
                    probe = following
                    while probe < length and text[probe] in " \t\r\n":
                        probe += 1
                    if probe >= length or text[probe] != "+":
                        break
                    joined = True
                    following = probe + 1
                elif text.startswith(("\\\n", "\\\r\n"), following):
                    # A backslash line continuation joins the next line's literal.
                    following = text.index("\n", following) + 1
                else:
                    break
            prefix = _STRING_PREFIX.match(text, following)
            if prefix is not None:
                following = prefix.end()
            if following >= length or text[following] not in "\"'`":
                break
            _, end, delimiter = _scan_quoted(text, following)
        return body, end, delimiter

    cursor = index
    while cursor < length and not text[cursor].isspace():
        cursor += 1
    # A shell word may start unquoted and only then open a quoted segment
    # (`PASSWORD=pre"first` + continuation). The whitespace walk above ends it
    # at the first line break, so the continuation survived both redaction and
    # detection; the quoted part runs to its real close instead.
    if not (heredoc and text.startswith("$(", index)):
        for probe in range(index, cursor):
            if text[probe] in "\"'`":
                _, inner_end, _ = _scan_value(text, probe, heredoc=False)
                if inner_end > cursor:
                    return index, inner_end, ""
                break
    if heredoc and text.startswith("$(", index):
        operators = []
        operator = _HEREDOC_OPERATOR.match(text, index)
        while operator is not None:
            operators.append(operator)
            operator = _HEREDOC_OPERATOR.match(text, operator.end())
        if operators:
            return index, _heredoc_end(text, operators), ""
    return index, cursor, ""


def _heredoc_end(text: str, operators: "list[re.Match[str]]") -> int:
    """End of the last terminator line of the heredocs on one line, or of the text.

    Every heredoc on the line is read in order, its body after the previous
    one's terminator (DS-2026-10-27-09). The terminator is exact, as the shell
    reads it: `<<-` strips leading tabs only, and a padded line is body.
    """
    end = _end_of_line(text, operators[-1].end())
    for operator in operators:
        indent = "\t*" if operator.group("dash") else ""
        word = operator.group("quoted") or operator.group("word")
        terminator = re.compile(rf"^{indent}{re.escape(word)}\r?$", re.M)
        found = terminator.search(text, end)
        if found is None:
            return len(text)
        end = found.end()
    return end


def _scan_quoted(text: str, index: int) -> tuple[int, int, str]:
    """``_scan_value`` for the one quoted literal opening at ``index``."""
    length = len(text)
    quote = text[index]
    delimiter = quote * 3 if text.startswith(quote * 3, index) else quote
    body = index + len(delimiter)
    close = _find_close(text, body, delimiter, backslash_escapes=True)
    if len(delimiter) == 1:
        # DS-2026-10-24-08: a YAML or SQL single-quoted scalar has no
        # backslash escape, so `\''` there is a literal backslash then an
        # embedded quote, not an escaped quote then the close. Which
        # grammar applies is unknowable here; the later close redacts
        # the whole value under either.
        literal = _find_close(text, body, delimiter, backslash_escapes=False)
        if close is None:
            # No close under the escaping grammar: the value runs at
            # least to the end of the line, so an earlier literal close
            # (an escaped quote in a truncated excerpt) must not end it.
            eol = _end_of_line(text, body)
            if literal is None or literal < eol:
                return body, eol, ""
            # A later-line literal close is not a close both grammars agree
            # on (DS-2026-10-26-16): unterminated, through that line's end.
            return body, _end_of_line(text, literal + 1), ""
        elif literal is not None and literal > close:
            close = literal
    if close is not None:
        return body, close, delimiter
    if len(delimiter) == 1:
        return body, _end_of_line(text, body), ""
    return body, length, delimiter


# The start positions from which a close search over the CURRENT text already
# failed, per (delimiter, grammar). ``body`` always follows an opening
# delimiter, so every search is aligned the same way and a failure from one
# start is a failure from every later one. Without this, one unterminated
# secret value per line (`token = \\"v`) walked to the end of the input for
# every later assignment: quadratic, 5.5s at 4,000 lines. The one shape the
# memo reads differently is an empty literal (`""`) after such a failure,
# which then runs to the end of its line: more redaction, never less.
_NO_CLOSE_MEMO: dict = {"text": None, "fails": {}}


def _find_close(text: str, body: int, delimiter: str, *, backslash_escapes: bool) -> Optional[int]:
    """Index of the delimiter that closes a quoted value opened at ``body``."""
    memo = _NO_CLOSE_MEMO
    if memo["text"] is not text:
        memo["text"] = text
        memo["fails"] = {}
    key = (delimiter, backslash_escapes)
    failed_from = memo["fails"].get(key)
    if failed_from is not None and body >= failed_from:
        return None
    quote = delimiter[0]
    cursor = body
    length = len(text)
    while cursor < length:
        if backslash_escapes and text[cursor] == "\\":
            cursor += 2
            continue
        if len(delimiter) == 1 and text.startswith(quote * 2, cursor):
            # A doubled quote escapes itself (SQL, TOML literal).
            cursor += 2
            continue
        if text.startswith(delimiter, cursor):
            return cursor
        cursor += 1
    memo["fails"][key] = body if failed_from is None else min(failed_from, body)
    return None


_LINE_BREAK = re.compile(r"[\r\n]")


def _end_of_line(text: str, pos: int) -> int:
    # One search for the nearest break: finding `\r` and `\n` separately
    # scanned to the end of an LF-only text on every call, quadratic over
    # its lines.
    newline = _LINE_BREAK.search(text, pos)
    return len(text) if newline is None else newline.start()


def _continuation_end(text: str, line_start: int, eol: int) -> int:
    """End of the lines after ``eol`` indented deeper than the key line.

    DS-2026-10-25-13 / -15: a YAML plain scalar continues on more-indented
    lines, and a wrapper on the key line (a Python paren, a YAML tag or
    anchor) puts the value on the next one. Both kept those lines. Stops at
    the first non-blank line indented no deeper than the key's; blank lines
    between deeper ones belong to the value.

    An unclosed bracket joins the next line whatever its indentation, the
    same implicit continuation the trailing backslash gets below: the
    indentation rule alone published `TOKEN = (` followed by the value at
    column 0 (DS-2026-10-27-21).

    A quoted (`> `) or commented (`# `) excerpt repeats its lead on EVERY
    line, the same shape the block-scalar rule models. A continuation line
    that repeats the key line's lead is measured after it: read from column
    0 the marker made the value look level with its key (DS-2026-11-18-12).
    A line carrying only the bare marker is blank.
    """
    indent = line_start
    while indent < len(text) and text[indent] in " \t":
        indent += 1
    lead = _CONTINUATION_LEAD.match(text, indent)
    indent -= line_start
    depth = _bracket_depth(text, line_start, eol)
    end = cursor = eol
    while cursor < len(text):
        # A trailing backslash joins the next line whatever its indentation
        # (a shell `KEY=\` then the value at column 0).
        joined = cursor > 0 and text[cursor - 1] == "\\"
        start = cursor + (2 if text.startswith("\r\n", cursor) else 1)
        first = start
        while first < len(text) and text[first] in " \t":
            first += 1
        line_end = _end_of_line(text, first)
        deeper = first - start > indent
        if lead is not None and first - start == indent:
            mark = lead.group("mark")
            if text.startswith(lead.group(0), first):
                inner = first + len(lead.group(0))
                while inner < len(text) and text[inner] in " \t":
                    inner += 1
                deeper = inner > first + len(lead.group(0))
                first = inner
            elif text.startswith(mark, first) and _end_of_line(
                text, first + len(mark)
            ) == first + len(mark) + _span_of(text, first + len(mark), " \t"):
                first = line_end
        if line_end == first:
            if joined:
                break
            # Blank: the next non-blank line decides.
            cursor = line_end
            continue
        # An unclosed bracket continues the value whatever the indentation;
        # a blank line inside one is still inside it, so the blank-line
        # branch above keeps deciding on the next non-blank line.
        if not deeper and not joined and depth <= 0:
            break
        depth = max(0, depth + _bracket_depth(text, first, line_end))
        end = cursor = line_end
    return end


# The key line's comment, quote or bullet lead: the block-scalar rule's `mark`
# and padding, bounded the same way (a marker run backtracks catastrophically
# when nested). The padding is required so `--flag` is a value, not a lead.
_CONTINUATION_LEAD = re.compile(r"(?P<mark>[#>*+\-](?:[#>*+\- \t]{0,22}[#>*+\-])?)[ \t]{1,23}")


def _span_of(text: str, pos: int, chars: str) -> int:
    """Length of the run of ``chars`` starting at ``pos``."""
    end = pos
    while end < len(text) and text[end] in chars:
        end += 1
    return end - pos


_BRACKETS = {"(": 1, "[": 1, "{": 1, ")": -1, "]": -1, "}": -1}


def _bracket_depth(text: str, start: int, end: int) -> int:
    """Net unclosed-bracket count over ``text[start:end]``, quotes skipped.

    A bracket inside a quoted run is data, not structure. The quote state is
    tracked here rather than by calling the value tokenizer: that one follows
    a triple-delimited or unterminated run past the slice, so a line of such
    openers would cost one whole-input walk each. Every character of the
    slice is read exactly once, so the cost is the slice's length.
    """
    depth = 0
    quote = ""
    cursor = start
    while cursor < end:
        char = text[cursor]
        if char == "\\":
            cursor += 2
            continue
        if quote:
            if char == quote:
                quote = ""
        elif char in "\"'`":
            quote = char
        else:
            depth += _BRACKETS.get(char, 0)
        cursor += 1
    return depth


class _LineStarts:
    """Start of the line holding each position, for positions in order.

    Searches back only to the previous position, so the total is linear.

    A LONE carriage return is a line break here too, because it is one to
    `_end_of_line` and to the value walk. Counting only `\n` put every
    position of a CR-only document on line one, so each bracket-depth slice
    ran from byte zero and the whole scan went quadratic: a pasted CR-only
    document stalled the publication gate and every other scrub call site.
    """

    def __init__(self, text: str) -> None:
        self._text = text
        self._seen = 0
        self._start = 0

    def __call__(self, pos: int) -> int:
        text = self._text
        newline = max(text.rfind("\n", self._seen, pos), text.rfind("\r", self._seen, pos))
        if newline != -1:
            self._start = newline + 1
        self._seen = max(self._seen, pos)
        return self._start


def _iter_assignments(text: str):
    """``(head_start, head_end, body_start, body_end, delimiter)`` per credential assignment.

    Non-overlapping: the scan resumes past each value, so a credential inside
    an already-consumed value is not re-reported.
    """
    cursor = 0
    line_start = _LineStarts(text)
    while cursor < len(text):
        head = _ASSIGNMENT_HEAD.search(text, cursor)
        if head is None:
            return
        head_end = _head_gap_end(text, head.end(), line_start(head.start()))
        body_start, body_end, delimiter = _scan_value(text, head_end)
        yield head.start(), head_end, body_start, body_end, delimiter
        cursor = max(body_end + len(delimiter), head_end + 1)


def _head_gap_end(text: str, separator_end: int, line_start: int) -> int:
    """Where the value starts after the key's separator at ``separator_end``.

    Whole comment lines may sit between the key and its value
    (DS-2026-10-25-11). DS-2026-11-20-03: a commented excerpt repeats its
    `#` lead on every line, like a `> ` quote, so those lines are the value,
    not comments: when the key line carries a `#` lead and the next line
    (past bare `#` lines) repeats it indented deeper, that line's lead is the
    value position and the quoted-excerpt continuation rule takes over.
    Otherwise the comment gap applies. Both walks read each skipped line
    once, and the scan resumes past what they consumed.
    """
    indent = line_start + _span_of(text, line_start, " \t")
    lead = _CONTINUATION_LEAD.match(text, indent)
    if lead is not None and lead.group("mark").startswith("#"):
        mark = lead.group("mark")
        gap = _HEAD_GAP_LINE_RE.match(text, separator_end)
        first = separator_end if gap is None else gap.end()
        while first > separator_end and text.startswith(mark, first):
            inner = first + len(mark)
            padding = _span_of(text, inner, " \t")
            if inner + padding == _end_of_line(text, inner):
                # A line carrying only the bare marker is blank; the next decides.
                first = inner + padding
                if first >= len(text):
                    break
                first += 2 if text.startswith("\r\n", first) else 1
                first += _span_of(text, first, " \t")
                continue
            if text.startswith(lead.group(0), first) and padding > len(lead.group(0)) - len(mark):
                return first
            break
    gap_end = _HEAD_GAP_RE.match(text, separator_end).end()
    if lead is not None and lead.group("mark").startswith("#"):
        # A comment line that carries the mark without repeating the lead
        # deeper is a comment in the gap, not the value, and the value may
        # repeat the lead on a LATER line. The walk above stops at the first
        # such line, and the plain comment gap then read the value line as
        # one more comment: the value was neither redacted nor reported, so
        # the publication gate approved it. Re-read only the region the gap
        # already consumed, so the cost stays what the regex paid; walking
        # on past it cost one pass over the REMAINDER per credential key,
        # because the gap cannot cross a bare CR and the cursor then
        # advanced a single line.
        value = _lead_value_in_gap(text, separator_end, gap_end, lead.group(0), mark)
        if value is not None:
            return value
    return gap_end


def _lead_value_in_gap(text: str, start: int, end: int, lead: str, mark: str) -> "int | None":
    """Start of the first line in ``text[start:end]`` that repeats ``lead``
    indented deeper than the mark: the value of a commented excerpt."""
    cursor = start
    while cursor < end:
        cursor += 2 if text.startswith("\r\n", cursor) else 1
        cursor += _span_of(text, cursor, " \t")
        if cursor >= end:
            return None
        if text.startswith(lead, cursor):
            padding = _span_of(text, cursor + len(mark), " \t")
            if padding > len(lead) - len(mark):
                return cursor
        cursor = _end_of_line(text, cursor)
    return None


# The idempotency opt-out tests the value in FULL. `startswith` let a value
# whose PREFIX is a label publish its remainder verbatim -- the same value-tail
# survival the tokenizer closed, in the one branch that declines to redact.
_REDACTION_LABEL = re.compile(r"\[redacted(?:-[a-z-]+)?\]")
# The query-string rule ends a value at the next `&name=` parameter; that
# parameter is structure, not a continuation of the credential.
_QUERY_PARAMETER = re.compile(r"&[A-Za-z_][A-Za-z0-9_.-]*=")


_PARAMETER_NAME_CHAR = re.compile(r"[A-Za-z0-9_.-]")


def _is_query_parameter(text: str, head_start: int) -> bool:
    """True when the credential key opens a URL query parameter (``?k=``/``&k=``).

    The key match may start inside a prefixed name (``client_api_key``), so
    the name run before it is skipped, bounded like every name run here.
    """
    cursor = head_start
    while cursor > 0 and head_start - cursor < 64 and _PARAMETER_NAME_CHAR.match(text[cursor - 1]):
        cursor -= 1
    return cursor > 0 and text[cursor - 1] in "?&"


def _is_already_redacted(body: str, *, url_query: bool = False) -> bool:
    """True when the value IS redaction output rather than a surviving tail.

    A rule that ran earlier may redact only part of a value and leave
    STRUCTURE behind: a URL query redactor rewrites `api_key=<secret>` and the
    following `&symbol=SPY` is the next parameter, not the credential. That
    tail must survive, so the opt-out cannot simply be "the value is exactly a
    label".

    Any other tail is part of the value: an opaque-literal test let a short
    punctuated password (`[redacted]!<v>`) survive whole, so only an exact
    label or a label then real query structure opts out.
    """
    rest = body.strip()
    label = _REDACTION_LABEL.match(rest)
    if label is None:
        return False
    rest = rest[label.end() :]
    if not rest:
        return True
    if _QUERY_PARAMETER.match(rest):
        # URL structure only when the key is itself a query parameter:
        # `PASSWORD=[redacted-key]&note=<v>` is one value, tail included.
        return url_query
    return False


def _redact_assignments(text: str) -> str:
    """Replace every credential assignment's value with the redaction label.

    Runs after the specific shapes, so a value one of them already tagged
    keeps its own tag.
    """
    out: list[str] = []
    last = 0
    eol = -1
    line_start = _LineStarts(text)
    for head_start, head_end, body_start, body_end, delimiter in _iter_assignments(text):
        if head_end < last:
            continue
        # Decided on the value token itself: the line's later text is other
        # assignments or prose, and re-reading it per value is quadratic. A
        # label with more words after it on the line is a partial redaction
        # (a provider rule took the first word of a passphrase): redact on.
        if _is_already_redacted(
            text[body_start:body_end],
            url_query=not delimiter and _is_query_parameter(text, head_start),
        ):
            after = body_end + len(delimiter)
            while after < len(text) and text[after] in " \t":
                after += 1
            if delimiter:
                continue
            if after >= len(text) or text[after] in "\r\n":
                # Unless the value continues on deeper lines an earlier rule
                # never saw: `authorization: Basic` then the credential.
                if _continuation_end(text, line_start(head_start), after) == after:
                    continue
        if not delimiter:
            # DS-2026-10-25-04: an unquoted value is redacted to the end of
            # its line. Stopping at whitespace published every word after
            # the first of a passphrase; detection keeps the narrower span.
            # The line end is reused while it lies ahead, keeping this linear.
            if eol < body_start:
                eol = _continuation_end(
                    text, line_start(head_start), _end_of_line(text, body_start)
                )
            # The tokenizer may already run past the line (a heredoc).
            body_end = max(body_end, eol)
        body = text[body_start:body_end]
        if not delimiter and not body:
            # An EMPTY quoted value still gets the label (the key is the tell);
            # an absent unquoted value has nothing to replace.
            continue
        out.append(text[last:head_end])
        if delimiter:
            out.append(f"{delimiter}[redacted-secret]{delimiter}")
        else:
            out.append("[redacted-secret]")
        last = body_end + len(delimiter)
    out.append(text[last:])
    return "".join(out)


_QUOTED_VALUE_TOKEN = re.compile(r"[A-Za-z0-9_+/=~-]{16,}")


def _quoted_value_is_secret(body: str) -> bool:
    """True when a QUOTED credential value carries an opaque literal.

    Quoted only: an unquoted value runs to the end of the line, so feeding it
    here would report ordinary code (`token = uuid4().hex`) as a credential.
    The conservative literal scanner below still owns the unquoted case.
    """
    return any(_is_opaque(m.group(0)) for m in _QUOTED_VALUE_TOKEN.finditer(body))


# Generic `password = ...` / `token: ...` shapes. They scrub well but match
# ordinary code (`token = uuid4().hex`), so detection uses only the
# specific shapes above.
_GENERIC_ASSIGNMENT_PATTERNS = [
    # A cookie header carries several opaque values; redact through end of line.
    # `=` too: an unquoted `COOKIE=a=b; sid=...` env line, same as detection.
    # A quoted value may continue on later lines; the tokenizer owns it.
    (re.compile(r"(\b(?:set-)?cookie[\"']?[ \t]*[:=][ \t]*)(?!(?:[rRbBuUfF]{1,2}|\$)?[\"'`]|[ \t])[^\r\n]*", re.IGNORECASE), r"\1[redacted-secret]"),
]

_SECRET_SCRUB_PATTERNS = _SPECIFIC_SCRUB_PATTERNS + _GENERIC_ASSIGNMENT_PATTERNS

# Detection-grade generic shape: a credential-named key assigned an opaque
# LITERAL (env line, export, JSON/YAML, quoted code). Opaque means 16+ chars of
# key alphabet with letters and digits, no dots, parens or `$` (so expressions
# and references stay clean) and no placeholder word.
#
# The key name is matched from the credential word onward: no leading
# identifier run. An unbounded leading run overlapped the credential word's own
# alphabet, so every offset of a long identifier run was retried at every
# prefix length and the scan cost grew quadratically -- and the push gate runs
# this scanner over text an outside contributor shapes. The search is
# unanchored, so a prefixed name (`ANTHROPIC_API_KEY`) still matches from its
# credential word; the trailing run is bounded well above any real suffix
# (`_PROD`). Detection is unchanged.
_SECRET_LITERAL_ASSIGNMENT = re.compile(
    # The key's closing quote may be escaped (JSON inside a string).
    rf"[\"']?{_SECRET_KEY}[A-Za-z0-9_-]{{0,64}}(?:\\?[\"'])?\]?\s*[:=]\s*"
    # A quoted value may open on the key line and start on the next one; its
    # opening quote may be escaped the same way.
    r"(?:\\?[\"'][ \t]*(?:\r?\n[ \t]*)?)?"
    # The value run is MAXIMAL (the first lookahead rejects its own alphabet,
    # so only one length is ever tried) and BOUNDED. An unbounded run with a
    # lookahead that rejected punctuation made every candidate rescan the
    # whole suffix: measured 0.0040s, 0.0156s, 0.0632s and 0.2527s for 250,
    # 500, 1000 and 2000 adjacent assignment-like fragments. The second
    # lookahead keeps the original semantic rejections, so a code expression
    # or a variable reference is still not a literal.
    r"(?P<value>[A-Za-z0-9_+/=~-]{16,1024})"
    r"(?![A-Za-z0-9_+/=~-])(?![.(\[$])",
    re.IGNORECASE,
)
_LONG_LITERAL = re.compile(r"[A-Za-z0-9_+/=~-]+")
_PLACEHOLDER = re.compile(
    r"test|fake|dummy|example|sample|placeholder|changeme|redacted|your|x{4}",
    re.IGNORECASE,
)


# A cookie header carries several `name=value` pairs. The assignment rule
# above reads only the first pair as the value, so a short first cookie hid an
# opaque session cookie after it; check every pair on the header line.
_COOKIE_HEADER = re.compile(
    # The pair run carries quote characters: a quoted pair value
    # (`sid="..."`) stopped the run dead and was never inspected
    # (DS-2026-10-22-15). Each pair's value is split on quotes below, so a
    # serialized header (`{"Cookie": "sid=...", "other": "..."}`) still
    # yields the cookie value as its own fragment.
    r"\b(?:set-)?cookie[\"']?[ \t]*[:=][ \t]*[\"']?(?P<pairs>[^\r\n]*)",
    re.IGNORECASE,
)
_COOKIE_VALUE = re.compile(r"[A-Za-z0-9_+/=~-]{16,}")
_QUOTE_SPLIT = re.compile(r"[\"']")


def _has_letter_and_digit(value: str) -> bool:
    return bool(re.search(r"[A-Za-z]", value) and re.search(r"\d", value))


def _is_opaque(value: str) -> bool:
    if not _has_letter_and_digit(value):
        return False
    if not _PLACEHOLDER.search(value):
        return True
    # DS-2026-10-26-17: a placeholder WORD inside a value does not make the
    # value a placeholder. Only one with no long opaque component is: a
    # component counts when what is left of it without the word is still
    # opaque, so `<8>test<8>` is a secret and `changeme<digits>` is not.
    for part in re.split(r"[^A-Za-z0-9]+", value):
        rest = _PLACEHOLDER.sub("", part)
        if len(part) >= 16 and len(rest) >= 12 and _has_letter_and_digit(rest):
            return True
    return False


_WRAPPER_PAREN = re.compile(r"\(+(?=(?:[rRbBuUfF]{1,2})?[\"'])")
_NODE_PROPERTY = re.compile(r"[!&][^\s]*")


def _collection_holds_secret(text: str, body_start: int) -> bool:
    """A quoted opaque literal inside an inline collection on the value line.

    DS-2026-11-18-11: `KEYS = ["<v>"]` or `tokens: {"a": "<v>"}` opens with
    a bracket the tokenizer reads as an unquoted value, so the literals behind
    it were redacted but never detected. Each quoted run on the line is read
    once, so the cost is the line's length.
    """
    end = _end_of_line(text, body_start)
    cursor = body_start
    while cursor < end:
        if text[cursor] in "\"'`":
            body, close, delimiter = _scan_quoted(text, cursor)
            if _quoted_value_is_secret(text[body:close]):
                return True
            cursor = max(close + len(delimiter), cursor + 1)
            continue
        cursor += 1
    return False


def _wrapped_value_is_secret(text: str, body_start: int, body_end: int) -> bool:
    """A literal behind a same-line wrapper: ``("<v>")`` or a YAML tag or
    anchor then the value. The tokenizer reads the wrapper as an unquoted
    value, which detection does not inspect for an opaque literal.
    """
    paren = _WRAPPER_PAREN.match(text, body_start, body_end)
    if paren is not None:
        return _quoted_value_is_secret(text[paren.end() : body_end])
    if text[body_start:body_end].startswith(("[", "{", "(")):
        return _collection_holds_secret(text, body_start)
    if _NODE_PROPERTY.fullmatch(text, body_start, body_end) is None:
        return False
    following = body_end
    while following < len(text) and text[following] in " \t":
        following += 1
    if following >= len(text) or text[following] in "\r\n":
        return False
    # No heredoc: only a literal matters here, and following one from every
    # wrapper re-scanned the rest of the text each time (DS-2026-10-27-12).
    value_start, value_end, delimiter = _scan_value(text, following, heredoc=False)
    value = text[value_start:value_end]
    if delimiter or (value_start > following):
        return _quoted_value_is_secret(value)
    return len(value) >= 16 and bool(_LONG_LITERAL.fullmatch(value)) and _is_opaque(value)


def find_secret_assignments(text: str) -> list[str]:
    """``["[redacted-secret]"]`` when ``text`` assigns a literal opaque value
    to a credential-named key, else ``[]``. Never returns the value.
    """
    for match in _SECRET_LITERAL_ASSIGNMENT.finditer(text or ""):
        if _is_opaque(match.group("value")):
            return ["[redacted-secret]"]
    # The same tokenizer the scrubber uses, so the two cannot drift: the
    # literal scanner above permits one opening quote and no string prefix,
    # which is how a multi-line, triple-delimited or prefixed value was
    # redacted but published as clean (DS-2026-10-22-10/-11/-12).
    text = text or ""
    line_start = _LineStarts(text)
    continued_to = -1
    for head_start, _head_end, body_start, body_end, delimiter in _iter_assignments(text):
        body = text[body_start:body_end]
        # DS-2026-10-25-14: an unclosed quoted value falls back to the line
        # end with no delimiter; its opening quote still marks it quoted.
        quoted = delimiter or (body_start > 0 and text[body_start - 1] in "\"'")
        if quoted and _quoted_value_is_secret(body):
            return ["[redacted-secret]"]
        # An unquoted value spans lines only through a heredoc.
        if not delimiter and "\n" in body and _quoted_value_is_secret(body):
            return ["[redacted-secret]"]
        if not delimiter and _wrapped_value_is_secret(text, body_start, body_end):
            return ["[redacted-secret]"]
        if not delimiter and head_start >= continued_to:
            # A key inside an earlier continuation was already covered by it.
            eol = _end_of_line(text, body_start)
            continued_to = _continuation_end(text, line_start(head_start), eol)
            span_start = eol
            # A next-line value in a quoted excerpt: the tokenizer read the
            # repeated lead (`>`) as the value and the literal follows it on
            # the same line (DS-2026-11-18-12).
            padded = body_end + _span_of(text, body_end, " \t")
            if _CONTINUATION_LEAD.fullmatch(text, body_start, padded) is not None:
                span_start = body_end
            if _quoted_value_is_secret(text[span_start:continued_to]):
                return ["[redacted-secret]"]
        # The literal scanner bounds its value run at 1024, so a longer
        # unquoted literal (a session token) matched neither rule.
        # Its leading run only: shell punctuation may follow it (DS-2026-10-27-14).
        literal = _LONG_LITERAL.match(body) if not delimiter else None
        if literal is not None and len(literal.group(0)) > 1024 and _is_opaque(literal.group(0)):
            return ["[redacted-secret]"]
    for match in _COOKIE_HEADER.finditer(text or ""):
        for pair in match.group("pairs").split(";"):
            for value in _QUOTE_SPLIT.split(pair.partition("=")[2]):
                value = value.strip()
                if _COOKIE_VALUE.fullmatch(value) and _is_opaque(value):
                    return ["[redacted-secret]"]
    return []


def _already_redacted(span: str) -> bool:
    """Scrubbing the WHOLE matched span changes nothing.

    The next-line pattern also consumes comment-gap lines and `finditer` is
    non-overlapping, so excusing on the value body alone hid a credential
    parked in that gap from the publication gate.
    """
    return scrub_credential_text(span) == span


def _is_redaction_label(body: str) -> bool:
    """``body`` is nothing but this module's own redaction label.

    The block and single-line rules collapse a value into a shape their own
    rule no longer matches, so detection reads their output as clean. The
    next-line and triple-delimited rules keep the structure they matched, so
    detection reported the label the scrubber had just written and the
    publication gate refused the sanitized text it exists to approve.
    Excusing the label is sound only because scrubbing such a body is a
    no-op, so nothing is hidden that is not also reported. The excuse is
    EXACT: `[redacted-secret]tail` is a value with a label-shaped prefix.
    """
    return body.strip() == _BLOCK_SCALAR_LABEL


def _next_line_value_present(text: str) -> bool:
    """A next-line credential value that is not already redacted."""
    return any(
        not (_is_redaction_label(match.group("body")) and _already_redacted(match.group(0)))
        for match in _SECRET_NEXT_LINE_SCALAR_RE.finditer(text)
    )


def _triple_quoted_value_present(text: str) -> bool:
    """A triple-delimited credential value that is not already redacted."""
    for match in _TRIPLE_QUOTED_ASSIGNMENT_RE.finditer(text):
        delimiter = match.group(2)
        body = match.group(0)[len(match.group(1)) + len(delimiter) :]
        if body.endswith(delimiter):
            body = body[: -len(delimiter)]
        if not (_is_redaction_label(body) and _already_redacted(match.group(0))):
            return True
    return False


def find_credential_shapes(text: str) -> list[str]:
    """Labels of specific credential shapes present in ``text``.

    Returns the redaction tag (for example ``[redacted-key]``), never the
    matched value, so the result is safe to log.
    """
    found: list[str] = []
    # NUL bytes split a marker without changing what a reader sees; drop them
    # before matching, as `scrub_credential_text` and the streaming scrubber do.
    text = (text or "").replace("\x00", "")
    if _SECRET_BLOCK_SCALAR_RE.search(text):
        found.append(_BLOCK_SCALAR_LABEL)
    # Detection covers every shape redaction covers; the publication gate
    # reads this list, so a shape taught only to the scrubber approves what
    # the scrubber would have hidden.
    if _BLOCK_SCALAR_LABEL not in found and _next_line_value_present(text):
        found.append(_BLOCK_SCALAR_LABEL)
    # Detection has to cover every shape redaction covers, or the two drift
    # and the publication gate approves what the scrubber would have hidden.
    # The triple-delimited value was taught to the scrubber without being
    # taught here: `find_secret_assignments` cannot stand in for it, because
    # its value pattern permits a single opening quote only. The rule is
    # keyed on the credential-word alternation, so an ordinary
    # `HELP = """..."""` docstring does not match it.
    if _triple_quoted_value_present(text or ""):
        found.append(_BLOCK_SCALAR_LABEL)
    for pattern, repl in _SPECIFIC_SCRUB_PATTERNS:
        if pattern.search(text or ""):
            label = re.sub(r"\\\d", "", repl).strip()
            if label not in found:
                found.append(label)
    return found


def scrub_credential_text(value: Any) -> Any:
    if isinstance(value, str):
        # A NUL byte inside a marker or a key would hide the shape from every
        # rule below while leaving the value readable; drop them first.
        value = value.replace("\x00", "")
        value = _redact_block_scalar(value)
        value = _redact_next_line_scalar(value)
        value = _redact_triple_quoted(value)
        for pattern, repl in _SECRET_SCRUB_PATTERNS:
            value = pattern.sub(repl, value)
        return _redact_assignments(value)
    if isinstance(value, dict):
        return {k: scrub_credential_text(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [scrub_credential_text(v) for v in value]
    return value
