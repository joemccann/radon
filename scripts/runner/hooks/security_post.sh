#!/bin/bash
# POST_RUN hook for loops/security.env and loops/security-deepsec.env.
# Installed root-owned in /usr/local/radon-runner/hooks; run_loop.sh runs it
# after every phase (and, bounded to 10s, from its TERM trap). It decides the
# phase status from the phase's own log slice, publishes the agent's private
# report to the PRIVATE reports repository, posts the machine-readable public
# phase line, and prints `status=` / `pr_url=` / `report_url=` for the page.
# The public comment is that line only. Finding text, PR numbers, paths and
# the refusal class stay off the issue.
#
# Ported from scripts/security_nightly.sh: phase_status, phase_marker_in_slice,
# deliver_status, _deliver_urls_verified, deliver_record_fresh_terminal,
# publish_private_report, _redact_secret_classes, resolve_pr_url,
# _sanitize_issue_text, _format_issue_body, report, prune_deadman_comments.
# Never runs agent-writable code: the helpers are the root-owned copies in
# $RUNNER_DIR/lib, run with an isolated interpreter.
set -uo pipefail

# Restrict command lookup to trusted system directories.
# Prevent PATH hijacking from agent-writable locations.
export PATH="/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin:/usr/local/bin"

: "${LOOP:?}" "${PHASE:?}" "${WORK:?}" "${LOOP_STATE:?}" "${RUNNER_DIR:?}"
# shellcheck disable=SC1091
source "$RUNNER_DIR/phase_status.sh"
PHASE_RC="${PHASE_RC:-0}"
PHASE_LOG="${PHASE_LOG:-/dev/null}"
# Never a bot-writable directory: the agent's CLI dirs are not on this PATH.
export PATH="${RADON_RUNNER_PATH:-/opt/homebrew/bin:/usr/bin:/bin}"
PY="${RUNNER_PYTHON:-/opt/homebrew/bin/python3.13}"
GH="${RADON_RUNNER_GH:-/opt/homebrew/bin/gh}"
GH_REPO="${RADON_WEEKEND_GH_REPO:-joemccann/radon}"
GH_HOST="${RADON_WEEKEND_GH_HOST:-github.com}"
TIMEOUT_BIN="$(command -v gtimeout || command -v timeout || true)"
NET_TIMEOUT_SECS="${RADON_WEEKEND_NET_TIMEOUT_SECS:-120}"
SCRATCH="$LOOP_STATE/scratch"
STAMP="$(date +%Y%m%dT%H%M%S)"
REPORTS_REMOTE="${RADON_SECURITY_REPORTS_REMOTE:-git@github.com:joemccann/radon-security-reports.git}"
REPORTS_WEB="${RADON_SECURITY_REPORTS_WEB:-https://github.com/joemccann/radon-security-reports/blob/main}"
REPORTS_KEY="$HOME/.radon-runner-reports-key"
BG_CEILING_MARKER="Background tasks still running after"
DELIVER_READY_MARKER="NIGHTLY DELIVER READY:"
DELIVER_INCOMPLETE_MARKER="NIGHTLY DELIVER INCOMPLETE:"

case "$LOOP" in
  security)
    PHASE_COMPLETE_MARKER="SECURITY-NIGHTLY PHASE COMPLETE:"
    CHECKPOINT_KEY=head_sha
    DEADMAN_TITLE="Nightly security runner"
    DEADMAN_LABEL="security-nightly" ;;
  security-deepsec)
    PHASE_COMPLETE_MARKER="SECURITY-DEEPSEC PHASE COMPLETE:"
    CHECKPOINT_KEY=last_audited_sha
    DEADMAN_TITLE="Nightly DeepSec runner"
    DEADMAN_LABEL="security-deepsec" ;;
  *) echo "status=FAILED (security_post.sh does not know loop $LOOP)"; exit 0 ;;
esac
PR_BRANCH_PREFIX="$LOOP/"
DEADMAN_CREATE_BODY="Rolling dead-man for the nightly ${LOOP} loop. Sanitized status only. Never a route, file, attack, secret, or account. A missing comment on a scheduled day means the runner did not fire."

net_bounded() { "$TIMEOUT_BIN" "$NET_TIMEOUT_SECS" "$@"; }
refuse_symlink() { [[ ! -L "$1" ]]; }
protocol_value() {
  local value="${1//$'\r'/}"
  printf '%s' "${value%%$'\n'*}"
}

# --- status ------------------------------------------------------------------

phase_status() {
  if [[ "$PHASE_RC" -eq 124 ]]; then
    printf 'TIMEOUT'
  elif [[ "$PHASE_RC" -eq 75 ]]; then
    printf 'INCOMPLETE (exit 75)'
  elif [[ "$PHASE_RC" -ne 0 ]]; then
    printf 'FAILED (exit %s)' "$PHASE_RC"
  elif grep -qF "$BG_CEILING_MARKER" "$PHASE_LOG" 2>/dev/null; then
    printf 'TRUNCATED (background work killed before the phase finished)'
  else
    printf 'OK'
  fi
}

# A deliver stamp without READY/INCOMPLETE is still complete when this phase
# wrote a terminal record (green / incomplete). Fail closed on a missing,
# launched, or stale record.
deliver_record_fresh_terminal() {
  local rec="$LOOP_STATE/.${LOOP}-deliver/record.json"
  [[ -f "$rec" && ! -L "$rec" ]] || return 1
  "$PY" -I -c '
import json, sys
from datetime import datetime, timezone
from pathlib import Path
path, since = Path(sys.argv[1]), int(float(sys.argv[2]))
try:
    rec = json.loads(path.read_text(encoding="utf-8"))
except Exception:
    sys.exit(1)
if rec.get("status") not in ("green", "incomplete"):
    sys.exit(1)
raw = rec.get("updated_at") or ""
if raw.endswith("Z"):
    raw = raw[:-1] + "+00:00"
try:
    ts = datetime.fromisoformat(raw)
except Exception:
    ts = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
if ts.tzinfo is None:
    ts = ts.replace(tzinfo=timezone.utc)
sys.exit(0 if int(ts.timestamp()) >= since else 1)
' "$rec" "$(stat -c %Y "$PHASE_START_MARK" 2>/dev/null || stat -f %m "$PHASE_START_MARK" 2>/dev/null || echo 0)"
}

