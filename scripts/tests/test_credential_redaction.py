"""scrub_credential_text must catch a bare HTTP "Bearer <token>" value, not
only "authorization: bearer <token>" (DS-2026-09-20-06)."""
from __future__ import annotations

import sys
from pathlib import Path

_SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from credential_redaction import scrub_credential_text  # noqa: E402


def test_bare_bearer_header_value_is_redacted():
    body = scrub_credential_text("curl -H 'Bearer abcdefghijklmnop9999' https://x")
    assert "abcdefghijklmnop9999" not in body
    assert "[redacted]" in body


def test_bearer_without_leading_authorization_keyword_is_redacted():
    body = scrub_credential_text("token was Bearer abcdefghijklmnop9999 sent")
    assert "abcdefghijklmnop9999" not in body


def test_authorization_bearer_assignment_still_redacted():
    body = scrub_credential_text("Authorization: Bearer opaque-value-123")
    assert "opaque-value-123" not in body


def test_bare_nvidia_and_cerebras_keys_are_redacted():
    nvidia = "nvapi-" + "A1b2C3d4E5f6G7h8I9j0"
    cerebras = "csk-" + "a1b2c3d4e5f6g7h8i9j0"
    body = scrub_credential_text(f"keys {nvidia} and {cerebras} pasted")
    assert nvidia not in body
    assert cerebras not in body
    assert "keys " in body and " pasted" in body


def test_generic_secret_assignments_are_redacted():
    # Env-file / config-dump shapes reach the embed + validator egress paths,
    # not only distill (DS-2026-09-27-02).
    token = "Zq9" + "xY7wV5uT3sR1"
    password = "Pw0" + "rdV4lue88"
    secret = "Cs1" + "ecretV4lue"
    body = scrub_credential_text(
        f"UW_TOKEN={token}\nDB_PASSWORD: '{password}'\n\"client_secret\": \"{secret}\""
    )
    assert token not in body
    assert password not in body
    assert secret not in body
    assert "UW_TOKEN=" in body and "DB_PASSWORD:" in body


def test_generic_assignment_leaves_plain_prose_untouched():
    text = "the token budget ran out; password reset scheduled"
    assert scrub_credential_text(text) == text


def test_authorization_scheme_and_compound_secret_keys_are_redacted():
    basic = "dXNlcjpw" + "YXNzd29yZA=="
    opaque = "tok" + "V4lue7788"
    aws = "wJalr" + "XUtnFEMI9x"
    django = "dj4n" + "goS3cret"
    body = scrub_credential_text(
        f"Authorization: Basic {basic}\n"
        f'{{"authorization": "Token {opaque}"}}\n'
        f"AWS_SECRET_ACCESS_KEY={aws}\nSECRET_KEY={django}"
    )
    for value in (basic, opaque, aws, django):
        assert value not in body


def test_paper_account_ids_and_url_userinfo_are_redacted():
    paper = "D" + "U7654321"
    secret = "pa" + "ss4Word9"
    body = scrub_credential_text(
        f"account {paper} rejected; connect https://svc:{secret}@db.example.test/x"
    )
    assert paper not in body
    assert secret not in body
    assert "https://svc:[redacted]@db.example.test/x" in body
    assert scrub_credential_text("see https://example.test/a@b") == "see https://example.test/a@b"


def test_pass_suffixed_keys_and_quoted_multiword_values_are_redacted():
    word = "hunt" + "er2x"
    phrase = "correct horse " + "battery staple"
    body = scrub_credential_text(
        f"MENTHORQ_PASS={word}\nDB_PWD: {word}\n"
        f'password: "{phrase}"\n{{"client_secret": \'{phrase}\'}}'
    )
    assert word not in body
    assert "horse" not in body and "staple" not in body
    assert "MENTHORQ_PASS=" in body
    prose = "3 tests pass: all green; bypass: none"
    assert scrub_credential_text(prose) == prose


def _pem_block(label: str) -> str:
    body = "MIIBVQIBADANBgkqhkiG9w0BAQEFAASCAT8wggE7AgEAAkEAqzNOTREAL" + "\nb3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQAAAAAAAAABqzNOTREAL"
    return f"-----BEGIN {label}-----\n{body}\n-----END {label}-----"


def test_private_key_blocks_are_redacted_and_detected():
    from credential_redaction import find_credential_shapes

    for label in ("PRIVATE KEY", "RSA PRIVATE KEY", "OPENSSH PRIVATE KEY", "ENCRYPTED PRIVATE KEY"):
        text = f"before\n{_pem_block(label)}\nafter"
        body = scrub_credential_text(text)
        assert "NOTREAL" not in body and "BEGIN" not in body, body
        assert body == "before\n[redacted-private-key]\nafter"
        assert find_credential_shapes(text) == ["[redacted-private-key]"]
    truncated = scrub_credential_text("x " + _pem_block("OPENSSH PRIVATE KEY").split("\n-----END")[0])
    assert "NOTREAL" not in truncated
    public = "-----BEGIN PUBLIC KEY-----\nMFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE\n-----END PUBLIC KEY-----"
    assert scrub_credential_text(public) == public


