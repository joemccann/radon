# Machine-readable nightly phase status. Sourced by run_loop.sh and the
# security post-run hook. The agent never writes this. A killed phase still
# posts because the caller runs it from finish_phase and from the SIGTERM trap.
#
# Public comment, and nothing else on the security issues:
#   <!-- radon-phase loop=<loop> phase=<phase> exit=<n> audited-through=<sha> ts=<utc> state=<state> reason=<token> -->
#   radon-phase loop=<loop> phase=<phase> exit=<n> audited-through=<sha> ts=<utc> state=<state> reason=<token>
#   audited-through: <sha>
# The sha line is only for phase=audit with exit 0.
# state is ran-changed, ran-no-change, skipped or failed. reason is a token,
# only when one is set (a skip always has one). Older lines have no state.
# Optional counts-only coverage line, set by the security post-run hook:
#   unreviewed: <n> commits since <YYYY-MM-DD>, reason <token>
#   unreviewed: unknown, reason <token>
# From PHASE_UNREVIEWED_COUNT (integer or "unknown"), PHASE_UNREVIEWED_SINCE
# and PHASE_UNREVIEWED_REASON. Omitted for 0 or anything that is not a token.
# Codes: 0 OK, 1 FAILED, 2 REFUSED, 70 GROUND TRUTH FAILED, 75 INCOMPLETE, 124 TIMEOUT.
# A signalled phase (143) posts 1.

phase_status_exit() {
  local status="${1:-}" rc="${PHASE_RC:-0}"
  if [[ -n "${PHASE_KILLED:-}" || "$rc" == 143 ]]; then printf '1'; return 0; fi
  if [[ -n "${PHASE_REFUSED:-}" || "$rc" == 2 ]]; then printf '2'; return 0; fi
  if [[ "$rc" == 124 ]]; then printf '124'; return 0; fi
  if [[ "$rc" == 70 ]]; then printf '70'; return 0; fi
  status="${status#"${status%%[![:space:]]*}"}"
  if [[ "${PHASE_HOOK_REQUIRED:-}" == 1 && -z "$status" && -z "${PHASE_REFUSED:-}" ]]; then
    printf '1'
    return 0
  fi
  phase_status_keyword_exit "$(phase_status_keyword "$status")" && return 0
  if [[ "$rc" == 0 ]]; then printf '0'
  elif [[ "$rc" == 75 ]]; then printf '75'
  else printf '1'
  fi
}

# The verdict keyword that opens a status: everything before the first space,
# colon or parenthesis. "GROUND TRUTH" is the one two-word keyword. Words
# later in the status never change the verdict.
phase_status_keyword() {
  local status="$1"
  if [[ "$status" == "GROUND TRUTH"* ]]; then printf 'GROUND TRUTH'; return 0; fi
  printf '%s' "${status%%[ :(]*}"
}

# Explicit keyword -> public exit table. Returns 1 for an unknown keyword so
# the caller falls back to the process exit.
phase_status_keyword_exit() {
  case "$1" in
    OK) printf '0' ;;
    FAILED|KILLED|CRASHED) printf '1' ;;
    REFUSED) printf '2' ;;
    "GROUND TRUTH") printf '70' ;;
    INCOMPLETE|TRUNCATED) printf '75' ;;
    TIMEOUT) printf '124' ;;
    *) return 1 ;;
  esac
}

# state for a public exit. PHASE_STATE wins when it is one of the four tokens.
# Exit 2 is skipped (a gate refused). Exit 0 is ran-changed only when
# PHASE_CHANGED is set. Every other exit is failed.
phase_status_state() {
  local exit_code="$1"  # pragma: allowlist secret
  case "${PHASE_STATE:-}" in
    ran-changed|ran-no-change|skipped|failed) printf '%s' "$PHASE_STATE"; return 0 ;;
  esac
  if [[ -n "${PHASE_SKIPPED:-}" || "$exit_code" == 2 ]]; then printf 'skipped'; return 0; fi
  if [[ "$exit_code" == 0 ]]; then
    if [[ -n "${PHASE_CHANGED:-}" ]]; then printf 'ran-changed'; else printf 'ran-no-change'; fi
    return 0
  fi
  printf 'failed'
}