# REL-188 (R-535): only a dedicated column-0 marker line counts, never a
# recital. Deliver also needs the stamp AFTER a verdict line.
# A line inside a fenced code block, or a stamp still carrying the prompt's
# `<run-id>` placeholder, is a quotation of the rule, not a stamp.
phase_marker_present() {
  local marker="" verdict_seen=0 saw_stamp=0 in_fence=0 line
  while IFS= read -r line || [[ -n "$line" ]]; do
    case "$line" in
      '```'*|'~~~'*) in_fence=$((1 - in_fence)); continue ;;
    esac
    [[ "$in_fence" -eq 0 ]] || continue
    [[ "$line" == *"<run-id>"* ]] && continue
    case "$line" in
      "$DELIVER_READY_MARKER"*|"$DELIVER_INCOMPLETE_MARKER"*) verdict_seen=1 ;;
      "$PHASE_COMPLETE_MARKER"*)
        saw_stamp=1
        if [[ "$PHASE" == deliver && "$verdict_seen" -eq 0 ]]; then marker=""; else marker="$line"; fi ;;
    esac
  done < "$PHASE_LOG"
  [[ -n "$marker" ]] && return 0
  [[ "$PHASE" == deliver && "$saw_stamp" -eq 1 ]] && deliver_record_fresh_terminal && return 0
  return 1
}

# The numeric id of a PR URL that belongs to the CONFIGURED host and
# owner/repo, else nothing. The record's URL is written by the agent and is
# printed to the operator verbatim, so it is pinned here before it is trusted
# or re-queried; the number is what goes to `gh`, so `-R` stays authoritative.
pr_number_in_repo() {
  local url="$1" n
  case "$url" in
    "https://$GH_HOST/$GH_REPO/pull/"*) n="${url#"https://$GH_HOST/$GH_REPO/pull/"}" ;;
    *) return 1 ;;
  esac
  [[ "$n" =~ ^[0-9]+$ ]] || return 1
  printf '%s' "$n"
}

# The ONE chokepoint for every "ready to merge" claim, from the durable record
# or from the transcript. An agent-asserted URL is not a merge cue: each
# claimed PR must be a same-repo OPEN PR on this loop's branch prefix, its
# live head must still be the SHA the record was verified at ($3), and that
# head's check rollup must be wholly successful. A rollup with no entries is
# PENDING, not green, and so is any entry that is not a COMPLETED CheckRun
# with a conclusion: gh spells an unfinished run `conclusion: ""`, and jq's
# `//` only falls through on null, so reading the conclusion directly left an
# EMPTY token that bash word splitting then dropped -- `SUCCESS,` verified as
# wholly green while a check was still running. Every entry yields a
# non-empty token now. An all-green rollup is still PENDING when it is a
# SUBSET of the suite: the PR-body check lands in seconds, long before the
# pytest and Vitest shards register on the head, so every name the clone's
# workflow files promise must be present (the same rule nightly_deliver's
# classify_checks applies in the watch step). Unreadable expectations are not
# a license: nothing verifies. A claim of ZERO PRs is accepted only by
# no_loop_pr_exists: the listing ran, came back short of the page limit, and
# held no same-repo PR on this prefix. A failed query or a full page is not
# absence.
# $1 urls, $2 claimed count, $3 the recorded head SHA ("" when none).
deliver_urls_verified() {
  local tok n fields state branch cross head rollup names conclusion expected floor count=0
  if [[ "${2:-}" == 0 ]]; then
    no_loop_pr_exists
    return
  fi
  # The expectations come from the workflow blobs committed at the head the
  # PR was verified at, never from the clone's working tree or index, both of
  # which the agent phase controls. An unknown commit verifies nothing.
  [[ -n "${3:-}" ]] || return 1
  expected="$(expected_check_names "$3")" || return 1
  [[ -n "$expected" ]] || return 1
  # The head's own files are a floor the agent's branch could lower by
  # deleting a job, so the names main promises are required as well. The
  # tip comes from the forge by the configured URL, and an object the agent
  # fetched cannot stand in for the commit the forge named.
  floor="$(forge_main_check_names)" || return 1
  expected="$(printf '%s\n%s\n' "$expected" "$floor" | sort -u)"
  for tok in $1; do
    case "$tok" in
      http://*|https://*)
        n="$(pr_number_in_repo "$tok")" || return 1
        fields="$(net_bounded "$GH" pr view "$n" -R "$GH_REPO" \
          --json state,headRefName,isCrossRepository,headRefOid,statusCheckRollup \
          -q '[(.state // ""), (.headRefName // ""), (.isCrossRepository | tostring), (.headRefOid // ""), ([.statusCheckRollup[]? | ((.status // "") | ascii_upcase) as $st | ((.conclusion // "") | ascii_upcase) as $cc | ((.state // "") | ascii_upcase) as $se | if $st != "" and $st != "COMPLETED" then "PENDING" elif $cc != "" then $cc elif $se != "" then $se else "PENDING" end] | join(",")), ([.statusCheckRollup[]? | ((.name // .context // "") | gsub("\\s+"; ""))] | join(","))] | join(" ")' \
          2>/dev/null || true)"
        read -r state branch cross head rollup names <<< "$fields"
        [[ "$state" == OPEN && "$cross" == false ]] || return 1
        [[ "$branch" == "$PR_BRANCH_PREFIX"* ]] || return 1
        [[ -n "$head" && "$head" == "$3" ]] || return 1
        [[ -n "$rollup" && -n "$names" ]] || return 1
        for conclusion in ${rollup//,/ }; do
          case "$conclusion" in
            SUCCESS|SKIPPED|NEUTRAL) ;;
            *) return 1 ;;
          esac
        done
        for tok in $expected; do
          [[ ",$names," == *",$tok,"* ]] || return 1
        done
        count=$((count + 1)) ;;
    esac
  done
  [[ "$count" -gt 0 && "$count" == "$2" ]]
}