def test_cookie_headers_and_session_keys_are_redacted():
    for text in (
        "Cookie: sessionid=qz1NOTREAL; other=qz2NOTREAL",
        "Set-Cookie: __session=qz3NOTREAL; Path=/",
        "SESSION_ID=qz4NOTREAL", "csrf=qz5NOTREAL", '{"xsrf": "qz6NOTREAL"}',
    ):
        body = scrub_credential_text(f"upstream sent {text}\nretry after review")
        assert "NOTREAL" not in body, body
        assert body.endswith("\nretry after review"), body
    prose = "the session ended cleanly: no cookie was read"
    assert scrub_credential_text(prose) == prose


def test_advisor_master_account_ids_are_redacted():
    body = scrub_credential_text("accounts F1234567 U7654321 DU1234567")
    assert body == "accounts [redacted-account] [redacted-account] [redacted-account]"


# Every shape find_secret_assignments detected before its key-name pattern was
# bounded, so the bound cannot silently narrow detection. Each case is
# ASSEMBLED AT RUNTIME from a key fragment, a separator and a value fragment:
# the repo contract is that no credential-shaped assignment is ever spelled
# as a source literal, even a synthetic one, so a later SHA cannot trip the
# secret scanner on this table.
_SECRET_ASSIGNMENT_PARTS = (
    ("API_KEY", "=", "a1b2c3d4e5f6g7h8"),
    ("MY_API_KEY", "=", "a1b2c3d4e5f6g7h8"),
    ("UW_TOKEN", "=", '"tok3n9abcdefghijklmn"'),
    ("export ANTHROPIC_API_KEY", "=", "sk9abcdefghijklmnop"),
    ('{"client_secret"', ": ", '"cs9abcdefghijklmnop"}'),
    ("password", ": ", "p4ssw0rdp4ssw0rdp4ss"),
    ("db_passwd", " = ", "'zq1xw2cv3bn4ml5kjh6'"),
    ("SESSION_ID", "=", "qz4abcdefghijklmn12"),
    ("csrf", " = ", "abc123def456ghi789j"),
    ("access-token", ": ", "Ab1Cd2Ef3Gh4Ij5Kl6M"),
    ("SECRET_KEY_PROD", "=", "0123456789abcdef"),
    ("x_pwd", "=", "abcdef0123456789xy"),
    ("accessKey", "=", "AKIA0123456789ABCDEF"),
)

_SECRET_ASSIGNMENT_CASES = tuple("".join(parts) for parts in _SECRET_ASSIGNMENT_PARTS)

_NOT_SECRET_ASSIGNMENT_PARTS = (
    ("token", " = ", "uuid4().hex"),
    ("API_KEY", "=", "$UW_TOKEN"),
    ("api_key", "=", "your-key-here-placeholder"),
    ("password", "=", "changeme123456789"),
    ("tests pass", ": ", "3 of 3 green"),
    ("token", "=", "short1"),
    ("api_key", "=", "allletterswithoutdigits"),
    ("api_key", "=", "1234567890123456"),
)

_NOT_SECRET_ASSIGNMENT_CASES = tuple("".join(parts) for parts in _NOT_SECRET_ASSIGNMENT_PARTS)


def test_secret_assignment_shapes_are_detected():
    from credential_redaction import find_secret_assignments

    for text in _SECRET_ASSIGNMENT_CASES:
        assert find_secret_assignments(text) == ["[redacted-secret]"], text
    for text in _NOT_SECRET_ASSIGNMENT_CASES:
        assert find_secret_assignments(text) == [], text


def test_secret_assignment_scan_stays_linear_on_long_identifier_runs():
    """The publication gate scans text an outside contributor shapes, so the
    scanner must stay linear. An unbounded key-name run made it quadratic: a
    long run of identifier characters stalled the gate for minutes."""
    import subprocess

    probe = (
        "import sys;"
        f"sys.path.insert(0, {str(_SCRIPTS_DIR)!r});"
        "from credential_redaction import find_secret_assignments as f;"
        "assert f('A' * 250_000 + '!') == []"
    )
    # A bounded scan needs ~0.3s here, interpreter startup included, so a 15s
    # ceiling is ~50x headroom and CI load cannot flake it. The unbounded
    # pattern needed minutes on this input.
    subprocess.run([sys.executable, "-c", probe], check=True, timeout=15)


# A value containing the OPPOSITE quote, or an escaped delimiter, used to end
# the match early and publish the tail. Every value below is invented.
_QUOTED_VALUE_PARTS = (
    ("API_KEY", "=", '"', "ab'cd9efgh12345", '"'),
    ("API_KEY", "=", "'", 'ab"cd9efgh12345', "'"),
    ("API_KEY", "=", '"', 'ab\\"cd9efgh12345', '"'),
    ("UW_TOKEN", ": ", '"', "zz'9ttt'uuu12345", '"'),
)


def test_quoted_values_are_redacted_through_their_real_closing_quote():
    for key, sep, open_q, value, close_q in _QUOTED_VALUE_PARTS:
        text = "config had " + key + sep + open_q + value + close_q + " set"
        out = scrub_credential_text(text)
        assert "efgh12345" not in out and "uuu12345" not in out, out
        assert out.startswith("config had ") and out.endswith(" set"), out


