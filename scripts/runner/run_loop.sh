#!/bin/bash
# One nightly loop, as if the operator opened an agent CLI in a fresh clone of
# main and pasted the loop's prompt: clone, run one agent session, notify.
#
#   run_loop.sh <loop>          loops/<loop>.env next to this script configures it
#
# Safety is the boundary this runs inside (a dedicated unprivileged user, no
# production credentials, a GitHub token that cannot merge to main), not this
# script. See docs/runner.md.
set -uo pipefail

SELF="${BASH_SOURCE[0]}"
RUNNER_DIR="$(cd "$(dirname "$SELF")" && pwd)"
# shellcheck disable=SC1091
source "$RUNNER_DIR/phase_status.sh"
STATE_DIR="${RADON_RUNNER_STATE:-$HOME/radon-runner}"
SECRETS_FILE="${RADON_RUNNER_ENV:-$HOME/.radon-runner.env}"
# Resolvers and hooks run under an isolated interpreter (no cwd, no user site).
RUNNER_PYTHON="${RADON_RUNNER_PYTHON:-/opt/homebrew/bin/python3.13}"
TIMED_OUT=124
EMPTY_OUTPUT=65
HOOK_SECS="${RADON_RUNNER_HOOK_SECS:-900}"
AGENT_PID=""
HOOK_PID=""
PHASE=""
POSTED_PHASES=""
MARKERS_ARMED=""
MARKERS_CLOSED=""
PHASE_ENTERED=""
PHASE_TREE=""
PHASE_STATE=""
PHASE_REASON=""
PHASE_CHANGED=""
# The runner, its hooks and helpers resolve binaries only from root- or
# admin-owned directories; the bot's own CLI dirs go on the agent's PATH alone.
RUNNER_PATH="${RADON_RUNNER_PATH:-/opt/homebrew/bin:/usr/bin:/bin}"
CURL_BIN="${RADON_RUNNER_CURL:-/usr/bin/curl}"
MODEL_CLIENTS_ROOT="${RADON_MODEL_CLIENTS_ROOT:-/Library/Radon/model-clients/current}"
MODEL_CLIENT_HELPER="$MODEL_CLIENTS_ROOT/lib/model_gateway/cli.py"
AGENT_PATH_PREFIX="$RUNNER_DIR/model-bin:$MODEL_CLIENTS_ROOT/bin:$HOME/.bun/bin"
export RADON_MODEL_GATEWAY_SOCKET="${RADON_MODEL_GATEWAY_SOCKET:-/Library/Radon/model-gateway-local/run/gateway.sock}"
# Every git the runner, its hooks and the agent run reads the root-owned
# config install.sh writes, never the bot-writable ~/.gitconfig.
export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL="${RADON_RUNNER_GITCONFIG:-$RUNNER_DIR/gitconfig}"
# Best-effort copy of the run log. A missing daemon never blocks the run.
LOGD_SOCKET="${RADON_RUNNER_LOGD_SOCKET:-/Library/Radon/runner-logs/ingest.sock}"
LOGD_PID=""

on_exit() {
  close_open_phases
  stop_log_follow
  release_lock
}

stop_log_follow() {
  [[ -z "${LOGD_PID:-}" ]] && return 0
  local pid="$LOGD_PID" i=0 rc=0 state=""
  LOGD_PID=""
  kill -USR1 "$pid" 2>/dev/null || true
  while (( i < 40 )); do
    state="$(ps -o stat= -p "$pid" 2>/dev/null | tr -d '[:space:]')"
    # A finished follower is a zombie until wait. kill -0 is true for both.
    if [[ -z "$state" || "$state" == Z* ]]; then
      wait "$pid" 2>/dev/null || rc=$?
      break
    fi
    sleep 0.05
    i=$((i + 1))
  done
  if [[ -n "$state" && "$state" != Z* ]]; then
    kill -TERM "$pid" 2>/dev/null || true
    wait "$pid" 2>/dev/null || rc=$?
  fi
  if [[ "$rc" == 1 ]] && ! grep -q 'runner-logd: streaming unavailable' "$LOG" 2>/dev/null; then
    printf '[%s] %s\n' "$(date -u +%FT%TZ)" "runner-logd: streaming unavailable" >> "$LOG"
  fi
}

# Tails the run log and sends each line to the log daemon. Agent output is
# redirected into the same file, so it is streamed as it is written. The
# follower exits on its own when the socket is missing and records that.
start_log_follow() {
  trap 'on_exit' EXIT
  [[ -f "$RUNNER_DIR/runner_logd.py" ]] || {
    printf '[%s] %s\n' "$(date -u +%FT%TZ)" "runner-logd: streaming unavailable" >> "$LOG"
    return 0
  }
  "$RUNNER_PYTHON" -I "$RUNNER_DIR/runner_logd.py" follow \
    --file "$LOG" --socket "$LOGD_SOCKET" --loop "$LOOP" &
  LOGD_PID=$!
}

log() { printf '[%s] %s\n' "$(date -u +%FT%TZ)" "$*" >> "$LOG"; }

load_config() {
  REPO_URL="https://github.com/joemccann/radon.git"
  AGENTS="claude"
  TIMEOUT_SECS=10800
  KILL_AFTER_SECS=60
  BRANCH_PREFIX="$LOOP"
  PROMPT=".claude/runner-prompts/$LOOP.md"
  LOG_DAYS=14
  # Optional knobs (docs/runner.md "Loop config"); empty means off.
  AGENT_ENV=""
  AGENT_UNSET=""
  ALLOWED_AGENTS=""
  AGENTS_RESOLVER=""
  KEEP_PATHS=""
  PHASES=""
  GH_GUARD=0
  REQUIRE_RESULT=0
  PRE_RUN=""
  POST_RUN=""
  DEADMAN_LABEL=""
  DEADMAN_TITLE=""
  SUBSCRIPTION_LOCK=""
  SCHEDULE_WEEKDAYS=""
  GH_REPO="${RADON_WEEKEND_GH_REPO:-joemccann/radon}"
  PHASE_RC=0
  PHASE_REFUSED=""
  PHASE_AUDITED_SHA=""
  PHASE_HOOK_REQUIRED=""
  PHASE_KILLED=""
  MARKER_POSTED=""
  local config="$RUNNER_DIR/loops/$LOOP.env"
  [[ -f "$config" ]] || { echo "no config $config" >&2; exit 64; }
  # shellcheck disable=SC1090
  source "$config"
  DATE="$(date +%F)"
  BRANCH="$BRANCH_PREFIX/$DATE"
  WORK="$STATE_DIR/work/$LOOP"
  RUN_DIR="$STATE_DIR/logs/$LOOP"
  LOG="$RUN_DIR/$DATE.log"
  PROMPT_FILE="$RUN_DIR/$DATE.prompt.md"
  # Survives every re-clone; the runner never deletes it.
  LOOP_STATE="$STATE_DIR/state/$LOOP"
  TIMEOUT_BIN="$(PATH="$RUNNER_PATH" command -v gtimeout || PATH="$RUNNER_PATH" command -v timeout || true)"
  mkdir -p "$RUN_DIR" "$LOOP_STATE"
  chmod 700 "$STATE_DIR/state" "$LOOP_STATE"
  : >> "$LOG"
  [[ -n "$TIMEOUT_BIN" ]] || { log "no timeout or gtimeout in $RUNNER_PATH"; exit 69; }
  export RADON_RUNNER_LOOP_STATE="$LOOP_STATE" RADON_RUNNER_PIDFILE="$LOOP_STATE/pids"
  apply_agent_env
}