# phase_status_body LOOP PHASE STATUS [TIMESTAMP]
# Prints the public comment. Returns 1 when loop or phase is not a token.
phase_status_body() {
  local loop phase status ts exit_code sha fields state reason  # pragma: allowlist secret
  loop="$(printf '%s' "${1:-}" | tr -cd 'a-z0-9-')"
  phase="$(printf '%s' "${2:-}" | tr -cd 'a-z0-9-')"
  status="${3:-}"
  ts="${4:-}"
  [[ "$loop" =~ ^[a-z0-9][a-z0-9-]*$ && "$phase" =~ ^[a-z0-9][a-z0-9-]*$ ]] || return 1
  if [[ -z "$ts" ]]; then ts="$(date -u +%Y-%m-%dT%H:%M:%SZ)"; fi
  [[ "$ts" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$ ]] || return 1
  exit_code="$(phase_status_exit "$status")"
  sha=""
  if [[ "$exit_code" == 0 && "$phase" == audit ]]; then
    case "${PHASE_AUDITED_SHA:-}" in
      [0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]*)
        sha="$(printf '%s' "$PHASE_AUDITED_SHA" | tr -cd '0-9a-f')"
        [[ "$sha" =~ ^[0-9a-f]{7,40}$ ]] || sha=""
        ;;
    esac
  fi
  fields="loop=${loop} phase=${phase} exit=${exit_code}"
  if [[ -n "$sha" ]]; then fields="${fields} audited-through=${sha}"; fi
  fields="${fields} ts=${ts}"
  state="$(phase_status_state "$exit_code")"
  fields="${fields} state=${state}"
  reason="${PHASE_REASON:-}"
  if [[ "$state" == skipped && -z "$reason" && "$exit_code" == 2 ]]; then
    reason="gate-refused"
  fi
  if [[ "$reason" =~ ^[a-z0-9][a-z0-9-]{0,39}$ ]]; then
    fields="${fields} reason=${reason}"
  fi
  printf '<!-- radon-phase %s -->\nradon-phase %s\n' "$fields" "$fields"
  if [[ -n "$sha" ]]; then printf 'audited-through: %s\n' "$sha"; fi
  phase_status_unreviewed_line
}

# Counts, a date and a reason token only. Never a sha, path or finding.
phase_status_unreviewed_line() {
  local count="${PHASE_UNREVIEWED_COUNT:-}" since="${PHASE_UNREVIEWED_SINCE:-}"
  local reason="${PHASE_UNREVIEWED_REASON:-}"
  [[ "$reason" =~ ^[a-z0-9][a-z0-9-]{0,39}$ ]] || return 0
  if [[ "$count" == unknown ]]; then
    printf 'unreviewed: unknown, reason %s\n' "$reason"
    return 0
  fi
  [[ "$count" =~ ^[0-9]{1,6}$ && "$since" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] || return 0
  count=$((10#$count))
  [[ "$count" -gt 0 ]] || return 0
  printf 'unreviewed: %s commits since %s, reason %s\n' "$count" "$since" "$reason"
}

# One phase name per line. PHASES="name:secs ..." when the loop runs a session
# per phase. A loop with no PHASES runs audit, remediate and deliver in one  # pragma: allowlist secret
# process and still owes a marker for each.
phase_roster() {
  local spec  # pragma: allowlist secret
  if [[ -n "${PHASES:-}" ]]; then
    for spec in $PHASES; do
      printf '%s\n' "${spec%%:*}"
    done
    return 0
  fi
  printf '%s\n' audit remediate deliver  # pragma: allowlist secret
}

roster_first() {
  local spec  # pragma: allowlist secret
  if [[ -n "${PHASES:-}" ]]; then
    for spec in $PHASES; do
      printf '%s' "${spec%%:*}"
      return 0
    done
  fi
  printf '%s' audit
}

# session_phase_plan PUBLIC_EXIT CHANGED PUBLISHED
# CHANGED and PUBLISHED are 0 or 1. One TSV row per single-session phase:
# phase, public exit, state, reason. The reason column may be empty.
# A gate refusal (exit 2) skips the run. A clean exit with no tree change and
# no PR ran the audit and the fix-up and did not publish. A clean exit that
# changed the tree without a PR failed delivery. A non-zero exit fails the  # pragma: allowlist secret
# audit; a later phase is failed only when this process already changed the
# tree or published, and skipped otherwise.
session_phase_plan() {
  local rc="${1:-1}" changed="${2:-0}" published="${3:-0}"  # pragma: allowlist secret
  if [[ "$rc" == 2 ]]; then
    printf 'audit\t2\tskipped\tgate-refused\n'
    printf 'remediate\t0\tskipped\tnot-started\n'
    printf 'deliver\t0\tskipped\tnot-started\n'  # pragma: allowlist secret
    return 0
  fi
  if [[ "$rc" == 0 ]]; then
    printf 'audit\t0\tran-no-change\t\n'
    if [[ "$changed" == 1 ]]; then
      printf 'remediate\t0\tran-changed\t\n'
    else
      printf 'remediate\t0\tran-no-change\t\n'
    fi
    if [[ "$published" == 1 ]]; then
      printf 'deliver\t0\tran-changed\t\n'  # pragma: allowlist secret
    elif [[ "$changed" == 1 ]]; then
      printf 'deliver\t1\tfailed\tno-pr\n'  # pragma: allowlist secret
    else
      printf 'deliver\t0\tskipped\tnothing-to-publish\n'  # pragma: allowlist secret
    fi
    return 0
  fi
  printf 'audit\t%s\tfailed\t\n' "$rc"
  if [[ "$changed" == 1 || "$published" == 1 ]]; then
    printf 'remediate\t%s\tfailed\tsession-incomplete\n' "$rc"
  else
    printf 'remediate\t0\tskipped\tnot-started\n'
  fi
  if [[ "$published" == 1 ]]; then
    printf 'deliver\t%s\tfailed\tsession-incomplete\n' "$rc"  # pragma: allowlist secret
  else
    printf 'deliver\t0\tskipped\tnot-started\n'  # pragma: allowlist secret
  fi
}