def test_jwt_scan_stays_linear_on_overlapping_prefixes():
    """The publication gate scans text an outside contributor shapes. The JWT
    rule matched from any position, so a run of overlapping prefixes gave one
    start per three characters, each scanning to the end of the run."""
    import subprocess

    probe = (
        "import sys;"
        f"sys.path.insert(0, {str(_SCRIPTS_DIR)!r});"
        "from credential_redaction import scrub_credential_text as s;"
        "t = 'eyJ' * 160_000;"
        "assert s(t) == t"
    )
    # Measured: linear needs well under a second here, while the position-free
    # rule needed 59s on this exact input (and 3.8s / 14.0s at a quarter and a
    # half of it, a clean 4x per doubling). A 20s ceiling is ~20x headroom for
    # the fix and a third of the regression's cost, so it can neither flake
    # nor pass a regression.
    subprocess.run([sys.executable, "-c", probe], check=True, timeout=20)


# A block scalar hides its value on the FOLLOWING lines, so a line-oriented
# rule publishes the whole body. Values below are invented.
def test_block_scalar_values_are_scrubbed():
    text = "password: |\n  NOTREALBLOCK1\n  NOTREALBLOCK2\nnext: fine\n"
    out = scrub_credential_text(text)
    assert "NOTREALBLOCK" not in out, out
    assert "next: fine" in out, out


def test_block_scalar_header_may_be_commented_or_carry_a_trailing_comment():
    for header in ("# password: |", "- password: |", "password: | # note"):
        text = header + "\n  NOTREALBLOCK3\ntail\n"
        out = scrub_credential_text(text)
        assert "NOTREALBLOCK3" not in out, out
        assert "tail" in out, out


def test_a_sibling_key_at_the_same_indent_is_not_eaten():
    text = "password: |\n  NOTREALBLOCK4\nkeep_me: ordinary prose\n"
    out = scrub_credential_text(text)
    assert "NOTREALBLOCK4" not in out, out
    assert "keep_me: ordinary prose" in out, out


def test_credential_shape_labels_survive_a_block_scalar():
    """find_credential_shapes derives its label from the replacement with
    re.sub, so a callable replacement in the specific-pattern list made it
    raise TypeError on any text containing a block scalar."""
    from credential_redaction import find_credential_shapes

    labels = find_credential_shapes("password: |\n  NOTREALLABEL1\ntail\n")
    assert labels == ["[redacted-secret]"], labels
    assert find_credential_shapes("nothing here") == []


def test_block_scalar_header_prefix_scan_is_linear():
    """The header prefix is one bounded run of one character class. A nested
    quantifier over an overlapping class backtracked catastrophically: 0.03s,
    0.51s and 8.3s at 16, 20 and 24 repetitions of a marker pair."""
    import subprocess

    probe = (
        "import sys;"
        f"sys.path.insert(0, {str(_SCRIPTS_DIR)!r});"
        "from credential_redaction import scrub_credential_text as s;"
        "t = '#- ' * 20_000 + 'x\\n';"
        "assert s(t) == t"
    )
    subprocess.run([sys.executable, "-c", probe], check=True, timeout=20)


def test_multiline_credential_and_key_bodies_are_scrubbed():
    """DS-2026-10-21-20: the hook alphabet includes `credential` and `[-_]key`,
    but the multiline rules only used `_SECRET_KEY`, so a block body survived
    after the header line was rewritten."""
    for header in (
        "credential: |",
        "signing_key: |",
        "webhook-key: |",
        'credential = """',
    ):
        if header.endswith('"""'):
            text = f"{header}\nNOTREALOPAQUE9\n\"\"\"\nsibling: keep\n"
        else:
            text = f"{header}\n  NOTREALOPAQUE9\nsibling: keep\n"
        out = scrub_credential_text(text)
        assert "NOTREALOPAQUE9" not in out, out
        assert "sibling: keep" in out, out
    prose = "author: |\n  ordinary prose stays\nnext: fine\n"
    assert scrub_credential_text(prose) == prose


def test_block_scalar_matches_a_prefixed_or_suffixed_credential_key():
    """`db_password` and `UW_TOKEN` are the ordinary spellings. The key
    alternation has no prefix or suffix run of its own, and the block rule is
    line-anchored, so without wrapping it matched neither and the generic
    assignment rule rewrote the header while the body survived."""
    for key in ("db_password", "UW_TOKEN", "ANTHROPIC_API_KEY", "x_pwd"):
        text = f"{key}: |\n  NOTREALPREFIXED1\ntail\n"
        out = scrub_credential_text(text)
        assert "NOTREALPREFIXED1" not in out, out
        assert "tail" in out, out