# The check names the forge's refs/heads/main promises, or non-zero. The
# clone's .git (config, refs, object store), the bot's ~/.gitconfig and its
# remote config are all agent-writable during the phase: git honours
# insteadOf, sshCommand and proxy settings from any of them, and `git show`
# does not hash-verify the objects it reads, so a forged tree stored under
# main's genuine id would answer for it. Main is therefore fetched fresh
# from the configured URL into a scratch repository this hook creates, with
# global and system config switched off, and its blobs are read there.
# Nothing agent-owned is read.
forge_main_check_names() {
  local scratch tip names
  [[ -n "${REPO_URL:-}" ]] || return 1
  scratch="$(mktemp -d "${TMPDIR:-/tmp}/radon-tip.XXXXXX")" || return 1
  if git init -q --bare "$scratch" 2>/dev/null \
    && GIT_DIR="$scratch" GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null GIT_TERMINAL_PROMPT=0 \
       net_bounded git --no-pager -c core.hooksPath=/dev/null -c core.fsmonitor=false \
       fetch -q --depth 1 "$REPO_URL" refs/heads/main 2>/dev/null \
    && tip="$(GIT_DIR="$scratch" GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null \
       git rev-parse --verify --quiet 'FETCH_HEAD^{commit}' 2>/dev/null)" \
    && [[ "$tip" =~ ^[0-9a-f]{40}$ ]] \
    && names="$(GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null expected_check_names "$tip" "$scratch")" \
    && [[ -n "$names" ]]; then
    rm -rf "$scratch"
    printf '%s\n' "$names"
    return 0
  fi
  rm -rf "$scratch"
  return 1
}

# The check names the workflow files committed at $1 promise on every PR
# head, one whitespace-stripped token per line (names carry spaces; the
# rollup side is stripped the same way), read from the repository at $2
# (the clone by default). Non-zero when they cannot be read.
expected_check_names() {
  local out line
  out="$("$TIMEOUT_BIN" 30 "$PY" -I "$RUNNER_DIR/lib/nightly_deliver.py" \
    expected-checks --root "${2:-$WORK}" --rev "$1" 2>/dev/null)" || return 1
  while IFS= read -r line; do
    line="${line//[[:space:]]/}"
    [[ -n "$line" ]] && printf '%s\n' "$line"
  done <<< "$out"
}

# The head SHA the record's green was verified at, or "" (DS-2026-10-21-10).
deliver_record_head_sha() {
  local rec="$LOOP_STATE/.${LOOP}-deliver/record.json" sha
  [[ -f "$rec" && ! -L "$rec" ]] || return 0
  sha="$("$PY" -I -c '
import json, sys
try:
    sha = json.load(open(sys.argv[1], encoding="utf-8")).get("head_sha") or ""
except Exception:
    sha = ""
sys.stdout.write(sha if isinstance(sha, str) else "")
' "$rec" 2>/dev/null || true)"
  [[ "$sha" =~ ^[0-9a-f]{7,40}$ ]] || sha=""
  printf '%s' "$sha"
}

# R-613: the durable record first, then the verdict line of this slice.
# Every green claim, from either source, goes through deliver_urls_verified
# with the recorded head SHA: a claim with nothing recorded to bind it to is
# not re-checkable, so it is INCOMPLETE.
deliver_status() {
  local from_record line rest tok n="" urls="" check="" sha
  from_record="$(RADON_WEEKEND_ROOT="$LOOP_STATE" "$TIMEOUT_BIN" 30 "$PY" -I "$RUNNER_DIR/lib/nightly_deliver.py" \
    deliver-status --loop "$LOOP" 2>/dev/null || true)"
  sha="$(deliver_record_head_sha)"
  case "$from_record" in
    ""|*"no deliver record"*) ;;
    *"deliver record has a branch but no PR"*) ;;
    *"nothing to merge"*)
      if deliver_urls_verified "" 0 ""; then printf '%s' "$from_record"
      else printf 'INCOMPLETE: unverified-zero-pr-claim'; fi
      return 0 ;;
    *"ready to merge:"*)
      if deliver_urls_verified "${from_record#*ready to merge:}" "${from_record%% PR(s)*}" "$sha"; then printf '%s' "$from_record"
      else printf 'INCOMPLETE: unverified-pr-url'; fi
      return 0 ;;
    *) printf '%s' "$from_record"; return 0 ;;
  esac
  line="$(grep -E "^(${DELIVER_READY_MARKER}|${DELIVER_INCOMPLETE_MARKER})" "$PHASE_LOG" 2>/dev/null | tail -n 1 || true)"
  case "$line" in
    "$DELIVER_READY_MARKER"*)
      rest="${line#"$DELIVER_READY_MARKER"}"
      for tok in $rest; do
        case "$tok" in
          prs=*) n="${tok#prs=}" ;;
          http://*|https://*) urls="${urls:+$urls }$tok" ;;
        esac
      done
      if [[ "${n:-0}" == "0" ]]; then
        if deliver_urls_verified "" 0 ""; then printf '0 PR(s), nothing to merge'
        else printf 'INCOMPLETE: unverified-zero-pr-claim'; fi
      elif deliver_urls_verified "$urls" "$n" "$sha"; then printf '%s PR(s) green, ready to merge: %s' "$n" "$urls"
      else printf 'INCOMPLETE: unverified-pr-url'; fi ;;
    "$DELIVER_INCOMPLETE_MARKER"*)
      rest="${line#"$DELIVER_INCOMPLETE_MARKER"}"
      for tok in $rest; do case "$tok" in check=*) check="${tok#check=}" ;; esac; done
      printf 'INCOMPLETE: %s' "${check:-unnamed check}" ;;
    *) printf 'INCOMPLETE (exit 0 without the deliver verdict line)' ;;
  esac
}