# Applied here so the resolver, the hooks and the agent all see the same
# environment. A value is never logged, only the name.
apply_agent_env() {
  local name pair
  for name in $AGENT_UNSET; do
    if [[ -n "${!name:-}" ]]; then log "IGNORING: $name"; fi
    unset "$name"
  done
  for pair in $AGENT_ENV; do
    export "${pair?}"
  done
}

# Literal dotenv assign. No source, no eval, no command substitution on the
# file. Last occurrence wins; an empty value counts as missing.
_dotenv_set() {
  case "$1" in
    PUSHOVER_USER) _DOTENV_PUSHOVER_USER="$2" ;;
    PUSHOVER_TOKEN) _DOTENV_PUSHOVER_TOKEN="$2" ;;
    GH_TOKEN) _DOTENV_GH_TOKEN="$2" ;;
  esac
}

_dotenv_parse_value() {
  local val="$1" first rest
  val="${val#"${val%%[![:space:]]*}"}"
  first="${val:0:1}"
  if [[ "$first" == '"' || "$first" == "'" ]]; then
    rest="${val:1}"
    case "$rest" in
      *"$first"*)
        _DOTENV_VAL="${rest%%"$first"*}"
        return 0
        ;;
    esac
  fi
  local s="$val" i=0 n=${#val} c j
  while [[ $i -lt $n ]]; do
    c="${s:$i:1}"
    if [[ "$c" == [[:space:]] ]]; then
      j=$((i + 1))
      while [[ $j -lt $n && "${s:$j:1}" == [[:space:]] ]]; do
        j=$((j + 1))
      done
      if [[ $j -lt $n && "${s:$j:1}" == "#" ]]; then
        s="${s:0:$i}"
        break
      fi
    fi
    i=$((i + 1))
  done
  _DOTENV_VAL="${s%"${s##*[![:space:]]}"}"
}

_dotenv_read_file() {
  local file="$1" allow="$2" line trimmed key
  _DOTENV_PUSHOVER_USER=""
  _DOTENV_PUSHOVER_TOKEN=""
  _DOTENV_GH_TOKEN=""
  _DOTENV_VAL=""
  [[ -f "$file" && -r "$file" ]] || return 0
  while IFS= read -r line || [[ -n "${line:-}" ]]; do
    line="${line%$'\r'}"
    trimmed="${line#"${line%%[![:space:]]*}"}"
    [[ -z "$trimmed" || "${trimmed:0:1}" == "#" ]] && continue
    case "$trimmed" in
      export[\ $'\t']*)
        trimmed="${trimmed#export}"
        trimmed="${trimmed#"${trimmed%%[![:space:]]*}"}"
        ;;
    esac
    [[ "$trimmed" == *=* ]] || continue
    key="${trimmed%%=*}"
    key="${key%"${key##*[![:space:]]}"}"
    case " $allow " in
      *" $key "*) ;;
      *) continue ;;
    esac
    _dotenv_parse_value "${trimmed#*=}"
    _dotenv_set "$key" "${_DOTENV_VAL}"
  done < "$file"
}