def test_secret_assignment_scan_is_linear_on_adjacent_fragments():
    """The value run used to be unbounded with a lookahead that rejected
    punctuation, so every candidate rescanned the whole suffix: 0.0040s,
    0.0156s, 0.0632s and 0.2527s for 250, 500, 1000 and 2000 adjacent
    assignment-like fragments, a clean 4x per doubling."""
    import subprocess

    probe = (
        "import sys;"
        f"sys.path.insert(0, {str(_SCRIPTS_DIR)!r});"
        "from credential_redaction import find_secret_assignments as f;"
        "f('api_key=a1' * 64_000 + '.')"
    )
    subprocess.run([sys.executable, "-c", probe], check=True, timeout=20)


def test_suffixed_credential_keys_are_scrubbed_not_only_detected():
    """Detection already accepted a suffix; redaction did not, so
    `SECRET_KEY_PROD=<value>` passed the scrubber the knowledge pipeline runs
    before sending document text to a model provider."""
    for key in ("SECRET_KEY_PROD", "DB_PASSWORD_BACKUP", "UW_TOKEN_STAGING", "api_key_v2"):
        text = f"the excerpt held {key}=NOTREALSUFFIXED1x9 and more\nnext line"
        out = scrub_credential_text(text)
        assert "NOTREALSUFFIXED1x9" not in out, out
        # An unquoted value is redacted to the end of its line (DS-2026-10-25-04).
        assert out == f"the excerpt held {key}=[redacted-secret]\nnext line", out


# A serialized cookie header (JSON / dict dump) has no colon directly after the
# header name, so the line-oriented header rule never saw it and the generic
# assignment rules did not carry the header name at all: the value was both
# published and reported clean (DS-2026-10-21-03). Values are invented.
_SERIALIZED_COOKIE_CASES = (
    '{"Cookie": "sid=qz7NOTREALvalue1234567890"}',
    '{"set-cookie": "__session=qz8NOTREALvalue1234567890; Path=/"}',
    "cookie = 'sid=qz9NOTREALvalue1234567890'",
    "COOKIE_HEADER=sidqzANOTREALvalue1234567890",
)


def test_serialized_cookie_headers_are_redacted_and_detected():
    from credential_redaction import find_secret_assignments

    for text in _SERIALIZED_COOKIE_CASES:
        body = scrub_credential_text("upstream sent " + text + "\nretry after review")
        assert "NOTREAL" not in body, body
        assert body.endswith("\nretry after review"), body
        assert find_secret_assignments(text) == ["[redacted-secret]"], text


def test_cookie_prose_without_an_assignment_survives():
    for prose in (
        "the cookie banner was dismissed and the run continued",
        "set-cookie handling is covered by the middleware test",
    ):
        assert scrub_credential_text(prose) == prose, prose
        from credential_redaction import find_secret_assignments

        assert find_secret_assignments(prose) == [], prose


# A triple-delimited value (Python or TOML) was matched as an EMPTY two-quote
# value, so the credential on the FOLLOWING lines was published untouched
# (DS-2026-10-20-13). An opaque password carries no provider prefix for the
# literal rules to catch, and the block-scalar rule covers YAML `|`/`>` only.
# Every value below is invented.
_TRIPLE_QUOTED_PARTS = (
    ("TOKEN", " = ", '"""', "qzBNOTREALopaque1234"),
    ("DB_PASSWORD", " = ", "'''", "qzCNOTREALopaque1234"),
    ("api_key", " = ", '"""', "qzDNOTREALopaque1234"),
    ("UW_TOKEN", ": ", '"""', "qzENOTREALopaque1234"),
    ('"password"', ": ", '"""', "qzFNOTREALopaque1234"),
)


def test_triple_delimited_assignment_values_are_redacted():
    for key, sep, delim, value in _TRIPLE_QUOTED_PARTS:
        text = f"config had\n{key}{sep}{delim}\n{value}\n{delim}\nand stopped"
        out = scrub_credential_text(text)
        assert "NOTREAL" not in out, out
        assert out.startswith("config had\n") and out.endswith("and stopped"), out


def test_triple_delimited_value_stops_at_its_real_close():
    text = 'TOKEN = """\nqzGNOTREALopaque1234\n"""\nnext_key = "keepme"\n'
    out = scrub_credential_text(text)
    assert "NOTREAL" not in out, out
    assert "keepme" in out, out


def test_a_truncated_triple_delimited_value_is_redacted_to_the_end():
    """A cut-off excerpt must not keep its body.

    The rule required the real closing delimiter, so an excerpt that ended
    mid-value did not match at all and the single-line rule then rewrote the
    opening delimiter pair as an empty value, leaving the credential on the
    following lines. A private-key block cut off before its END line has
    always been redacted to the end of the text; this now matches it.
    """
    for key, sep, delim, value in _TRIPLE_QUOTED_PARTS:
        text = f"log tail\n{key}{sep}{delim}\n{value}"
        out = scrub_credential_text(text)
        assert "NOTREAL" not in out, out
        assert out.startswith("log tail\n"), out


def test_an_ordinary_triple_quoted_docstring_is_left_alone():
    """The key alternation still gates the rule: no credential word, no match."""
    text = 'HELP = """\nusage: radon scan\n"""\n'
    assert scrub_credential_text(text) == text