resume_detail() {
  if [[ "$PHASE" == deliver ]]; then
    printf '%s' "the next fire resumes the same private run, branch and PR"
    return 0
  fi
  case "${1:-}" in
    INCOMPLETE*)
      printf '%s' "the agent exited 0 without declaring the phase complete — this phase is INCOMPLETE; the audited SHA was NOT advanced and the next fire resumes the same private run" ;;
    TRUNCATED*)
      printf '%s' "the harness killed unfinished background work and the agent still exited 0 — this phase is INCOMPLETE; the audited SHA was NOT advanced" ;;
    TIMEOUT*)
      printf '%s' "the phase hit its wall-clock cap; incomplete, the audited SHA was NOT advanced" ;;
    *)
      printf '%s' "the phase ended with a non-zero status; the audited SHA was NOT advanced" ;;
  esac
}

# Sets STATUS (the page and dead-man text; OK* means the phase succeeded) and
# DETAIL (hook-generated, never agent text).
decide() {
  if [[ -n "${PHASE_STATUS:-}" ]]; then
    STATUS="$PHASE_STATUS"
    DETAIL="the runner was signalled before the phase finished — launchd ExitTimeOut, a bootout, an operator kill or a reboot; partial work may exist on the dated branch"
    return 0
  fi
  if [[ -n "${PHASE_REFUSED:-}" ]]; then
    STATUS="REFUSED"
    DETAIL="$PHASE_REFUSED"
    return 0
  fi
  STATUS="$(phase_status)"
  if [[ "$STATUS" == OK ]] && ! phase_marker_present; then
    STATUS="INCOMPLETE (exit 0 without the phase-completion marker)"
  fi
  if [[ "$PHASE" == deliver ]]; then
    if [[ "$STATUS" == OK ]]; then
      STATUS="$(deliver_status)"
    elif [[ "$STATUS" == TIMEOUT* ]]; then
      STATUS="INCOMPLETE: deliver cap hit before CI went green ($STATUS)"
    fi
  fi
  case "$STATUS" in
    *"ready to merge: "*|"0 PR(s), nothing to merge")
      DETAIL="CI is green on every PR this cycle delivered; merging is the operator's call. Verified findings stay private."
      STATUS="OK: $STATUS" ;;
    "INCOMPLETE: "*)
      DETAIL="CI could not be made green inside the deliver cap — this phase is INCOMPLETE; the branch and PR number are in the private run-record and the next fire resumes them" ;;
    "INCOMPLETE (exit 0 without the deliver verdict line)")
      DETAIL="the agent exited 0 without declaring the deliver verdict — this phase is INCOMPLETE; the next fire resumes the same private run, branch and PR" ;;
    OK)
      DETAIL="0 public findings to disclose. The phase completed. Verified findings stay private." ;;
    *)
      DETAIL="$(resume_detail "$STATUS")" ;;
  esac
}

# --- private report ------------------------------------------------------------

# Credential assignments, case-insensitive (BSD sed has no I flag): the key
# may be quoted (JSON) or a hyphenated header name, the value quoted (spaces
# inside) or led by an auth scheme word. POSIX ERE takes the longest alternative.
_SECRET_KEY_ERE='[A-Za-z0-9_-]*([Tt][Oo][Kk][Ee][Nn]|[Ss][Ee][Cc][Rr][Ee][Tt]|[Pp][Aa][Ss][Ss]|[Aa][Uu][Tt][Hh]|[Cc][Rr][Ee][Dd][Ee][Nn][Tt][Ii][Aa][Ll]|[Aa][Pp][Ii][-_]?[Kk][Ee][Yy]|[-_][Kk][Ee][Yy]|[Cc][Oo][Oo][Kk][Ii][Ee]|[Ss][Ee][Ss][Ss]([Ii][Oo][Nn])?[-_]?[Ii][Dd]|_[Ss][Ee][Ss][Ss][Ii][Oo][Nn]|[CcXx][Ss][Rr][Ff])[A-Za-z0-9_-]*'
_SECRET_SEP_ERE="[\"']?[[:space:]]*[=:][[:space:]]*"
_SECRET_VALUE_ERE="(\"[^\"]*\"|'[^']*'|([Bb]asic|[Bb]earer|[Dd]igest|[Tt]oken)[[:space:]]+[^[:space:]]+|[^[:space:]]+)"
_COOKIE_HEADER_ERE='(^|[^[:alnum:]_])(([Ss][Ee][Tt]-)?[Cc][Oo][Oo][Kk][Ii][Ee][[:blank:]]*:[[:blank:]]*).*'

# PEM / OpenSSH / PGP private-key blocks span lines, so a line-oriented rule
# needs a sed range: the whole block collapses to one marker line and a block
# cut off before its END line is dropped to the end of the report.
_KEY_BEGIN_ERE='-----BEGIN ([A-Z0-9]+ )*PRIVATE KEY( BLOCK)?-----'
_KEY_END_ERE='-----END ([A-Z0-9]+ )*PRIVATE KEY( BLOCK)?-----'