_radon_dotenv_path() {
  local path="" line
  if [[ -n "${RADON_RUNNER_DOTENV:-}" ]]; then
    path="$RADON_RUNNER_DOTENV"
  elif [[ -f "$RUNNER_DIR/dotenv-path" && -r "$RUNNER_DIR/dotenv-path" ]]; then
    IFS= read -r line < "$RUNNER_DIR/dotenv-path" || true
    line="${line%$'\r'}"
    path="$line"
  fi
  case "$path" in
    /*) printf '%s' "$path" ;;
  esac
}

# GitHub/tool credentials stay with the local runner. Model grants belong only
# to the standalone service, reached through the supervised local Unix socket.
load_secrets() {
  local dotenv_path from="" checked
  dotenv_path="$(_radon_dotenv_path)"
  _dotenv_read_file "$SECRETS_FILE" "GH_TOKEN"
  if [[ -n "${_DOTENV_GH_TOKEN}" ]]; then
    export GH_TOKEN="$_DOTENV_GH_TOKEN"
  fi
  unset CLAUDE_CODE_OAUTH_TOKEN

  if [[ -n "${PUSHOVER_USER:-}" && -n "${PUSHOVER_TOKEN:-}" ]]; then
    from="env"
  else
    if [[ -n "${PUSHOVER_USER:-}" || -n "${PUSHOVER_TOKEN:-}" ]]; then
      log "pushover: incomplete env"
      unset PUSHOVER_USER PUSHOVER_TOKEN
    fi
    if [[ -n "$dotenv_path" ]]; then
      _dotenv_read_file "$dotenv_path" "PUSHOVER_USER PUSHOVER_TOKEN"
      if [[ -n "${_DOTENV_PUSHOVER_USER}" && -n "${_DOTENV_PUSHOVER_TOKEN}" ]]; then
        export PUSHOVER_USER="$_DOTENV_PUSHOVER_USER"
        export PUSHOVER_TOKEN="$_DOTENV_PUSHOVER_TOKEN"
        from="dotenv $dotenv_path"
      elif [[ -n "${_DOTENV_PUSHOVER_USER}" || -n "${_DOTENV_PUSHOVER_TOKEN}" ]]; then
        log "pushover: incomplete dotenv $dotenv_path"
      fi
    fi
    if [[ -z "$from" ]]; then
      _dotenv_read_file "$SECRETS_FILE" "PUSHOVER_USER PUSHOVER_TOKEN"
      if [[ -n "${_DOTENV_PUSHOVER_USER}" && -n "${_DOTENV_PUSHOVER_TOKEN}" ]]; then
        export PUSHOVER_USER="$_DOTENV_PUSHOVER_USER"
        export PUSHOVER_TOKEN="$_DOTENV_PUSHOVER_TOKEN"
        from="$SECRETS_FILE"
      elif [[ -n "${_DOTENV_PUSHOVER_USER}" || -n "${_DOTENV_PUSHOVER_TOKEN}" ]]; then
        log "pushover: incomplete $SECRETS_FILE"
      fi
    fi
  fi

  if [[ -n "$from" ]]; then
    log "pushover: PUSHOVER_USER present, PUSHOVER_TOKEN present (source: $from)"
  else
    checked="env"
    [[ -n "$dotenv_path" ]] && checked="$checked, $dotenv_path"
    checked="$checked, $SECRETS_FILE"
    log "pushover: credentials missing (checked: $checked); notifications skipped"
  fi
}

proc_start() { ps -o lstart= -p "$1" 2>/dev/null | tr -s ' ' | sed 's/^ //;s/ $//'; }

# REL-291 / R-710: missing metadata or an unreadable process fingerprint is
# uncertain ownership, never permission to delete the active agent's clone.
lock_state() {
  local dir="$1" holder started observed
  holder="$(cat "$dir/pid" 2>/dev/null)"
  started="$(cat "$dir/start" 2>/dev/null)"
  case "$holder" in ''|*[!0-9]*|0|1) return 2 ;; esac
  kill -0 "$holder" 2>/dev/null || return 1
  [[ -n "$started" ]] || return 2
  observed="$(proc_start "$holder")"
  [[ -n "$observed" ]] || return 2
  [[ "$observed" == "$started" ]] && return 0
  return 1
}

release_one() {
  # An EXIT from a displaced process must never remove a successor's lock.
  [[ "$(cat "$1/pid" 2>/dev/null)" == "$$" ]] || return 0
  rm -rf "$1"
}

release_lock() {
  [[ -z "${SUB_LOCK:-}" ]] || release_one "$SUB_LOCK"
  [[ -z "${LOCK:-}" ]] || release_one "$LOCK"
}

# 0 acquired, 10 a live owner holds it, 75 uncertain or the reclaim lost the race.
claim_mkdir_lock() {
  local dir="$1" busy_log="$2" busy_note="$3" state
  if ! mkdir "$dir" 2>/dev/null; then
    lock_state "$dir"; state=$?
    if [[ "$state" == 0 ]]; then
      log "$busy_log"
      notify "radon $LOOP: skipped" "$busy_note"
      return 10
    fi
    if [[ "$state" != 1 ]]; then
      notify "radon $LOOP: REFUSED" "lock ownership is uncertain; preserve the clone and inspect $dir before removing an orphaned lock"
      return 75
    fi
    # Serialize reclaimers INSIDE the existing directory. Recheck after the
    # claim: a contender that observed the old directory may now see a new
    # owner's directory. Incomplete new metadata remains fail-closed.
    mkdir "$dir/reaping" 2>/dev/null || return 75
    lock_state "$dir"; state=$?
    if [[ "$state" != 1 ]]; then
      rmdir "$dir/reaping" 2>/dev/null || true
      return 75
    fi
    rm -rf "$dir"
    mkdir "$dir" || return 75
  fi
  echo $$ > "$dir/pid"
  proc_start $$ > "$dir/start"
  return 0
}

acquire_lock() {
  local rc
  SUB_LOCK=""
  if [[ -n "$SUBSCRIPTION_LOCK" && ! "$SUBSCRIPTION_LOCK" =~ ^[A-Za-z0-9_-]+$ ]]; then
    notify "radon $LOOP: REFUSED" "SUBSCRIPTION_LOCK must be one token"
    exit 2
  fi
  LOCK="$STATE_DIR/$LOOP.lock"
  claim_mkdir_lock "$LOCK" \
    "skipped: the recorded process is still running this loop" \
    "the previous run is still running; this fire did not start"
  rc=$?
  [[ "$rc" == 0 ]] || { [[ "$rc" == 10 ]] && exit 0; exit 75; }
  if [[ -n "$SUBSCRIPTION_LOCK" ]]; then
    SUB_LOCK="$STATE_DIR/subscription-$SUBSCRIPTION_LOCK.lock"
    claim_mkdir_lock "$SUB_LOCK" \
      "skipped: the $SUBSCRIPTION_LOCK subscription lock is held" \
      "another loop holds the $SUBSCRIPTION_LOCK subscription lock; this fire did not start"
    rc=$?
    if [[ "$rc" != 0 ]]; then
      release_one "$LOCK"
      [[ "$rc" == 10 ]] && exit 0
      exit 75
    fi
  fi
  trap 'on_exit' EXIT
}

prune_logs() {
  find "$RUN_DIR" -type f -mtime +"$LOG_DAYS" -delete 2>/dev/null || true
}

# The resolver's stdout replaces AGENTS; empty or failed output keeps AGENTS
# as the safety ladder.
resolve_agents() {
  local out
  [[ -n "$AGENTS_RESOLVER" ]] || return 0
  # The resolver reads the gateway catalog without model or notification grants.
  out="$(env -u PUSHOVER_USER -u PUSHOVER_TOKEN PATH="$AGENT_PATH_PREFIX:$RUNNER_PATH" \
    "$TIMEOUT_BIN" 120 "$RUNNER_PYTHON" -I "$RUNNER_DIR/$AGENTS_RESOLVER" --rungs 2>>"$LOG")" || out=""
  out="$(printf '%s' "$out" | tr -s '[:space:]' ' ' | sed 's/^ //;s/ $//')"
  if [[ -n "$out" ]]; then
    AGENTS="$out"
    log "resolver: $AGENTS"
  else
    log "resolver gave no rungs; safety ladder $AGENTS"
  fi
}

refuse() {
  notify "radon $LOOP: REFUSED" "$1"
  PHASE_REFUSED="${1:-refused}"
  PHASE_RC=2
  PHASE_STATE=""
  PHASE_REASON=""
  PHASE_CHANGED=""
  PHASE_KILLED=""
  local phase="${PHASE:-}"  # pragma: allowlist secret
  [[ -n "$phase" ]] || phase="$(roster_first)"
  post_phase_marker "$phase" "REFUSED"
  close_open_phases
  exit 2
}

refuse_disallowed_agents() {
  local rung
  [[ -n "$ALLOWED_AGENTS" ]] || return 0
  for rung in $AGENTS; do
    case " $ALLOWED_AGENTS " in
      *" ${rung%%:*} "*) ;;
      *) refuse "agent ${rung%%:*} is not allowed for this loop (ALLOWED_AGENTS=$ALLOWED_AGENTS)" ;;
    esac
  done
}

require_guard() {
  [[ "$GH_GUARD" == 1 ]] || return 0
  [[ -x "$RUNNER_DIR/guard/$LOOP/gh" ]] || refuse "GH_GUARD=1 but $RUNNER_DIR/guard/$LOOP/gh is missing; rerun install.sh $LOOP"
}

keep_path_ok() {
  case "$1" in
    ""|/*|..|../*|*/..|*/../*) log "KEEP_PATHS entry '$1' refused: relative paths only"; return 1 ;;
  esac
}

# KEEP_PATHS live in $LOOP_STATE/keep while the clone is replaced. Whatever is
# in keep/ is always restored, so a crash between the two leaves nothing
# behind; a copy already in keep/ (operator seeded, or stranded) wins.
stash_keep_paths() {
  local p
  for p in $KEEP_PATHS; do
    keep_path_ok "$p" || continue
    [[ -e "$WORK/$p" || -L "$WORK/$p" ]] || continue
    if [[ -L "$WORK/$p" ]]; then log "not keeping $p: it is a symlink"; continue; fi
    if [[ -e "$LOOP_STATE/keep/$p" ]]; then log "keeping the copy of $p already in keep/"; continue; fi
    mkdir -p "$(dirname "$LOOP_STATE/keep/$p")"
    mv "$WORK/$p" "$LOOP_STATE/keep/$p" || log "could not keep $p"
  done
}

restore_keep_paths() {
  local p
  for p in $KEEP_PATHS; do
    keep_path_ok "$p" || continue
    [[ -e "$LOOP_STATE/keep/$p" ]] || continue
    rm -rf "${WORK:?}/$p"
    mkdir -p "$(dirname "$WORK/$p")"
    mv "$LOOP_STATE/keep/$p" "$WORK/$p" || log "could not restore $p"
  done
}

fresh_clone() {
  local attempt
  stash_keep_paths
  rm -rf "$WORK"
  mkdir -p "$(dirname "$WORK")"
  for attempt in 1 2 3; do
    if git clone -q "$REPO_URL" "$WORK" >> "$LOG" 2>&1; then
      restore_keep_paths
      return 0
    fi
    rm -rf "$WORK"
    [[ "$attempt" == 3 ]] || sleep "${RADON_RUNNER_RETRY_PAUSE:-30}"
  done
  return 1
}

build_prompt() {
  {
    echo "Date: $DATE"
    if [[ -n "$PHASE" ]]; then echo "Phase: $PHASE"; fi
    if [[ -n "$PRE_RUN" ]]; then
      echo "Branch: $BRANCH (create it from HEAD, the pinned CI-green base, or resume it; it is the only branch you may push)"
    else
      echo "Branch: $BRANCH (create it from origin/main; it is the only branch you may push)"
    fi
    if [[ -n "$PHASE" || -n "$PRE_RUN" ]]; then echo "State: $LOOP_STATE"; fi
    echo "Time budget: $((TIMEOUT_SECS / 60)) minutes, then this session is stopped."
    echo
    cat "$WORK/$PROMPT"
  } > "$PROMPT_FILE"
}

# Log-only observation. The proxy is armed only after the root-owned flag
# gate and a live localhost probe. A missing flag leaves the environment alone.
arm_egress_proxy() {
  local py="$RUNNER_DIR/egress_proxy.py"
  [[ -f "$py" && ! -L "$py" ]] || return 0
  "$RUNNER_PYTHON" -I "$py" gate >/dev/null 2>&1 || return 0
  "$RUNNER_PYTHON" -I "$py" probe >/dev/null 2>&1 || return 0
  export http_proxy="http://localhost:8373"
  export https_proxy="$http_proxy"
  export HTTP_PROXY="$http_proxy"
  export HTTPS_PROXY="$https_proxy"
  export NO_PROXY="localhost,::1"
  export no_proxy="$NO_PROXY"
  [[ -n "${LOG:-}" ]] && log "egress: log-only proxy for this phase"
  return 0
}

# Runs in the child, inside timeout's process group, with cwd = the clone.
launch_agent() {
  local agent="$1" provider="${2:-}"
  arm_egress_proxy
  unset PUSHOVER_USER PUSHOVER_TOKEN
  export RADON_RUNNER_AGENT="$agent" RADON_RUNNER_MODEL="$provider"
  # The root-owned client adapter controls model traffic. The existing clone,
  # approval flags, stdin and process group remain the execution boundary.
  local helper="$MODEL_CLIENTS_ROOT/lib/model_gateway/cli.py"
  case "$agent" in
    claude) CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS=0 exec "$RUNNER_PYTHON" -I "$helper" launch claude -- "$MODEL_CLIENTS_ROOT/bin/claude" -p "$(cat "$PROMPT_FILE")" \
              ${provider:+--model "$provider"} --effort medium --dangerously-skip-permissions --output-format text \
              --disallowedTools ScheduleWakeup Monitor CronCreate < /dev/null ;;
    codex|agy|fx) exec "$RUNNER_PYTHON" -I "$helper" launch codex -- "$MODEL_CLIENTS_ROOT/bin/codex" exec --dangerously-bypass-approvals-and-sandbox -c model_reasoning_effort=medium \
              --color never - < "$PROMPT_FILE" ;;
    grok) exec "$RUNNER_PYTHON" -I "$helper" launch grok -- "$MODEL_CLIENTS_ROOT/bin/grok" --prompt-file "$PROMPT_FILE" --reasoning-effort medium --cwd "$PWD" \
              --always-approve --output-format plain < /dev/null ;;
    *) echo "unknown agent $agent" >&2; exit 64 ;;
  esac
}

# macOS keeps lsof in /usr/sbin, which is on neither RUNNER_PATH nor the
# root-owned plist PATH, so resolve it by absolute path too. A bare `lsof` here
# silently enumerated nothing and left the detached-process sweep inert.
lsof_bin() {
  local candidate
  if [[ -n "${RADON_RUNNER_LSOF:-}" ]]; then
    [[ -x "$RADON_RUNNER_LSOF" ]] || return 1
    printf '%s' "$RADON_RUNNER_LSOF"
    return 0
  fi
  candidate="$(command -v lsof 2>/dev/null)" && [[ -n "$candidate" ]] && { printf '%s' "$candidate"; return 0; }
  for candidate in /usr/sbin/lsof /usr/bin/lsof /bin/lsof; do
    [[ -x "$candidate" ]] || continue
    printf '%s' "$candidate"
    return 0
  done
  return 1
}

# pid<TAB>cwd for every process this user owns.
cwd_listing() {
  local d path lsof
  if [[ -e /proc/self/cwd ]]; then
    for d in /proc/[0-9]*; do
      path="$(readlink "$d/cwd" 2>/dev/null)" && printf '%s\t%s\n' "${d#/proc/}" "$path"
    done
    return 0
  fi
  if ! lsof="$(lsof_bin)"; then
    log "cannot enumerate process working directories: no /proc and no usable lsof; detached-process sweep skipped"
    return 1
  fi
  "$lsof" -nP -w -a -u "$(id -un)" -d cwd -Fpn 2>/dev/null \
    | awk '/^p/ { pid = substr($0, 2) } /^n/ { print pid "\t" substr($0, 2) }'
  return 0
}

# Seconds process $1 has been running (`ps -o etime=`, [[dd-]hh:]mm:ss).
proc_age_secs() {
  local e d=0 h=0 m=0 s=0 a b c
  e="$(ps -o etime= -p "$1" 2>/dev/null)"
  e="${e//[[:space:]]/}"
  [[ -n "$e" ]] || return 1
  if [[ "$e" == *-* ]]; then d="${e%%-*}"; e="${e#*-}"; fi
  IFS=: read -r a b c <<< "$e"
  if [[ -n "$c" ]]; then h="$a"; m="$b"; s="$c"; else m="$a"; s="$b"; fi
  printf '%s' "$(( 10#$d * 86400 + 10#$h * 3600 + 10#$m * 60 + 10#$s ))"
}

# After the group kill: anything that left the group (a new session, a
# daemonized job) and still works in this loop's clone or state, plus pids
# the agent declared in $RADON_RUNNER_PIDFILE that started during this phase.
# Every other loop has its own WORK and state, and a declared pid that is (or
# descends from) another loop's live runner is skipped, so no other loop is
# ever touched.
# Live lock holders of the other loops.
other_runners() {
  local lock
  for lock in "$STATE_DIR"/*.lock; do
    [[ "$lock" != "${LOCK:-}" && -f "$lock/pid" ]] || continue
    cat "$lock/pid" 2>/dev/null
  done
}

# True when $1 is one of the pids in $2 or a descendant of one.
descends_from() {
  local pid="$1" others="$2" depth
  for depth in $(seq 1 64); do
    case " $others " in *" $pid "*) return 0 ;; esac
    pid="$(ps -o ppid= -p "$pid" 2>/dev/null | tr -d ' ')"
    [[ -n "$pid" && "$pid" != 0 && "$pid" != 1 ]] || return 1
  done
  return 1
}

reap_leftovers() {
  local work state pid path rest age now others victims=""
  work="$(cd -P "$WORK" 2>/dev/null && pwd -P)"
  state="$(cd -P "$LOOP_STATE" 2>/dev/null && pwd -P)"
  while IFS=$'\t' read -r pid path; do
    [[ -n "$pid" && "$pid" != "$$" ]] || continue
    if [[ -n "$work" ]]; then
      case "$path" in "$work"|"$work"/*) victims="$victims $pid"; continue ;; esac
    fi
    if [[ -n "$state" ]]; then
      case "$path" in "$state"|"$state"/*) victims="$victims $pid" ;; esac
    fi
  done <<< "$(cwd_listing)"
  if [[ -f "$RADON_RUNNER_PIDFILE" && ! -L "$RADON_RUNNER_PIDFILE" ]]; then
    now="$(date +%s)"
    others="$(other_runners | tr '\n' ' ')"
    while read -r pid rest; do
      [[ -z "$rest" ]] || continue
      case "$pid" in ''|*[!0-9]*|0|1) continue ;; esac
      [[ "$pid" != "$$" ]] || continue
      age="$(proc_age_secs "$pid")" || continue
      (( now - age >= ${PHASE_STARTED_AT:-0} - 2 )) || continue
      if [[ -n "${others// /}" ]] && descends_from "$pid" "$others"; then
        log "not reaping declared pid $pid: it belongs to another loop's run"
        continue
      fi
      victims="$victims $pid"
    done < "$RADON_RUNNER_PIDFILE"
  fi
  [[ -n "${victims// /}" ]] || return 0
  log "reaping leftover processes:$victims"
  # shellcheck disable=SC2086
  kill -KILL $victims 2>/dev/null || true
}

# GNU timeout leads its own process group, so one group kill afterwards also
# reaps anything the agent left running (dev servers, watchers).
run_agent() {
  local agent="${1%%:*}" provider="" output_start
  [[ "$1" == *:* ]] && provider="${1#*:}"
  output_start="$(wc -c < "$LOG")"
  ( cd "$WORK" || exit 70
    # The security prompts' native audit workflows resolve the clone from it.
    export PROMPT_FILE RADON_REPO_ROOT="$WORK"
    export PATH="$AGENT_PATH_PREFIX:$PATH"
    [[ "$GH_GUARD" != 1 ]] || export PATH="$RUNNER_DIR/guard/$LOOP:$PATH"
    exec "$TIMEOUT_BIN" -k "$KILL_AFTER_SECS" "$TIMEOUT_SECS" \
      /bin/bash "$SELF" --launch "$agent" "$provider" ) >> "$LOG" 2>&1 &
  AGENT_PID=$!
  wait "$AGENT_PID"
  AGENT_RC=$?
  kill -KILL -- "-$AGENT_PID" 2>/dev/null || true
  AGENT_PID=""
  # Grok with no usable model catalog ends its turn at once and still exits 0.
  # Read this before reap_leftovers, which writes to the same log.
  if [[ "$AGENT_RC" == 0 && "$agent" == grok ]] \
    && ! LC_ALL=C grep -aq '[^[:space:]]' < <(tail -c "+$((output_start + 1))" "$LOG"); then
    log "grok exited 0 with no output"
    AGENT_RC=$EMPTY_OUTPUT
  fi
  # Every runner prompt ends with a RESULT: line. A clean exit without one
  # from this rung did no task (2026-12-25/26: grok printed only its hooks
  # banner, exited 0 in two seconds, and the night scored an unrun audit).
  if [[ "$AGENT_RC" == 0 && "$REQUIRE_RESULT" == 1 ]] \
    && ! LC_ALL=C grep -aq 'RESULT:' < <(tail -c "+$((output_start + 1))" "$LOG"); then
    log "$agent exited 0 without a RESULT line"
    AGENT_RC=$EMPTY_OUTPUT
  fi
  reap_leftovers
  return "$AGENT_RC"
}

find_pr() {
  (cd "$WORK" && gh pr list --head "$BRANCH" --state all --json url,isCrossRepository \
    --jq '[.[]|select(.isCrossRepository==false)][0].url // empty' 2>/dev/null)
}

# One curl config line, form-string = "key=value", with backslash, double quote,
# CR and LF escaped so a value can neither end the string nor add an option.
curl_field() {
  local v="$2"
  v="${v//\\/\\\\}"; v="${v//\"/\\\"}"; v="${v//$'\n'/\\n}"; v="${v//$'\r'/\\r}"
  printf 'form-string = "%s=%s"\n' "$1" "$v"
}

# Credentials reach curl as a config on stdin, never on its argv (ps shows argv
# to every local user); -q first so no curlrc is read.
notify() {
  local title="$1" message="$2" url="${3:-}" url_title="${4:-}" rc=0 status
  log "$title: $message ${url}"
  [[ -n "${PUSHOVER_USER:-}" && -n "${PUSHOVER_TOKEN:-}" ]] || return 0
  status="$(
    {
      curl_field token "$PUSHOVER_TOKEN"
      curl_field user "$PUSHOVER_USER"
      curl_field title "$title"
      curl_field message "$message"
      [[ -z "$url" ]] || curl_field url "$url"
      [[ -z "$url_title" ]] || curl_field url_title "$url_title"
    } | "$CURL_BIN" -q -sS -m 20 -o /dev/null -w '%{http_code}' --config - \
      https://api.pushover.net/1/messages.json 2>/dev/null
  )" || rc=$?
  if [[ "$rc" -ne 0 || ( -n "${status:-}" && "$status" != "200" ) ]]; then
    log "pushover: send failed status=${status:-$rc}"
  fi
  return 0
}

# A private run-record written during this phase that marks a stage, a
# checkpoint, or a status. An older record from a previous night does not
# count, and a symlink is not read.
phase_progress_checkpointed() {
  (
    local scratch="$LOOP_STATE/scratch" dir rec mtime start
    [[ -d "$scratch" && ! -L "$scratch" ]] || return 1
    start="${PHASE_STARTED_AT:-0}"
    [[ "$start" =~ ^[0-9]+$ ]] || start=0
    shopt -s nullglob
    for dir in "$scratch"/*; do
      [[ -d "$dir" && ! -L "$dir" ]] || continue
      rec="$dir/run-record.md"
      [[ -f "$rec" && ! -L "$rec" ]] || continue
      mtime="$(stat -c %Y "$rec" 2>/dev/null || stat -f %m "$rec" 2>/dev/null || echo 0)"
      [[ "$mtime" =~ ^[0-9]+$ ]] || continue
      if (( mtime + 2 < start )); then continue; fi
      if head -c 65536 "$rec" | grep -Eiq '^(status:|checkpoint:|stage[[:space:]].*complete)'; then
        return 0
      fi
    done
    return 1
  )
}

run_agents_in_order() {
  local agent name retried=0
  USED_AGENT=""
  FAILURES=""
  for agent in $AGENTS; do
    name="${agent%%:*}"
    log "starting $agent"
    if run_agent "$agent"; then USED_AGENT="$agent"; return 0; fi
    # One retry of a claude rung that died on its own. The wall-clock cap
    # (124) already spent the phase budget and is not a crash.
    if [[ "$name" == claude && "$AGENT_RC" != "$TIMED_OUT" ]]; then
      retried=1
      log "retrying $agent once after exit $AGENT_RC"
      if run_agent "$agent"; then USED_AGENT="$agent"; return 0; fi
    fi
    FAILURES="$FAILURES $agent=$AGENT_RC"
    log "$agent exited $AGENT_RC"
    [[ "$AGENT_RC" == "$TIMED_OUT" ]] && return 1
    [[ "$agent" == "${AGENTS##* }" ]] || reset_after_failed_rung "$agent"
  done
  if [[ "$retried" == 1 && "$AGENT_RC" != "$TIMED_OUT" ]] && phase_progress_checkpointed; then
    log "checkpointed progress after a claude CLI failure; scoring INCOMPLETE"
    AGENT_RC=75
  fi
  return 1
}

report() {
  local pr result
  pr="$(find_pr)"
  result="$(grep -ao 'RESULT:.*' "$LOG" | tail -n 1)"
  if [[ -n "$USED_AGENT" ]]; then
    notify "radon $LOOP: done via $USED_AGENT" "${result:-no RESULT line}" "$pr"
    return 0
  fi
  notify "radon $LOOP: FAILED" "agents:${FAILURES}${result:+ | $result}" "$pr"
  return 1
}

# PRE_RUN / POST_RUN: root-owned scripts under $RUNNER_DIR, bounded, run in
# the clone with the phase's facts in their environment and the runner's
# PATH. Run in the background and waited on, so a SIGTERM reaches on_signal
# at once instead of after the hook. Sets HOOK_OUT (whatever the hook printed,
# even if it was killed) and returns the hook's rc.
run_hook() {
  local out_file rc old_umask
  old_umask="$(umask)"
  umask 077
  out_file="$(mktemp "$STATE_DIR/.hook.out.XXXXXX")" || { umask "$old_umask"; return 1; }
  umask "$old_umask"
  ( cd "$WORK" 2>/dev/null || cd /
    export PATH="$RUNNER_PATH"
    export LOOP PHASE WORK LOOP_STATE BRANCH RUNNER_DIR REPO_URL KEEP_PATHS AGENT_UNSET \
      PHASE_RC PHASE_LOG PHASE_START_MARK PHASE_REFUSED PHASE_STATUS RUNNER_PYTHON \
      PHASE_AUDITED_SHA PHASE_HOOK_REQUIRED PHASE_KILLED PHASE_CHANGED PHASE_REASON
    exec "$TIMEOUT_BIN" -k 10 "$HOOK_SECS" /bin/bash "$RUNNER_DIR/$1" ) > "$out_file" 2>> "$LOG" &
  HOOK_PID=$!
  wait "$HOOK_PID"
  rc=$?
  kill -KILL -- "-$HOOK_PID" 2>/dev/null || true
  HOOK_PID=""
  HOOK_OUT="$(cat "$out_file" 2>/dev/null)"
  rm -f "$out_file"
  return "$rc"
}

hook_value() { printf '%s\n' "$1" | sed -n "s/^$2=//p" | tail -n 1; }

# HEAD after the pre-run pin, before the agent. Published only for an audit
# that exits 0.
capture_audited_sha() {
  PHASE_AUDITED_SHA=""
  [[ -e "$WORK/.git" ]] || return 0
  PHASE_AUDITED_SHA="$(git -C "$WORK" rev-parse HEAD 2>/dev/null || true)"
}

# HEAD and a dirty-file count, so a phase can be told from the one before it.
tree_fingerprint() {
  local head count  # pragma: allowlist secret
  [[ -e "$WORK/.git" ]] || { printf ''; return 0; }
  head="$(git -C "$WORK" rev-parse HEAD 2>/dev/null || true)"  # pragma: allowlist secret
  count="$(git -C "$WORK" status --porcelain 2>/dev/null | wc -l | tr -d ' ')"
  printf '%s %s' "$head" "$count"
}

snapshot_tree() {
  PHASE_TREE="$(tree_fingerprint)"
}

tree_changed() {
  [[ -e "$WORK/.git" ]] || return 1
  [[ "$(tree_fingerprint)" != "${PHASE_TREE:-}" ]]
}

# A failed rung's edits belong to no one: the next rung starts the task over,
# and leaving them would score that rung's clean exit as a tree change it never
# made (2026-12-22: grok's uncommitted edits + codex exit 0 = deliver no-pr).
# Only a clone that was clean at the snapshot is reset, so nothing the pre-run
# hook or the runner left in the tree is lost. Ignored files (KEEP_PATHS,
# node_modules, vendor wheels) survive: clean runs without -x.
reset_after_failed_rung() {
  local agent="$1" head="${PHASE_TREE%% *}" count="${PHASE_TREE##* }"
  [[ -e "$WORK/.git" && -n "$head" ]] || return 0
  tree_changed || return 0
  if [[ "$count" != 0 ]]; then
    log "not resetting the clone after $agent exited $AGENT_RC: it had $count dirty path(s) before the agent"
    return 0
  fi
  log "reset the clone after $agent exited $AGENT_RC: $(git -C "$WORK" status --porcelain 2>/dev/null | wc -l | tr -d ' ') dirty path(s), HEAD $(git -C "$WORK" rev-parse --short HEAD 2>/dev/null)"
  git -C "$WORK" reset -q --hard "$head" && git -C "$WORK" clean -q -fd
}

record_phase() {
  local phase="$1"  # pragma: allowlist secret
  case " ${POSTED_PHASES:-} " in
    *" $phase "*) ;;
    *) POSTED_PHASES="${POSTED_PHASES:-} $phase" ;;
  esac
}

# Public dead-man line from the process exit. The agent does not write it.
# One attempt per phase. A hook that already printed marker_posted=1 counts
# as that attempt. A failed gh call still counts, so the exit path does not
# paper over it with a second skipped line; the digest then scores the gap.
post_phase_marker() {
  local phase="$1" status="$2" body issue gh title
  [[ -n "${DEADMAN_LABEL:-}" ]] || { log "phase marker not posted: no DEADMAN_LABEL"; return 0; }
  phase="${phase:-audit}"
  case " ${POSTED_PHASES:-} " in
    *" $phase "*) return 0 ;;
  esac
  if [[ -n "${MARKER_POSTED:-}" ]]; then
    record_phase "$phase"
    MARKER_POSTED=""
    return 0
  fi
  body="$(phase_status_body "$LOOP" "$phase" "$status" || true)"
  [[ -n "$body" ]] || return 0
  record_phase "$phase"
  gh="${RADON_RUNNER_GH:-}"
  [[ -n "$gh" ]] || gh="$(command -v gh || true)"
  [[ -n "$gh" && -n "${TIMEOUT_BIN:-}" ]] || { log "phase marker not posted: no gh"; return 0; }
  issue="$("$TIMEOUT_BIN" 20 "$gh" issue list -R "$GH_REPO" --label "$DEADMAN_LABEL" --state open \
    --json number -q '.[0].number' 2>>"$LOG" || true)"
  if [[ ! "$issue" =~ ^[0-9]+$ ]]; then
    title="${DEADMAN_TITLE:-Nightly ${LOOP} runner}"
    local missing="A missing daily comment means the runner did not fire."
    [[ -z "${SCHEDULE_WEEKDAYS:-}" ]] || missing="A missing comment on a scheduled day means the runner did not fire."
    "$TIMEOUT_BIN" 20 "$gh" issue create -R "$GH_REPO" --title "$title" --label "$DEADMAN_LABEL" \
      --body "Rolling dead-man for the nightly ${LOOP} loop. Machine-readable phase status only. $missing" \
      >/dev/null 2>>"$LOG" || true
    issue="$("$TIMEOUT_BIN" 20 "$gh" issue list -R "$GH_REPO" --label "$DEADMAN_LABEL" --state open \
      --json number -q '.[0].number' 2>>"$LOG" || true)"
  fi
  [[ "$issue" =~ ^[0-9]+$ ]] || { log "phase marker not posted: no issue"; return 0; }
  if "$TIMEOUT_BIN" 20 "$gh" issue comment "$issue" -R "$GH_REPO" --body "$body" >>"$LOG" 2>&1; then
    # Do not set MARKER_POSTED here. That flag means the hook already posted
    # this phase. Leaving it set swallows the next phase's comment.
    log "phase marker posted loop=$LOOP phase=$phase"
  else
    log "phase marker post failed"
  fi
  return 0
}

# Apply one planned row. Clears the kill/refuse flags so a skipped line is
# not forced back to exit 1.
post_planned_phase() {
  local phase="$1" rc="$2" state="$3" reason="$4"  # pragma: allowlist secret
  local saved_killed="${PHASE_KILLED:-}" saved_refused="${PHASE_REFUSED:-}"  # pragma: allowlist secret
  PHASE_KILLED=""
  PHASE_REFUSED=""
  PHASE_RC="$rc"
  PHASE_STATE="$state"
  PHASE_REASON="$reason"
  PHASE_CHANGED=""
  PHASE_SKIPPED=""
  MARKER_POSTED=""
  [[ "$state" == skipped ]] && PHASE_SKIPPED=1
  post_phase_marker "$phase" ""
  PHASE_KILLED="$saved_killed"
  PHASE_REFUSED="$saved_refused"
  PHASE_STATE=""
  PHASE_REASON=""
  PHASE_SKIPPED=""
}

# Single-session loops: one process, three markers.
post_session_markers() {
  local rc="$1" changed="${2:-0}" published="${3:-0}"  # pragma: allowlist secret
  local phase exit_code state reason  # pragma: allowlist secret
  while IFS=$'\t' read -r phase exit_code state reason; do
    [[ -n "$phase" ]] || continue
    post_planned_phase "$phase" "$exit_code" "$state" "$reason"
  done < <(session_phase_plan "$rc" "$changed" "$published")
  MARKERS_CLOSED=1
}

# Phases that never posted. The one that had started and died without a
# line is failed. The ones not entered are skipped.
close_open_phases() {
  [[ "${MARKERS_ARMED:-}" == 1 ]] || return 0
  [[ "${MARKERS_CLOSED:-}" == 1 ]] && return 0
  local phase  # pragma: allowlist secret
  MARKERS_CLOSED=1
  while IFS= read -r phase; do
    [[ -n "$phase" ]] || continue
    case " ${POSTED_PHASES:-} " in
      *" $phase "*) continue ;;
    esac
    if [[ "$phase" == "${PHASE:-}" && -n "${PHASE_ENTERED:-}" ]]; then
      post_planned_phase "$phase" 1 failed ""
    else
      post_planned_phase "$phase" 0 skipped not-started
    fi
  done < <(phase_roster)
}

finish_phase() {
  local out="" status="" pr="" report_url=""
  MARKER_POSTED=""
  PHASE_HOOK_REQUIRED=""
  PHASE_STATE=""
  PHASE_REASON=""
  PHASE_CHANGED=""
  tree_changed && PHASE_CHANGED=1
  if [[ -n "$POST_RUN" ]]; then
    run_hook "$POST_RUN"
    out="$HOOK_OUT"
    [[ -z "$out" ]] || printf '%s\n' "$out" >> "$LOG"
    status="$(hook_value "$out" status)"
    pr="$(hook_value "$out" pr_url)"
    report_url="$(hook_value "$out" report_url)"
    MARKER_POSTED="$(hook_value "$out" marker_posted)"
    # Fail closed: a hook that timed out, crashed or is missing decided nothing
    # (a refused phase still pages REFUSED below).
    if [[ -z "$status" && -z "$PHASE_REFUSED" ]]; then
      status="FAILED (post-run hook gave no status)"
      PHASE_HOOK_REQUIRED=1
    fi
  else
    pr="$(find_pr)"
  fi
  if [[ -z "$status" ]]; then
    if [[ -n "$PHASE_REFUSED" ]]; then status="REFUSED: $PHASE_REFUSED"
    elif [[ "$PHASE_RC" == 0 ]]; then status="OK"
    elif [[ "$PHASE_RC" == "$TIMED_OUT" ]]; then status="TIMEOUT"
    elif [[ "$PHASE_RC" == 75 ]]; then status="INCOMPLETE (exit 75)"
    else status="FAILED (exit $PHASE_RC)"; fi
  fi
  [[ -z "$PHASE_REFUSED" ]] || ANY_REFUSED=1
  [[ "$status" == OK* ]] || ANY_NOT_OK=1
  [[ -n "$pr" ]] && PHASE_CHANGED=1
  notify "radon $LOOP $PHASE" "$status${pr:+ $pr}" "$report_url" "${report_url:+Open private report}"
  post_phase_marker "$PHASE" "$status"
}

# requirements.txt installs fastembed from a gitignored wheel. A fresh clone
# does not contain it, and the security pre-run git clean removes vendor/.
# Build the wheel after that hook and before the agent so the first
# uv/pip install resolves the file. A failure is logged; the agent still starts.
materialize_fastembed_wheel() {
  local req="$WORK/requirements.txt"
  local script="$WORK/scripts/deps/materialize_fastembed_pillow13.py"
  local wheel="$WORK/vendor/fastembed-0.8.0-py3-none-any.whl"
  [[ -f "$req" && ! -L "$req" && -f "$script" && ! -L "$script" ]] || return 0
  grep -qF 'file:./vendor/fastembed-0.8.0-py3-none-any.whl' "$req" || return 0
  if [[ -L "$WORK/vendor" ]]; then
    rm -f -- "$WORK/vendor"
  elif [[ -L "$wheel" ]]; then
    rm -f -- "$wheel"
  fi
  [[ -f "$wheel" && ! -L "$wheel" ]] && return 0
  log "materializing fastembed wheel before the package install"
  if ! "$TIMEOUT_BIN" 120 "$RUNNER_PYTHON" -I "$script" >>"$LOG" 2>&1; then
    log "fastembed wheel materialize failed"
    return 0
  fi
  if [[ ! -f "$wheel" || -L "$wheel" ]]; then
    log "fastembed wheel materialize failed"
  fi
}

# PHASES="name:secs ...": one agent session per phase, each with its own
# header and timeout. Every phase runs whatever the earlier rc.
run_phases() {
  local spec out rc offset
  ANY_REFUSED=0
  ANY_NOT_OK=0
  for spec in $PHASES; do
    PHASE="${spec%%:*}"
    TIMEOUT_SECS="${spec#*:}"
    PROMPT_FILE="$RUN_DIR/$DATE.$PHASE.prompt.md"
    PHASE_LOG="$RUN_DIR/$DATE.$PHASE.slice.log"
    PHASE_START_MARK="$LOOP_STATE/.phase-start-$PHASE"
    : > "$PHASE_START_MARK"
    PHASE_STARTED_AT="$(date +%s)"
    rm -f "$RADON_RUNNER_PIDFILE"
    PHASE_REFUSED=""
    PHASE_STATUS=""
    PHASE_RC=0
    PHASE_KILLED=""
    PHASE_HOOK_REQUIRED=""
    MARKER_POSTED=""
    PHASE_ENTERED=1
    log "phase $PHASE: budget ${TIMEOUT_SECS}s"
    if [[ -n "$PRE_RUN" ]]; then
      run_hook "$PRE_RUN"
      rc=$?
      out="$HOOK_OUT"
      [[ -z "$out" ]] || printf '%s\n' "$out" >> "$LOG"
      if (( rc != 0 )); then
        PHASE_REFUSED="$(hook_value "$out" refused)"
        PHASE_REFUSED="${PHASE_REFUSED:-the pre-run check failed (exit $rc)}"
        PHASE_RC=2
      fi
    fi
    capture_audited_sha
    snapshot_tree
    offset="$(wc -c < "$LOG" | tr -d ' ')"
    if [[ -z "$PHASE_REFUSED" ]]; then
      materialize_fastembed_wheel
      build_prompt
      run_agents_in_order
      PHASE_RC=$AGENT_RC
      [[ -z "$USED_AGENT" ]] || PHASE_RC=0
    fi
    tail -c "+$((offset + 1))" "$LOG" > "$PHASE_LOG"
    finish_phase
  done
  close_open_phases
  (( ANY_REFUSED )) && return 2
  (( ANY_NOT_OK )) && return 75
  return 0
}

# launchd stops a job with SIGTERM and SIGKILLs it ExitTimeOut seconds later:
# page first, then give POST_RUN ten seconds for the dead-man.
on_signal() {
  trap - TERM INT
  [[ -z "$AGENT_PID" ]] || kill -KILL -- "-$AGENT_PID" 2>/dev/null || true
  [[ -z "$HOOK_PID" ]] || kill -KILL -- "-$HOOK_PID" 2>/dev/null || true
  HOOK_PID=""
  reap_leftovers
  notify "radon $LOOP${PHASE:+ $PHASE}" "KILLED (SIG$1)"
  PHASE_KILLED=1
  PHASE_RC=143
  PHASE_STATUS="KILLED (SIG$1)"
  MARKER_POSTED=""
  if [[ -n "$POST_RUN" && -n "$PHASE" ]]; then
    HOOK_SECS=10
    run_hook "$POST_RUN"
    [[ -z "$HOOK_OUT" ]] || printf '%s\n' "$HOOK_OUT" >> "$LOG"
    MARKER_POSTED="$(hook_value "$HOOK_OUT" marker_posted)"
  fi
  if [[ -z "${PHASES:-}" ]]; then
    local public changed=0 published=0  # pragma: allowlist secret
    public="$(phase_status_exit "")"
    tree_changed && changed=1
    [[ -n "$(find_pr || true)" ]] && published=1  # pragma: allowlist secret
    PHASE_KILLED=""
    PHASE_REFUSED=""
    post_session_markers "$public" "$changed" "$published"
  else
    PHASE_STATE=""
    PHASE_REASON=""
    PHASE_CHANGED=""
    post_phase_marker "${PHASE:-$(roster_first)}" "KILLED (SIG$1)"
    close_open_phases
  fi
  exit 143
}

main() {
  LOOP="${1:?usage: run_loop.sh <loop>}"
  load_config
  load_secrets
  # After load_secrets: the follower scrubs the loaded values from its
  # own environment, so it must be forked once they are there.
  start_log_follow
  acquire_lock
  MARKERS_ARMED=1
  trap 'on_signal TERM' TERM
  trap 'on_signal INT' INT
  prune_logs
  resolve_agents
  refuse_disallowed_agents
  require_guard
  if ! fresh_clone; then
    notify "radon $LOOP: FAILED" "could not clone $REPO_URL"
    PHASE_RC=70
    PHASE_AUDITED_SHA=""
    PHASE_STATE=""
    PHASE_REASON=""
    PHASE_CHANGED=""
    PHASE_KILLED=""
    PHASE_REFUSED=""
    post_phase_marker "$(roster_first)" "GROUND TRUTH FAILED"
    close_open_phases
    return 70
  fi
  if [[ -n "$PHASES" ]]; then
    run_phases
    return
  fi
  if [[ -n "$PRE_RUN" ]]; then
    run_hook "$PRE_RUN"
    hook_rc=$?
    [[ -z "$HOOK_OUT" ]] || printf '%s\n' "$HOOK_OUT" >> "$LOG"
    if (( hook_rc != 0 )); then
      hook_reason="$(hook_value "$HOOK_OUT" refused)"
      refuse "${hook_reason:-the pre-run check failed (exit $hook_rc)}"
    fi
  fi
  materialize_fastembed_wheel
  build_prompt
  PHASE=audit
  PHASE_ENTERED=1
  PHASE_STARTED_AT="$(date +%s)"
  rm -f "$RADON_RUNNER_PIDFILE"
  capture_audited_sha
  snapshot_tree
  run_agents_in_order
  PHASE_RC="${AGENT_RC:-1}"
  [[ -z "${USED_AGENT:-}" ]] || PHASE_RC=0
  local public changed=0 published=0 rc  # pragma: allowlist secret
  public="$(phase_status_exit "")"
  tree_changed && changed=1
  report
  rc=$?
  if [[ "$PHASE_RC" == 75 ]]; then rc=75; fi
  [[ -n "$(find_pr || true)" ]] && published=1  # pragma: allowlist secret
  post_session_markers "$public" "$changed" "$published"
  return "$rc"
}

if [[ "${1:-}" == "--launch" ]]; then
  launch_agent "${2:?}" "${3:-}"
fi
main "$@"