def test_text_after_a_complete_triple_quoted_value_survives():
    """Running to end-of-input is the FALLBACK, not the default: a value that
    does close must not swallow the rest of the report."""
    text = 'TOKEN = """\nqzINOTREALopaque1234\n"""\nthen exited'
    out = scrub_credential_text(text)
    assert "NOTREAL" not in out, out
    assert out.endswith("then exited"), out


def _detectors():
    from credential_redaction import find_credential_shapes
    import sys as _sys, pathlib as _pl
    _sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[1]))
    from ir_push_gate import find_private_identifiers
    return find_credential_shapes, find_private_identifiers


def test_a_triple_delimited_credential_is_DETECTED_not_only_redacted():
    """Detection must cover every shape redaction covers.

    `scrub_credential_text` learned the triple-delimited grammar while
    `find_credential_shapes` did not, so `ir_push_gate` approved publishing
    a commit whose content the scrubber would have hidden.
    `find_secret_assignments` cannot stand in: its value pattern permits a
    single opening quote only.
    """
    for key, sep, delim, value in _TRIPLE_QUOTED_PARTS:
        complete = f"{key}{sep}{delim}\n{value}\n{delim}\n"
        truncated = f"{key}{sep}{delim}\n{value}"
        shapes, gate = _detectors()
        for text in (complete, truncated):
            assert shapes(text), text
            assert gate(text), text


def test_detection_does_not_fire_on_an_ordinary_triple_quoted_docstring():
    """The rule is keyed on the credential-word alternation, so a docstring
    with no credential word in its key is not a publication finding."""
    shapes, gate = _detectors()
    text = 'HELP = """\nusage: radon scan\n"""\n'
    assert shapes(text) == []
    assert gate(text) == []


# The scrubber's own output has to read clean to the publication gate, or
# the gate refuses the sanitized text it exists to approve. The block and
# single-line rules collapse their value into a shape their own rule no
# longer matches; the next-line and triple-delimited rules keep the
# structure they matched, so detection re-reported the label it had just
# written. Values are invented.
_REDACTED_BODY_SHAPES = (
    "password:\n  {v}\n",
    "password=\n  {v}\n",
    "password:\n  # rotate me\n  {v}\n",
    'password = """{v}"""\n',
    "password: |\n  {v}\n",
    'password = "{v}"\n',
)


def test_the_scrubbers_own_output_reads_clean_to_the_publication_gate():
    """Every shape the scrubber rewrites must leave text the gate approves.

    A report is scrubbed and then gated; a label the detector reads back as a
    credential shape refuses a push whose content holds no credential.
    """
    shapes, gate = _detectors()
    for shape in _REDACTED_BODY_SHAPES:
        scrubbed = scrub_credential_text(shape.format(v="qzSNOTREALopaque9876"))
        assert "NOTREAL" not in scrubbed, scrubbed
        assert shapes(scrubbed) == [], (shape, scrubbed)
        assert gate(scrubbed) == [], (shape, scrubbed)
        assert scrub_credential_text(scrubbed) == scrubbed, scrubbed


def test_only_a_body_that_is_nothing_but_the_label_is_excused():
    """The excuse is exact. A label-shaped PREFIX, a label with a tail and a
    label above a second line are values, and each stays a finding."""
    shapes, gate = _detectors()
    for text in (
        "password:\n  [redacted-secret]qzTNOTREALtail1234\n",
        'password = """[redacted-secret]qzTNOTREALtail1234"""\n',
        "password:\n  [redacted-secret]\n  qzTNOTREALsecond123\n",
        "password:\n  [redacted-secretx]\n",
    ):
        assert shapes(text) == ["[redacted-secret]"], text
        assert gate(text), text


def test_an_excused_label_body_is_a_scrub_no_op():
    """Detection may excuse only what the scrubber would not have touched,
    or the gate approves text the scrubber hides."""
    for shape in _REDACTED_BODY_SHAPES:
        text = shape.format(v="[redacted-secret]")
        if scrub_credential_text(text) != text:
            continue
        shapes, _ = _detectors()
        assert shapes(text) == [], text


def test_single_line_and_empty_quoted_values_are_unchanged():
    assert scrub_credential_text('TOKEN = ""') == 'TOKEN = "[redacted-secret]"'
    assert scrub_credential_text("TOKEN = ''") == "TOKEN = '[redacted-secret]'"
    single = scrub_credential_text('TOKEN = "qzHNOTREALopaque1234"')
    assert single == 'TOKEN = "[redacted-secret]"', single


# DS-2026-10-22-03: a quoted (`> `) or commented (`# `) excerpt repeats its
# lead on EVERY line, but continuation lines had to start with whitespace, so
# only the header matched the lead and the body survived. Values are invented.
def _block_lines(lead: str, *body: str) -> str:
    return "".join(f"{lead}{line}\n" for line in body)


def test_a_quoted_or_commented_block_scalar_body_is_redacted():
    from credential_redaction import find_credential_shapes

    for lead in ("> ", "# ", ">", "#"):
        text = _block_lines(
            lead,
            "password: |",
            "  qzQNOTREALquoted1",
            "",
            "  qzQNOTREALquoted2",
            "sibling: keep",
        ).replace(f"{lead}\n", f"{lead.rstrip()}\n")
        out = scrub_credential_text(text)
        assert "NOTREAL" not in out, out
        assert f"{lead}sibling: keep" in out, out
        assert find_credential_shapes(text) == ["[redacted-secret]"], text