# DS-2026-10-20-06: the CANONICAL scrubber runs first, from the root-owned
# lib copy with an isolated interpreter. It consumes YAML block-scalar bodies
# before anything line-oriented sees them (a line-oriented pass rewrote the
# `key: |` header and published the indented body) and it shares its key
# alphabet with the rest of the repo, so a compound credential name is not
# missed here alone. The sed pass below then adds the key classes the module
# does not carry (`credential`, a bare `-key` / `_key` suffix). It never sees
# an unconsumed block. A failed scrub returns non-zero and the caller's &&
# chain abandons the publish: fail closed, never publish unredacted.
_redact_secret_classes() {
  # Secret literals only. Routes, file:line and findings stay: this text
  # goes to the PRIVATE repository, not the public issue.
  "$PY" -I -c '
import sys
sys.path.insert(0, sys.argv[1])
from credential_redaction import scrub_credential_text
sys.stdout.write(scrub_credential_text(sys.stdin.read()))
' "$RUNNER_DIR/lib" \
  | /usr/bin/sed -E \
    -e "/${_KEY_BEGIN_ERE}/,/${_KEY_END_ERE}/{/${_KEY_BEGIN_ERE}/!d;}" \
    -e "s,^.*${_KEY_BEGIN_ERE}.*$,[REDACTED]," \
    -e "s,${_COOKIE_HEADER_ERE},\\1\\2[REDACTED],g" \
    -e 's,[Bb]earer [^[:space:]]+,Bearer [REDACTED],g' \
    -e 's#(^|[^[:alnum:]_])(sk-(ant-)?[A-Za-z0-9_-]{20,}|sk_(live|test)_[A-Za-z0-9]{6,}|(xai|nvapi|csk)-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{22,}|xox[abpors]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}|eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,})#\1[REDACTED]#g' \
    -e "s,(${_SECRET_KEY_ERE}${_SECRET_SEP_ERE})${_SECRET_VALUE_ERE},\\1[REDACTED],g"
}

# Home directories collapse to ~. A line that pairs a P0/P1 severity or a
# private finding id with an attack, route, payload, or proof is a finding
# detail, not a crash diagnostic.
_redact_diag_lines() {
  HOME_PATH="${HOME:-}" /usr/bin/awk '
    function collapse_home(s, h, out, i) {
      if (h == "" || substr(h, 1, 1) != "/") return s
      out = ""
      while ((i = index(s, h)) > 0) {
        out = out substr(s, 1, i - 1) "~"
        s = substr(s, i + length(h))
      }
      return out s
    }
    BEGIN { home = ENVIRON["HOME_PATH"] }
    {
      line = collapse_home($0, home)
      gsub(/\/Users\/[^\/[:space:]]+/, "~", line)
      gsub(/\/home\/[^\/[:space:]]+/, "~", line)
      sev = line ~ /(^|[^A-Za-z0-9])P[01]([^A-Za-z0-9]|$)/
      fid = line ~ /DS-[0-9][0-9][0-9][0-9]-/
      detail = line ~ /[Aa]ttack|[Ee]xploit|[Pp]ayload|PoC|poc|proof of|CWE-|\/api\//
      if ((sev || fid) && detail) print "[redacted detail]"
      else print line
    }
  '
}

_phase_clock() {
  [[ -n "${1:-}" && -e "$1" && ! -L "$1" ]] || return 0
  date -u -r "$1" +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || true
}

# Last lines of this phase's log, secret-scrubbed, or a fixed omission line.
# A failed scrub publishes no tail. The scrub runs over the WHOLE log and the
# tail is cut from its output, never the other way round: a cut can drop a
# block-scalar header or an assignment's key while keeping the opaque value,
# and without that context no rule recognises the value as a secret.
_sanitize_log_tail() {
  local cleaned clipped
  if [[ ! -f "${PHASE_LOG:-}" || -L "${PHASE_LOG:-}" ]]; then
    printf '%s\n' "(no phase log)"
    return 0
  fi
  if ! cleaned="$(_redact_secret_classes <"$PHASE_LOG" | _redact_diag_lines)"; then
    printf '%s\n' "(log tail omitted: redaction failed)"
    return 0
  fi
  clipped="$(printf '%s\n' "$cleaned" | tail -n 80 | tail -c 4000)"
  # bash 3.2 parses $'\x60\x60\x60' inside ${//} as an unclosed backtick.
  clipped="${clipped//\`\`\`/[fence]}"
  printf '%s\n' "$clipped"
}