def test_an_unquoted_block_scalar_baseline_is_unchanged():
    text = "password: |\n  qzRNOTREALplain1\nsibling: keep\n"
    assert scrub_credential_text(text) == "password: [redacted-secret]\nsibling: keep\n"


def test_a_quoted_non_secret_block_scalar_is_left_alone():
    from credential_redaction import find_credential_shapes

    for lead in ("> ", "# "):
        text = _block_lines(lead, "description: |", "  ordinary prose stays", "next: fine")
        assert scrub_credential_text(text) == text
        assert find_credential_shapes(text) == []


def test_a_triple_quoted_authorization_value_is_redacted():
    scheme = "Basic"
    for delim in ('"""', "'''"):
        text = f'authorization = {delim}{scheme} qzSNOTREALauth1234{delim}\nnext = "keep"\n'
        out = scrub_credential_text(text)
        assert "NOTREAL" not in out, out
        assert 'next = "keep"' in out, out


def _cookie_value() -> str:
    return "qz" + "NOTREAL" + "value" + "".join(str(n) for n in range(10))


def test_every_cookie_in_a_header_is_detected_not_only_the_first():
    from credential_redaction import find_secret_assignments

    value = _cookie_value()
    for text in (
        f"Cookie: theme=light; sid={value}",
        f'{{"Cookie": "theme=light; sid={value}"}}',
        f"Set-Cookie: a=b; __session={value}; Path=/",
        f"cookie = 'lang=en; sid={value}'",
    ):
        assert find_secret_assignments(text) == ["[redacted-secret]"], text
    for text in (
        "Cookie: theme=light; lang=en",
        "Set-Cookie: theme=dark; Path=/; HttpOnly",
        "the cookie banner was dismissed: theme=light",
    ):
        assert find_secret_assignments(text) == [], text


def test_long_cookie_headers_and_values_are_still_inspected():
    from credential_redaction import find_secret_assignments

    filler = "; ".join(f"pref{n}=on" for n in range(800))
    assert len(filler) > 4096
    assert find_secret_assignments(f"Cookie: {filler}; sid={_cookie_value()}") == ["[redacted-secret]"]
    long_value = _cookie_value() * 120
    assert len(long_value) > 1024
    assert find_secret_assignments(f"Cookie: theme=light; sid={long_value}") == ["[redacted-secret]"]


def test_yaml_quoted_values_split_across_lines_or_doubling_quotes():
    from credential_redaction import find_secret_assignments

    value = _cookie_value()
    for text in (
        f'password: "\n  {value}"\nnext: 1',
        f"password: '\n  {value}'\nnext: 1",
        f"password: 'ab''{value}'\nnext: 1",
    ):
        body = scrub_credential_text(text)
        assert "NOTREAL" not in body, body
        assert body.endswith("\nnext: 1"), body
    for text in (f'password: "\n  {value}"', f"password: '\n  {value}'"):
        assert find_secret_assignments(text) == ["[redacted-secret]"], text


def test_unquoted_cookie_assignment_redacts_every_pair():
    value = _cookie_value()
    body = scrub_credential_text(f"COOKIE=theme=light; sid={value}\nnext: 1")
    assert "NOTREAL" not in body, body
    assert body.endswith("\nnext: 1"), body


# The bearer rule runs before the assignment tokenizer, so anything it eats
# out of a quoted value changes where that value appears to end. Eating a
# closing quote was fixed once (DS-2026-10-26-08); eating the BACKSLASH that
# escapes a quote is the same root cause and left the credential's tail in
# cleartext for the public PR body and rolling-issue sinks.
def test_bearer_does_not_consume_the_escape_before_a_quote():
    body = scrub_credential_text('PASSWORD="bearer \\" hunter2secretvalue"')
    assert "hunter2secretvalue" not in body, body


def test_bearer_escape_variants_redact_the_whole_value():
    for text in (
        'TOKEN="bearer \\" tail_secret_abcdef"',
        "SECRET='bearer \\' tail_secret_abcdef'",
        'TOKEN="bearer\\" tail_secret_abcdef"',
    ):
        body = scrub_credential_text(text)
        assert "tail_secret_abcdef" not in body, (text, body)


def test_a_backslash_inside_a_bare_bearer_token_is_still_redacted():
    body = scrub_credential_text("authorization: bearer abc\\\\123def456ghi")
    assert "123def456ghi" not in body, body


def test_bare_pass_and_auth_block_bodies_are_scrubbed():
    """The hook's line alphabet names a bare `pass` and `auth` key, so a
    `pass: |` header is rewritten there, but the multiline rules did not carry
    either name and the indented body was published intact."""
    for header in ("pass: |", "auth: >", "PASS: |", 'auth = """'):
        if header.endswith('"""'):
            text = f"{header}\nNOTREALOPAQUE9\n\"\"\"\nsibling: keep\n"
        else:
            text = f"{header}\n  NOTREALOPAQUE9\n  second line\nsibling: keep\n"
        out = scrub_credential_text(text)
        assert "NOTREALOPAQUE9" not in out, out
        assert "sibling: keep" in out, out
    prose = ("tests pass: 3 of 3\nauthor: |\n  ordinary prose stays\n"
             "passage: |\n  quoted paragraph\n")
    assert scrub_credential_text(prose) == prose