# The agent writes latest-report-<phase>.md. A phase with no file newer than
# its start still gets a harness report (exit, clock, short log tail). A
# symlink is left untouched. A stale regular file is replaced, not republished.
write_missing_phase_report() {
  local src="$SCRATCH/latest-report-${PHASE}.md"
  # A regular file newer than the phase start is the agent's report.
  if [[ -f "$src" && ! -L "$src" && -n "${PHASE_START_MARK:-}" && "$src" -nt "$PHASE_START_MARK" ]]; then
    return 0
  fi
  # Never replace or follow a symlink. A stale regular file is not this phase.
  if [[ -L "$src" || -L "$SCRATCH" || ( -e "$SCRATCH" && ! -d "$SCRATCH" ) ]]; then
    return 0
  fi
  if [[ -e "$src" && ! -f "$src" ]]; then
    return 0
  fi
  mkdir -p -m 700 "$SCRATCH" || return 0
  if [[ -L "$src" || ( -e "$src" && ! -f "$src" ) ]]; then
    return 0
  fi
  local started ended mins start_epoch now_epoch tail tmp day
  started="$(_phase_clock "${PHASE_START_MARK:-}")"
  ended="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  start_epoch=""
  if [[ -n "${PHASE_START_MARK:-}" && -e "$PHASE_START_MARK" && ! -L "$PHASE_START_MARK" ]]; then
    start_epoch="$(stat -c %Y "$PHASE_START_MARK" 2>/dev/null || stat -f %m "$PHASE_START_MARK" 2>/dev/null || true)"
  fi
  now_epoch="$(date +%s)"
  if [[ "$start_epoch" =~ ^[0-9]+$ ]]; then
    mins="$(( (now_epoch - start_epoch) / 60 ))"
  else
    mins="unknown"
  fi
  [[ -n "$started" ]] || started="unknown"
  tail="$(_sanitize_log_tail)"
  day="${STAMP:0:4}-${STAMP:4:2}-${STAMP:6:2}"
  tmp="$(mktemp "$SCRATCH/.failure-report.XXXXXX")" || return 0
  {
    printf '# %s %s %s\n\n' "$LOOP" "$PHASE" "$day"
    printf '## Summary\n\n'
    printf '| Field | Value |\n|---|---|\n'
    printf '| Status | NO AGENT REPORT |\n'
    printf '| Phase | `%s` |\n' "$PHASE"
    printf '| Exit | `%s` |\n' "$PHASE_RC"
    printf '| Started | `%s` |\n' "$started"
    printf '| Ended | `%s` |\n' "$ended"
    printf '| Duration | %s min |\n\n' "$mins"
    printf '%s\n\n' "The phase ended without an agent report. This harness record is the exit, the clock, and a short tail of this phase's log."
    printf '## Log tail\n\n'
    printf '```text\n%s\n```\n' "$tail"
  } > "$tmp" || { rm -f -- "$tmp"; return 0; }
  chmod 600 "$tmp" || { rm -f -- "$tmp"; return 0; }
  mv -f -- "$tmp" "$src"
}

# Best-effort: a failure leaves REPORT_URL empty and the page says so. The
# deploy key lives only in this hook's GIT_SSH_COMMAND; every push is a fresh
# clone with a freshly pinned GitHub host key.
publish_private_report() {
  REPORT_URL=""
  write_missing_phase_report
  local src="$SCRATCH/latest-report-${PHASE}.md" day rel dir hosts ssh_cmd
  [[ -f "$src" && -f "$REPORTS_KEY" ]] || return 0
  refuse_symlink "$src" || return 0
  refuse_symlink "$SCRATCH" || return 0
  # Only a report written during THIS phase; a stale one would be re-linked.
  [[ -n "${PHASE_START_MARK:-}" && "$src" -nt "$PHASE_START_MARK" ]] || return 0
  day="${STAMP:0:4}-${STAMP:4:2}-${STAMP:6:2}"
  rel="reports/$LOOP/$day/$PHASE.md"
  dir="$(mktemp -d "${TMPDIR:-/tmp}/radon-reports.XXXXXX")" || return 0
  hosts="$dir/known_hosts"
  # GitHub's published ed25519 host key (docs.github.com "GitHub's SSH key fingerprints").
  printf '%s\n' 'github.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl' > "$hosts"
  ssh_cmd="/usr/bin/ssh -i $REPORTS_KEY -o IdentitiesOnly=yes -o UserKnownHostsFile=$hosts -o StrictHostKeyChecking=yes -o ConnectTimeout=20"
  if GIT_SSH_COMMAND="$ssh_cmd" net_bounded git clone --quiet --depth 1 "$REPORTS_REMOTE" "$dir/repo" >/dev/null 2>&1 \
     && mkdir -p "$(dirname "$dir/repo/$rel")" \
     && _redact_secret_classes < "$src" > "$dir/repo/$rel" \
     && git -C "$dir/repo" add -- "$rel" >/dev/null 2>&1 \
     && git -C "$dir/repo" -c user.name="radon-$LOOP" -c user.email="radon-nightly@users.noreply.github.com" \
          commit --quiet -m "$LOOP $PHASE $STAMP" >/dev/null 2>&1 \
     && GIT_SSH_COMMAND="$ssh_cmd" net_bounded git -C "$dir/repo" push --quiet origin HEAD:main >/dev/null 2>&1; then
    REPORT_URL="$REPORTS_WEB/$rel"
    echo "private report published: $rel" >&2
  fi
  rm -rf -- "$dir"
}

# Newest open same-repo PR on this loop's prefix; a fork can carry the name.
# Absence of a loop PR must be PROVEN before a zero-PR verdict is accepted.
# resolve_pr_url below cannot do it: it swallows query errors with `|| true`,
# so an auth failure or timeout is indistinguishable from "no PR", and it
# reads one repo-wide page and filters by branch prefix client side, so a
# loop PR older than that page is invisible. Either way an OK "nothing to
# merge" could be printed while a loop PR sat unmerged.
#
# Returns 0 ONLY when the listing ran, came back short of the page limit
# (so nothing was truncated away) and held no PR on this loop's prefix.
PR_LIST_PROOF_LIMIT=100
no_loop_pr_exists() {
  local counts rc total matching
  counts="$(net_bounded "$GH" pr list -R "$GH_REPO" --state open \
    --limit "$PR_LIST_PROOF_LIMIT" --json url,headRefName,isCrossRepository \
    -q "[length, ([.[] | select(.isCrossRepository == false) | select(.headRefName | startswith(\"$PR_BRANCH_PREFIX\"))] | length)] | join(\" \")" \
    2>/dev/null)"
  rc=$?
  [[ "$rc" -eq 0 && -n "$counts" ]] || return 1
  read -r total matching <<< "$counts"
  [[ "$total" =~ ^[0-9]+$ && "$matching" =~ ^[0-9]+$ ]] || return 1
  [[ "$matching" -eq 0 ]] || return 1
  [[ "$total" -lt "$PR_LIST_PROOF_LIMIT" ]] || return 1
  return 0
}

resolve_pr_url() {
  local url
  url="$(net_bounded "$GH" pr list -R "$GH_REPO" --state open --limit 20 --json url,headRefName,updatedAt,isCrossRepository \
    -q "[.[] | select(.isCrossRepository == false) | select(.headRefName | startswith(\"$PR_BRANCH_PREFIX\"))] | sort_by(.updatedAt) | reverse | .[0].url" \
    2>/dev/null || true)"
  [[ "$url" == "null" ]] && url=""
  printf '%s' "$url"
}

# --- coverage -------------------------------------------------------------------

# Counts-only "unreviewed" line for the public phase comment (phase_status.sh).
# The base is the loop's private checkpoint (the same key security_pre.sh hands
# nightly_audit_context.py); the tip is origin/main as fetched by the pre hook.
# A scanner that failed, a phase that ended early, or an audit that exited 0
# without advancing the checkpoint all leave a positive count here, so a gap
# that used to show only in the private report is visible on the issue.
# The clone is agent-writable: git runs with hooks and fsmonitor disabled, and
# only an integer, a date and a fixed reason token leave this function.
covgit() { git --no-pager -c core.hooksPath=/dev/null -c core.fsmonitor=false -C "$WORK" "$@"; }

unreviewed_reason() {
  case "$(phase_status_exit "$STATUS")" in
    0) if [[ "$PHASE" == audit ]]; then printf 'checkpoint-not-advanced'; else printf 'awaiting-audit'; fi ;;
    2) printf 'refused' ;;
    70) printf 'ground-truth-failed' ;;
    75) printf 'incomplete' ;;
    124) printf 'timeout' ;;
    *) printf 'failed' ;;
  esac
}

compute_unreviewed() {
  PHASE_UNREVIEWED_COUNT=""
  PHASE_UNREVIEWED_SINCE=""
  PHASE_UNREVIEWED_REASON=""
  local ckpt="$SCRATCH/last-audited.json" base tip count since
  [[ -e "$WORK/.git" ]] || return 0
  tip="$(covgit rev-parse --verify --quiet 'refs/remotes/origin/main^{commit}' 2>/dev/null)"
  [[ "$tip" =~ ^[0-9a-f]{40}$ ]] || return 0
  if [[ ! -f "$ckpt" || -L "$ckpt" ]]; then
    PHASE_UNREVIEWED_COUNT=unknown PHASE_UNREVIEWED_REASON=no-checkpoint
    return 0
  fi
  base="$("$PY" -I -c '
import json, re, sys
try:
    v = json.load(open(sys.argv[1], encoding="utf-8")).get(sys.argv[2])
except Exception:
    v = None
print(v if isinstance(v, str) and re.fullmatch(r"[0-9a-f]{7,40}", v) else "")
' "$ckpt" "$CHECKPOINT_KEY" 2>/dev/null)"
  if [[ -z "$base" ]]; then
    PHASE_UNREVIEWED_COUNT=unknown PHASE_UNREVIEWED_REASON=checkpoint-unreadable
    return 0
  fi
  if ! covgit merge-base --is-ancestor "$base" "$tip" >/dev/null 2>&1; then
    PHASE_UNREVIEWED_COUNT=unknown PHASE_UNREVIEWED_REASON=checkpoint-not-ancestor
    return 0
  fi
  count="$(covgit rev-list --count "$base..$tip" 2>/dev/null)"
  since="$(covgit log -1 --format=%cs "$base" 2>/dev/null)"
  [[ "$count" =~ ^[0-9]+$ && "$count" -gt 0 ]] || return 0
  PHASE_UNREVIEWED_COUNT="$count"
  PHASE_UNREVIEWED_SINCE="$since"
  PHASE_UNREVIEWED_REASON="$(unreviewed_reason)"
}