def test_repeated_unterminated_secret_values_scan_linearly():
    """A secret-named assignment whose quote is escaped (`token = \\"v`) has no
    close under the escaping grammar, so the close search walked to the end of
    the input; one such line per assignment repeated that walk for every later
    assignment: 0.3s at 1,000 lines, 5.5s at 4,000. A failed whole-suffix search
    must not be repeated from a later start."""
    import subprocess

    probe = (
        "import sys, time;"
        f"sys.path.insert(0, {str(_SCRIPTS_DIR)!r});"
        "from credential_redaction import scrub_credential_text as s;"
        "t = ''.join(f'token{i} = \\\\\"NOTREAL{i}\\n' for i in range(6000));"
        "t0 = time.perf_counter(); out = s(t);"
        "assert time.perf_counter() - t0 < 2.0;"
        "assert 'NOTREAL5999' not in out and 'NOTREAL0' not in out"
    )
    subprocess.run([sys.executable, "-c", probe], check=True, timeout=60)


def test_a_comment_between_concatenated_literals_does_not_end_the_value():
    """The gap walk between adjacent literals crossed whitespace, `+` and a
    line break, but a JavaScript comment ended the value at the empty first
    literal and the concatenated body survived."""
    for text in (
        'token = "" /* note */ + "NOTREALOPAQUE9"\n',
        'token = "" + /* note */ "NOTREALOPAQUE9"\n',
        'token = "" // note\n  + "NOTREALOPAQUE9"\n',
        'token = "" + // note\n  "NOTREALOPAQUE9"\n',
    ):
        out = scrub_credential_text(text)
        assert "NOTREALOPAQUE9" not in out, out
    prose = 'token = "" // the next statement is unrelated\nname = "keep"\n'
    assert 'name = "keep"' in scrub_credential_text(prose)


def test_named_key_aliases_are_redacted_on_a_single_line():
    """`signing_key`, `webhook-key`, `private_key` and `credential` were known
    only to the block-scalar and triple-quoted rules; an ordinary quoted or
    bare assignment under those names survived the scrubber and the literal
    detector. Generic `*_key` names stay prose (`primary_key = "id"`)."""
    for text in (
        'signing_key = "NOTREALOPAQUE9"\n',
        'credential: "NOTREALOPAQUE9"\n',
        "webhook-key=NOTREALOPAQUE9\n",
        'PRIVATE_KEY = "NOTREALOPAQUE9"\n',
        "access_key: NOTREALOPAQUE9\n",
    ):
        out = scrub_credential_text(text)
        assert "NOTREALOPAQUE9" not in out, out
    prose = 'primary_key = "id"\nauthor = "ann"\ntests pass: 3 of 3\n'
    assert scrub_credential_text(prose) == prose


def test_a_json_serialized_inside_a_string_is_redacted_and_detected():
    """JSON nested in another string carries a backslash before the key's
    closing quote (`{\\"password\\": \\"<v>\\"}`), so neither the assignment head
    nor the literal detector saw a credential key followed by its separator and
    the prefixless value survived both."""
    from credential_redaction import find_secret_assignments

    for text in (
        'log: "{\\"password\\": \\"NOTREALOPAQUE9ABCDEF\\"}"\n',
        '{\\"token\\": \\"NOTREALOPAQUE9ABCDEF\\"}\n',
        'payload = "{\\"api_key\\":\\"NOTREALOPAQUE9ABCDEF\\"}"\n',
    ):
        out = scrub_credential_text(text)
        assert "NOTREALOPAQUE9ABCDEF" not in out, out
        assert find_secret_assignments(text), text


def test_private_key_block_closes_only_at_its_own_end_label():
    """A key block ends at the END marker carrying ITS label (the streaming
    scrubber's rule since #1731). An END line with another label is body text,
    so the lines after it are still the key and never reach the output."""
    from credential_redaction import find_credential_shapes

    block = _pem_block("OPENSSH PRIVATE KEY")
    opener, rest = block.split("\n", 1)
    body, closer = rest.rsplit("\n", 1)
    foreign_closer = _pem_block("PRIVATE KEY").rsplit("\n", 1)[1]
    text = f"before\n{opener}\n{body}\n{foreign_closer}\n{body}\n{closer}\nafter"
    scrubbed = scrub_credential_text(text)
    assert "NOTREAL" not in scrubbed and "END PRIVATE" not in scrubbed, scrubbed
    assert scrubbed == "before\n[redacted-private-key]\nafter"
    assert find_credential_shapes(text) == ["[redacted-private-key]"]