# The public audited-through claims the pinned head was audited. For these
# loops that is true only when the private checkpoint now names that head: an
# exit-0 audit that recorded OPERATOR_REQUIRED, or one whose scanner stopped
# early, leaves the checkpoint behind and must not post the sha.
drop_unproven_audited_sha() {
  [[ "$PHASE" == audit && -n "${PHASE_AUDITED_SHA:-}" ]] || return 0
  local ckpt="$SCRATCH/last-audited.json" base="" pinned
  if [[ -f "$ckpt" && ! -L "$ckpt" ]]; then
    base="$("$PY" -I -c '
import json, re, sys
try:
    v = json.load(open(sys.argv[1], encoding="utf-8")).get(sys.argv[2])
except Exception:
    v = None
print(v if isinstance(v, str) and re.fullmatch(r"[0-9a-f]{7,40}", v) else "")
' "$ckpt" "$CHECKPOINT_KEY" 2>/dev/null)"
  fi
  pinned="$(printf '%s' "$PHASE_AUDITED_SHA" | tr -cd '0-9a-f')"
  if [[ -z "$base" || ${#base} -gt ${#pinned} || "${pinned:0:${#base}}" != "$base" ]]; then
    PHASE_AUDITED_SHA=""
  fi
}

# --- dead-man -------------------------------------------------------------------

_sanitize_issue_text() {
  local text="$1"
  [[ -n "$text" ]] || { printf '%s' "$text"; return 0; }
  # Keep the usage URL only when sentence punctuation alone follows it; any
  # other suffix redacts the whole token before the keep substitution runs.
  local usage_tail="]).,;:!'\">"
  text="$(printf '%s' "$text" | /usr/bin/sed -E \
    -e "s#[^[:space:]]*claude\\.ai/settings/usage[${usage_tail}]*[^${usage_tail}[:space:]][^[:space:]]*#[REDACTED]#g" \
    || true)"
  text="${text//https:\/\/claude.ai\/settings\/usage/$'\x01USAGE\x01'}"
  text="${text//http:\/\/claude.ai\/settings\/usage/$'\x01USAGE\x01'}"
  text="${text//claude.ai\/settings\/usage/$'\x01USAGE\x01'}"
  text="$(printf '%s' "$text" | /usr/bin/sed -E \
    -e "s,${_COOKIE_HEADER_ERE},\\1\\2[REDACTED],g" \
    -e 's,[A-Za-z][A-Za-z0-9+.-]*://[^[:space:]]+,[REDACTED],g' \
    -e 's,(^|[^[:alnum:].])/(api|admin)/[^[:space:]]+,\1[REDACTED],g' \
    -e 's,[A-Za-z0-9./_-]+\.(py|ts|tsx|js|mjs|cjs|sh|go|rb|java|json|yml|yaml|toml|md):[0-9]+,[REDACTED],g' \
    -e 's,[Bb]earer [^[:space:]]+,Bearer [REDACTED],g' \
    -e 's#(^|[^[:alnum:]_])(sk-(ant-)?[A-Za-z0-9_-]{20,}|sk_(live|test)_[A-Za-z0-9]{6,}|(xai|nvapi|csk)-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{22,}|xox[abpors]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}|eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,})#\1[REDACTED]#g' \
    -e "s,${_SECRET_KEY_ERE}${_SECRET_SEP_ERE}${_SECRET_VALUE_ERE},[REDACTED],g" \
    -e 's,[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z][A-Za-z]+,[REDACTED],g' \
    -e 's,(^|[^A-Za-z0-9])(radon)?(trader|operator)[0-9]+,\1[REDACTED],g' \
    -e 's,[Cc]heck the runner,,g' \
    -e 's,[Oo]n the runner,,g' \
    || true)"
  text="${text//$'\x01USAGE\x01'/claude.ai/settings/usage}"
  printf '%s' "$text"
}

_format_issue_body() {
  local phase="$1" status="$2"
  # $3, the old detail argument, is not published. The public comment is the
  # harness line: loop, phase, exit, sha and timestamp.
  phase_status_body "$LOOP" "$phase" "$status"
}

# R-612: post FIRST; prune only once the post is confirmed, keeping it.
report() {
  local body issue posted keep
  PHASE_MARKER_POSTED=""
  body="$(_format_issue_body "$PHASE" "$STATUS" "$DETAIL")"
  issue="$(net_bounded "$GH" issue list -R "$GH_REPO" --label "$DEADMAN_LABEL" --state open \
    --json number -q '.[0].number' 2>/dev/null || true)"
  if [[ -z "$issue" ]]; then
    echo "gh issue call failed or found no dead-man issue (auth expired?)" >&2
    net_bounded "$GH" issue create -R "$GH_REPO" --title "$DEADMAN_TITLE" --label "$DEADMAN_LABEL" \
      --body "$DEADMAN_CREATE_BODY" >/dev/null 2>&1 || true
    issue="$(net_bounded "$GH" issue list -R "$GH_REPO" --label "$DEADMAN_LABEL" --state open \
      --json number -q '.[0].number' 2>/dev/null || true)"
  fi
  [[ -n "$issue" ]] || return 0
  posted="$(net_bounded "$GH" issue comment "$issue" -R "$GH_REPO" --body "$body" 2>/dev/null || true)"
  if [[ -z "$posted" ]]; then
    echo "gh issue call failed: the phase comment did not post" >&2
    return 0
  fi
  PHASE_MARKER_POSTED=1
  # R-657: no parseable comment id, no prune.
  keep="${posted##*issuecomment-}"
  [[ "$keep" =~ ^[0-9]+$ ]] || return 0
  [[ "${RADON_WEEKEND_SKIP_ISSUE_PRUNE:-0}" == 1 ]] && return 0
  "$TIMEOUT_BIN" 30 "$PY" -I "$RUNNER_DIR/lib/nightly_issue_prune.py" --gh-bin "$GH" --issue "$issue" \
    --branch-prefix "$PR_BRANCH_PREFIX" --keep "$keep" >/dev/null 2>&1 || true
}

# Run dirs older than 30 days go (the old weekend_prune.py job).
prune_scratch() {
  [[ -d "$SCRATCH" && ! -L "$SCRATCH" ]] || return 0
  find "$SCRATCH" -mindepth 1 -maxdepth 1 -type d -mtime +30 -exec rm -rf {} + 2>/dev/null || true
}

main() {
  local pr status_line pr_line report_line
  decide
  status_line="$(protocol_value "$STATUS")"
  # Printed first so the runner has a verdict even if a network step below
  # hangs past the hook's cap; the final status line supersedes it.
  echo "status=$status_line"
  if [[ -z "${PHASE_STATUS:-}" ]]; then publish_private_report; else REPORT_URL=""; fi
  pr="$(resolve_pr_url)"
  # A published PR is a change even when this phase left HEAD where it found it.
  [[ -z "$pr" ]] || PHASE_CHANGED=1
  compute_unreviewed
  drop_unproven_audited_sha
  report
  [[ -z "${PHASE_MARKER_POSTED:-}" ]] || echo "marker_posted=1"
  prune_scratch
  pr_line="$(protocol_value "$pr")"
  report_line="$(protocol_value "$REPORT_URL")"
  if [[ -n "$REPORT_URL" ]]; then
    echo "status=$status_line"
  else
    echo "status=${status_line} (no private report this phase)"
  fi
  echo "pr_url=$pr_line"
  echo "report_url=$report_line"
}

main
exit 0