def test_private_key_block_with_nul_in_its_markers_is_redacted():
    """NUL bytes inside a marker are dropped before matching, as the streaming
    scrubber does, so a split `BE\\x00GIN` still opens a block."""
    from credential_redaction import find_credential_shapes

    block = _pem_block("RSA PRIVATE KEY")
    split = block.replace("-----BEGIN", "-----BE\x00GIN").replace("PRIVATE KEY-----", "PRIVATE\x00 KEY-----")
    text = f"before\n{split}\nafter"
    scrubbed = scrub_credential_text(text)
    assert "NOTREAL" not in scrubbed and "\x00" not in scrubbed, scrubbed
    assert scrubbed == "before\n[redacted-private-key]\nafter"
    assert find_credential_shapes(text) == ["[redacted-private-key]"]
    assert scrub_credential_text({"k": [split]}) == {"k": ["[redacted-private-key]"]}


# DS-2026-11-18-05: the supplemental key names (bare `pass` / `auth` and a
# generic `[_-]key`) are deliberately kept off the single-line rules so prose
# survives, but a value carried on the FOLLOWING line is not prose: the
# structural block-scalar rule already redacts `deploy_key: |`, while the same
# key with a plain next-line scalar published the value. Values are invented.
def test_a_next_line_plain_scalar_under_a_structural_only_key_is_redacted():
    from credential_redaction import find_credential_shapes

    for key in ("deploy_key", "deploy-key", "pass", "auth", "x_pwd", "signing_key"):
        text = f"{key}:\n  qzSNOTREALnextline1\nsibling: keep\n"
        out = scrub_credential_text(text)
        assert "NOTREAL" not in out, out
        assert "sibling: keep" in out, out
        assert find_credential_shapes(text) == ["[redacted-secret]"], text


def test_a_next_line_scalar_may_be_quoted_or_bulleted_like_a_report_excerpt():
    for lead in ("> ", "# ", "- "):
        text = f"{lead}deploy_key:\n{lead}  qzSNOTREALnextline2\n{lead}tail\n"
        out = scrub_credential_text(text)
        assert "NOTREAL" not in out, out
        assert f"{lead}tail" in out, out


def test_a_nested_mapping_under_a_structural_only_key_keeps_its_structure():
    """The value of a next-line mapping or sequence is not the credential;
    redacting it would hide report structure, and each child key is judged by
    its own name."""
    for body in ("  path: /tmp/deploy\n", "  - first\n", "\n  \n"):
        text = f"deploy_key:\n{body}sibling: keep\n"
        assert scrub_credential_text(text) == text, text


def test_next_line_prose_under_a_prose_key_is_unchanged():
    """`primary_key` is deliberately absent: a generic `[_-]key` carrying its
    value on the next line is the same structural shape the block-scalar rule
    already redacts, so it is redacted there too. Only same-line prose is what
    the single-line alphabet protects."""
    for text in (
        "author:\n  Jane Doe\nnext: fine\n",
        "tests pass: 3\nnext: fine\n",
        "passage:\n  ordinary prose\n",
    ):
        assert scrub_credential_text(text) == text, text


def test_next_line_scalar_scan_is_linear():
    """Same bound as the block-scalar header: one start per line, one bounded
    run per lookahead, no nested quantifier over an overlapping class."""
    import subprocess

    probe = (
        "import sys;"
        f"sys.path.insert(0, {str(_SCRIPTS_DIR)!r});"
        "from credential_redaction import scrub_credential_text as s;"
        "t = 'deploy_key:\\n' + '  a' * 40_000 + '\\n';"
        "s(t)"
    )
    subprocess.run([sys.executable, "-c", probe], check=True, timeout=20)


def test_a_quoted_value_opening_on_the_next_line_stays_with_the_tokenizer():
    """The next-line rule must not eat the opening line of a QUOTED value:
    the literal may close lines below, and consuming its opener alone
    published the continuation (and released the streaming follower's hold)."""
    text = 'password:\n  "qzSNOTREALquoted1\nqzSNOTREALquoted2"\ntail\n'
    out = scrub_credential_text(text)
    assert "NOTREAL" not in out, out
    assert "tail" in out, out


def test_a_next_line_body_ends_with_its_indented_run():
    """A blank line and a sibling at the header's indentation end the value,
    so the surrounding report survives."""
    text = "deploy_key:\n  qzSNOTREALnextline3\n\nsibling: ordinary prose\n"
    out = scrub_credential_text(text)
    assert "NOTREAL" not in out, out
    assert out.endswith("\nsibling: ordinary prose\n"), out


def test_a_next_line_value_is_redacted_under_an_equals_separator():
    text = "deploy_key =\n  qzSNOTREALnextline5\n"
    out = scrub_credential_text(text)
    assert "NOTREAL" not in out, out


def test_comment_lines_between_the_header_and_the_value_do_not_release_it():
    """The value tokenizer walks whole comment lines in the head gap for a
    quoted value; the plain next-line rule walks the same gap."""
    text = "deploy_key:\n  # note\n  # second note\n  qzSNOTREALnextline6\ntail\n"
    out = scrub_credential_text(text)
    assert "NOTREAL" not in out, out
    assert "# second note" in out, out
    assert "tail" in out, out
