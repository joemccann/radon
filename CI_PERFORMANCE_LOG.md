# CI Performance Ledger

Append-only ledger for the nightly CI/deploy performance loop
(`.claude/skills/ci-performance/SKILL.md`, runner
`scripts/ci_performance_nightly.sh`). Never renumber or rewrite prior entries.
IDs continue as `CIP-###`.

## Measurement contract

- **Primary clock:** GitHub `workflow_run.created_at` -> successful
  `Deploy to VPS` job `completed_at`, for `push` runs of `ci.yml` on `main`.
  Source of truth is `gh api repos/joemccann/radon/actions/runs/<id>/jobs`.
- **Critical path** is reconstructed from `needs:` edges by walking back from
  `Deploy to VPS` to the latest-completing predecessor at each hop. The sum of
  parallel job durations is never reported as elapsed time.
- **Queue delay** (job `started_at - created_at`) is recorded separately and
  never counted as a code performance change.
- **Run classes:** `mixed` (Vitest and pytest shards both ran), `web` (Vitest
  only), `python` (pytest only), `docs` (both gates skipped by
  `scripts/ci/path_filter.py`), plus cache-cold / cache-warm, queued or
  degraded, and failed / cancelled / rolled back. Only same-class, same-cache
  runs are compared. Failed, cancelled and rolled-back runs count toward
  reliability, never toward performance.
- **Windows:** rolling last ten successful comparable runs; p50 and p95 both
  reported. A final `ACCEPTED` needs >= 5 comparable before and >= 5 after.
- **Acceptance:** same-class p50 improves >= 10% and >= 15s; p95 regresses
  <= 5% / 15s; cold p50 regresses <= 10%; runner-seconds grow <= 20% unless the
  PR documents the trade; no test inventory, coverage, path ownership, gate
  dependency, provenance, health, recovery or rollback coverage shrinks.
- **Deliver report:** every time-saving fix's #196 comment (and the deliver
  write-up) includes `| Job | Before | After | % change |` from cited Actions
  runs. `% change = (after - before) / before * 100` (negative = faster).
  After still `VALIDATING` / `INSUFFICIENT_SAMPLE` prints pending +
  `TBD until` N samples. Do not invent timings.
- **Runner usage:** the repo is on a free plan (`/timing` reports
  `billable.UBUNTU.total_ms = 0`), so runner cost is tracked as the sum of job
  wall seconds per run ("runner-seconds").
- **Cache state proxy:** the `Build and publish node image` step duration
  (~60-75s warm with every dependency layer `CACHED`; 250-340s cold) and the
  `setup-uv` / `actions/cache` "Cache hit" log lines.

## Ledger

### CIP-000 - bootstrap anchors (recorded 2026-08-31, mode audit)

Historical evidence carried in from the 2026-08-30 image work; starting
points, not permanent baselines.

| Run | SHA | Class | Push -> production | Note |
|---|---|---|---|---|
| [33290751126](https://github.com/joemccann/radon/actions/runs/33290751126) | 0f33b878 | mixed | 467s | pre-image-work baseline (skill text says 468s) |
| [33294190643](https://github.com/joemccann/radon/actions/runs/33294190643) | 92278f6a | mixed, cold node image | 471s | node image 283s + prepull 85s on the critical path |
| [33294882038](https://github.com/joemccann/radon/actions/runs/33294882038) | 2f46a166 | mixed, warm | 231s | `perf(ci): eliminate duplicate node image layer`; node build 71s, prepull 16s |
| [33295066378](https://github.com/joemccann/radon/actions/runs/33295066378) | fda36450 | docs, warm | 113s | cache-behaviour evidence only |

Outcome: `ACCEPTED` as the standing baseline shift (before n=10 mixed p50 455s
/ p95 481s; after n=15 mixed p50 238s / p95 269s; see CIP-001 tables).

### 2026-08-31 - audit - branch `ci-performance/2026-08-31`

- Audited range: `2f46a166..39bf6f5e` (52 commits; first audit, so the range
  starts at the CIP-000 baseline shift). Runner state: dedicated clone
  `~/radon-weekend/radon-ci-performance`, lock pid owned by this cycle, clean
  tree at `39bf6f5e`, no orphaned stash.
- Changed CI/build/deploy surfaces in range: `.github/workflows/ci.yml` (+38/-2:
  contract-* jobs, cloud `omit`, app-images gated on secret-scan R-442),
  `scripts/ci/path_filter.py` (+87: green-base resolution T-312),
  `cloud/scripts/deploy.sh` (+9), `cloud/scripts/radon-app-runtime.sh` (+10),
  `cloud/scripts/sync-control-plane.sh` (+18/-5), `docker/app/.dockerignore`
  (+2/-2). Test inventory: 84 files / +8528 lines (largest: STREAKS, vol-cone).
- Gate closure verified on `origin/main`: `scripts/tests/test_ci_gate_integrity.py`
  + `test_ci_deploy_concurrency.py` + `test_path_filter.py` = 67 passed;
  `cloud/tests/test_app_images.py` + `test_actions_node24.py` = 40 passed.
  `main` has no `required_status_checks` (branch protection: enforce_admins
  only; rulesets empty); the Production environment carries a branch policy and
  no reviewer rule; every `uses:` is a 40-char SHA. All 14 gate jobs remain in
  `deploy.needs` and in `stage-release`/`prepull-images` `needs`.

**Sample set** (40 most recent `ci.yml` push runs on `main`, 2026-08-30T00:19Z
to 2026-08-31T05:17Z): 30 success, 8 failure, 2 cancelled. Failures and
cancellations are excluded from performance windows and counted here for
reliability. No queued/infra-degraded run: first-job queue delay 1-3s on every
run; inter-job hops 2-4s.

| Class / window | n | p50 | p95 | min | max | gates authorize p50 |
|---|---|---|---|---|---|---|
| mixed, warm, after `2f46a166` | 15 | 238s | 269s | 214s | 274s | 123s |
| mixed, warm, before `2f46a166` | 10 | 455s | 481s | 414s | 490s | 238s |
| web, warm, after | 2 | 247s | - | 212s | 282s | 106s |
| docs, warm, after | 3 | 127s | - | 113s | 141s | 34s |
| python-only | 0 | - | - | - | - | - |

Cold-cache after-window sample: none (every after-run shows all dependency
layers `CACHED` and uv/bun cache hits). Runner-seconds per mixed run: 1592-1741
(p50 1690); web 918-1026; docs 137-153.

**Current critical path, mixed class** (representative run
[33359053839](https://github.com/joemccann/radon/actions/runs/33359053839),
226s): `Path filter` 7s (+1s queue) -> `pytest (scripts-rs)` 87s (+2s) ->
`pytest coverage ratchet` 13s (+2s) -> `Prestage VPS release` 17s (+2s) ->
`Deploy to VPS` 88s (+4s). Across the 15 after-runs the binding pytest shard
alternates between `scripts-npsz` (job p50 86s, pytest step 73s),
`scripts-jm` (81s / 65s), `scripts-rs` (71s / 55s, max 97s / 84s) and
`pytest (cloud al)` (97s / 84s, no ratchet behind it). The web gate closes at
~104-106s (slowest Vitest shard p50 74s + coverage merge 9s) and the node image
at ~95-110s (job 78s p50 after secret-scan), so both become the wall as soon as
the python gate drops below ~105s.

**Deploy job breakdown** (fast run 88s): ssh + job fetch 4s, runner/recover/sync
3s, deploy.sh stale-tip fetch 3s, stop-clean + activate 6s, `restart-managed`
16s, gates 1s, fixed 40s stability window, `sync-scheduled-units` 8s, finalize
2s. Three of 15 after-runs took 123-150s: +60s from `wait_for_gateway_ready`
(`cloud/scripts/deploy.sh:1204-1218`, 12 x 5s) while the broker reported
`auth_state=unreachable, upstream_dead=true` (IB nightly/weekend reset). That
wait is the pre-teardown relay-ordering guard; an early exit would weaken it
and is rejected under rail 9.

**Standing sweeps**: no new serialized `needs` edge; shard union contracts
green; no duplicate checkout/install on the critical path (setup overhead per
shard ~9s, all cache hits; `Path filter` full-history fetch costs 0.3s over
shallow and is load-bearing for the 30-green lookback); no unstable cache key;
node image 737MB compressed / 26 layers, per-push fresh layers 29MB, second tag
reuses blobs (0.3s); prepull 10s; `actions/cache@v4.2.3` is a node20 action
running under forced node24 (hygiene, not latency; not in
`cloud/tests/test_actions_node24.py` NODE24_PINS); `.prestage` runner dirs
never match `RUNNER_NAME` in `prune-deploy-runners.py:14` so they accumulate
(reliability note, not latency).

#### CIP-001 - python test gate tail: duration-balanced pytest shards + xdist on the cloud shards - SELECTED

- Evidence: `.github/workflows/ci.yml:295-316` letter-glob shards;
  `ci.yml:521` runs the cloud shards serially (`python -m pytest ... -q -rs
  --durations=25`, no `-n`) while `pytest-xdist==3.8.0` is already installed
  from `requirements-dev.txt`. Job 99386754211 (`cloud al`): 765 passed in
  91.2s serial, top-25 = 55s (`test_ib_gateway_control.py` 18.2s,
  `test_deploy_corrections.py` 17.1s, `test_bootstrap_control_plane.py`
  15.3s). Job 99386754867 (`scripts-jm`): 794 passed in 64.7s, of which one
  test burns a real 40.0s
  (`scripts/tests/test_menthorq_dashboard_bootstrap.py:270`
  `test_expired_session_payload_is_rejected` stubs `wait_for_timeout` to
  return instantly while `scripts/clients/menthorq_dashboard_client.py:436,522`
  spins on `time.monotonic()` for the full
  `REQUEST_PATH_AUTH_BUDGET_SECONDS=40.0`) and `test_leap_garch_no_duplicate_scan.py`
  sleeps 2 x 10s. Job 99386754684 (`scripts-npsz`): 1463 passed in 72.8s;
  `test_vixcor.py` and `test_weekend_wrapper_self_rewrite.py` are files #60 and
  #73 of 78 so `--dist loadfile` starts them last. Job 99386754761
  (`scripts-rs`): 1024 passed in 70.7s; `test_rel137_weekend_wrapper_survivability.py`
  is a 45.7s serial floor (real subprocess timeout/SIGKILL drills; leave it).
- Hypothesis: (a) run cloud `al`/`mz` with `-n auto --dist loadfile` (keep
  `edge` serial: it is the wall-clock Caddy mechanism shard), (b) re-partition
  the scripts shards so the heavy file leads its shard's collection order and
  no shard exceeds the rel137 floor, (c) make the menthorq expired-session test
  deadline-injected so it exits in <1s while the production 40s budget stays
  covered by the existing budget assertions. Predicted python gate: max shard
  job ~65-69s + ratchet ~18s = ~85-90s (from 123s), which makes the web gate
  (~106s) the wall: predicted mixed p50 238s -> ~218-222s (-16 to -20s, -7 to
  -8%), p95 269s -> ~250s. Not enough alone to clear the 10% bar; it is the
  first of a three-step stack (CIP-002 node image, CIP-003 Vitest gate) and
  its effect on each shard is separately measurable from job timestamps.
- Shard count unchanged (10 + 3); runner-seconds change ~-90s per mixed run
  (cloud al 97 -> ~45s, jm 81 -> ~40s) = about -5%.
- Affected paths: `.github/workflows/ci.yml` (`py-tests` matrix rows, cloud
  run line), `scripts/tests/test_ci_deploy_concurrency.py:310-328` (pinned
  shard names; union test re-derives), `scripts/tests/test_menthorq_dashboard_bootstrap.py`.
  `DOCS_CONTRACT_BASE` fetch-depth pin at `ci.yml:326` (`scripts-df`) unchanged.
- Safety: recursive union == inventory contract must stay green
  (`test_pytest_shard_union_equals_recursive_collection`,
  `test_cloud_shard_union_equals_recursive_collection`); no test removed,
  skipped or deselected; coverage combine unchanged (`--expect-shards` is the
  Vitest count, untouched). Risk: xdist on cloud may surface state leaks
  (`test_deploy_corrections.py::TestRootHelper` process-group kills); the PR's
  own `pull_request` run exercises the cloud shards before merge.
- Revert trigger: any cloud/scripts shard flake attributable to xdist in the
  first five main runs, or a python gate p50 that does not drop below 105s.
- Validation: five comparable mixed warm after-runs vs the 15 before-runs
  above; per-shard job wall from `gh api .../runs/<id>/jobs`.

#### CIP-002 - node image: `COPY scripts/` invalidates the Next build on python-only pushes - DEFERRED (next)

`docker/app/Dockerfile.node:61-62,79`: `COPY scripts/ ./scripts` precedes `bun
run build`, so a scripts-only push (47 of 167 pushes in the last 7 days) pays
the 37s dependency-layer unpack + 23s Turbopack build for a 1.7MB layer (run
33356840635 node job 82s vs 16-19s on runs where neither tree changed). The
build reads only `scripts/config/market_holidays.json`
(`web/lib/serviceHealthWindows.ts:14`); `@tools` imports are type-only. Move
`scripts/` after the build (`COPY --link --chown`), copy the one JSON before
it. Saves ~60s of node-job wall on ~28% of pushes; ownership of
`/home/radon` under `--link` needs an image-level check;
`cloud/tests/test_app_images.py` ordering assertions to add. Becomes
critical-path-relevant once CIP-001 lands.

#### CIP-003 - Vitest gate (~106s) - DEFERRED

Eight shards p50 63-74s (shard 5 slowest), `--shard` is file-count balanced;
exec 53s of a 69s job, `import 43s / environment 44s / setup 28s` per shard
report. Options: duration-aware shard assignment or +2 shards (+~30
runner-seconds). Measure after CIP-001 exposes it as the wall.

#### CIP-004 - deploy tail: `sync-scheduled-units` 7-8s and duplicate job-level fetch 2-3s - DEFERRED

`cloud/scripts/deploy-root-helper.sh:1137-1233` spawns ~300 processes (per-unit
`git cat-file` + 2 x sha256sum over 96 allowlisted units) after the green
marker; batch with `git cat-file --batch` keeping every check. Deploy job
`git -C ~/radon fetch --prune origin main` (`ci.yml:913`) can be conditional
on `git cat-file -e "$SHA^{commit}"` (deploy.sh:1685 refetches and rejects a
non-tip). Together ~8-10s p50; root-helper edits ship via
`sync-control-plane`.

#### Rejected / no-change

- Gateway-wait early exit: weakens the pre-teardown ordering guard (rail 9).
  Zero-risk follow-up is to log the observed `auth_state/port_listening/
  upstream_dead` per attempt so p95 waits are classifiable.
- Dependency/cache lane: every install step is at floor (uv cache hit, 81
  wheels in 2s; bun cache 225MB restore 4s); shallow `Path filter` checkout
  saves 0.3s and weakens the green lookback; py-coverage 4s is source parsing,
  not output. No candidate above ~1s.
- Image compression / mediatype / Turbopack persistent cache: <=5s net, would
  rewrite 26 layer digests or add experimental flags.

Outcome for tonight: `VALIDATING` pending remediate (CIP-001). Residual
bottleneck after CIP-001: web gate ~106s and node image ~95-110s in parallel,
then the fixed ~88s deploy (40s of it the stability window).

### 2026-08-31 - remediate - CIP-001 implemented - branch `ci-performance/2026-08-31`

**Pre-edit record.** Baseline: the 15 mixed warm after-runs in the audit table
(p50 238s / p95 269s; python gate p50 123s = slowest scripts shard job ~87s +
2s hop + ratchet ~13-18s; `cloud al` job 97s with no ratchet behind it).
Critical path: `Path filter` -> slowest pytest shard -> `pytest coverage
ratchet` -> `Prestage VPS release` -> `Deploy to VPS`. Hypothesis: three
independent, separately measurable cuts to the python gate tail: (a) xdist on
cloud `al`/`mz`, (b) lead the measured wall-floor modules in the scripts
shards, (c) deadline-inject the one test that burns a real 40s. Expected:
python gate 123s -> ~85-90s, mixed p50 238s -> ~218-222s (-7 to -8%), the web
gate (~106s) becomes the wall. Affected paths: `.github/workflows/ci.yml`,
`scripts/tests/test_ci_deploy_concurrency.py`,
`scripts/tests/test_menthorq_dashboard_bootstrap.py`,
`scripts/tests/test_menthorq_bootstrap_deadline.py`. Revert trigger: a cloud
`al`/`mz` failure attributable to worker contention in the first five `main`
runs, or a python gate p50 that stays above 105s.

**Change.**

- `ci.yml` `cloud-tests`: new matrix key `xdist` (`-n auto --dist loadfile`
  on `al` and `mz`, empty on `edge`) word-split into the run line. `edge`
  stays serial (Caddy wall-clock mechanism). `al`'s only other caddy spawner,
  `test_caddyfile.py::TestRestartWindowMechanism`, runs `admin off` on
  ephemeral ports and `loadfile` keeps the module on one worker.
  `test_deploy_corrections.py` kill-groups target children started with
  `start_new_session=True` / their own recorded pgid, never the worker's.
- `ci.yml` `py-tests`: `scripts-jm`, `scripts-npsz`, `scripts-rs` name their
  measured wall-floor modules ahead of the letter glob (pytest de-duplicates
  the glob hit; `--collect-only` counts identical: jm 795, npsz 1464, rs
  1024; first collected id is the lead in all three). Shard names, count (10),
  globs, `DOCS_CONTRACT_BASE` fetch-depth pin and coverage combine unchanged.
- `test_menthorq_dashboard_bootstrap.py::test_expired_session_payload_is_rejected`:
  the fake page's `wait_for_timeout` returns instantly, so the session poll
  spun on `time.monotonic()` for the full 40.0s budget. It now monkeypatches
  `REQUEST_PATH_AUTH_BUDGET_SECONDS` to 0.5 for that test only and asserts the
  poll exits in < 5s. `test_menthorq_bootstrap_deadline.py` pins the module
  default `== 40.0` so the override can never become the production value;
  the existing `< 50` proxy-fit and total-deadline contracts are untouched.

**Contracts (red -> green).**

- New `test_heavy_pytest_modules_lead_their_shard` (pins
  `PYTEST_SHARD_LEAD_MODULES`, asserts each lead exists on disk and matches
  its own shard's glob so a lead can only reorder, never move, a module) and
  `test_cloud_shards_parallelise_except_the_wall_clock_edge_shard`: both
  failed on the pre-change workflow (`KeyError: 'xdist'`, lead order), pass
  after.
- `_partition` in `test_pytest_filename_shards_partition_scripts_tests` now
  counts overlap per shard ROW instead of per token (a same-row lead + glob
  is one shard; the fixture test gains the two-row double-run case that must
  still red). Recursive-union contracts
  `test_pytest_shard_union_equals_recursive_collection` /
  `test_cloud_shard_union_equals_recursive_collection` unchanged and green.
- Baseline red for (c): `7 passed in 40.20s`, `40.00s call
  test_expired_session_payload_is_rejected`. After: 41 menthorq tests in
  0.89s, that test 0.50s.
- Focused: `test_ci_deploy_concurrency.py` + `test_ci_gate_integrity.py` +
  `test_path_filter.py` = 69 passed; `cloud/tests/test_app_images.py` +
  `test_actions_node24.py` = 40 passed. YAML parses; every cloud matrix row
  dry-run through the real step script (mapfile shim on bash 3.2): `al` 26
  files + xdist flags with the edge module omitted, `edge` 1 file serial, `mz`
  17 files + xdist flags; `bash -n` clean.

**Local xdist evidence (diagnostic only; Mac mini at load 6-14 with three
other nightly loops running).** `cloud mz` under `-n 4 --dist loadfile`: 744
passed in 61.8s. `cloud al` under `-n 4`, two runs: 723/725 passed, 38/36
failed, 35 of them identical serially (`operator-radon.sh: line 266:
mapfile: command not found`, macOS bash 3.2 baseline; two supervisor tests
are serially flaky on macOS too). One test,
`test_ib_gateway_control.py::test_healthy_start_and_concurrent_stop_are_serialized`
(2.0s wait for the fake-docker inspect marker), failed in both loaded xdist
runs and passed serially and when its module ran alone under `-n 4`: a
cross-worker CPU-contention sensitivity, not an xdist ordering defect. Its
budget was NOT loosened (rail 6). It is the named revert trigger; the PR's
own `pull_request` run is the first Linux sample.

**Full local gate (serial, this tree).** ac 1825, df 1283, i 816, gh 401, jm 795, npsz 1463, rs 1024, daemons 772, rest-api 786, rest 346 passed (0 failed); cloud mz 744, edge 30 passed; cloud al 725 passed + 35 macOS-only baseline failures (`mapfile` on bash 3.2, identical on the unchanged tree) + the contention-sensitive marker-wait test noted below.

**Runner-seconds.** Shard count unchanged (10 + 3). Expected -80 to -100s per
mixed run (`cloud al` 97 -> ~45s job, `scripts-jm` 81 -> ~40s), about -5%.

**Residual bottleneck after CIP-001.** Web gate ~106s (8 Vitest shards p50
63-74s + coverage merge) in parallel with the node image ~95-110s, then the
fixed ~88s deploy (40s stability window). Next: CIP-002 (node image
`scripts/` copy boundary), then CIP-003 (Vitest shard balance).

PR: https://github.com/joemccann/radon/pull/211 (commit is the branch tip carrying `CIP-001` in its subject).

Outcome: `VALIDATING` (0 of 5 comparable after-runs; human merge required).

**First Linux sample - PR run
[33370066924](https://github.com/joemccann/radon/actions/runs/33370066924)
(`pull_request`, `a0b3b178`, warm cache, n=1; not a production run, not an
after-sample).** Every pytest job green with the same inventories. Per-shard
pytest step, before (run 33359053839) -> now:

| Shard | Before | Now | Read |
|---|---|---|---|
| `cloud al` | 91.2s (job 97s) | 29.9s (job 45s), 765 passed 2 skipped | (a) confirmed; the contention-sensitive marker-wait test passed |
| `cloud mz` | 17.4s (job 21s) | 10.0s (job 21s) | (a) confirmed, off the path |
| `scripts-jm` | 64.7s (job 81s) | 41.3s (job 59s) | (c) confirmed, -23s |
| `scripts-npsz` | 72.8s (job 86s) | 73.7s (job 88s); top files unchanged (vixcor 23.2s, self_rewrite 20.3s) | (b) no effect: the shard is work-bound, W ~ 4 x 73s ~ 290s across 78 modules, so lead order cannot move the wall |
| `scripts-rs` | 70.7s (job 71s; before-window job range 71-97s) | 80.1s (job 97s) | (b) inconclusive at n=1 inside the shard's own noise band; also work-bound (W ~ 300s) |

Python gate authorization in this run: run created 07:49:19Z -> `pytest
coverage ratchet` completed 07:51:25Z = 126s (before p50 123s), bound by
`scripts-rs` 97s + 2s hop + 16s ratchet. Correction to the audit model: the
binding constraint on `npsz` and `rs` is total per-shard work divided by the
4 runner vCPUs, not the position of the 20-45s floor modules. (b) is
therefore `INSUFFICIENT_SAMPLE` and (a)/(c) are the measured cuts; CIP-001
as merged is expected to remove the `cloud al` and `scripts-jm` walls only,
leaving the mixed p50 roughly unchanged until the work-bound shards are
re-partitioned.

Unrelated in the same run: `Playwright P0-financial smoke (non-gating)` failed
at `bun install --frozen-lockfile` with `Fail extracting tarball for "next"`
(registry transient; the job is non-gating and did not run on the last six
`main` runs). Re-run requested for a clean PR check.

**Next safest candidate - CIP-005 (supersedes the (b) part of CIP-001):**
re-partition `scripts-npsz` / `scripts-rs` by measured per-module work into
the light shards (`scripts-gh` 16.7s, `rest` 12.6s, `scripts-daemons` 19.3s,
`rest-api` 19.5s, `scripts-ac` 28.8s) without changing shard count. Needs
per-module work on Linux: `--durations=25` truncates it and local Mac mini
profiles are contention-distorted (self_rewrite 488s locally vs 20s in CI).
Cheapest evidence: one PR-branch run with `--durations=0` on the two shards
(log-only, no workflow change on `main`), or a `--junitxml` artifact from
`py-tests`. Target: every scripts shard <= ~55s pytest step, python gate
<= ~85s, which makes the web gate (~106s) the wall as originally predicted.

### 2026-09-01 - audit - branch `ci-performance/2026-09-01`

- Audited range: `39bf6f5e..b1c0008a` (7 commits: PRs #210-#216). Runner
  state: dedicated clone `~/radon-weekend/radon-ci-performance`, lock
  `.weekend-runner.lock` owned by this cycle's wrapper (pid 31517), clean
  tree at `b1c0008a`, no orphaned stash, Mac mini load 6.1 (three sibling
  loops running; local timings diagnostic only).
- Changed CI/build/deploy surfaces in range: `.github/workflows/ci.yml`
  (+23/-4: CIP-001 xdist/lead modules, `changes` job `timeout-minutes: 5`
  R-509), `scripts/ci/path_filter.py` (+71: 60s bound on the green-run
  lookback; REL-179 routes `CLAUDE.md`/`AGENTS.md`/`SKILL.md` edits fail-CLOSED
  to both gates and test-referenced `.md` files to their focused modules),
  `cloud/scripts/{drift_audit.py,ib-gateway-control.sh,ib-gateway-remote-certs.sh}`,
  `cloud/.gitleaks.toml` (+18, allowlist repair). No Dockerfile, action pin,
  `needs:` edge, timeout, health wait or rollback path changed; every `uses:`
  in `ci.yml` / `app-images.yml` is still a 40-char SHA. Test inventory:
  +30 files / +2519 lines across `scripts/tests`, `cloud/tests`, `web/tests`.
- Gate closure re-verified on `origin/main`: `test_ci_deploy_concurrency.py`
  + `test_ci_gate_integrity.py` + `test_path_filter.py` = 78 passed (was 69;
  the range added 9 path-filter contracts). All 14 gate jobs remain in
  `deploy.needs` and in the `if:` expression; `branches/main/protection` still
  carries `enforce_admins` and no `required_status_checks` (unchanged; the
  workflow `needs` closure is the gate). Environment `Production`: branch
  policy only, no reviewer rule.

**Samples (last 30 `push` runs of `ci.yml` on `main`, 2026-08-30T05:31Z ..
2026-09-01T01:57Z; 20 success, 8 failure, 2 cancelled; queue delay 2-4s on
every run, no degraded run).**

| Class / cache | n | p50 | p95 | min-max | Notes |
|---|---|---|---|---|---|
| mixed, warm | 15 | 238s | 274s | 214-305s | 14 before CIP-001 merge + 1 after |
| web, warm | 3 | 212s | 282s | 206-282s | 282s run had a 60s gateway wait |
| docs, warm | 2 | 134s | 141s | 127-141s | |
| python, warm | 0 | - | - | - | |

Runner-seconds per mixed run p50 ~1690 (free plan, billable 0); latest
mixed run 1759 (the `scripts-i` shard grew, see below).

**Reliability record (not performance).** Five consecutive `main` runs failed
between 13:18Z and 15:46Z on 2026-08-31 (33396202710, 33396538584 = the
CIP-001 merge, 33396577585, 33407177442, 33410378860): all five at `Secret
scan (gitleaks)` on a `generic-api-key` hit in
`scripts/tests/test_rel180_loop_launchers.py` (fixture `.env` literal,
introduced by #210's range; allowlisted in `cloud/.gitleaks.toml` by
32318ae4 with `test_gitleaks_policy.py`), plus three merge-collision test
failures in 33410378860 (`scripts-npsz`, `scripts-rs`, `rest-api`). No
production deploy for 11h 10m (39bf6f5e 05:19Z -> 32318ae4 16:35Z). Not
caused by CIP-001: the CIP-001 run's own test jobs were cancelled by the next
push's per-shard `cancel-in-progress` groups, as designed.

**CIP-001 status: `INSUFFICIENT_SAMPLE` (1 of 5 comparable mixed after-runs).**
The one after-run, 33414421566, took 305s (deploy 139s, see the 59s gap
below), so the mixed p50 is unchanged at 238s. The shard-level effect is
confirmed on all four post-merge Linux `main` runs (33396577585, 33407177442,
33410378860, 33414421566; the failed runs still ran the shards to completion):

| Shard | before step p50 (n=15) | after step p50 (n=4) | Read |
|---|---|---|---|
| `cloud al` | 84s (job 97s) | 34s (job 47s) | (a) confirmed |
| `cloud mz` | 18s | 10s | (a) confirmed, off path |
| `scripts-jm` | 65s (job 80s) | 46s (job 60s) | (c) confirmed |
| `scripts-npsz` | 73s (job 86s) | 76s (job 90s) | (b) no effect, work-bound |
| `scripts-rs` | 63s (job 76s, max 99s) | 80s (job 94s, max 106s) | (b) no effect; grew with new `test_s*`/`test_r*` modules |
| `scripts-i` | 27s (max 48s) | 54s (job 68s) | grew ~+27s in range (new `test_i*` modules) |

Python gate authorization (run created -> `pytest coverage ratchet` done):
after-runs 129s, 134s, 141s, 129s vs before p50 123s. The gate is
`scripts-rs` job (94s p50) + 2s hop + ratchet 20s. Web gate p50 104s
(slowest Vitest job p50 78s + hop + ratchet 8s). The revert trigger
("python gate p50 > 105s") is technically hit but by the work-bound shards
CIP-001 (b) could never move, not by (a)/(c), which removed 50s and 20s of
work from their shards with zero flake in four Linux runs; no revert.

**Critical path, mixed (33414421566, 305s):** `Path filter` 8s -> `pytest
(scripts-rs)` 92s -> `pytest coverage ratchet` 20s -> auth at 129s ->
`Prestage VPS release` 24s -> `Deploy to VPS` 145s (of which a 59s silent
gap, below) -> 305s. **Critical path, web (33460698950, 206s):** `Path
filter` 8s -> `Vitest (shard 4/8)` 72s -> `Vitest coverage ratchet` 8s ->
auth at 95s (node image done at 94s: co-critical for web-only runs) ->
prestage 18s -> deploy 86s -> 206s.

**Deploy decomposition (normal, 33460698950, job 86s):** SSH + runner
extract + recover-only pass 6s; `sync-control-plane` 3s; preflight +
`deploy.sh` fetch of origin/main 4s (the ci.yml step already fetched: CIP-004
duplicate); prestaged release reuse + exact image pair verify <1s; gateway
ready + python env check 5s; `stop-clean` + checkout + `restart-managed`
15s; post-deploy gate <1s; stability window 40s (fixed); `sync-scheduled-units`
7s (CIP-004); edge config + prune + SSH close 4s.

**Deploy p95 drivers (4 of 20 successful deploys >= 123s).** 33342589109 and
33359662191: `wait_for_gateway_ready` ran all 12 attempts (60s, rail 9,
gateway not authenticated); 33414421566: a 59s silent gap between `IB gateway
data plane ready` 16:32:50 and `HEAD is now at 32318ae4` 16:33:49, i.e.
inside `stop_services_for_transition` (`sudo radon-deploy-root stop-clean`)
or the checkout in `activate_staged_release` (`deploy.sh:1027,1225-1236`);
normal runs take 5s here and neither step logs a duration. 33336928809:
worktree build 37s because no prestaged release existed (`Seeded web/.next`
path). Hypothesis for the 59s: a unit whose stop waited on its
`TimeoutStopSec` after 11h without a deploy; unverifiable from the log.

**Standing sweeps.** No new serialized `needs` edge; no duplicate checkout /
install added; caches at floor (uv hit, bun 225MB restore ~6s); node image
warm 60-62s (cold 250-340s, none in window); prepull 6-7s; no `latest` tag
fallback; path filter fail-closed strengthened (REL-179); Vitest shard
imbalance unchanged (step p50 48-59s, slowest per run p50 78s job).

#### CIP-005 - re-partition the work-bound `scripts-rs` / `scripts-npsz` shards by measured per-module work, with a durations instrument - SELECTED

- Evidence: `ci.yml:311-316` letter globs; `scripts-rs` step 74-89s across
  the four post-merge runs (1080-1089 tests; `--durations=25` top files:
  `test_rel137_weekend_wrapper_survivability.py` 45.3s serial floor,
  `test_run_flow_refresh_wrapper.py` 11.8s, `test_run_portfolio_refresh_retry.py`
  11.1s, `test_run_signals_refresh_wrapper.py` 9.6s, `test_robinhood_priority.py`
  9.0s, `test_robinhood_client.py` 4.0s; top-25 sum 93s of ~300s total
  work), `scripts-npsz` step 69-76s (1472-1486 tests; `test_vixcor.py`
  22.3s, `test_weekend_wrapper_self_rewrite.py` 20.3s, `test_path_filter.py`
  6.0s; top-25 sum 51s of ~290s). Light shards with headroom: `scripts-gh`
  18s step, `rest` 13s, `scripts-daemons` 21s, `rest-api` 30s, `scripts-df`
  32s, `scripts-ac` 36s. `--durations=25` covers under a third of each
  shard's work, so the remaining ~200s per shard is invisible; last night's
  lesson says do not re-partition on that.
- Hypothesis: (1) instrument first: add `--junitxml` to the `py-tests` run
  line and ship the XML inside the existing `pytest-coverage-<shard>`
  artifact (same upload step, +~50KB, 0s on the critical path; retention 3
  days); the PR's own `pull_request` run then yields exact per-module work
  on Linux for all ten shards. (2) Move whole module groups by bash glob
  negation, keeping ten shards and the recursive-union contract: `test_ru*.py`
  (~33s) to `rest`, `test_ro*.py` (~13s) to `scripts-gh`, `test_vi*.py` and
  `test_we*.py` (~50s) to `scripts-daemons` / `rest-api`, and whichever
  further modules the junit data shows are needed to bring every scripts
  shard to <= ~60s step (`test_r[!ou]*.py test_s*.py`, `test_v[!i]*.py
  test_w[!e]*.py` style rows; `fnmatch` in `_partition` and `glob` in
  `_expand_shard_paths` both honour `[!x]`). Predicted python gate 129s ->
  ~97-101s (slowest scripts job ~75-79s + 2s + 20s), which puts the web gate
  (104s) on the wall: mixed p50 238s -> ~215-220s (-18 to -23s, -8 to -10%),
  p95 274s -> ~255s. Borderline for the 10% bar alone; with CIP-004 (-8 to
  -10s on every class) it clears it. Each shard's effect is separately
  measurable from job timestamps.
- Shard count unchanged (10 + 3); runner-seconds ~0 (work moves, no new
  job); junit adds <1s per shard.
- Affected paths: `.github/workflows/ci.yml` (`py-tests` matrix rows, run
  line, upload path), `scripts/tests/test_ci_deploy_concurrency.py`
  (`test_pytest_shards_then_combines_coverage_ratchet` pins `upload.path ==
  ".coverage"`; `PYTEST_SHARD_LEAD_MODULES` names the lead modules that move
  with their glob; the per-row overlap guard and both union contracts are the
  safety net), `scripts/ci/merge_vitest_coverage.py` untouched, `py-coverage`
  `find -name .coverage` untouched.
- Safety: no test removed, skipped or deselected; union == recursive
  inventory contracts stay green; coverage combine reads `.coverage` by name
  so a sibling XML in the artifact cannot change the ratchet;
  `DOCS_CONTRACT_BASE` fetch-depth pin (`scripts-df`) untouched. Risk: a
  moved module that depends on shard-local state (none of the candidates
  share fixtures across files; `loadfile` keeps each module on one worker).
- Revert trigger: any moved module failing on its new shard in the first
  five `main` runs, or `scripts-rs`/`npsz` step p50 not dropping below 65s.
- Validation: five comparable mixed warm after-runs vs the 15 before-runs
  above; per-shard job wall + junit per-module sums from
  `gh api .../runs/<id>/jobs` and the artifacts.

#### CIP-004 - deploy tail (`sync-scheduled-units` 7s + duplicate fetch 3-4s) - DEFERRED (second)

Unchanged from 2026-08-31; measured again tonight at 7s + 4s on 33460698950.
On every class's critical path; root-helper edit ships via
`sync-control-plane`. Next after CIP-005.

#### CIP-006 - deploy p95: silent 59s `stop-clean`/checkout gap and 60s gateway wait are unattributable from the log - DEFERRED (observability only)

`deploy.sh` logs nothing between `IB gateway data plane ready` and `HEAD is
now at` (`deploy.sh:1225-1236` -> root helper `stop-clean` ->
`activate_staged_release`), and `wait_for_gateway_ready` logs neither
`auth_state` nor `port_listening` per attempt. Log the per-unit stop
duration and the observed gateway fields; no wait shortened (rail 9). Worth
~0s p50, but it is the only way to classify the 4/20 slow deploys.

#### CIP-002 (node image `scripts/` copy boundary) / CIP-003 (Vitest balance) - DEFERRED

Node image (94s from run start) is co-critical only for web-only runs (3 of
20); in mixed runs it finishes ~35s before the python gate. Vitest slowest
job p50 78s vs shard p50 67-70s: ~8-10s of imbalance, becomes the wall only
after CIP-005 lands.

#### Rejected / no-change

- Gateway-wait early exit (rail 9) and a shorter stability window (rail 9):
  never.
- Dropping the `py-coverage` barrier VM (20s hop) to a check inside the
  slowest shard: the ratchet must see all ten data files; T-160.
- Increasing to 11 scripts shards: +35-45 runner-seconds per run for the
  same effect CIP-005 gets by moving work into shards with 40-60s of
  headroom.

Outcome for tonight: `VALIDATING` pending remediate (CIP-005). CIP-001
remains `INSUFFICIENT_SAMPLE` (1/5 mixed after-runs; shard effects
confirmed n=4). Residual bottleneck after CIP-005: web gate ~104s in
parallel with the python gate ~100s, then prestage ~18s + deploy ~86s (40s
fixed), with CIP-004 the next cut.

### 2026-09-02 - audit - branch `ci-performance/2026-09-02`

- Audited range: `b1c0008a..db25990d` (25 commits: PRs #217-#239 plus three
  direct fixes). Runner state: dedicated clone
  `~/radon-weekend/radon-ci-performance`, exclusive lock
  `/tmp/radon-ci-performance.lock` owned by this cycle, clean tree at
  `db25990d`, no orphaned stash.
- Changed CI/build/deploy surfaces in range: `.github/workflows/ci.yml`
  (+76/-15 across #217 CIP-005 instrument, #224 docs-ownership gate repair,
  #229 PR-output formatter, #230 safety interlocks),
  `cloud/scripts/setup-vps.sh` (+3), `test_ci_deploy_concurrency.py` (+9),
  `test_path_filter.py` (+1). Range diff has NO `needs:`, `uses:`, `timeout`,
  `continue-on-error` or `if:` gate-relevant change; all action pins remain
  40-char SHAs. Gate closure re-verified on `origin/main`:
  `test_ci_deploy_concurrency.py` + `test_ci_gate_integrity.py` +
  `test_path_filter.py` = 78 passed (matches last night).
- CIP-005 stage 1 (junitxml instrument) merged 12:26Z as `5664cb3c` (#217);
  the re-partition was deliberately staged behind the junit data, so no gate
  movement was expected or observed. The instrument works: all ten
  `pytest-coverage-<shard>` artifacts on run 33598078630 carry
  `pytest-junit.xml`.

**Samples (25 `push` runs on `main` since last audit, 2026-09-01T09:44Z ..
2026-09-02T06:15Z; 19 success, 5 failure, 1 cancelled; queue delay 2-4s).**

| Class / cache | n | p50 | p95 | min-max | Notes |
|---|---|---|---|---|---|
| mixed, warm | 17 | 255s | ~343s | 235-344s | all post-CIP-001; 15 post-CIP-005-stage-1 |
| web, warm | 2 | 267s | - | 231-303s | 303s run: node image 129s cold-ish layer |
| docs, warm | 0 | - | - | - | |

Decomposition of the mixed set: gate-auth (all required gates done) p50 135s
(126-160s, stable); deploy job p50 94s but p95 ~180s. **The apparent total
p50 regression (238s -> 255s) is entirely deploy-side: 7 of 20 successful
deploys ran 113-182s against an 84-96s floor.** Decoded logs for the 182s
(job 99995952645), 149s (100142669277) and 145s (100071713121) deploys show
each burned the full bounded 60s `wait_for_gateway_ready` ("Gateway not
ready (attempt 1/12)" at +12s, `HEAD is now at` at +77s; rail 9, wait
preserved); the 182s run additionally lost ~90s after `Scheduled units match`
to a "known-good caddy reload reconciliation also failed" retry path. The
slow deploys cluster behind back-to-back merges (19:26-20:14Z, 23:44-23:55Z,
05:59Z) - consistent with each deploy's restart leaving the gateway
data-plane not-ready for the next deploy minutes later. Every deploy log also
prints "install-units: ignoring malformed manifest line" x6 (benign-looking,
unattributed; noted for CIP-006).

**Critical path, fast mixed (33598078630, 235s):** `Path filter` 8s ->
`pytest (scripts-rs)` 99s job (ends +112s) -> `pytest coverage ratchet` 18s
(ends +133s = gate auth) -> `Prestage VPS release` 12s -> `Deploy to VPS`
84s -> 235s. Web gate ends +109s: the python gate is the wall by ~24s on
every mixed run.

**Exact per-module work (junit, run 33598078630, Linux).** Shard work totals:
`scripts-npsz` 157s, `scripts-rs` 115s, `scripts-i` 61s, `scripts-ac` 34s,
`scripts-jm` 33s, `rest-api` 30s, `scripts-df` 23s, `scripts-daemons` 14s,
`scripts-gh` 6s, `rest` 3s (total 476s; job wall = ~22-25s setup + makespan
+ upload). Serial floors (loadfile keeps a module on one worker):
`test_vixcor` 50.4s, `test_rel137_weekend_wrapper_survivability` 47.2s,
`test_weekend_subscription_only` 36.5s, `test_weekend_wrapper_self_rewrite`
29.3s, `test_ib_gateway_remote_serve` 28.4s, `test_leap_garch_no_duplicate_scan`
21.3s, `test_ib_gateway_remote` 20.2s. Movable bulk: `test_we*` in npsz
~72s over 7 files; `test_ru*` in rs ~39s over 6 files; `test_ro*` in rs
13.5s over 2 files. `--durations=25` had covered <1/3 of this; the junit
data settles the 2026-08-31 work-bound-vs-tail-bound question: npsz and rs
are BOTH - big movable bulk plus one ~50s floor each.

#### CIP-005 stage 2 - move `test_we*` out of npsz and `test_ro*`/`test_ru*` out of rs - SELECTED

- Hypothesis: with floors at 50.4s (vixcor, stays in npsz) and 47.2s
  (rel137, stays in rs), the best achievable slowest scripts makespan is
  ~52s. Moves: `test_we*.py` (~72s work) -> `scripts-gh` (6s work, job 28s);
  `test_ru*.py` (~39s) -> `rest` (3s, job 28s); `test_ro*.py` (13.5s) ->
  `scripts-daemons` (14s, job 34s). New globs stay letter-expressible:
  npsz drops `test_we*` via `test_[t-v]*.py test_w[!e]*.py test_[x-z]*.py`;
  rs becomes `test_r[!ou]*.py test_s*.py` (rel137 = `test_re…` stays; both
  `fnmatch` and shell `[!x]` semantics already proven in the 09-01 plan).
  No `test_q*.py` exists; union contract remains fail-closed.
- Predicted: npsz work 157->85 (makespan ~52s, job ~77s from 95-118s); rs
  work 115->63 (makespan ~48s, job ~73s from 95-99s); gh job ~60s, rest
  ~40s, daemons ~36s; slowest scripts job ~77s, python gate ~133s ->
  ~110-115s; gate-auth ~135s -> ~110-113s (web gate 109s becomes co-wall).
  Mixed p50 -20 to -25s on the deploy-clean floor (235s -> ~212s). Clears
  10% + 15s against the deploy-clean before-set; deploy-noise runs excluded
  by class rules.
- Shard count unchanged (10); runner-seconds ~0 (work moves); no new job.
- Affected paths: `ci.yml` py-tests matrix rows (npsz, rs, gh, rest,
  daemons), `test_ci_deploy_concurrency.py` (lead-module pin
  `PYTEST_SHARD_LEAD_MODULES`: `test_weekend_subscription_only` leads gh;
  vixcor keeps leading npsz, rel137 keeps leading rs; per-row overlap guard
  and both union contracts are the safety net).
- Safety: no test removed/skipped/deselected; union == recursive inventory
  contract stays green; `DOCS_CONTRACT_BASE` fetch-depth pin (scripts-df)
  untouched; coverage combine (`find -name .coverage`) untouched. Risk:
  a moved module depending on shard-local state (candidates share no
  cross-file fixtures; `loadfile` keeps each module on one worker).
- Revert trigger: any moved module failing on its new shard in the first
  five `main` runs, or npsz/rs job p50 not dropping below 85s.
- Validation: five deploy-clean mixed warm after-runs vs the deploy-clean
  before-set (235,236,237,240,247,250,252,254 - n=8 available); per-shard
  job walls from `gh api .../runs/<id>/jobs`.

#### CIP-001 - REJECTED as a performance win; kept merged

n=17 mixed after-runs (>=5): total p50 255s vs 238s before fails every
acceptance bar, but the regression is attributable to the deploy gateway-wait
cluster, not the change: gate-auth p50 135s vs python gate 123-129s before
(within noise). The real delivered effect: `cloud al` job 97s -> 44-48s
(xdist), off the critical path, and a real 40.0s test burn removed. No gate
weakened, runner minutes flat, nothing to revert. Closed.

#### CIP-004 (deploy tail: `sync-scheduled-units` 7s + duplicate fetch) - DEFERRED (next after CIP-005 stage 2)

Measured again at ~7s + 4s on 33598078630. Unchanged plan.

#### CIP-006 - deploy p95 observability - DEFERRED, evidence grew

Now 7/20 deploys (was 4/20) hit the 60s gateway wait; the caddy
reconciliation retry (90s, one run) and the x6 "malformed manifest line"
warnings are new unattributed signals. Per-attempt `auth_state` +
`port_listening` logging and per-unit stop durations remain the ask; rail 9
forbids any wait change. Worth ~0s p50; explains ~all of current p95.

#### Reliability record (not performance)

5 failures in range: 33507703819 (#217 merge - non-gating Playwright smoke
only; deploy of `5664cb3c` still completed), 33531056589, 33563795226,
33574419366, 33577243449; 1 cancelled (33585420153, superseded by the next
push, as designed). Not performance samples.

Outcome for tonight: `VALIDATING` pending remediate (CIP-005 stage 2).
Residual bottleneck after stage 2: python gate ~110-115s and web gate ~109s
co-wall, then prestage + deploy 84-96s floor with a 60s gateway-wait p95
tail (CIP-006), with CIP-004 the next p50 cut.

### 2026-09-03 - audit - branch `ci-performance/2026-09-03`

- Audited range: `db25990d..0202e32d` (17 commits: PRs #240-#255 plus two
  direct pushes). Runner state: dedicated clone, exclusive lock
  `/tmp/radon-ci-performance.lock` owned by this cycle, clean tree, no
  orphaned stash.
- **CIP-005 stage 2 was selected on 09-02 but never implemented**: PR #241
  merged as the audit ledger only; `.github/workflows/ci.yml` and
  `test_ci_deploy_concurrency.py` are unchanged in the whole range (range
  has zero `.github/` diffs). The 09-02 remediate phase produced no ledger
  entry, no commit, and no PR - a silent remediate no-op. Stage 2 carries
  forward as tonight's remediate item unchanged.
- Changed CI/build/deploy surfaces: none. Changed test surfaces: 9 new
  python test files (notably `test_rel189_*` and `test_rel191_*` land in
  `scripts-rs`, adding work to the already-heaviest movable shard, and
  `test_iv_spread` lands in `scripts-i`). Union contract remains fail-closed;
  gate closure re-verified locally: 78 contract tests passed
  (`test_ci_deploy_concurrency` + `test_ci_gate_integrity` +
  `test_path_filter`).

**Samples (15 `push` runs on `main` in range, 2026-09-02T13:43Z ..
2026-09-02T23:34Z; 12 success, 1 failure, 2 cancelled; queue delay 2-4s).**

| Class / cache | n | p50 | p95 | min-max | Notes |
|---|---|---|---|---|---|
| mixed/py, warm | 11 | 267s | ~400s | 231-408s | 390s+408s runs follow back-to-back merges (gateway wait) |
| web, warm | 1 | 262s | - | - | 33667322880 |

**Critical path (33695685875, 252s, mixed warm):** `Path filter` 7s ->
`pytest (scripts-rs|scripts-npsz)` 98s (end +108) -> `pytest coverage
ratchet` 19s (end +130) -> `Prestage` 23s -> `Deploy to VPS` 89s -> 248s.
Identical shape to 09-02: the npsz/rs pair is still the python-gate wall,
web gate ends +85, exactly what stage 2 targets. Deploy tail cluster
(gateway wait) reproduced on 33682386903 (390s) and 33694683198 (408s),
both minutes after a prior deploy - CIP-006 evidence grows again.

#### CIP-005 stage 2 - RE-SELECTED for tonight's remediate

Plan, predicted savings, safety rails, revert trigger, and validation set
are unchanged from the 2026-09-02 entry (moves: `test_we*` -> scripts-gh,
`test_ru*` -> rest, `test_ro*` -> scripts-daemons; predicted gate-auth
~135s -> ~110-113s, deploy-clean mixed p50 -20 to -25s). The new
`test_rel18*/19*` files stay in `scripts-rs` by glob (`test_r[!ou]*.py`)
alongside rel137 - consistent with the plan.

#### CIP-004, CIP-006 - DEFERRED, unchanged plans

Outcome for tonight: `VALIDATING` pending remediate (CIP-005 stage 2).
Residual bottleneck after stage 2: python/web gate co-wall ~110s, then the
84-96s deploy floor with the 60s gateway-wait p95 tail (CIP-006).

#### Lesson

- 2026-09-03: a remediate phase can no-op silently (09-02 selected stage 2,
  wrapper posted phases, but no commit/PR/ledger entry ever appeared). The
  next audit must always diff `origin/main` for the previously selected
  change before assuming it merged - which tonight's step 2 caught.

### 2026-09-04 - audit - branch `ci-performance/2026-09-04`

- Audited range: `0202e32d..2b936ebc` (50 commits: PRs #256-#270 plus direct
  pushes). Runner state: dedicated clone (`.radon-weekend-runner` present),
  lock `/tmp/radon-ci-performance.lock` taken by this cycle, clean tree, no
  orphaned stash. `flock` is unavailable on macOS zsh here - the lock is the
  pid file plus the wrapper's own serialization.
- **CIP-005 stage 2 still has not landed - third consecutive silent remediate
  no-op.** PR #258 (the 09-03 audit) merged as ledger text only. The only
  `.github/workflows/ci.yml` diff in the whole 50-commit range is the security
  loop's caddy pin + sha512 verification (`dd81b66c`); the `py-tests` matrix
  rows are byte-identical to 09-01. Stage 2 carries forward again.
- Changed CI/build/deploy surfaces: `ci.yml` caddy install pinned to v2.11.4
  with checksum verification (rail 10 strengthened, not weakened; `GH_TOKEN`
  dropped from that step). `cloud/services/radon-mcp.service`,
  `radon-ib-gateway-remote.service`.
- Changed test surfaces: 35 new test files. 25 land in `scripts-rs`
  (`test_rel1xx/2xx`), 1 new `test_weekend_prune.py` lands in the `test_we*`
  group of `scripts-npsz`, 4 in `rest-api`, 5 in `cloud`. Both already-heaviest
  movable shards grew, which is exactly what stage 2 relieves.
- Gate closure re-verified locally: 78 contract tests passed
  (`test_ci_deploy_concurrency` + `test_ci_gate_integrity` + `test_path_filter`,
  8.44s). Every required gate remains inside the deploy dependency closure.

**Samples (13 successful `push` runs on `main` in range,
2026-09-03T13:20Z .. 2026-09-04T02:53Z; 6 failures, 2 cancelled excluded;
queue delay 2-4s, reported separately and not counted as a win).**

| Class / cache | n | p50 | p95 | min-max |
|---|---|---|---|---|
| mixed/py, warm | 13 | 271s | ~500s | 232-623s |

Prior window p50 was 267s (09-03) and 255s (09-02): flat, no drift, and no
merged perf change to attribute movement to. 33776679233 (623s) and
33786454504 (381s) are back-to-back-merge deploy-gateway-wait runs (CIP-006).

**Critical path (33830913939, 261s, mixed warm; identical shape on
33828589948 / 271s):**
`Path filter` 9s (+10) -> `pytest (scripts-npsz)` 119s (+131) ->
`pytest coverage ratchet` 21s (+155) -> `Prepull exact app images` 8s (+165)
-> `Prestage VPS release` 12s (+169) -> `Deploy to VPS` 86s (+259).

Every other gate finishes by +115: `scripts-rs` +115 (101s), Vitest tail
+101, `cloud edge` +93, node image +38. `scripts-npsz` alone is the wall and
is now 119-124s, up from the 95-118s band measured on 09-01/09-02 - the
shard grew as predicted when new modules landed.

#### CIP-005 stage 2 - RE-SELECTED (unchanged) for tonight's remediate

Moves, predicted savings, safety rails, revert trigger and validation set are
unchanged from the 2026-09-02 entry: `test_we*` -> `scripts-gh` (ends +51,
huge headroom), `test_ru*` -> `rest` (ends +44), `test_ro*` ->
`scripts-daemons` (ends +52). New glob shapes: npsz becomes
`test_[t-v]*.py test_w[!e]*.py test_[x-z]*.py`; rs becomes
`test_r[!ou]*.py test_s*.py`. The explicit lead-module pin
`scripts/tests/test_weekend_wrapper_self_rewrite.py` must move off the npsz
row with the glob, and `PYTEST_SHARD_LEAD_MODULES` in
`test_ci_deploy_concurrency.py` updated to match. `test_weekend_prune.py`
(new this range) rides the same move. Union contract stays fail-closed;
no test removed, skipped, deselected or reweighted.
- Predicted: npsz job 119s -> ~77-85s, rs 101s -> ~75-85s, coverage ratchet
  start pulled ~35-40s earlier; mixed warm p50 271s -> ~232-240s. Clears the
  10% + 15s bar. Shard count unchanged (10), runner-seconds ~flat.

#### CIP-004 (deploy tail: `sync-scheduled-units` + duplicate fetch) - DEFERRED

Unchanged plan. Deploy floor is now a stable 86-88s across all three sampled
runs, so this remains the next p50 cut after stage 2.

#### CIP-006 - deploy p95 observability - DEFERRED, evidence unchanged

2 of 13 successful runs in range carry the gateway-wait tail (623s, 381s),
both minutes after a prior deploy. Still ~0s p50, still ~all of p95.

#### Reliability record (not performance)

6 failures in range (33797295439, 33784525460, 33775920298, 33774024242,
33771071956, 33769343624, 33767456463), 2 cancelled (33767296903,
33767212158 - superseded pushes, as designed). Not performance samples.

Outcome for tonight: `VALIDATING` pending remediate (CIP-005 stage 2).
Residual bottleneck after stage 2: python/web gate co-wall ~100-110s, then
the 86-88s deploy floor (CIP-004) with the gateway-wait p95 tail (CIP-006).

#### Lesson

- 2026-09-04: the 09-03 lesson ("diff `origin/main` for the previously
  selected change before assuming it merged") fired again and caught a third
  no-op. Add the stronger rule: when an audit re-selects the SAME `CIP-###`
  for a third consecutive night, the audit must state the no-op explicitly in
  the PR body's Issue section so the operator sees the loop is not shipping,
  rather than burying it in the ledger.

### 2026-09-04 - remediate - branch `ci-performance/2026-09-04`

- **CIP-005 stage 2 IMPLEMENTED** (first time after three consecutive silent
  no-ops on 09-02, 09-03 and the 09-04 audit's carry-forward).
- Changed files: `.github/workflows/ci.yml` (py-tests matrix rows
  `scripts-gh`, `scripts-npsz`, `scripts-rs`, `scripts-daemons`, `rest`),
  `scripts/tests/test_ci_deploy_concurrency.py`
  (`PYTEST_SHARD_LEAD_MODULES`).
- Moves: `test_we*` npsz -> `scripts-gh` (8 modules, gh ended +51 with
  headroom); `test_ru*` rs -> `rest` (6 modules, rest ended +44);
  `test_ro*` rs -> `scripts-daemons` (2 modules, daemons ended +52).
  New globs: npsz `test_[n-p]*.py test_[t-v]*.py test_w[!e]*.py
  test_[x-z]*.py`; rs `test_r[!ou]*.py test_s*.py`. Lead pins follow their
  modules: `test_weekend_wrapper_self_rewrite.py` now leads `scripts-gh`,
  the three `test_run_*_refresh` modules now lead `rest`, `test_vixcor.py`
  keeps leading npsz and rel137 keeps leading rs.
- Red/green: `PYTEST_SHARD_LEAD_MODULES` updated first ->
  `test_heavy_pytest_modules_lead_their_shard` FAILED (`scripts-gh: got
  ['scripts/tests/test_[g-h]*.py']`); after the `ci.yml` edit, 78 passed in
  8.32s (`test_ci_deploy_concurrency` + `test_ci_gate_integrity` +
  `test_path_filter`). Union/partition contract green: no overlap, no
  unsharded file, no unsharded subdirectory.
- Every glob resolves against the checkout (27 / 79 / 80 / 4 / 9 tokens for
  gh / npsz / rs / daemons / rest), so an empty expansion cannot silently
  drop a module; an unmatched literal would fail pytest closed.
- Safety: no test removed, skipped, deselected or reweighted; shard count
  unchanged (10); no `needs` edge, coverage ratchet, provenance, health,
  stability-window or rollback surface touched; runner-seconds ~flat (work
  moves between existing jobs).
- Predicted: npsz job 119s -> ~77-85s, rs 101s -> ~75-85s, coverage ratchet
  starts ~35-40s earlier, mixed warm p50 271s -> ~232-240s.
- Revert trigger: any moved module failing on its new shard in the first
  five `main` runs, or npsz/rs job p50 not dropping below 85s.
- Validation: five deploy-clean mixed warm after-runs vs the deploy-clean
  before-set; per-shard job walls from `gh api .../runs/<id>/jobs`.
- Outcome: `VALIDATING` (implemented, awaiting post-merge samples).
- Residual bottleneck: python/web gate co-wall ~100-110s, then the 86-88s
  deploy floor (CIP-004) with the gateway-wait p95 tail (CIP-006).

### 2026-09-05 - audit - branch `ci-performance/2026-09-05`

- Audited range: `2b936ebc..391aaaea` (118 commits: PRs #272-#301). Runner
  state: dedicated clone verified, stale lock reclaimed, tree clean at
  `391aaaea`.
- CI/deploy surface delta: `ci.yml` (CIP-005 stage 2 shard globs via PR
  #272; e2e job gained a second `bun run build` with
  `NEXT_PUBLIC_RADON_DEMO=1` plus `demo-workstation-data.spec.ts` via
  PR #293), `app-images.yml` (`load: true` + hardened Playwright smoke on
  the python image), python image gained Playwright Chromium (PR #285).
- Samples (mixed warm, deploy-clean `main` successes, workflow createdAt ->
  Deploy-to-VPS completedAt, 16 runs 33890263669..33938475254):
  231 234 236 243 244 244 244 252 254 260 262 263 271 287 306 319 —
  **p50 253s, p95 ~316s**. Push-to-production is UNCHANGED by the delta;
  Deploy job wall 72-96s (CIP-004 floor intact). Queue delay negligible on
  all 16.
- Failed/cancelled runs (33934165998, 33933705972, 33932478962,
  33929247644, 33911589496, 33892597609, 33892580953, 33892167740,
  33891258539) excluded from performance windows; counted for reliability
  only.
- **New bottleneck evidence — e2e container apt tail.** The
  `Playwright P0-financial smoke` job runs
  `apt-get update -qq && apt-get install -y -qq unzip`
  (`.github/workflows/ci.yml:725`, needed because
  `mcr.microsoft.com/playwright:v1.58.2-jammy` ships without unzip and
  setup-bun requires it). Step norm is 5-8s (runs 33890263669: 5s,
  33917247042: 8s, 33934337009: 7s) but both 2026-09-05 successes hit a
  degraded mirror: **319s in 33938475254 and 448s in 33935134766**, tripling
  the job (130s norm -> 463/594s run wall). Off the deploy critical path
  (job is non-gating for deploy) but it inflates PR time-to-green (the
  deliver phase's watch clock) and runner minutes by up to ~7.5 min/run
  with no retry/timeout defense.
- Demo rebuild cost inside the same job measured at 22s build + 5s spec —
  real but minor; the 09-05 wall explosions are apt, not the demo build.
- CIP-005 stage 2 post-merge shard walls so far (2 mixed samples):
  scripts-npsz 91s (was 119s, on target), scripts-gh 91s, scripts-rs
  103s/108s — **rs is above the 85s revert-trigger line**; 3 more samples
  needed before invoking it. Outcome stays `VALIDATING`
  (`INSUFFICIENT_SAMPLE` for acceptance).

#### CIP-007 - remove the unbounded apt-get network dependency from the e2e job (selected)

- Hypothesis: provisioning unzip via apt with no timeout/retry exposes every
  e2e run to Ubuntu-mirror latency; bounding or eliminating the network
  fetch caps a measured 319-448s tail back to <10s.
- Options for remediate, smallest first: (a) add
  `-o Acquire::Retries=3 -o Acquire::http::Timeout=15` and a step
  `timeout-minutes`; (b) eliminate apt entirely by extracting bun without
  unzip (hermetic); either preserves the pinned setup-bun action and all
  gates.
- Expected: ~0s on the p50 (step norm already 5-8s), up to ~440s off the
  tail per affected run; runner-minute reduction on degraded days;
  confidence high (step-level timestamps), effort low, risk low
  (provisioning-only, no test or gate change).
- Validation: step duration across the next five mixed runs; no e2e spec
  count change.

#### CIP-008 - demo workstation rebuild serialized in e2e (ranked second)

- 27s serialized per e2e run (`ci.yml:764-776`). Candidate: reuse
  `web/.next/cache` between the two builds or split into a parallel job.
  Deferred below CIP-007 tonight: small, and off the deploy path.

#### CIP-004 / CIP-006 - unchanged evidence, remain DEFERRED

- Deploy floor 72-96s and gateway-wait tail unchanged across the 16-run
  window.

Outcome for tonight: audit `DONE`; CIP-007 handed to remediate (with
CIP-008 behind it). Residual bottleneck for the production clock stays the
python/web gate co-wall then the deploy floor (CIP-004).

### 2026-09-05 - remediate - branch `ci-performance/2026-09-05`

- **CIP-007 IMPLEMENTED** (commit `1bb2cfa2`). Both apt-get invocations in
  the e2e job's unzip provisioning step now carry `Acquire::Retries=3` and
  `Acquire::http::Timeout=15`, and the step is capped at
  `timeout-minutes: 3`. A degraded mirror now fails fast (~90s worst case
  with retries) instead of running 319-448s inside the job's 25-minute
  budget.
- Changed files: `.github/workflows/ci.yml` (e2e-financial-smoke apt step),
  `scripts/tests/test_ci_gate_integrity.py`
  (`test_e2e_apt_provisioning_is_bounded`, added first).
- Red/green: new contract test FAILED against the unbounded step
  (`Acquire::Retries` assertion), green after the `ci.yml` edit. Full
  workflow contract set: 79 passed in 9.23s
  (`test_ci_gate_integrity` + `test_ci_deploy_concurrency` +
  `test_path_filter`). YAML parse clean.
- Safety: provisioning-only; no test, spec, gate, `needs` edge, coverage,
  provenance, health, stability-window or rollback surface touched.
  setup-bun pin unchanged. Runner minutes strictly reduced on degraded
  days, unchanged otherwise.
- Expected: ~0s p50 effect (step norm 5-8s); caps the measured 319-448s
  tail; up to ~7.5 runner-min/run saved on degraded days.
- Revert trigger: the apt step failing on a healthy mirror in any of the
  next five `main` runs.
- Validation: step duration + conclusion across the next five mixed runs;
  spec count unchanged (21 e2e specs).
- Outcome: `VALIDATING`.
- **CIP-008 DEFERRED** with rationale: `web/.next/cache` is already shared
  between the two builds (same workspace, cache survives the rebuild), so
  the 22s is post-cache demo-boundary compile; a parallel-job split would
  duplicate checkout + bun install + build (~60s+ runner time) to save 27s
  off a non-gating job. No safe material change tonight.
- CIP-005 stage 2 remains `VALIDATING` (rs shard 103/108s vs 85s trigger;
  needs 3 more post-merge samples). CIP-004 / CIP-006 unchanged, DEFERRED.
- Residual bottleneck: python/web gate co-wall ~100-110s, then the 86-88s
  deploy floor (CIP-004).

### 2026-09-06 - audit - branch `ci-performance/2026-09-06`

- Audited range: `391aaaea..7a7ca4ae` (67 commits: PRs #302-#308 plus direct
  pushes). Runner state clean; lock `/tmp/radon-ci-perf.lock` held.
- CI-surface delta: `ci.yml` CIP-007 apt bounding + T-448 trace-upload
  reorder (e2e job, non-gating); `docker/app/Dockerfile.python` R-665
  browser digest (build-layer only); cloud deploy scripts hardened
  (REL-234/242, off the CI clock). No `needs` edge, shard, gate, or
  provenance change on the deploy path.
- Samples (mixed/full-stack, cache warm, successful `push` runs, primary
  clock createdAt -> Deploy completedAt): 34009244091 ~272s,
  33983869958 ~258s, 33983574603 ~270s, 33983111642 ~254s,
  33938475254 ~242s, 33935134766 ~228s, 33917247042 ~320s(deploy 96s),
  33913674034 245s, 33912581935 264s, 33911671244 261s. p50 ~256s,
  p95 ~305s. Two cancelled (34009218862, 33911589496 - push-supersede),
  4 failures 09-04/05 (test defects, excluded from perf). Note: run
  updatedAt overstates the clock when the non-gating Playwright job tails
  (33935134766 shows 594s updatedAt vs 228s to deploy) - never use
  updatedAt for the primary clock.
- Critical path (34009244091): path-filter 10s -> pytest gate wall 146s
  (scripts-npsz ends 03:35:02) -> pytest ratchet 21s -> prestage 12s ->
  deploy 74s.
- **Top bottleneck / CIP-009: fan-out job-slot saturation.** The gate
  fan-out launches ~25 concurrent jobs (8 vitest + 13 pytest + 2 images +
  perimeter + non-gating Playwright) against the plan's 20-job concurrency
  cap, so one gate shard queues until a slot frees and becomes the tail:
  scripts-npsz started 03:33:30 vs peers 03:32:53 (+37s) in 34009244091;
  scripts-gh started 18:23:32 vs 18:22:56 (+36s) in 33983869958. The late
  shard, not the slowest shard's work (~103s scripts-rs), sets the pytest
  gate wall. Candidates, in order: (a) merge small pytest shards
  (cloud-mz 28s into cloud-al 44s; rest 40s + rest-api 39s) preserving the
  fail-closed shard-union contract, cutting fan-out toward 20;
  (b) if still over cap, defer the non-gating Playwright job's start off
  the gate window. Expected ~30-37s off p50 (~256 -> ~220s), high
  confidence on evidence, low risk, runner minutes roughly unchanged
  (merges reduce per-job setup). Validation: late-start delta gone across
  five post-merge mixed runs; shard-union contract green.
- CIP-007 validation sample 1/5: apt step normal in 34009244091 (e2e job
  139s, no mirror tail). Stays `VALIDATING`.
- CIP-005 stage 2: scripts-rs 103s/100s/108s in range (trigger 85s) -
  still `VALIDATING`, imbalance persists but is NOT the tail while
  CIP-009 slot delay dominates.
- Residual after CIP-009: pytest gate work-wall (~103s scripts-rs, CIP-005)
  then the 74-96s deploy floor (CIP-004, DEFERRED).
- Outcome for tonight: audit `DONE`; CIP-009 handed to remediate.

### 2026-09-06 - remediate - branch `ci-performance/2026-09-06`

- **CIP-009 IMPLEMENTED.** Gate fan-out cut from ~25 jobs to 20 at t=0 so
  no gate shard queues past the 20-slot concurrency cap:
  (a) cloud shard `mz` (28s) merged into `al` (44s; glob widened to
  `test_[a-z]*.py`, edge omit unchanged, xdist loadfile unchanged);
  (b) pytest shard `rest-api` (39s, `scripts/api/tests`) merged into
  `rest` (40s), lead modules kept first for loadfile;
  (c) non-gating `e2e-financial-smoke` deferred behind `secret-scan`
  (the app-images pattern), freeing its t=0 slot for a gate shard while
  staying OUT of the deploy `needs`.
- Changed files: `.github/workflows/ci.yml`,
  `scripts/tests/test_ci_deploy_concurrency.py` (shard-list contracts
  updated red->green), `scripts/tests/test_ci_gate_integrity.py`
  (`test_e2e_starts_after_secret_scan_to_stay_under_the_job_slot_cap`,
  added first, red against the old `needs`).
- Red/green: 2 contract tests red pre-edit, new e2e test red pre-edit;
  full workflow contract set green after: 80 passed in 8.37s
  (`test_ci_deploy_concurrency` + `test_ci_gate_integrity` +
  `test_path_filter`). YAML parse clean.
- Merged-shard proof: rest collects 1324 tests in one invocation (no
  conftest clash; `scripts/api/tests` and `scripts/tests` are proper
  packages); local run 1228 passed + 96 failed, the identical 96 fail in
  `scripts/api/tests` alone on clean tree (macOS platform baseline,
  diagnostic only — CI runs Linux). Cloud al merged glob collects
  1767/1797 with edge's 30 deselected. Shard-union set-equality contract
  green.
- Safety: no test, spec, gate, coverage, provenance, health,
  stability-window, or rollback surface removed; deploy `needs` closure
  unchanged; e2e stays non-gating and still runs on every web delta;
  py-coverage combine is pattern-globbed (`pytest-coverage-*`), count-free.
- Expected: ~30-37s off mixed p50 (~256s -> ~220s); runner minutes
  slightly reduced (two fewer job setups per run). Revert trigger: any
  gate shard start-delay >10s vs peers, or merged-shard wall >103s
  (current scripts-rs work-wall), across the next five mixed runs.
- Validation: late-start delta and merged shard walls over the next five
  post-merge mixed `main` runs. Outcome: `VALIDATING`.
- CIP-007 stays `VALIDATING` (1/5 samples), CIP-005 `VALIDATING`,
  CIP-004/006/008 `DEFERRED`.
- Residual bottleneck: pytest gate work-wall (~103s scripts-rs, CIP-005)
  then the 74-96s deploy floor (CIP-004).

### 2026-09-07 - audit - branch `ci-performance/2026-09-07`

- Audited range: `7a7ca4ae..e4eaa255` (current `origin/main`; CI/build/deploy
  delta includes CIP-009's 20-job fan-out reduction, browser-digest
  verification, and non-gating e2e curation). Dedicated clone markers,
  clean tree, GitHub auth, and branch protection passed. A stale runner-lock
  PID `30117` was not live; its PID record was preserved at
  `/tmp/ci-performance-stale-lock-pid-30117-1788813171` before lock reclaim.
- Fetched 30 recent `ci.yml` push runs and inspected job timestamps for the
  latest 20 successful production deployments: 34159444700, 34157062180,
  34152165447, 34149839236, 34147406205, 34146092563, 34144867253,
  34139478919, 34135766258, 34125447978, 34123112764, 34075526643,
  34070170311, 34059150420, 34058443392, 34057622273, 34056595464,
  34055839444, 34054981297, 34054072433. The latest ten deployment clocks
  are 247, 251, 252, 253, 260, 266, 277, 320, 355, 366 seconds (p50 263s,
  p95 366s); this is an unpooled health window, not a performance claim.
  Queue delay was 1-4s in representative runs and is separated from work.
- Comparable mixed/warm representative run
  [34152165447](https://github.com/joemccann/radon/actions/runs/34152165447)
  primary clock: 320s. Critical path is Path filter 10s -> pytest
  `scripts-rs` 104s (91s test execution, 13s setup/upload) -> pytest
  coverage ratchet 19s -> Prestage 64s -> Deploy 105s. The Python image
  ended 5s before the ratchet; stage/prepull began together, then Deploy
  began 3s after their final completion. Its Deploy log confirms the fixed
  40s stability window remained intact and exact-SHA completion.
- CIP-009 validation: no gate-start delay in 34152165447; all Python shards
  began at 18:34:36Z (the former slot-cap symptom is absent). `scripts-rs`
  remains 104s and is the Python tail, but an xdist/repartition experiment
  would expose the 129s Python image as the next gate and yields at most the
  observed 5s on this critical path. It is not a material candidate.
- Docker/cache audit: Python-image 129s includes required local browser smoke
  and exact-image publication; node image was 92s. The 64s prestage was a
  requirements-hash cache miss caused by new dependencies, while
  `cloud/scripts/deploy.sh:649-674` already uses a hash-addressed wheel cache
  with fail-closed wheel installation. Removing or weakening that rebuild is
  unsafe; no recurring cache defect was verified.
- Safety closure: all current protected gate contexts remain required;
  `stage-release` and `prepull-images` retain the exact deploy-gate closure
  at `.github/workflows/ci.yml:825,912`, and Deploy retains both plus the two
  host-preparation jobs at `:955`. Production branch policy remains enabled;
  every workflow action pin is immutable. No test-union, coverage, path-filter,
  artifact provenance, cancellation, health, recovery, or rollback regression
  was found.
- Outcome: `NO_SAFE_CHANGE` / `INSUFFICIENT_SAMPLE`. No `CIP-010` is allocated:
  the only measured recurring floor is the deliberately retained 40s stability
  window and current image/provenance work. CIP-005, CIP-007, and CIP-009 stay
  `VALIDATING`; CIP-004/006/008 remain `DEFERRED`. Residual bottleneck is the
  mixed gate/image co-wall followed by the protected Deploy floor.

### 2026-09-07 - remediate - branch `ci-performance/2026-09-07`

- Runner state: dedicated markers verified; exclusive `.weekend-runner.lock`
  acquired; branch synchronized through `ff2b31f8`. `RADON_WEEKEND_REDUCED=1`
  limits this phase to verified P0/P1 findings.
- Remediation eligibility: the audit supplied no P0/P1 source-actionable
  finding. The observed `scripts-rs` tail can improve the representative
  critical path by at most 5s before the Python-image wall and would require a
  risky repartition/xdist experiment; the remaining 40s deploy stability
  window, exact-SHA image verification, and required gate closure are protected
  rails. No `CIP-010` was allocated and no lower-priority change was made.
- Verification: `../venv-ci-performance/bin/python -m pytest
  scripts/tests/test_ci_gate_integrity.py
  scripts/tests/test_ci_deploy_concurrency.py scripts/tests/test_path_filter.py
  -q` — **87 passed in 8.91s**; workflow input present; `git diff --check
  origin/main...HEAD` clean. This is a clean baseline/safety validation, not a
  production timing claim.
- Safety: no test inventory, coverage, path classification, gate dependency,
  immutable action pin, artifact provenance, exact-SHA verification, health,
  rollback, recovery, cancellation, or stability-window behavior changed.
- Outcome: `NO_SAFE_CHANGE` / `INSUFFICIENT_SAMPLE` under reduced-cap scope.
  CIP-005, CIP-007, and CIP-009 remain `VALIDATING`; CIP-004/006/008 remain
  `DEFERRED`. No operator action is required; residual bottleneck remains the
  mixed gate/image co-wall followed by the protected Deploy floor.

### 2026-09-08 - audit - branch `ci-performance/2026-09-08`

- Audited range: `e4eaa255..cc77928d` (11 commits). Dedicated clone markers,
  GitHub auth, clean `origin/main` baseline, protected required contexts, and
  Production policy passed. The stale `.weekend-runner.lock` PID `3035` was
  not live; its record was preserved at
  `/tmp/ci-performance-stale-lock-pid-3035-1788851222` before exclusive lock
  reclaim.
- Measured the latest 20 successful `ci.yml` push deployments (mixed/full
  stack, normal/warm cache behavior): 34182021631, 34177063112, 34171361141,
  34166458298, 34166071648, 34165771214, 34163840162, 34162884350,
  34162540703, 34159969877, 34159444700, 34157062180, 34152165447,
  34149839236, 34147406205, 34146092563, 34144867253, 34139478919,
  34135766258, 34125447978. Primary clocks (createdAt -> successful Deploy
  to VPS completedAt) were 269, 273, 316, 255, 247, 251, 235, 253, 263,
  250, 277, 252, 320, 247, 266, 253, 260, 251, 366, 355 seconds: p50 258s,
  p95 355s. First-job queue was 2-4s and is reported separately, not as a
  code-performance gain. The 316/355/366s runs are retained as degraded-tail
  reliability evidence, not pooled as an optimization win.
- Representative current run
  [34182021631](https://github.com/joemccann/radon/actions/runs/34182021631)
  (269s): Path filter 10s -> pytest `scripts-rs` 115s -> pytest coverage
  ratchet 14s -> prestage 22s -> Deploy 92s. Node image (115s) co-ends with
  `scripts-rs`; Python image is 60s. Prepull is 19s and prestage confirms the
  exact SHA pair is local before deployment. Deploy's protected 40-second
  stability window, health/recovery/rollback behavior, and non-canceling
  concurrency remain intact.
- CI-surface delta adds required PR execution for the protected matrix checks
  and a local-only worker budget; it does not alter main push fan-out, test
  union, coverage ratchets, action pinning, image provenance, gate closure,
  or deploy safety. `scripts-rs` is the recurring work tail (98-115s), but
  reducing it cannot advance the representative path materially because the
  required node image co-wall is 115s; repartitioning risks shard-union and
  billed-runner regressions for at most a few seconds.
- Safety closure re-verified: `stage-release` and `prepull-images` retain the
  complete deploy-gate set at `.github/workflows/ci.yml:830,917`; Deploy
  retains those host-preparation jobs and all gates at `:960`; branch
  protection keeps all required contexts. Pinned actions, path-filter
  fail-closed contracts, recursive shard-union checks, artifact checks, exact
  SHA verification, health, recovery, rollback, cancellation, and the 40s
  stability rail remain present.
- Outcome: `NO_SAFE_CHANGE` / `INSUFFICIENT_SAMPLE`. No `CIP-010` is
  allocated: no source-actionable candidate clears the 15-second / 10%
  materiality floor without weakening a rail or increasing runner minutes.
  CIP-005, CIP-007, and CIP-009 remain `VALIDATING`; CIP-004/006/008 remain
  `DEFERRED`. Residual bottleneck is the required `scripts-rs`/node-image
  co-wall followed by the protected deployment floor.

### 2026-09-08 - remediate - branch `ci-performance/2026-09-08`

- Runner state: dedicated markers, GitHub auth, remote dated branch, and an
  exclusive `.weekend-runner.lock` were verified. `RADON_WEEKEND_REDUCED=1`
  restricts this phase to P0/P1 findings.
- Remediation eligibility: the current audit supplied no P0/P1
  source-actionable finding. The measured `scripts-rs`/node-image co-wall
  cannot yield the required material critical-path reduction without a risky
  shard experiment, and the 40-second stability window, exact-SHA image pair,
  and complete deploy-gate closure are protected rails. No `CIP-010` was
  allocated and no lower-priority change was made.
- Verification: `../venv-ci-performance/bin/python -m pytest
  scripts/tests/test_ci_gate_integrity.py
  scripts/tests/test_ci_deploy_concurrency.py scripts/tests/test_path_filter.py
  -q` — **88 passed in 9.56s**; `git diff --check origin/main...HEAD` is
  clean. This is a safety baseline, not a production timing claim.
- Safety: no test inventory, coverage, path classification, gate dependency,
  immutable action pin, artifact provenance, exact-SHA verification, health,
  rollback, recovery, cancellation, or stability-window behavior changed.
- Outcome: `NO_SAFE_CHANGE` / `INSUFFICIENT_SAMPLE` under reduced-cap scope.
  CIP-005, CIP-007, and CIP-009 remain `VALIDATING`; CIP-004/006/008 remain
  `DEFERRED`. No operator action is required; residual bottleneck remains the
  required `scripts-rs`/node-image co-wall followed by the protected deployment
  floor.

### 2026-09-08 - audit (post-main delta) - branch `ci-performance/2026-09-08`

- Runner state: dedicated `.radon-weekend-runner` and
  `.radon-ci-performance-runner` markers and GitHub auth verified. A stale
  `.weekend-runner.lock` PID `94470` was not live; its complete lock directory
  was recoverably preserved at `/tmp/ci-performance-stale-lock-94470-1788905276`
  before reclaim. The dated branch remains based on its prior audited merge;
  `.codex` tool-injected files are immutable in this session, so a merge of
  `origin/main` was correctly refused rather than overwriting them.
- Audited range: `cc77928d..90071618` (18 commits). Changed production surfaces
  include image/deploy support, cloud services/tests, scripts, and the
  CI-performance wrapper/no-op contracts; no main-push CI DAG, required gate,
  path-filter union, image provenance, or deploy safety edge changed.
- Measured 20 successful `ci.yml` push deployments: mixed/full-stack runs
  34282762384, 34282189377, 34280791988, 34279399373, 34276675858,
  34274227210, 34269178378, 34264670821, 34260959262, 34257021149,
  34182021631, 34177063112, 34171361141, 34166458298, 34166071648,
  34165771214, and 34163840162 have primary clocks of 268, 281, 279, 380,
  304, 384, 268, 256, 276, 266, 269, 273, 316, 255, 247, 251, and 235s
  (p50 269s, p95 380s). Docs/control-plane runs 34260739908, 34258090170,
  and 34257548131 are separately classified (166, 166, 159s; p50 166s).
  First-job queue is 2-3s and excluded from code-performance claims. The 210s
  Deploy jobs in 34279399373 and 34274227210 remain degraded-tail reliability
  evidence, not comparable optimization wins. No explicit cold-cache sample
  was identified; cache state is normal/warm and `INSUFFICIENT_SAMPLE` applies.
- Representative run [34282762384](https://github.com/joemccann/radon/actions/runs/34282762384)
  reconstructs the current predecessor path: Path filter 12s -> pytest
  `scripts-rs` 108s -> pytest coverage 19s -> parallel prestage/prepull 16s
  -> Deploy 101s = 268s from creation. Node/Python image builds are 89/74s;
  the 17 mixed samples place `scripts-rs` at p50/p95 108/114s, node image
  90/123s, Python image 60/74s, coverage 16/21s, prestage 15/28s, prepull
  16/22s, and Deploy 94/210s. Runner minutes are unavailable from GitHub's
  free-plan timing API; summed job wall time is unchanged because no change was
  made.
- Safety closure passed: the 24 protected contexts remain required; complete
  gate closure is retained at `.github/workflows/ci.yml:830,917,960`; exact
  SHA staging/prepull checks remain at `:898,947-948`; deploy remains
  non-canceling at `:985-987`; the Production branch policy is enabled; and
  `cloud/scripts/deploy.sh:83-85,1504` retains the 40-second stability gate,
  health, recovery, and rollback rails. Immutable action pins, recursive
  shard-union, fail-closed fallback, coverage ratchets, and artifact checks
  remain intact.
- Candidate ranking: no `CIP-010` allocated. Rebalancing `scripts-rs` is the
  only observable source-level lead, but it is work-bound, has no demonstrated
  >=15s path reduction before the node-image/deploy floors, and risks
  shard-union coverage or increased runner minutes. Removing coverage, gate
  dependencies, exact-SHA checks, prestage/prepull verification, or the 40s
  stability window violates rails. Expected recurring savings: <15s;
  confidence low; effort/risk and validation cost high.
- Verification: `../venv-ci-performance/bin/python -m pytest
  scripts/tests/test_ci_gate_integrity.py scripts/tests/test_ci_deploy_concurrency.py
  scripts/tests/test_path_filter.py -q` — **88 passed in 12.55s**; current-main
  `test_phase_noop_declaration.py` source was inspected because its tracked
  path is blocked by the immutable injected `.codex` tree. `git diff --check`
  is clean. Outcome: `NO_SAFE_CHANGE` / `INSUFFICIENT_SAMPLE`; CIP-005,
  CIP-007, and CIP-009 remain `VALIDATING`; CIP-004/006/008 remain `DEFERRED`.
  Residual bottleneck is the required `scripts-rs`/coverage/image fan-in then
  the protected deployment floor. Revert trigger: any future optimization that
  shrinks a protected closure, test inventory, provenance, or stability rail.

### 2026-09-08 - remediate (post-main delta) - branch `ci-performance/2026-09-08`

- Runner state: dedicated markers and GitHub auth remain valid; the dated
  branch was synchronized with `origin/main` while preserving both append-only
  ledger/task records. `RADON_WEEKEND_REDUCED=1` confines this phase to P0/P1.
- Remediation eligibility: the post-main audit has no P0/P1 source-actionable
  candidate. The `scripts-rs`/coverage/image co-wall has no demonstrated
  >=15-second critical-path reduction before the required node-image and
  protected deployment floors; a repartition would risk shard-union coverage
  and runner minutes. The exact-SHA image pair, complete gate closure, and
  40-second stability window remain non-negotiable rails. No CIP-010 allocated.
- Verification: `test_ci_gate_integrity.py` + `test_ci_deploy_concurrency.py`
  (**45 passed**), `test_path_filter.py` (**43 passed**), and the
  ci-performance subset of `test_phase_noop_declaration.py` (**6 passed**);
  `.github/workflows/ci.yml` YAML parsing, `bash -n
  scripts/ci_performance_nightly.sh`, and both diff checks passed.
- Safety/impact: no source workflow behavior changed; test inventory, coverage,
  path classification, required-gate closure, immutable pins, provenance,
  exact-SHA verification, health, rollback, recovery, cancellation, and the
  stability window are unchanged. Runner-minute impact is zero. Outcome:
  `NO_SAFE_CHANGE` / `INSUFFICIENT_SAMPLE`; CIP-005/CIP-007/CIP-009 remain
  `VALIDATING`, CIP-004/CIP-006/CIP-008 remain `DEFERRED`. Residual bottleneck
  remains the required gate/image co-wall followed by the protected deploy floor.

### 2026-09-09 - audit - branch `ci-performance/2026-09-09`

- Runner state: dedicated `.radon-weekend-runner` and
  `.radon-ci-performance-runner` markers, clean tree, GitHub auth,
  `origin/main`, required toolchain, Production branch policy, and required
  24-context protection were verified. Stale `.weekend-runner.lock` PID
  `39557` was not live and was recoverably preserved at
  `/tmp/ci-performance-stale-lock-39557-1788937623` before this cycle acquired
  the exclusive lock.
- Audited range: `90071618..964b6b77` (37 commits). The only main-push CI DAG
  delta is `.github/workflows/ci.yml:707-831`: two extra curated Playwright
  specs and failure-safe screenshot uploads inside the explicitly non-gating
  smoke job. The range otherwise changes application, cloud, scripts, tests,
  loop contracts, and codemap surfaces; it does not change main-push gate
  dependencies, shard union, image provenance, cache keys, or deployment code.
- Measured 20 successful organic push deployments: [34305489737](https://github.com/joemccann/radon/actions/runs/34305489737),
  [34303977126](https://github.com/joemccann/radon/actions/runs/34303977126),
  [34303414507](https://github.com/joemccann/radon/actions/runs/34303414507),
  [34302866076](https://github.com/joemccann/radon/actions/runs/34302866076),
  [34302311554](https://github.com/joemccann/radon/actions/runs/34302311554),
  [34293769730](https://github.com/joemccann/radon/actions/runs/34293769730),
  [34293308363](https://github.com/joemccann/radon/actions/runs/34293308363),
  [34292532478](https://github.com/joemccann/radon/actions/runs/34292532478),
  [34291886209](https://github.com/joemccann/radon/actions/runs/34291886209),
  [34290757322](https://github.com/joemccann/radon/actions/runs/34290757322),
  [34290364871](https://github.com/joemccann/radon/actions/runs/34290364871),
  [34289896392](https://github.com/joemccann/radon/actions/runs/34289896392),
  [34289149129](https://github.com/joemccann/radon/actions/runs/34289149129),
  [34285316666](https://github.com/joemccann/radon/actions/runs/34285316666),
  [34282762384](https://github.com/joemccann/radon/actions/runs/34282762384),
  [34282189377](https://github.com/joemccann/radon/actions/runs/34282189377),
  [34280791988](https://github.com/joemccann/radon/actions/runs/34280791988),
  [34279399373](https://github.com/joemccann/radon/actions/runs/34279399373),
  [34276675858](https://github.com/joemccann/radon/actions/runs/34276675858),
  and [34274227210](https://github.com/joemccann/radon/actions/runs/34274227210).
  Primary clocks (createdAt -> successful Deploy completedAt) are 502, 272,
  266, 279, 297, 274, 267, 385, 335, 258, 189, 295, 264, 306, 268, 281,
  279, 380, 304, and 384 seconds: rolling p50 281s, p95 385s. The 502s latest
  sample is queue/infrastructure-degraded: first job queue is only 2s but the
  `scripts-rs` runner did not begin until 233s after creation; it is retained
  as reliability evidence and not treated as a code-performance regression.
  Cache state is ordinary/warm, with no explicit cold sample; comparison is
  therefore `INSUFFICIENT_SAMPLE`.
- Representative normal mixed run [34282762384](https://github.com/joemccann/radon/actions/runs/34282762384)
  is 268s: Path filter -> `scripts-rs` -> Python coverage -> parallel prestage/
  prepull -> Deploy. Across the sample, p50/p95 job walls are Path filter
  11/12s, `scripts-rs` 109/116s, node image 97/124s, Python image 63/82s,
  Python coverage 17/21s, prestage 20/24s, prepull 17/22s, and Deploy 101/210s.
  Latest run's same job walls are 114, 97, 21, 23, 20, and 102s respectively;
  its excess is runner scheduling, not executable work.
- Safety closure re-verified: `stage-release` and `prepull-images` preserve
  the complete gate set at `.github/workflows/ci.yml:834-967`; Deploy retains
  both host-preparation needs and is non-canceling at `:968-1040`; exact SHA
  image pair handling remains required; Production branch policy is enabled;
  and `cloud/scripts/deploy.sh:1603-1689` retains health, recovery, rollback,
  and the 40-second stability rail. Pinned actions, fail-closed path fallback,
  recursive shard-union, coverage ratchets, and artifact checks remain intact.
- Candidate ranking: no `CIP-010` allocated. Repartitioning the work-bound
  `scripts-rs` shard remains the only source-level lead, but its demonstrated
  ceiling is below the 15-second/10% materiality floor before the node-image
  and protected deployment floors, while raising shard-union and runner-minute
  risk. The new non-gating Playwright work cannot advance push-to-production.
  Expected recurring saving <15s, confidence low, effort/risk and validation
  cost high. Queue delays require runner capacity or GitHub scheduling action,
  not a safe source change.
- Verification: `../venv-ci-performance/bin/python -m pytest
  scripts/tests/test_ci_gate_integrity.py scripts/tests/test_ci_deploy_concurrency.py
  scripts/tests/test_path_filter.py -q` — **88 passed in 9.05s**; Production
  environment API and `git diff --check origin/main...HEAD` passed. Runner
  minutes are unavailable from the free-plan API; no source change means zero
  runner-minute impact. Outcome: `NO_SAFE_CHANGE` / `INSUFFICIENT_SAMPLE`.
  CIP-005/CIP-007/CIP-009 remain `VALIDATING`; CIP-004/CIP-006/CIP-008 remain
  `DEFERRED`. Revert trigger: any later candidate that shrinks protected gate
  closure, inventory, provenance, recovery/rollback, or stability behavior.

### 2026-09-09 - remediate - branch `ci-performance/2026-09-09`

- Runner state: dedicated markers, dated remote branch, GitHub authentication,
  `origin/main`, and the audit's required 24-context Production protection
  remain verified. The audit's stale lock had already been recoverably
  preserved before remediation; no other live loop lock was present.
  `RADON_WEEKEND_REDUCED=1` limits this phase to verified P0/P1 findings.
- Remediation eligibility: the current audit supplied zero P0/P1
  source-actionable findings. The only observed source lead is the work-bound
  `scripts-rs` shard, whose demonstrated critical-path ceiling is below 15
  seconds before the node-image and protected Deploy floors; a repartition
  risks shard-union completeness and higher runner minutes. The 40-second
  stability window, complete required-gate closure, and exact-SHA image pair
  are protected rails. No `CIP-010` was allocated, and no lower-priority
  change was substituted.
- Verification: `../venv-ci-performance/bin/python -m pytest
  scripts/tests/test_ci_gate_integrity.py scripts/tests/test_ci_deploy_concurrency.py
  scripts/tests/test_path_filter.py -q` — **88 passed in 9.48s**; `.github/
  workflows/ci.yml` parsed, `bash -n scripts/ci_performance_nightly.sh`, and
  both base and worktree `git diff --check` commands passed. A detached
  broader stage exited before its prewritten `pytest_rc` placeholder changed
  and without its `DONE` sentinel, so it is explicitly not counted as a
  passing gate; no code-bearing workflow change required widening the focused
  contract baseline.
- Safety/impact: no test inventory, coverage, path classification, gate
  dependency, immutable pin, artifact provenance, exact-SHA verification,
  health, recovery, rollback, cancellation, or stability behavior changed.
  Runner-minute impact is zero; cache state remains ordinary/warm and
  production validation is `INSUFFICIENT_SAMPLE`. Outcome: `NO_SAFE_CHANGE` /
  `INSUFFICIENT_SAMPLE`; CIP-005/CIP-007/CIP-009 remain `VALIDATING`, and
  CIP-004/CIP-006/CIP-008 remain `DEFERRED`. Residual bottleneck remains the
  required `scripts-rs`/image co-wall followed by the protected Deploy floor.

### 2026-09-10 - remediate - branch `ci-performance/2026-09-10`

- Runner state: dedicated markers, GitHub authentication, `origin/main`, a
  fresh dated branch, and exclusive lock ownership were verified. The stale
  lock PID `6814` was not live and was recoverably preserved at
  `/tmp/ci-performance-stale-lock-6814-1789024085` before reclamation.
  `RADON_WEEKEND_REDUCED=1` limits remediation to P0/P1 findings.
- Remediation eligibility: the last completed audit contains no P0/P1
  source-actionable finding. The post-audit main delta `964b6b77..9dce4b3a`
  changes AI-cycle, MenthorQ, cloud-unit, documentation, and test surfaces,
  but no CI workflow, cache, Docker image, path-filter, required-gate, or
  deployment surface. The prior measured `scripts-rs`/image co-wall remains
  below the materiality floor and is not an eligible substitute. CIP-010
  records this reduced-scope decision, not an experiment; no lower-priority
  change was made.
- Verification: `../venv-ci-performance/bin/python -m pytest
  scripts/tests/test_ci_gate_integrity.py scripts/tests/test_ci_deploy_concurrency.py
  scripts/tests/test_path_filter.py -q` — **88 passed in 10.95s**; Ruby YAML
  parsing of `.github/workflows/ci.yml`, `bash -n
  scripts/ci_performance_nightly.sh`, and `git diff --check origin/main...HEAD`
  passed. These are safety baselines, not production timing claims.
- Safety/impact: no test inventory, coverage, path classification, required
  gate closure, immutable pin, artifact provenance, exact-SHA verification,
  health, recovery, rollback, cancellation, or stability behavior changed.
  Runner-minute impact is zero. Outcome: `NO_SAFE_CHANGE` /
  `INSUFFICIENT_SAMPLE`; CIP-005/CIP-007/CIP-009 remain `VALIDATING`, and
  CIP-004/CIP-006/CIP-008 remain `DEFERRED`. Residual bottleneck remains the
  required `scripts-rs`/image co-wall followed by the protected Deploy floor.

### 2026-09-11 - audit - branch `ci-performance/2026-09-11`

- Runner state: dedicated `.radon-weekend-runner` and
  `.radon-ci-performance-runner` markers, clean `origin/main` worktree,
  GitHub auth, required toolchain, and 24 required main-protection contexts
  were verified. Stale `.weekend-runner.lock` PID `53671` was not live and was
  recoverably preserved at `/tmp/ci-performance-stale-lock-53671-1789110409`
  before this cycle acquired the exclusive lock.
- Audited range: `964b6b77..f1f59a73` (18 commits). CI changes add an MCP
  golden-contract artifact to `scripts-jm` (`.github/workflows/ci.yml:429-440`)
  and curated non-gating Playwright specs/screenshot artifacts (`:786-835`).
  There is no required-gate, cache-key, Docker-context, image-provenance,
  path-filter, deploy, health, recovery, rollback, or stability change.
- Measurement: 20 successful organic push deployments
  [34566867492](https://github.com/joemccann/radon/actions/runs/34566867492)
  through [34303977126](https://github.com/joemccann/radon/actions/runs/34303977126)
  yield primary-clock p50 280s/p95 502s (createdAt to Deploy completion), with
  2-3s first-job queue. Runs 34508092057 (967s) and 34305489737 (502s) have
  normal executable walls but GitHub skipped-job timestamp anomalies/late
  scheduling; retained as infrastructure reliability samples and excluded from
  code-performance comparison. Ordinary/warm cache state has no comparable
  cold sample, so the result is `INSUFFICIENT_SAMPLE`.
- Current normal mixed path is Path filter (p50 10s) -> `scripts-rs` (p50
  112s; latest 110s) / node image (p50 97s; latest 129s) -> Python coverage
  (p50 16s) -> parallel prestage/prepull (p50 19s/17s) -> Deploy (p50 98s;
  latest 97s). Latest exact SHA `f1f59a732d25edcb7839a769006f12ba9a554af7`
  completed production at 263s. GitHub free-plan timing provides no billed
  minutes; no source change means zero runner-minute impact.
- Safety closure: `stage-release` and `prepull-images` retain the full gate
  closure at `.github/workflows/ci.yml:878-979`; Deploy retains both at
  `:998-1050` with non-canceling production concurrency. Pinned actions,
  exact SHA image verification, fail-closed path fallback, recursive shard
  union, coverage merges, and branch protection remain intact. Deployment
  retains rollback artifacts and the 40-second NRestarts stability window at
  `cloud/scripts/deploy.sh:83-85,1424-1505,1603-1618`.
- Candidate ranking: no CIP-011 allocated. The only source lead is the
  work-bound `scripts-rs`/node-image co-wall; rebalancing cannot demonstrate
  the >=15s/10% recurring critical-path threshold before required coverage and
  protected deployment floors, and risks shard-union completeness and runner
  minutes. The added MCP work is below the current `scripts-rs` wall; Playwright
  remains non-gating. Queue/timestamp anomalies require GitHub capacity support,
  not a safe source edit. Expected saving <15s, low confidence, high validation
  cost/risk. Outcome: `NO_SAFE_CHANGE` / `INSUFFICIENT_SAMPLE`; CIP-005,
  CIP-007, CIP-009 remain `VALIDATING`; CIP-004, CIP-006, CIP-008 remain
  `DEFERRED`.
- Verification: `../venv-ci-performance/bin/python -m pytest
  scripts/tests/test_ci_gate_integrity.py scripts/tests/test_ci_deploy_concurrency.py
  scripts/tests/test_path_filter.py -q` — **89 passed in 8.92s**; workflow YAML
  parse, `bash -n scripts/ci_performance_nightly.sh`, and `git diff --check
  origin/main...HEAD` passed. Revert trigger: reject any future candidate that
  shrinks protected closure, test inventory, provenance, recovery/rollback, or
  stability behavior.
- Publication: audit commit `c12493a3`, PR
  [#402](https://github.com/joemccann/radon/pull/402), and rolling issue
  [comment](https://github.com/joemccann/radon/issues/196#issuecomment-5630830093)
  are published; PR validation is owned by the later deliver phase.

### 2026-09-11 - remediate - branch `ci-performance/2026-09-11`

- Runner state: dedicated `.radon-weekend-runner` and
  `.radon-ci-performance-runner` markers, clean dated audit branch, GitHub
  authentication, `origin/main`, and the audit's 24 required protection
  contexts were re-verified. `RADON_WEEKEND_REDUCED=1` confines remediation
  to P0/P1; no live loop lock was present.
- Remediation eligibility: CIP-011 supplies zero P0/P1 source-actionable
  findings. The measured `scripts-rs`/node-image co-wall is work-bound and
  cannot demonstrate the >=15-second/10% recurring critical-path threshold
  before required coverage and protected deployment floors. Repartitioning it
  would put recursive shard-union completeness and runner-minute use at risk.
  No lower-priority candidate was substituted and no CIP experiment was
  allocated.
- Verification: `../venv-ci-performance/bin/python -m pytest
  scripts/tests/test_ci_gate_integrity.py scripts/tests/test_ci_deploy_concurrency.py
  scripts/tests/test_path_filter.py -q` — **89 passed in 9.32s**; Ruby YAML
  parsing of `.github/workflows/ci.yml`, `bash -n
  scripts/ci_performance_nightly.sh`, and both base/branch diff checks passed.
  These local checks are safety evidence, not production timing claims.
- Safety/impact: test inventory, coverage, path classification, required gate
  closure, immutable pins, exact-SHA image provenance, host health, recovery,
  rollback, cancellation, and the 40-second stability window are unchanged.
  Runner-minute impact is zero. Outcome: `NO_SAFE_CHANGE` /
  `INSUFFICIENT_SAMPLE`; CIP-005/CIP-007/CIP-009 remain `VALIDATING`, and
  CIP-004/CIP-006/CIP-008 remain `DEFERRED`. Residual bottleneck remains the
  required gate/image co-wall followed by the protected Deploy floor.

### 2026-09-13 - audit - branch `ci-performance/2026-09-13`

- Runner state: dedicated `.radon-weekend-runner` and `.radon-ci-performance-runner` markers, clean `origin/main` base, GitHub authentication, Python 3.13, 24 required main-protection contexts, and Production's custom branch policy were verified. Stale lock PID `13635` was not live; its PID was recoverably preserved at `/tmp/ci-performance-stale-lock-13635-1789283213` before exclusive lock acquisition.
- Audited range: `f1f59a73..9db44a3f` (12 commits). It changes prior audit/reliability ledgers and task tracking, codemap output, and the web share-P&L component/tests; it does not change CI workflow DAGs, cache keys, Docker contexts, image transfer/provenance, path-filter fallback, required-gate closure, or deploy/health/recovery/rollback code.
- Measurement: fetched 25 recent organic `main` CI runs and classified 20 current samples. Twelve successful mixed/full samples with all gates show createdAt-to-Deploy clocks of 263--967s; p50 291s/p95 746s includes GitHub scheduling/timestamp outliers [34508092057](https://github.com/joemccann/radon/actions/runs/34508092057) and [34655414656](https://github.com/joemccann/radon/actions/runs/34655414656). Ordinary/warm cache state is not a comparable experiment and remains `INSUFFICIENT_SAMPLE`; failures 34642195003/34611662506 and cancellations 34736718992/34736710036 remain reliability evidence only.
- Current representative exact-SHA run [34736734969](https://github.com/joemccann/radon/actions/runs/34736734969) had 3s first-job queue and a 286s primary clock: Path filter 12s -> `scripts-rs` 108s (pytest 96s) plus node image 124s (BuildKit 107s) -> Python coverage 21s -> parallel prestage/prepull 28s/25s -> Deploy 95s (SSH 91s). Across detailed normal samples, `scripts-rs` p50 113s/p95 120s, node image p50 119s/p95 132s, and Deploy p50 105s/p95 141s; queue p50 3s. Queue/scheduling are reported separately, not as source performance.
- Safety/DAG sweep: `.github/workflows/ci.yml:864-1044` keeps the identical full gate closure for prestage/prepull and Deploy, exact SHA images, and non-canceling production deploy. Immutable action pins, cache scopes at `.github/workflows/app-images.yml:40-108`, recursive shard-union and coverage contracts, and fail-closed path classification remain intact. Deployment retains exact-image-before-teardown, transition/rollback and health behavior, and the 40-second stability floor at `cloud/scripts/deploy.sh:83-85,425-440,1430-1505`.
- Candidate ranking: no CIP-012 allocated. The measured `scripts-rs`/node-image co-wall is work-bound and has no evidence of a safe recurring >=15s/10% reduction before the 95--141s protected Deploy floor. Repartitioning risks shard-union completeness and added runner minutes; cache, transfer, duplicate-setup, path-filter, cancellation, provenance, prestage/prepull, recovery, and rollback sweeps found no new source-actionable defect. Expected saving <15s, low confidence, high validation cost/risk; free-plan timing reports no billed minutes. Outcome: `NO_SAFE_CHANGE` / `INSUFFICIENT_SAMPLE`; CIP-005/CIP-007/CIP-009 remain `VALIDATING` and CIP-004/CIP-006/CIP-008 remain `DEFERRED`.
- Verification: `../venv-ci-performance/bin/python -m pytest scripts/tests/test_ci_gate_integrity.py scripts/tests/test_ci_deploy_concurrency.py scripts/tests/test_path_filter.py -q` -- **89 passed in 9.00s**; Ruby YAML parsing, `bash -n scripts/ci_performance_nightly.sh`, and `git diff --check origin/main...HEAD` passed. No source change and zero runner-minute impact. Revert trigger: reject any future candidate that shrinks gate closure, test inventory, coverage, path classification, immutable provenance, health/recovery/rollback, or stability behavior.
- Publication: audit commits `3e94727d` and `09115dcd` (publication metadata), PR [#419](https://github.com/joemccann/radon/pull/419), and rolling issue comment [#196](https://github.com/joemccann/radon/issues/196#issuecomment-5651867765) are published; PR validation belongs to the deliver phase.

### 2026-09-13 - remediate - branch `ci-performance/2026-09-13`

- Runner state: dedicated markers, dated remote branch, GitHub authentication, `origin/main`, and the audit's Production-protection closure were re-verified. The stale `.weekend-runner.lock` PID `23060` was not live and was recoverably preserved at `/tmp/ci-performance-stale-lock-23060-1789283590` before exclusive lock acquisition. `RADON_WEEKEND_REDUCED=1` limits this phase to verified P0/P1 findings.
- Remediation eligibility: CIP-012 supplied zero P0/P1 source-actionable findings. The measured `scripts-rs`/node-image co-wall has no demonstrated safe recurring >=15-second/10% reduction before the protected 95--141-second Deploy floor; repartitioning would risk shard-union completeness and increased runner minutes. No lower-priority change was substituted and no new CIP was allocated.
- Verification: `../venv-ci-performance/bin/python -m pytest scripts/tests/test_ci_gate_integrity.py scripts/tests/test_ci_deploy_concurrency.py scripts/tests/test_path_filter.py -q` -- **89 passed in 8.91s**; Ruby YAML parsing, `bash -n scripts/ci_performance_nightly.sh`, and both `git diff --check` baselines passed. These local results validate safety only, not production timing.
- Safety/impact: no test inventory, coverage, path classification, gate dependency, immutable pin, cache provenance, artifact provenance, exact-SHA verification, health, recovery, rollback, cancellation, or stability behavior changed. Runner-minute impact is zero. Outcome: `NO_SAFE_CHANGE` / `INSUFFICIENT_SAMPLE`; CIP-005/CIP-007/CIP-009 remain `VALIDATING`, CIP-004/CIP-006/CIP-008 remain `DEFERRED`; residual bottleneck remains the required gate/image co-wall then the protected Deploy floor. Revert trigger: reject any candidate that weakens a protected rail.

### 2026-09-14 - audit - branch `ci-performance/2026-09-14`

- Runner state: dedicated `.radon-weekend-runner` and `.radon-ci-performance-runner` markers, clean `origin/main` base, GitHub authentication, Python 3.13, and 24 required main-protection contexts were verified. Stale `.weekend-runner.lock` PID `51377` was not live and was recoverably preserved at `/tmp/ci-performance-stale-lock-51377-1789369615` before exclusive lock acquisition.
- Audited range: `9db44a3f..9b9a65c7` (35 commits, 76 files). It changes cloud drift/read-only contracts, path-filter/codemap scheduling, security/research/model-ladder, web assistant, documentation, ledgers, and tests. No CI workflow, Docker context, image-transfer, deploy, health, rollback, or stability source changed. The changed path-filter surface removed the `test_codemap.py::TestCommittedArtifacts::test_matches_live_graph` cross-tree contract at `scripts/ci/path_filter.py:258-263` and its PR-gate selection assertions at `scripts/tests/test_path_filter.py:308-333`.
- Measurement: fetched 25 recent organic `main` CI runs: 16 successful deployments, 7 cancellations, and 2 failures. The 15 ordinary/warm successful mixed/full samples excluding infrastructure-degraded [34655414656](https://github.com/joemccann/radon/actions/runs/34655414656) (566s primary clock; 151s Deploy wall) have createdAt-to-Deploy p50 275s/p95 364s; queue is 2--3s on representative runs and reported separately. No comparable cold-cache window exists; free-plan timing reports no billed minutes, so runner cost is wall-time only and `INSUFFICIENT_SAMPLE` remains the only valid performance outcome. Cancellations [34775268802](https://github.com/joemccann/radon/actions/runs/34775268802), [34775266084](https://github.com/joemccann/radon/actions/runs/34775266084), [34774784866](https://github.com/joemccann/radon/actions/runs/34774784866), [34758234240](https://github.com/joemccann/radon/actions/runs/34758234240), [34736718992](https://github.com/joemccann/radon/actions/runs/34736718992), [34736710036](https://github.com/joemccann/radon/actions/runs/34736710036), and failures [34642195003](https://github.com/joemccann/radon/actions/runs/34642195003)/[34611662506](https://github.com/joemccann/radon/actions/runs/34611662506) remain reliability evidence only.
- Current representative path: [34776663938](https://github.com/joemccann/radon/actions/runs/34776663938) (exact SHA `9b9a65c7156f1b9d705db5cf6f659590b15297d9`) completed production in 262s: Path filter 8s, `scripts-rs` 115s, exact node image 92s, coverage/fan-in, then Deploy 89s. Comparable [34769073976](https://github.com/joemccann/radon/actions/runs/34769073976) records `scripts-rs` 116s, node image 93s, and Deploy 100s; [34736734969](https://github.com/joemccann/radon/actions/runs/34736734969) records 108s/95s. The work-bound `scripts-rs`/node-image co-wall remains the bottleneck before the protected deployment floor; non-gating Playwright (179--195s) is off the release path.
- Safety/DAG sweep: the full protected gate closure is still identical for prestage/prepull at `.github/workflows/ci.yml:864-997` and for Deploy at `:998-1050`; Deploy retains non-canceling production concurrency, pinned actions, exact-SHA pair verification, coverage fan-in, rollback/recovery, health checks, and the 40-second NRestarts stability floor at `cloud/scripts/deploy.sh:83-85,1430-1505`. Production has its expected custom main branch policy. Recursive shard-union, coverage, cache/provenance, image transfer, duplicate setup, path fallback, cancellation, prestage/prepull, and rollback sweeps found no new timing optimization that clears the 15-second/10% materiality threshold.
- Candidate ranking: `CIP-013` (P0 safety, hand to remediate) restores fail-closed artifact-freshness coverage for the deleted codemap cross-tree contract without returning generated codemap artifacts to per-PR feature branches. Evidence is `f7bb7620` removing the contract and its test coverage; risk is a silent stale or invalid generated import graph, not an asserted elapsed-time win. Expected critical-path effect 0s, confidence high, effort low, runner-minute effect zero on the main deploy path, and validation cost is the path-filter/codemap contract suite. No safe material latency experiment is ranked behind it: repartitioning the 115--116s co-wall has <15s demonstrated ceiling and risks shard-union completeness and runner minutes. Outcome: `NO_SAFE_CHANGE` for performance / `VALIDATING` CIP-013 safety restoration; CIP-005/CIP-007/CIP-009 remain `VALIDATING`, CIP-004/CIP-006/CIP-008 remain `DEFERRED`.
- Verification: `../venv-ci-performance/bin/python -m pytest scripts/tests/test_ci_gate_integrity.py scripts/tests/test_ci_deploy_concurrency.py scripts/tests/test_path_filter.py scripts/tests/test_codemap.py -q` -- **118 passed in 21.01s**; workflow YAML parse, `bash -n scripts/ci_performance_nightly.sh`, Production environment API, and `git diff --check origin/main...HEAD` passed. No production action was invoked. Revert trigger: reject any remediation that shrinks gate closure, test inventory, path fallback, artifact provenance, health/recovery/rollback, or stability behavior.
- Publication: audit commit `7cabd4a3`, PR [#429](https://github.com/joemccann/radon/pull/429), and rolling issue comment are published; PR validation is owned by the later deliver phase.

### 2026-09-14 - remediate - branch `ci-performance/2026-09-14`

- Runner state: dedicated markers, dated remote branch, GitHub authentication,
  `origin/main`, and the audit's Production-protection closure were
  re-verified. `RADON_WEEKEND_REDUCED=1` confines remediation to P0/P1;
  CIP-013 is the sole eligible source-actionable P0.
- CIP-013 hypothesis and change: `f7bb7620` removed the per-PR codemap
  freshness assertion with no replacement at the nightly artifact owner. Add
  `TestNightlyRefresh::test_verifies_generated_artifacts_before_opening_a_pr`
  and make `scripts/codemap_nightly.sh` regenerate then run
  `TestCommittedArtifacts::test_matches_live_graph` before its diff/PR path.
  The expected primary-clock saving is 0s; this is a fail-closed safety
  restoration with zero main-deploy runner-minute impact. Generated artifacts
  remain nightly-owned and are not returned to feature branches.
- Red/green evidence: the new focused test failed before the shell command
  existed and passed after it; `../venv-ci-performance/bin/python -m pytest
  scripts/tests/test_ci_gate_integrity.py scripts/tests/test_ci_deploy_concurrency.py
  scripts/tests/test_path_filter.py scripts/tests/test_codemap.py -q` passed
  **119 tests in 14.46s**. `bash -n scripts/codemap_nightly.sh`, workflow YAML
  parsing, and `git diff --check` passed.
- Serial full baseline: scripts pytest completed **11,527 passed, 50 failed,
  19 skipped** in 1870.27s; cloud and Vitest also failed outside the two
  changed codemap paths, while root pytest passed. The sentinel recorded every
  stage (`scripts=1`, `cloud=1`, `root=0`, `vitest=1`, `DONE 1`); no unrelated
  failure was changed or bypassed. This is local baseline evidence only, not a
  production timing claim.
- Safety/impact: gate selection, recursive inventory, cache/artifact
  provenance, exact-SHA image checks, health, recovery, rollback, cancellation,
  and the 40-second stability floor are unchanged. Outcome: `VALIDATING`
  CIP-013; revert if the nightly flow can publish without a regenerated graph
  passing the committed-artifact contract. Residual performance bottleneck
  remains the `scripts-rs`/node-image co-wall and protected Deploy floor.

### 2026-09-15 - audit - branch `ci-performance/2026-09-15`

- Runner state: dedicated `.radon-weekend-runner` and
  `.radon-ci-performance-runner` markers, clean `origin/main` base, GitHub
  authentication, Python 3.13, and 24 required main-protection contexts were
  verified. Stale `.weekend-runner.lock` PID `41844` was not live and was
  recoverably preserved at `/tmp/ci-performance-stale-lock-41844-1789456014`
  before exclusive lock acquisition.
- Audited range: `9b9a65c7..fe96fdac` (40 commits, 44 files). It changes
  nightly/incident control-plane scripts, security dependency floors, cloud
  runtime and wipe contracts, scanners, docs, ledgers, and tests. CI workflow
  DAGs, image build contexts/cache keys, path-filter fallback, required gate
  closure, exact-image transfer, deploy health/recovery/rollback, and the
  stability window did not change. `scripts/ci_performance_nightly.sh:603-668`
  only expands subscription-billing reroute refusal coverage.
- Measurement: fetched 30 recent organic `main` CI runs: 20 successful
  deployments, 5 cancellations, and 3 failures in the returned window (the
  balance is superseded history). Nineteen comparable mixed/full successful
  deployments excluding docs-only [34870979307](https://github.com/joemccann/radon/actions/runs/34870979307)
  yield createdAt-to-Deploy p50 **284s** / p95 **333s**; first-required-job
  queue is 2--3s in representative runs and is not treated as code time.
  [34911054382](https://github.com/joemccann/radon/actions/runs/34911054382)
  is cache/infrastructure-degraded at 402s and is retained separately:
  its node BuildKit step was 142s versus 5s in warm
  [34910390815](https://github.com/joemccann/radon/actions/runs/34910390815).
  There is still no five-run cold-cache comparison; free-plan timing reports
  no billed minutes. Result remains `INSUFFICIENT_SAMPLE`.
- Current representative DAG: [34909678726](https://github.com/joemccann/radon/actions/runs/34909678726)
  completed production in 333s: Path filter 10s -> `scripts-rs` 141s and node
  image 95s -> Python coverage 21s -> parallel prestage/prepull 12s/17s ->
  Deploy 129s. The latest cache-degraded run is Path filter 10s -> node image
  167s / `scripts-rs` 116s -> Python coverage 20s -> parallel host prep 56s
  -> Deploy 155s. Node BuildKit cache state, not a newly serialized source
  edge, explains that outlier; non-gating Playwright remains off the path.
- Safety/DAG sweep: `.github/workflows/ci.yml:864-1050` keeps identical full
  gate closure for prestage, prepull, and Deploy; both exact-SHA image builds
  stay in that closure, and Deploy concurrency remains non-canceling.
  `.github/workflows/app-images.yml:22-108` preserves pinned actions, isolated
  GHA cache scopes, and exact SHA tags; all workflow actions are SHA pinned.
  Recursive shard-union, coverage merges, fail-closed path fallback, and
  immutable artifact handling remain contracted. `cloud/scripts/deploy.sh:
  1448-1505,1603-1692` retains health, transition recovery, rollback, and the
  40-second NRestarts stability rail.
- Candidate ranking: no `CIP-014` allocated. The observed `scripts-rs` / node
  image co-wall persists, but cache-warm node publication is already 5s and
  its 142s cold/degraded variance lacks a comparable source-controlled sample;
  a cache/key/transfer change cannot be justified without weakening immutable
  inputs or proving a recurring miss. Repartitioning the 116--141s
  `scripts-rs` work-bound shard still has a demonstrated ceiling below the
  15-second/10% materiality floor and risks shard-union completeness and
  runner-minute growth. Expected recurring saving <15s, confidence low, risk
  and validation cost high. Outcome: `NO_SAFE_CHANGE` / `INSUFFICIENT_SAMPLE`;
  CIP-005/CIP-007/CIP-009 remain `VALIDATING`, CIP-013 remains `VALIDATING`,
  and CIP-004/CIP-006/CIP-008 remain `DEFERRED`.
- Verification: `../venv-ci-performance/bin/python -m pytest
  scripts/tests/test_ci_gate_integrity.py scripts/tests/test_ci_deploy_concurrency.py
  scripts/tests/test_path_filter.py scripts/tests/test_codemap.py -q` --
  **119 passed in 15.48s**; Ruby YAML parsing of both workflows, `bash -n
  scripts/ci_performance_nightly.sh`, and `git diff --check origin/main...HEAD`
  passed. No production action was invoked; no source change means zero
  runner-minute impact. Revert trigger: reject any future candidate that
  shrinks gate closure, inventory, coverage, path fallback, immutable
  provenance, health/recovery/rollback, or stability behavior.
- Publication: audit commit `0b30b5c5`, PR
  [#441](https://github.com/joemccann/radon/pull/441), and rolling issue
  [comment](https://github.com/joemccann/radon/issues/196#issuecomment-5676243449)
  are published; PR validation is owned by the later deliver phase.

### 2026-09-15 - remediate - branch `ci-performance/2026-09-15`

- Runner state: dedicated markers, the dated remote branch, GitHub
  authentication, `origin/main`, the audit's 24 required protection contexts,
  and exclusive runner-lock ownership were re-verified.
  `RADON_WEEKEND_REDUCED=1` confines this phase to verified P0/P1 findings.
- Remediation eligibility: the completed audit supplies zero P0/P1
  source-actionable findings. The work-bound `scripts-rs`/node-image co-wall
  has no demonstrated safe recurring >=15-second/10% reduction; cache-degraded
  node variance lacks a comparable source-controlled sample. No lower-priority
  change was substituted and no CIP experiment was allocated.
- Verification: `../venv-ci-performance/bin/python -m pytest
  scripts/tests/test_ci_gate_integrity.py scripts/tests/test_ci_deploy_concurrency.py
  scripts/tests/test_path_filter.py scripts/tests/test_codemap.py -q` passed
  **119 tests in 14.60s**; both workflow YAML files parsed, `bash -n
  scripts/ci_performance_nightly.sh`, and both diff checks passed. The detached
  serial broader baseline prewrote `scripts/cloud/root/vitest` result slots but
  produced no `DONE` sentinel; it is explicitly not counted as a passing gate.
- Safety/impact: no test inventory, coverage, path classification, gate
  dependency, immutable pin, cache or artifact provenance, exact-SHA image
  verification, health, recovery, rollback, cancellation, or 40-second
  stability behavior changed. Runner-minute impact is zero. Outcome:
  `NO_SAFE_CHANGE` / `INSUFFICIENT_SAMPLE`; CIP-005/CIP-007/CIP-009/CIP-013
  remain `VALIDATING`, CIP-004/CIP-006/CIP-008 remain `DEFERRED`. Residual
  bottleneck remains the required gate/image co-wall then protected Deploy
  floor. Revert trigger: reject any candidate that weakens a protected rail.

### 2026-09-17 - audit - branch `ci-performance/2026-09-17`

- Runner state: dedicated `.radon-weekend-runner` and `.radon-ci-performance-runner` markers, clean `origin/main` (`0833758b5ef3583a33386124eb01e01224931c08`), GitHub authentication, Python 3.13, Production custom-branch policy, and all 24 required main-protection contexts were verified. Stale `.weekend-runner.lock` PID `75167` was not live and was recoverably preserved at `/tmp/ci-performance-stale-lock-75167-1789628816` before audit lock acquisition.
- Audited range: `fe96fdac..0833758b` (51 commits, 315 files). CI delta `.github/workflows/ci.yml:717-880` adds four curated chain/workspace E2E specs and four screenshot uploads to the explicitly non-gating Playwright smoke job. It does not change the protected `deploy.needs` closure, path-filter fallback, test-shard membership, coverage merge, cache key/scope, Docker context, immutable action pin, exact-SHA image transfer, health/recovery/rollback, or stability window.
- Measurement: fetched and classified 35 recent organic `main` CI runs: 26 completed deployments, 5 cancellations, and 2 failures in the retained run window; failed/cancelled samples are reliability evidence only. The latest exact-SHA mixed/full release [35177183773](https://github.com/joemccann/radon/actions/runs/35177183773) reached successful Deploy in 274s from `createdAt`, with a 2s first-job queue. The rolling ten latest ordinary mixed/full samples (runs 35177183773, 35145551778, 35135276160, 35133811684, 35128853386, 35048622543, 35038433486, 35029245850, 35019111664, 35012937987) have primary-clock p50 292s/p95 357s. Control-plane-only [35051076130](https://github.com/joemccann/radon/actions/runs/35051076130) at 168s and cache-degraded [34911054382](https://github.com/joemccann/radon/actions/runs/34911054382) at 401s remain separate. No five-run cold-cache before/after class exists; free-plan timing reports no billed minutes, so `INSUFFICIENT_SAMPLE` remains required.
- Current representative DAG: [35177183773](https://github.com/joemccann/radon/actions/runs/35177183773), SHA `0833758b5ef3583a33386124eb01e01224931c08`, had Path filter 9s after 2s queue; the gate fan-out's longest required work was node-image 121s (BuildKit publication 103s) alongside `scripts-rs` 107s (pytest 91s); Python coverage 21s; parallel prestage/prepull 28s/19s; then Deploy 93s (SSH 90s). This is the reconstructed predecessor path, not a sum of parallel jobs. Non-gating Playwright completed in 249s and remains off the release path.
- Safety/DAG sweep: `.github/workflows/ci.yml:910-1082` keeps the identical required closure for prestage, prepull, and Deploy; Deploy is non-canceling and exact-SHA host preparation stays after the full gate set. `.github/workflows/app-images.yml:22-108` retains SHA-pinned actions, isolated content-addressed GHA cache scopes, and exact tags; `cloud/scripts/deploy.sh:83-85,1448-1505,1603-1692` preserves the 40-second NRestarts stability floor, health checks, transition recovery, rollback, and marker. Branch protection returns the expected 24 contexts and Production has its main-only branch policy.
- Candidate ranking: no `CIP-014` allocated. The only CI delta is non-gating and cannot reduce the critical path. The node-image/`scripts-rs` co-wall remains work-bound; no repeated source-controlled cache miss, duplicate transfer/setup, serialized `needs` edge, shard imbalance, or unsafe overlap was measured. A repartition/cache/transfer experiment has demonstrated recurring saving below 15s, low confidence, high safety/validation cost, and risks recursive shard-union completeness or runner-minute growth. Outcome: `NO_SAFE_CHANGE` / `INSUFFICIENT_SAMPLE`; CIP-005/CIP-007/CIP-009/CIP-013 remain `VALIDATING`, CIP-004/CIP-006/CIP-008 remain `DEFERRED`.
- Verification: `../venv-ci-performance/bin/python -m pytest scripts/tests/test_ci_gate_integrity.py scripts/tests/test_ci_deploy_concurrency.py scripts/tests/test_path_filter.py scripts/tests/test_codemap.py -q` -- **119 passed in 17.13s**; both workflow YAML files parsed, `bash -n scripts/ci_performance_nightly.sh`, and base/branch `git diff --check` passed. These are safety evidence, not production timing claims. No production action was invoked; runner-minute impact is zero. Revert trigger: reject any future candidate that shrinks gate closure, inventory, coverage, path fallback, immutable provenance, exact-image verification, health/recovery/rollback, cancellation behavior, or stability behavior.

### 2026-09-17 - remediate - branch `ci-performance/2026-09-17`

- Runner state: dedicated markers, dated remote branch, GitHub authentication, `origin/main`, the audit's 24 required protection contexts, Production custom-branch policy, and exclusive runner-lock ownership were re-verified. `RADON_WEEKEND_REDUCED=1` confines remediation to P0/P1 findings.
- Remediation eligibility: the completed audit supplies zero P0/P1 source-actionable findings. No lower-priority substitute is permitted. The node-image/`scripts-rs` co-wall remains work-bound with no demonstrated safe recurring >=15-second/10% reduction; cache, transfer, shard, DAG, provenance, recovery, and rollback candidates remain `INSUFFICIENT_SAMPLE` or unsafe.
- Verification: focused protected contracts `scripts/tests/test_ci_gate_integrity.py`, `test_ci_deploy_concurrency.py`, `test_path_filter.py`, and `test_codemap.py` passed **119 tests in 14.99s**; both workflow YAML files parsed, `bash -n scripts/ci_performance_nightly.sh`, and base/branch diff checks passed. The detached serial broader stage prewrote `scripts/cloud/vitest` slots but ended without a `DONE` sentinel; it is explicitly not counted as a passing gate or performance sample.
- Safety/impact: no workflow, test, image, cache, artifact, deploy, or trading-state source changed. Test inventory, coverage, path classification, required gates, immutable provenance, exact-SHA verification, health, recovery, rollback, cancellation, and the 40-second stability floor remain unchanged; runner-minute impact is zero. Outcome: `NO_SAFE_CHANGE` / `INSUFFICIENT_SAMPLE`; CIP-005/CIP-007/CIP-009/CIP-013 remain `VALIDATING`, CIP-004/CIP-006/CIP-008 remain `DEFERRED`. Residual bottleneck remains the required node-image/`scripts-rs` co-wall then the protected Deploy floor. Revert trigger: reject any candidate that weakens a protected rail.

### 2026-09-28 - remediate - CIP-014 - branch `ci-performance/2026-09-28`

- Runner state: dedicated `.radon-weekend-runner` and `.radon-ci-performance-runner` markers present. HEAD started at `origin/main` `5c27667c87f314feaf7fbbcaad03613fd9e00546`. `RADON_WEEKEND_REDUCED=1` confines this phase to verified P0/P1. The rolling issue #196 audit comment (2026-09-28) is the checkpoint; this ledger had no entry after 2026-09-17.
- Audited range carried forward: `4f3a972770d442f6fc31c7d2c8a26faa831a3c26..5c27667c87f314feaf7fbbcaad03613fd9e00546`. `audited-through: 5c27667c87f314feaf7fbbcaad03613fd9e00546`.
- Comparable before window (mixed/full successful main deploys, primary clock createdAt to Deploy completedAt): runs 36379054426, 36366891075, 36350192672, 36345053254, 36343933835, 36340006005, 36338310328, 36334033874, 36298313765. n=9, p50 382s, p95 430s. Queue before the first job is 2-3s and is not execution time. Representative run [36379054426](https://github.com/joemccann/radon/actions/runs/36379054426): `pytest (scripts-gh)` 231s (04:45:46Z-04:49:37Z), pytest step 213s, `test_weekend_subscription_only.py` 184.5s / 900 tests on one worker; `pytest (scripts-jm)` 178s (04:45:46Z-04:48:44Z), `test_loop_lifecycle_adversarial.py` 118.8s / 172 tests. `scripts-rs` 157s is the next wall. Node image is off the critical path on this window.
- Hypothesis: `--dist loadfile` cannot split a module. Moving the four heavy subscription classes (53.0s, 51.3s, 38.7s, 29.9s) and the two lifecycle floors (50.8s detach, 33.0s reclaim) into separate modules the current `scripts-gh` and `scripts-jm` globs already collect lets the existing workers run them together. No new shard. Predicted push-to-deploy p50 about 330s (about 52s, 14%) once both tails fall near a 105s job and `scripts-rs` (~140-158s) becomes the wall. One-file-only split does not clear 10%. Outcome stays `VALIDATING` until five comparable mixed after-runs.
- Changed paths: `scripts/tests/weekend_subscription_only_lib.py`, `scripts/tests/loop_lifecycle_adversarial_lib.py`, `scripts/tests/test_weekend_subscription_only_*.py`, `scripts/tests/test_loop_lifecycle_adversarial_*.py`, `scripts/tests/test_cip014_loadfile_tails.py`, `scripts/tests/test_path_filter.py` (web-fixture exemption follows the uncollected lib), `docs/operations.md`, `docs/security-approved-tools.md`. Workflow YAML, shard count, `--dist loadfile`, deploy gates, coverage, and the 40s stability window are unchanged.
- Red then green: `test_cip014_loadfile_tails.py` failed 2 / passed 5 while both suites were single files. After the split, 7 passed. Collect-only inventory stayed 1072 (900 + 172).
- Gates, serial on a contended host (load > 10), not a timing sample: contract set `test_ci_gate_integrity.py` `test_ci_deploy_concurrency.py` `test_path_filter.py` `test_codemap.py` `test_cip014_loadfile_tails.py` — 127 passed, 1 skipped in 22.12s. The seven slice modules — 1071 passed, 1 skipped. The detach module and the 33s reclaim case together under `-n 2 --dist loadfile` — 5 passed in 59.99s. Ruby YAML parse of `ci.yml` and `app-images.yml`, `bash -n scripts/ci_performance_nightly.sh`, and `git diff --check origin/main` passed.
- Safety: same tests, same shard globs, same worker count. Lifecycle process cases take `tmp_path` (four read-only source comparisons are the exception). Revert if either shard flakes or `test_pytest_shard_union_equals_recursive_collection` fails. Runner minutes should fall with the two shorter jobs; no shard was added. Free plan reports no billed milliseconds.
- Not in this reduced run: CIP-009 stays `VALIDATING` (a late Vitest shard still finishes before prestage; not source-actionable). CIP-013 stays `VALIDATING` (the codemap check is already on main; waiting on an organic nightly log). CIP-002, CIP-003, CIP-004, CIP-006, CIP-007, CIP-008 stay deferred at P2/P3. CIP-005 stays off the critical path, as the audit recorded.
- Residual bottleneck after this lands: `scripts-rs` around 140-158s, then the protected deploy floor. Performance outcome: `VALIDATING` / `INSUFFICIENT_SAMPLE` (0 of 5 after-runs).

### 2026-09-29 - CIP-015 - record Flex retry sleeps instead of waiting on fake SSH - VALIDATING

**Audit and scope.** Audited `6a19490baab85b91d0dd02511c36749c8d23718c..c274a773228ed29226721694370d3a1c2739494e`
(six commits, 164 changed paths), on `ci-performance/2026-09-29` only.
No open `ci-performance/*` PRs. CIP-014 is merged; CIP-015 is the next ID.
The runner migrations (#786/#791) retire the old wrapper test inventory and
change the current bottleneck. Their speedup cannot be credited to CIP-014
or tonight's work. This experiment changes two test files only; production
code, workflow, shard membership and count remain unchanged.

**Measurement.** Thirty organic `main` push runs, latest 36502433090.
The implicit-repository `gh run list` initially returned an old September 19
window; `--repo joemccann/radon` agrees with the Actions workflow API on the
September 29 window below. `gh run view --log` omitted reusable image jobs;
`--log --job` returned empty output, so image evidence uses the Actions job
logs API. Tabbed workflow logs were parsed with `line.split('\t', 2)`;
raw job logs have timestamps directly. All elapsed values use workflow
createdAt to successful Deploy completedAt, never workflow updatedAt.
Quantiles use linear interpolation. Warm means the image dependency steps
are CACHED and applicable uv restores hit, not that all source layers hit.
Queued means any required job started >15s after its actual predecessors
completed; first-job queue is reported separately. No queue gain is claimed.
These rolling health cohorts cross source revisions and are not an experiment
acceptance comparison. Cold successful cohort: zero.

| Class | Cache | Queue state | n | p50 | p95 | Initial queue p50/p95 | Gate p50/p95 | Runner seconds p50 | Runs |
|---|---|---|---:|---:|---:|---|---|---:|---|
| mixed | warm | ordinary | 6 | 359.5 | 407.2 | 2.0/3.5 | 225.5/263.5 | 2628.5 | 36502433090, 36457689300, 36445686994, 36431446311, 36428306493, 36427174355 |
| mixed | warm | queued | 10 | 384.0 | 431.4 | 2.5/3.0 | 242.5/290.1 | 2692.5 | 36487944594, 36485793872, 36473577042, 36467607737, 36461578479, 36444746794, 36440701678, 36432859704, 36379054426, 36366891075 |
| docs | warm | ordinary | 1 | 189.0 | 189.0 | 3.0/3.0 | 82.0/82.0 | 222.0 | 36458669324 |
| web | warm | rerun | 1 | 2290.0 | 2290.0 | 3.0/3.0 | 133.0/133.0 | 1564.0 | 36452937300 |
| python | warm | ordinary | 1 | 407.0 | 407.0 | 3.0/3.0 | 261.0/261.0 | 1518.0 | 36401307340 |

Reliability: 19 success, 8 cancelled, 3 failure. The three failures
(36460098792, 36443511899, 36432259362) refused stale main SHAs before
teardown. Cancelled 36459367579 nevertheless completed a stable deployment
in 413s; it remains excluded from performance wins. Web run 36452937300
is attempt 2: 2290s is a REAL createdAt-to-deployment interval, not a
skipped-job timestamp error. Attempt 1 failed durable transition recovery
on retired `radon-forktest` units; its deploy began 16:44:58Z, and attempt 2
began 17:17:13Z. This is recovery/degraded evidence, not a warm performance
win. Main subsequently fixed transient-unit selection in #783. No main
rerun or workflow dispatch was requested tonight. No rollback was observed
in the ordinary success cohort; the failed recovery stays in this record.
Runner usage sums job wall seconds, including non-gating work; the free-plan
`/timing` endpoint reports zero billable ms. Rerun wall sums below describe
the latest job listing and are lower bounds on cumulative attempts.

| Run | Class/cache | State | Initial / largest gate queue | Release seconds | Runner seconds |
|---|---|---|---|---:|---:|
| 36502433090 | mixed/warm | success/ordinary | 2s / 4s | 303.0 | 2404 |
| 36487944594 | mixed/warm | success/queued | 2s / 58s | 395.0 | 2478 |
| 36487742441 | mixed/warm | cancelled/queued | 3s / 52s | none | 1916 |
| 36487702899 | mixed/unknown/unknown | cancelled/queued | 3s / 57s | none | 1520 |
| 36487665210 | web/warm | cancelled/ordinary | 3s / 4s | none | 1009 |
| 36485793872 | mixed/warm | success/queued | 2s / 72s | 383.0 | 2630 |
| 36473577042 | mixed/warm | success/queued | 2s / 39s | 357.0 | 2684 |
| 36467607737 | mixed/warm | success/queued | 3s / 70s | 427.0 | 2678 |
| 36461578479 | mixed/warm | success/queued | 2s / 39s | 344.0 | 2755 |
| 36460098792 | mixed/warm | failure/queued | 2s / 39s | none | 2550 |
| 36459367579 | mixed/warm | cancelled/queued | 3s / 22s | 413.0 | 2746 |
| 36458669324 | docs/warm | success/ordinary | 3s / 4s | 189.0 | 222 |
| 36457689300 | mixed/warm | success/ordinary | 2s / 6s | 334.0 | 2550 |
| 36452937300 | web/warm | success/rerun | 3s / 1938s | 2290.0 | 1564 |
| 36445686994 | mixed/warm | success/ordinary | 2s / 9s | 344.0 | 2617 |
| 36444746794 | mixed/warm | success/queued | 3s / 72s | 435.0 | 2740 |
| 36444548465 | mixed/warm | cancelled/queued | 3s / 51s | none | 1930 |
| 36444399219 | mixed/warm | cancelled/queued | 3s / 23s | none | 1911 |
| 36443511899 | mixed/warm | failure/ordinary | 2s / 7s | none | 2554 |
| 36442429286 | mixed/warm | cancelled/rerun | 3s / 593s | none | 2716 |
| 36440701678 | mixed/warm | success/queued | 3s / 39s | 342.0 | 2772 |
| 36432859704 | mixed/warm | success/queued | 3s / 79s | 370.0 | 2682 |
| 36432655341 | mixed/warm | cancelled/ordinary | 3s / 4s | none | 2237 |
| 36432259362 | mixed/warm | failure/ordinary | 3s / 9s | none | 2356 |
| 36431446311 | mixed/warm | success/ordinary | 2s / 6s | 375.0 | 2814 |
| 36428306493 | mixed/warm | success/ordinary | 2s / 14s | 417.0 | 2773 |
| 36427174355 | mixed/warm | success/ordinary | 4s / 4s | 378.0 | 2640 |
| 36401307340 | python/warm | success/ordinary | 3s / 4s | 407.0 | 1518 |
| 36379054426 | mixed/warm | success/queued | 3s / 38s | 409.0 | 2701 |
| 36366891075 | mixed/warm | success/queued | 2s / 38s | 385.0 | 2758 |

**Current critical path.** Run [36502433090](https://github.com/joemccann/radon/actions/runs/36502433090),
SHA c274a773228ed29226721694370d3a1c2739494e, 303s total:
2s queue -> Path filter 13s -> 2s hop -> scripts-df 142s -> 2s hop ->
pytest coverage 19s -> 4s hop -> prepull 18s -> 4s hop -> Deploy 97s.
Prestage runs alongside prepull, after the same complete gate set, and takes
9s. Gates authorize at +180s. The longest actual predecessor chain is
reconstructed from needs, not a sum of sibling durations. Python shard walls
46-142s (3.09x max/min); Vitest 72-107s (1.49x). The next Python wall is
npsz 107s; its gate would authorize near +145s, ahead of current +180s.
The web coverage gate completes +137s and the node image +116s.

Job breakdown below: setup is job start to first execution step; execution
is test/build/SSH/scan steps; cleanup/gaps include artifact and post steps.
Queue is measured after actual needs, not workflow start.

| Job (Actions ID) | Queue after needs | Setup | Execution steps | Cleanup/gaps | Wall |
|---|---:|---:|---:|---:|---:|
| Path filter (109196150181) | 2s | 8s | 2s | 3s | 13s |
| Secret scan (gitleaks) (109196150324) | 2s | 8s | 1s | 2s | 11s |
| Exact app images / Build python image (109196206786) | 3s | 11s | 44s | 6s | 61s |
| Exact app images / Build node image (109196206822) | 2s | 9s | 82s | 10s | 101s |
| pytest (cloud al) (109196215119) | 2s | 11s | 91s | 4s | 106s |
| pytest (cloud edge) (109196215155) | 2s | 10s | 70s | 4s | 84s |
| Perimeter smoke (next start + curl) (109196215258) | 2s | 16s | 31s | 4s | 51s |
| Playwright P0-financial smoke (non-gating) (109196215367) | 2s | 2s | 312s | 8s | 322s |
| Vitest (shard 2/8) (109196215563) | 2s | 17s | 79s | 6s | 102s |
| Vitest (shard 5/8) (109196215588) | 3s | 16s | 86s | 5s | 107s |
| Vitest (shard 7/8) (109196215609) | 3s | 20s | 81s | 5s | 106s |
| Vitest (shard 6/8) (109196215620) | 2s | 13s | 70s | 3s | 86s |
| Vitest (shard 3/8) (109196215622) | 2s | 17s | 51s | 4s | 72s |
| Vitest (shard 4/8) (109196215654) | 2s | 13s | 74s | 4s | 91s |
| pytest (scripts-ac) (109196215711) | 2s | 18s | 48s | 4s | 70s |
| Vitest (shard 1/8) (109196215718) | 2s | 16s | 80s | 5s | 101s |
| Vitest (shard 8/8) (109196215748) | 2s | 12s | 77s | 3s | 92s |
| pytest (scripts-df) (109196215801) | 2s | 17s | 123s | 2s | 142s |
| pytest (scripts-rs) (109196215928) | 2s | 9s | 83s | 3s | 95s |
| pytest (scripts-gh) (109196215929) | 2s | 12s | 29s | 5s | 46s |
| pytest (scripts-npsz) (109196215974) | 2s | 9s | 95s | 3s | 107s |
| pytest (scripts-daemons) (109196215978) | 2s | 12s | 30s | 6s | 48s |
| pytest (scripts-i) (109196215993) | 2s | 10s | 65s | 3s | 78s |
| pytest (scripts-jm) (109196216017) | 2s | 13s | 66s | 7s | 86s |
| pytest (rest) (109196216079) | 4s | 8s | 62s | 4s | 74s |
| Vitest coverage ratchet (109196711005) | 3s | 4s | 3s | 2s | 9s |
| pytest coverage ratchet (109196861726) | 2s | 12s | 5s | 2s | 19s |
| Prestage VPS release (109196959638) | 2s | 2s | 6s | 1s | 9s |
| Prepull exact app images (109196959668) | 4s | 1s | 15s | 2s | 18s |
| Deploy to VPS (109197058119) | 4s | 1s | 95s | 1s | 97s |

**Images/cache/deploy.** Latest Python build/publish step 43s, image export
2.4s, cache export 1.3s; node step 82s, Next build 28.5s, image export
14.2s, cache export 12.3s (exports overlap; do not add them). Node context
22.63MB/0.5s, cached dependency unpack about 26.6s. Image job IDs
109196206786/109196206822. Current cache API inventory: 453 entries,
10,863,611,815 bytes, 207 main entries; no measured repeated dependency miss
in the successful sample cohort. Prepull job 109196959668 is 18s, its pull
step 15s. Deploy job 109197058119 is 97s, SSH 95s: prestaged release reused
00:22:04Z; promotion begins 00:22:07Z; all restarted units active
00:22:37Z; 40-second stability confirmed 00:23:19Z; job complete
00:23:30Z. Required health, recovery, rollback artifacts, transition journal,
green marker, exact-SHA Python/node verification and non-cancelling deploy
concurrency are unchanged.

**Ranked candidates, before editing.**

1. **CIP-015, selected:** `scripts/tests/test_flex_sftp_pull.py:804-871`
   (base lines), `test_flex_pull_sftp_get_reset.py:96-145`, production retry
   policy `scripts/flex_sftp_pull.py:79-80,290,305`, shard
   `.github/workflows/ci.yml:346-347`. Latest df job 109196215801 is 142s,
   pytest step 123s (pytest session 121.29s). Its JUnit has 118.2s total
   testcase work, 77.3s in the Flex pull file and 14.0s in reset regressions.
   On four CPUs the work floor is ~30s, so this is a serial file tail,
   not work saturation. Eleven 2s+5s backoffs produce 77s in the first file;
   two more produce 14s in the second. Replace waiting with recorded delay
   requests and matching monotonic advancement in these fake-SSH tests.
   Expected critical-path saving ~35s (303 -> ~268s, 11.6%), bounded by
   npsz/web/image peers; expected runner wall reduction 60-77s (2.5-3.2%).
   High confidence in removed waiting, medium in release gain, low safety
   risk with unchanged assertions and added retry-policy checks. Validation:
   focused tests plus PR Linux gates, then organic before/after cohorts.
2. **CIP-002, DEFERRED:** node `COPY scripts` before Next compilation,
   `docker/app/Dockerfile.node:65-66,84`; latest node job above completes
   +116s, below projected +145s gates. Zero current critical-path gain;
   cold/layer ownership and image verification cost remain material.
3. **CIP-003/CIP-005, DEFERRED/INSUFFICIENT_SAMPLE:** Vitest imbalance
   and npsz work, `.github/workflows/ci.yml:242,354-355`; latest Vitest
   shard 5 job 109196215588 takes 107s, npsz job 109196215974 takes 107s.
   Optimizing either alone after CIP-015 exposes the other within ~8s.
   Additional shards raise runner usage; no demonstrated independent 15s
   win. Low confidence, medium validation cost, no change selected.
4. **CIP-004, DEFERRED:** duplicate fetch/scheduled-unit reconciliation,
   `.github/workflows/ci.yml:1131`, `cloud/scripts/deploy-root-helper.sh`
   sync-scheduled-units. Historical 8-10s ceiling; latest finalization
   tail ~11s after stability. Medium confidence, higher recovery risk and
   validation cost; below materiality. Do not trim restart/health/stability.
5. **CIP-009, INSUFFICIENT_SAMPLE:** runner queue gaps 16-86s in queued
   samples, workflow fan-out. Latest maximum gate hop 4s, so no recurring
   source-controlled gain demonstrated; fewer shards may serialize work.
   Queue variability cannot be counted as an experiment win.
6. **CIP-006/CIP-007/CIP-008, DEFERRED:** deploy timing instrumentation,
   browser setup and demo rebuild. Zero demonstrated deploy-path saving;
   no observability-only or non-gating refactor substituted for optimization.

**CIP-015 baseline/hypothesis recorded before editing.** Strict current
inventory before cohort contains only 36502433090 (mixed/warm/ordinary):
303s release, 142s df, 180s gate, 2404 runner-seconds. Earlier Flex df
samples 36487944594 (139s), 36485793872 (141s), 36473577042 (145s),
36467607737 (151s) have the same sleeping tests but different retired-wrapper
inventory/queue conditions. They demonstrate the file cost, not five matched
release samples. Expected saved seconds above are predictions, not measured
after values. Revert trigger: any changed retry/outcome/timeout semantics,
attributable flake, inventory loss, or attributable failure of acceptance.

**Change and verification.** The opt-in `sftp_retry_clock` replaces only
`flex_sftp_pull.time`; sleep calls are recorded and add to real monotonic
elapsed time. Other modules and mtime tests retain real time. All existing
outcome/heartbeat/file assertions remain; reset tests additionally assert
exact 2s/5s requests, including both runs of per-account/query failures.
Three added cases pin three attempts, (2,5,10) retry policy, 90s transport
timeout, timeout exhaustion, host-key no-retry, and virtual elapsed budget.
Production source and budgets were not changed.

Red: the new delay assertion failed against the uninstrumented fixture
(1 failed, 7.68s). Green: 38 existing cases passed, then 136 focused
Flex/deadline/gate/inventory/path-filter cases passed with the three added
policy cases. Separate cloud invocation: 49 image/action-pin contracts
passed. Collection: 38 original, 3 added, 0 removed. Python syntax and both
workflow YAML files parse; no YAML/JSON/TOML/shell file changed. Diff check
and secret-pattern scan passed. Local durations are diagnostic only.
Full suites, Vitest, Docker and workflow lint are delegated to PR CI as
required by this runner's tool constraints; no local result claims them.

| Job | Before | After | % change |
|---|---|---|---|
| pytest (scripts-df) | 142s | pending | TBD until 5 samples |

Before is Actions run 36502433090, job 109196215801, not a local timing.
Status VALIDATING, zero after-main samples. Acceptance requires five
comparable before and five after: same-class/cache p50 >=10% and >=15s
faster, p95 no worse by >5% or >15s, cold p50 <=10% worse, runner minutes
<=20% increase unless disclosed, and every inventory/gate/provenance/health/
recovery/rollback rail intact. Neither a green PR nor one fast main run
accepts the experiment.

**Carry-forward findings.** No previous entry is rewritten.

- CIP-002/003/004/006/008: DEFERRED as ranked above. Before anchors remain
  CIP-002 node ~82s versus cached 16-19s on 33356840635; CIP-003 web gate
  ~106s (33359053839); CIP-004 ~7s+4s on 33598078630; CIP-006 seven of twenty
  historical deploys with 60s gateway waits; CIP-008 27s demo work off path.
- CIP-005: INSUFFICIENT_SAMPLE (previously VALIDATING). Before clean mixed
  releases 235,236,237,240,247,250,252,254s recorded in stage-2 entry;
  original shard npsz119s, rs~103-108s. Runner migrations now confound those
  inventories; no acceptance or performance rejection inferred from them.
- CIP-007: DEFERRED (previous comments also say VALIDATING). Historical
  setup tails 319-448s, ordinary 5-8s; first after 34009244091 normal.
  It is off the release critical path. Keep bounded provisioning; no claim
  of a production latency win. Five matched step samples and unchanged spec
  count remain its specific validation requirement.
- CIP-009: INSUFFICIENT_SAMPLE (previously VALIDATING). Before anchors
  34009244091,33983869958,33983574603,33983111642,33938475254,33935134766,
  33917247042,33913674034,33912581935,33911671244: p50~256s/p95~305s,
  observed fan-out delays 36-37s. Queue variability and changed inventory
  prevent attributing today's release times to the fan-out reduction.
- CIP-013: VALIDATING, safety-only, zero predicted deployment savings.
  Before safety baseline f7bb7620 removed the freshness contract; the
  2026-09-14 ledger records red/green and nightly-owner restoration.
  Organic codemap merge #768 exists but Actions cannot attest the local
  pre-publication nightly command. No host access used; nightly log proof
  remains unavailable to this Actions-only audit.
- CIP-014: INSUFFICIENT_SAMPLE, now superseded by wrapper retirement.
  Prior recorded before mixed/warm runs 36340006005,36343933835,36345053254,
  36350192672,36366891075,36379054426,36427174355,36428306493,36431446311
  (p50 385s/p95 430s); prior after 36432859704,36440701678,36444746794,
  36445686994,36457689300,36461578479,36467607737,36473577042
  (p50 350s/p95 432s). That 9% reduction did not meet 10%, and mixed queue
  conditions prevent acceptance. #786/#791 subsequently removed the target
  wrapper suites; no further clean five-sample attribution is possible.
  No attributable safety regression or slowdown demonstrated, and no revert
  of retired systems is proposed. Acceptance for all performance findings
  remains the five-before/five-after contract above, including cold samples.

**Gate audit.** Branch rules expose the active main-review ruleset
24143098, one approval plus last-push approval; no required-status-check
contexts are returned. Classic protection is inaccessible without admin.
Operator check: compare Settings > Branches > main > required status checks
with the deploy needs closure. Locally the complete 12-job gate set is
identical for prestage/prepull/deploy (plus both preparation jobs on deploy),
including both coverage ratchets, secret scan, fail-closed path filter,
contracts, images and perimeter smoke. All third-party action uses remain
SHA-pinned. No gate, source ownership, artifact reuse, exact-SHA image,
health, recovery, rollback, concurrency or stability behavior changed.


## CIP-016 - reuse the gated exact image when prestage defers (2026-10-03)

Status: **VALIDATING**; publication previously BLOCKED by workflow-token scope.
This resumes the reserved, unpublished CIP-016 from issue #196's October 2
checkpoint; the ID is not allocated to a new experiment. No open performance
PR exists, and the ledger on origin/main still ends at CIP-015.

**Pre-edit baseline and hypothesis.** Actions run 36924192928, Deploy to VPS
job 110578504846: mixed/warm/ordinary, workflow-created to deployment-completed
342s, gate 155s, deploy wall 163s / SSH 161s, total runner wall 2651s.
Prestage deferred for control-plane mismatch; final deployment compiled Next
from 20:51:12Z through its trace audit at 20:51:59Z, despite the gated exact
image already containing that build. Enable the existing opt-in only after
recovery and control-plane synchronization in the immutable final invocation.
Expected net saving 40-47s on this fallback (about 12-14% of that release),
medium confidence in recurring impact: only one matching fallback baseline.
Runner effect: approximately 40-47 fewer seconds, under 2%, no new shards.
Affected paths: .github/workflows/ci.yml and cloud/tests/test_ci_deploy_image_reuse.py.

**Safety and revert trigger.** The original proof still requires a full
40-character SHA, installed/target container drop-in equality, loaded unit
paths/environment/ExecStart, no pending daemon reload, retained host BUILD_ID
and successful exact-image pair pull. Every failed proof compiles normally;
the independent pair verification still precedes teardown. Recovery runs
before the opt-in. No cache key, inventory, coverage, path ownership, required
needs, health check, 40-second stability window, rollback artifact, transition
journal, green marker or non-cancelling deploy lock changes. Revert on any
attributable provenance/runtime/rollback/recovery regression, flake, rail
violation or established performance rejection. Manual invocations remain
unopted-in.

**Current Actions audit.** Origin/main 15bdb9a4bb09a3bae00fae7e6c4d3b9f8e838489,
18 commits / 117 paths since cb47c52ab055221fd7d88ead72ff28acb554e7d7.
Thirty organic main pushes: no synthetic workflow run or production access.
Newest 37096358725: release 331s, all required gates authorize at +153s,
initial queue 2s, total runner wall 2439s. Critical predecessor is node image
111127037114 (136s wall / build 110s), then prepull 111127410108 (18s),
then deploy 111127461351 (155s / SSH 153s). Deploy reuses prestage and spends
about 61s waiting for advisory Gateway readiness before teardown. This wait
and all health/recovery guarantees remain unchanged. The node-image lead
over the next gate is only 8s; current test-family balance improvements
usually expose a peer gate within 1-14s, below materiality. No additional
candidate meets the measured safety/impact bar. Full cohort tables, cache
strata, per-job timing, Linux module work and carry-forward findings are in
tonight's single issue #196 comment. Queue changes are not code gains.

| Job | Before | After | % change |
|---|---|---|---|
| Deploy to VPS (prestage-deferred fallback) | 163s | pending | TBD until 5 samples |

Before: Actions run 36924192928, job 110578504846. Zero after-main samples;
the whole-class result must also improve, rather than accepting a rare
fallback in isolation. Five comparable before and five after required: same
class/cache p50 at least 10% and 15s faster; p95 no worse than 5% or 15s;
cold p50 no worse than 10%; runner minutes no more than 20% higher unless
disclosed; all test/gate/provenance/health/recovery/rollback rails intact.
Neither local timing nor green PR CI establishes a win.

**Verification.** Restored the checkpoint's nine-case executable regression
on tonight's current source: 2 failed / 7 passed before, 83 passed after
with frozen-artifact, prestage, image and action-pin contracts. Gate/inventory/
path-filter contracts pass separately. YAML and every inline shell script
parse; all 58 action references across the three CI/image workflows are
pinned. Diff checks and secret-pattern review precede commit. Full suites,
Vitest, Docker builds and workflow lint are delegated to PR CI on this
runner; none is claimed locally. Publication and exact-head CI depend on
GitHub accepting this workflow change; the October 2 token lacked workflow
scope and tonight's read-only scope header still reports repo only.


## CIP-018 - rebalance test_v* suite from scripts-npsz to scripts-gh (2026-10-05)

Status: **VALIDATING**.

**Pre-edit baseline and hypothesis.**
Across 28 comparable successful main push runs, `pytest coverage ratchet` was
the final gate authorizing deployment in 12 releases. In `py-tests`, `scripts-npsz`
is severely work-bound on Linux runners: 95 test modules, 1950 tests, and 144.2s
of raw test execution time (job wall 100-112s, pytest step 82-101s), dominated by
`test_vixcor.py` (49.89s) and `test_vixts.py` (11.58s). In contrast, `scripts-gh`
has only 32 modules and 15.4s of test execution (job wall 42-45s, pytest step 25-33s).
Moving `test_v*.py` (11 modules, ~64s test work) and lead module `test_vixcor.py`
from `scripts-npsz` into `scripts-gh`, and designating `test_path_filter.py` as
the collection lead for `scripts-npsz` (`test_[n-p]*.py`, `test_[t-u]*.py`,
`test_w[!e]*.py`, `test_[x-z]*.py`), balances test work to ~79.4s in `scripts-gh`
and ~80.2s in `scripts-npsz`.
Expected critical-path saving: 35-45s on `scripts-npsz` job, reducing deploy
authorization latency by 20-27s on pytest-gated releases. Runner minutes: flat
(work reallocated between existing shards; zero new shards). High confidence in
balanced execution; zero production runtime risk.
Affected paths: `.github/workflows/ci.yml`, `scripts/tests/test_ci_deploy_concurrency.py`, `CI_PERFORMANCE_LOG.md`.

**Safety and revert trigger.**
Shard membership remains glob-derived; partition tests enforce 0 overlap, 0
missing files, and complete directory representation. All 1950 tests continue
to execute; test isolation, coverage ratchet (56%), and deploy dependency
closures are untouched. Revert on any module failure on its new shard in PR CI
or the first five organic main runs, or if `scripts-npsz` or `scripts-gh` job wall
exceeds 90s.

| Job | Before | After | % change |
|---|---|---|---|
| pytest (scripts-npsz) | 112s | pending | TBD until 5 samples |

Before: Actions run 37224252323, job 111500572258 (112s wall / 101s pytest step).
Additional before samples: 37223269249 (111s), 37222279939 (112s), 37220425944 (100s),
37219711133 (108s). Five comparable before and five after required: same-class/cache
p50 at least 10% and 15s faster; p95 no worse than 5% or 15s; cold p50 no worse than 10%;
runner minutes no more than 20% higher unless disclosed; all test/gate/provenance/health/
recovery/rollback rails intact. Neither local timing nor green PR CI establishes a win.

**Verification.**
Added failing contract assertions in `scripts/tests/test_ci_deploy_concurrency.py`
(`test_pytest_shards_then_combines_coverage_ratchet` and `test_heavy_pytest_modules_lead_their_shard`);
verified red (2 failed, 35 passed), then green (37 passed) after `ci.yml` update.
All 95 standing contract tests pass (`test_ci_deploy_concurrency.py`, `test_ci_gate_integrity.py`,
`test_path_filter.py`). Cloud contracts pass (`test_ci_deploy_image_reuse.py`, `test_caddyfile.py`).
`ci.yml` YAML syntax verified valid. Full test suites, Vitest, Docker builds, and workflow lint
are delegated to PR CI per runner constraints.

## 2026-10-06 - CIP-018 review and surgical revert

Status: **REJECTED** under its recorded shard-wall revert trigger. Restoration
is **VALIDATING** until PR CI completes; no production performance win is
claimed. CIP-019 remains unused. This entry appends evidence without rewriting
the original experiment or its five before anchors.

**Trigger and decision recorded before the workflow repair.** Organic main
run [37357797556](https://github.com/joemccann/radon/actions/runs/37357797556),
job [111924636029](https://github.com/joemccann/radon/actions/runs/37357797556/job/111924636029),
`pytest (scripts-gh)`: 93s wall, 76s pytest execution, 11s setup, 1s startup,
3s queue reported separately. The original CIP-018 entry says to revert if
`scripts-npsz` or `scripts-gh` wall exceeds 90s. This is the sixth successful
post-merge run (nine successful post-merge runs observed). The recorded
wall-time trigger has no first-five limit; the module-failure trigger does. It is an ordinary mixed/warm run, without an anomalous
checkout/cache/setup interval. Linux JUnit records 957 tests / 75.4s test work
in gh and 1638 tests / 48.9s work in npsz. The full release succeeded in 259s;
this is a predeclared experiment stop, not evidence of a failed deployment or
an attribution claim about a whole-release regression.

**Before and after evidence.** Original before anchors are retained:
37224252323, 37223269249, 37222279939, 37220425944, 37219711133. Today's
Actions job timestamps give npsz walls 112/111/112/92/116s respectively,
which corrects the previous ledger's 100/108s for the last two without
rewriting it. Path-filter logs arm both full gates on these five runs;
37224252323 is startup-degraded, 37223269249 ordinary, the other three
queued. Do not pool them to claim acceptance. All post-merge successful
runs are 37411423244, 37409193643, 37406286981, 37357797556, 37351413778,
37347531671, 37344719250, 37343432200, 37339970805. No synthetic samples.
The current 30-run window has only three pre-merge mixed/warm/ordinary
releases versus five after: before p50/p95 268.0/279.7s, after 286.0/306.8s.
Inventories and host preparation also changed; this is descriptive, not a
causal slower-release comparison. Neither this small before cohort nor the
PR-only 58s shard timing establishes the required five-before/five-after win.

**Restoration hypothesis and expected cost.** Restore exactly the two glob
rows and original heavy-module lead ownership from before #910. No shard is
added; the same work remains on nine machines. npsz will likely return toward
its 100-116s baseline and gh toward 39-51s. Gate closure may lengthen by
roughly 0-25s depending on sibling gates. This is disclosed recovery of a
rejected experiment, not a new time-saving proposal. Runner minutes are
expected approximately flat; no measured post-revert main sample exists.
Affected paths: `.github/workflows/ci.yml` and
`scripts/tests/test_ci_deploy_concurrency.py`, plus this append-only record
and the task checklist. Main-only Production environment bindings added by
#915 remain intact. No unrelated main changes are reverted.

| Job | Before restoration | After restoration | % change |
|---|---|---|---|
| pytest (scripts-gh) | 93s | pending | TBD until 5 samples |
| pytest (scripts-npsz) | 60s | pending | TBD until 5 samples |

Both rows cite run 37357797556; npsz job 111924636164. These are the stopped
experiment's current job walls, not a promise of faster restoration.

**Safety and verification.** New glob-derived V-family ownership/early-lead
regression: 1 failed / 37 passed on the optimized workflow before the repair.
The repair restores original owners and strict matching pins; full partition,
recursive inventory union, coverage and production-host gate contracts remain
required. It preserves fail-closed path classification, 56% Python and all
Vitest coverage ratchets, every `needs` and result guard, exact 40-character
image pair proof before teardown, fallback/recovery, retained artifacts,
transition journal, green marker, 40-second stability and non-cancelling
deploy concurrency. Revert the restoration only through a new reviewed
experiment with matched Linux/release evidence; never loosen the trigger or
a gate to call CIP-018 accepted. Focused green results and exact-head CI are
recorded in the PR and tonight's one issue #196 comment. Local full suites,
Vitest, Docker builds and workflow lint are left to PR CI per runner contract.

**Audit and ranking.** Main 393345550d521548808d9884be0e5ab10ae48854:
11 commits / 78 paths since actual checkpoint
72e09ffb18ceba5ebf485b66ee052b00fc7956c6. The previous issue's 72e09ffb full
marker was invalid; its short prefix resolves uniquely and matches Actions
run 37224252323's head SHA. No open ci-performance/* PR existed at entry.
Date-filtered Actions API and gh query agree on the newest 30 organic main
runs: 26 success, one hosted-runner acquisition failure, three cancellations.
No completed sample is discarded from reliability; zero rollback observed.
Full cohort tables, critical path, Linux module timings, cache classifications,
per-job queue/setup/execution, candidate rankings and all carried findings are
in tonight's rolling comment, as required by this run's explicit delivery
contract. No other candidate passes recurring materiality and safety together.

## CIP-019 - stop holding publish on the Actions cache upload (2026-10-08)

Status: **VALIDATING**.

**Pre-edit baseline and hypothesis.**
BuildKit already pushed the exact SHA image, then kept the image job, and
therefore prepull and deploy, waiting on `cache-to: type=gha,mode=max`.
The upload is a different store from GHCR, so it re-sends blobs the registry
push already finished. Measured `sending cache export` durations:

| Run | Job | Export | What it blocked |
|---|---|---|---|
| 37664940638 | 112941785137 python | 403.7s | Push finished 18:15:25Z; export finished 18:22:24Z. Build step 604s. Successful deploy clock 853s. Workflow conclusion failure (non-gating Playwright apt). |
| 37472489871 | 112299418661 node | 104.2s | Cold node was the authorizing gate. Release 440s, gates 248s, build step 198s. |
| 37637121211 | 112846333863 node | 55.4s | Node was the authorizing gate. Release 442s, build step 130s. Also runner-queued. |
| 37406286981 | 112084550530 node | 44.8s | Node was the authorizing gate. Release 338s, build step 137s. |

Warm exports are not the authorizing gate: 37721713558 python export 2.1s
(build step 71s, gates +156s, release 293s) and node export 0.8s (build step
5s). Main now writes `type=registry,ref=<image>:buildcache,mode=max` on the
same GHCR package the SHA push just filled, and reads that tag only after
`imagetools inspect` succeeds. Until the tag exists, cache-from stays the
existing GHA scope so the first post-merge build is not a forced miss.
Pull requests still write only the GHA cache because their caller token
cannot push packages. Expected critical-path save is the post-push part of
the export on image-authorizing runs (about 30-90s typical, about 400s on
the 403.7s sample) and about 0s on warm test-bound releases. Confidence
medium: registry blob mounts were not timed before merge. Runner minutes
should fall on those cold image jobs and stay flat on warm hits. No new
shard.

**Safety and revert trigger.**
Deploy, prepull and the runtime still address `ghcr.io/joemccann/radon-python`
and `radon-node` by the 40-character SHA. `buildcache` is absent from
`deploy.sh`, `deploy-root-helper.sh` and `radon-app-runtime.sh`. Exact SHA
and `:latest` tags are unchanged. Provenance stays off. The python image
still loads and runs the hardened browser smoke before the job succeeds.
A missing `buildcache` tag does not fail the build. PR cache export still
does not need `packages:write`. No test inventory, coverage, path ownership,
`needs`, health check, 40-second stability window, rollback artifact,
transition journal, green marker or non-cancelling deploy lock changes.
Revert if a main or PR image job fails on the missing cache tag, if the
registry export is slower than the GHA export it replaced, if any deploy
path pulls `buildcache`, or if provenance, health or rollback regresses.

| Job | Before | After | % change |
|---|---|---|---|
| Exact app images / Build python image | 604s | pending | TBD until 5 samples |
| Exact app images / Build node image | 198s | pending | TBD until 5 samples |

Before rows are the cold build steps that included the blocking export:
python run 37664940638 job 112941785137, node run 37472489871 job
112299418661. They are not warm p50. Five comparable image-authorizing
before and five after runs are required: same-class p50 at least 10% and
15s faster; p95 no worse than 5% or 15s; cold p50 no worse than 10%;
runner minutes no more than 20% higher unless disclosed; every test, gate,
provenance, health, recovery and rollback rail intact. Warm test-bound
releases are a separate class and are not expected to move. Neither local
timing nor green PR CI establishes a win.

**Verification.**
`TestImageBuildUsesRemoteCache` was red on the old literal GHA `cache-to`
(2 failed) and red again on the missing-tag case (2 failed) before the
selector learned to keep GHA cache-from when `buildcache` is absent. Green
after: 10 passed in that class plus the PR token-scope tests. Workflow YAML
parses. Both selector scripts pass `bash -n`. Full suites, Vitest, Docker
builds and workflow lint are left to PR CI.

## CIP-020 - retag a smoked python image when its inputs are unchanged (2026-10-15)

Status: **VALIDATING**.

**Pre-edit baseline and hypothesis.**
CIP-019 stopped writing the Actions cache on main. A fresh builder then
re-downloads the registry cache and `load: true` still exports a docker
tarball so the hardened browser smoke can `docker run --pull=never`. On
web-only run 38597907211 (job 115969417991) every Dockerfile layer was
cached, `#17` still fetched a 655MB blob (about 75s), and `sending tarball`
took 53.9s. The python image job finished at 198s and the next gate at 150s,
so the image closed the deploy. Release clock 339s. The same shape on the
other image-authorizing web runs: 38583477883 wall 207s overhang 76s clock
371s; 38579158094 wall 191s overhang 60s clock 373s; 38433108405 wall 226s
overhang 96s clock 426s. Older web runs whose GHA cache was still warm hid
this job behind Vitest (overhang 0). Mixed test-bound releases had save p50
0s in the same window. Hypothesis: publishing the existing smoked digest
under the commit SHA, when `scripts/ci/python_image_inputs.py` matches the
`ihash-<sha256>` tag recorded after a previous smoke, removes that job from
the critical path. Expected save is the overhang, about 48-76s on the three
newest web releases, and about 0s when Vitest or pytest already finishes
later. Confidence medium. Runner minutes fall on a hit (the python image
job shrinks) and stay flat on a miss. No new shard.

**Safety and revert trigger.**
A miss, an empty hash, or an unknown COPY or dockerignore pattern builds
and smokes exactly as before (`load: true`, `--pull=never`, `--network none`,
`--cap-drop ALL`). The `ihash-` tag is written only after that smoke. The
reuse path retags that digest to the 40-character SHA and to `:latest` with
`docker buildx imagetools create`, then refuses the job unless the raw
manifest bytes match. It does not `docker pull`, and it is not a deploy
ref. `deploy.sh`, `deploy-root-helper.sh`, and `radon-app-runtime.sh` do
not mention `ihash-` or `buildcache`. An index-write failure warns and
still lets the smoked SHA tag deploy. No test inventory, coverage, path
ownership, `needs`, health check, 40-second stability window, rollback
artifact, transition journal, green marker, or non-cancelling deploy lock
changes. Revert if a reused digest was not smoked, if deploy pulls `ihash-`,
if a changed Dockerfile input is retagged, or if provenance, health, or
rollback regresses.

| Job | Before | After | % change |
|---|---|---|---|
| Exact app images / Build python image | 178s | pending | TBD until 5 samples |

Before is the python image job wall on run 38597907211 (job
115969417991), the newest web release whose build log showed a full layer
cache hit plus the 53.9s tarball. Five comparable image-authorizing web
releases before and five after are required: same-class p50 at least 10%
and 15s faster; p95 no worse than 5% or 15s; cold p50 no worse than 10%;
runner minutes no more than 20% higher unless disclosed; every test, gate,
provenance, health, recovery, and rollback rail intact. Warm test-bound
releases are a separate class and are not expected to move. Neither local
timing nor green PR CI establishes a win.

**Verification.**
`scripts/tests/test_cip020_python_image_reuse.py` was red (6 failed: missing
reuse step, missing `load` guard, missing hasher) and then green (7 passed).
`TestImageBuildUsesRemoteCache` and `TestImageWorkflowTokenScope` stayed
green (10 passed). Workflow YAML parses. Changed shell steps pass `bash -n`.
Full suites, Vitest, Docker builds, and workflow lint are left to PR CI.
PR CI run 38700766351 then failed the same contract on `pytest (scripts-ac)`:
pytest-xdist wrote `__pycache__` under `scripts/` between two hasher
processes, and `.dockerignore` still copied bytecode, so the two digests
differed. `**/__pycache__` and `**/*.pyc` are now excluded, and the hasher
matches those patterns. A clean checkout's image bytes do not change. An
unknown pattern still refuses and the workflow still builds.

2026-10-16 ordered-merge review: regression head 3cd5b7d0, CI38968296722 / job117200214357 reproduced 2 failed and 3037 passed: chmod-only COPY changes retained the same digest and directory symlinks were omitted. Hash copied file permissions, refuse directory symlinks and unusual directory modes, and retain full build/smoke fallback. GitHub owns fresh full-suite verification; no local suites.

2026-10-16 parser follow-up: head8739c052, CI38969889199 / job117205531902 reproduced 4 unsupported-source failures (3039 other tests passed). Refuse unsupported COPY spelling/whitespace, ADD and unknown external stages instead of omitting source inputs. Known previously parsed stages remain covered by their original COPY inputs. Ignore links only when an understood dockerignore rule excludes their entire source path.

CIP-013 requested organic-nightly evidence: read /Users/joemccann-mac-mini/radon-weekend/logs/codemap-nightly.log without rerunning suites. The 2026-10-16 nightly records `1 passed in 1.06s`, regenerated from b79e1f5c, passed the substantive-change gate, and published https://github.com/joemccann/radon/pull/1101 at a8248bc7. This supplies the pending host-only freshness evidence; it makes no CIP-020 latency claim.

## CIP-021 - skip the app-image disk wipe when 40 GiB is already free (2026-10-29) - VALIDATING

`#1330` (`6ff8bae2`) added `Free runner disk` in front of both image builds
after ENOSPC on a 7.7GB runner. Every main `ubuntu-24.04` log since then
shows `/dev/root` 145G with 86G free before the step and 110G after. The
step is silent `rm -rf` of Android, .NET, GHC, GHCup and CodeQL, then
`docker system prune -af` (2.488GB). It costs 69-339s and, on clean mixed
pushes, is why `Exact app images` authorizes deploy.

Evidence (job timestamps, `gh run view --json jobs`; disk lines from
`gh run view --log --job`):

| Run | Class | Clock | Authorizer | Overhang | Disk on the later image | Python build step |
|---|---|---|---|---|---|---|
| [40719830345](https://github.com/joemccann/radon/actions/runs/40719830345) | mixed, warm rebuild | 504s | images | 132s | 165s | 120s |
| [40726456392](https://github.com/joemccann/radon/actions/runs/40726456392) | mixed, warm rebuild | 512s | images | 112s | 126s | 121s |
| [40723327678](https://github.com/joemccann/radon/actions/runs/40723327678) | mixed, warm rebuild | 537s | images | 129s | 126s | 157s |
| [40730390208](https://github.com/joemccann/radon/actions/runs/40730390208) | mixed, warm rebuild | 552s | images | 126s | 188s | 93s |
| [40749197175](https://github.com/joemccann/radon/actions/runs/40749197175) | mixed, cold rebuild | 700s | images | 253s | 155s | 273s |
| [40710640135](https://github.com/joemccann/radon/actions/runs/40710640135) | mixed, python reused | 333s | images | 18s | 69s | skipped |

Warm-rebuild p50 clock is 524.5s (n=4; a fifth same-cache sample does not
exist yet, the wipe landed the same day). Predicted clock if the wipe is
skipped and `df` stays ~1s: 372s, 400s, 412s, 426s (p50 406s, about -119s /
-23%). The cold run stays image-authored after a 154s cut because the 273s
build remains. The reuse run only had 18s of overhang. Queue on these runs
is 2-3s and is not part of the gain. Runner wall on the four warm runs is
3737-4003s; both image jobs skip the wipe, about -200s to -350s of runner
time, under 20%.

Representative critical path, run 40719830345 (clock 504s, queue 3s): path
filter ends about +16s, `pytest (cloud al)` is still the slow test shard,
pytest coverage ends before the image jobs, python image job 122927533216
ends at +340s after a 165s wipe plus a 120s build. `df` at 15:49:36Z is
86G free. Prestage and prepull then overlap. Deploy SSH is 118s.

**Change.** `.github/workflows/app-images.yml` keeps the same deletions and
`docker system prune -af || true` when `df -Pk` available KiB is missing or
below `40 * 1024 * 1024`. At or above that bar it prints the skip and still
prints `df -h /` before Buildx. Both image jobs share one script. No `needs`
edge, test, coverage, provenance, health, rollback, or stability window
changes. The 7.7GB runner cannot clear 40 GiB, so `#1330`'s ENOSPC path
still deletes.

**Safety and revert trigger.** Fail closed: unparsable `df` still deletes.
The step stays immediately before `docker/setup-buildx-action` and has no
`if:`. Revert this commit if an image job dies with ENOSPC after logging
`skipping toolchain delete`, or if a runner with under 40 GiB free skips
the delete.

| Job | Before | After | % change |
|---|---|---|---|
| Exact app images / Build python image | 310s | pending | TBD until 5 samples |
| Exact app images / Build node image | 262s | pending | TBD until 5 samples |

Before python wall is run 40730390208 job 122965019214. Before node wall is
run 40726456392 job 122951385640. Acceptance remains five comparable
warm-rebuild mixed runs before and five after: same-class p50 at least 10%
and 15s faster; p95 no worse than 5% or 15s; cold p50 no worse than 10%;
runner minutes no more than 20% higher. The warm-rebuild before set has
four runs, not five. Status `VALIDATING`.

**Verification.** `cloud/tests/test_app_image_runner_disk.py` was red
(`test_large_disk_skips_the_toolchain_delete` failed: no threshold) then
green (5 passed in that file; 7 passed with the two node-image workflow
asserts). `scripts/tests/test_cip020_python_image_reuse.py` stayed 15
passed. Workflow YAML parses. The disk step passes `bash -n`. Full suites,
Vitest, Docker builds, and workflow lint are left to PR CI.

## CIP-022 - reuse verified model clients for an identical gateway image (2026-10-31) - VALIDATING

Steady-state deploys retag the model gateway image (CIP-020) and still
export its CLI payload twice during `restart-managed`, after services are
stopped. Each export is a cold `docker`/`podman run` of the gateway image
with a 60s cap (`cloud/scripts/model_clients.py`).

Evidence, deploy SSH logs (`gh run view --log --job`), offsets from the
first log line:

| Run | Attempt | Clock | Deploy job | Image | Client promotion |
|---|---|---|---|---|---|
| [41178410707](https://github.com/joemccann/radon/actions/runs/41178410707) | 1 | 498s | 222s (job 124471474378) | both retagged, build skipped | 88.0s (control plane current at +35.7s, promoted at +123.7s) |
| [41175064099](https://github.com/joemccann/radon/actions/runs/41175064099) | 2 | 898s | 230s (job 124463041105) | gateway build 217s | 86.9s (+47.9s to +134.8s) |

The attempt-1 success is the comparable before sample. Its critical path is
`pytest (cloud al)` ending at +230s (job wall 209s), then prepull 39s, then
deploy. The 88s export sits inside the deploy SSH (215s) and after the
40-second stability window's predecessor, so it moves the primary clock.
Queue on that run is 2s and is not part of the gain. Ten percent of the
498s clock is 50s. Removing the export on an image-id hit is expected to
save about 88s, which clears 15s and 10%. A changed image id still exports.
Runner minutes do not increase.

**Change.** `reuse_identical_image_clients` inspects only
`ghcr.io/joemccann/radon-model-gateway:<40 hex>` tags. When the deploying
tag's image id matches a donor whose Linux receipt and Darwin bundle already
pass the recovery verifiers, it copies those bytes, rewrites `release_sha`,
re-checks every hash, and activates the Linux selector. It does not activate
the Darwin `current` symlink. A tree that already exists for this SHA is not
proof: the registry tag can move, so that case falls through to export and
the existing byte comparison. A miss, a corrupt donor, or an inspect failure
falls through to the existing two exports. No `needs` edge, test inventory,
coverage, health check, stability window, rollback, or exact-SHA image
admission change.

**Safety and revert trigger.** Fail closed to export. `:latest` and
`ihash-` tags are not donors. Revert if a reused receipt's hash does not
match the image export, if Darwin `current` moves before commit, or if
promotion succeeds without either a reuse line or the two export containers.

| Job | Before | After | % change |
|---|---|---|---|
| Deploy to VPS | 222s | pending | TBD until 5 samples |

Before is the deploy job wall on run 41178410707 (job 124471474378), the
newest attempt-1 mixed success that paid the 88s export. Acceptance remains
five comparable warm mixed deploys before and five after: same-class p50 at
least 10% and 15s faster; p95 no worse than 5% or 15s; cold p50 no worse
than 10%; runner minutes no more than 20% higher. The before set has one
attempt-1 success, not five. Status `VALIDATING`.

**Verification.** `cloud/tests/test_model_clients_reuse.py` was red (4
failed: missing `reuse_identical_image_clients`) then green. A fifth test
was red while an existing tree for the same SHA skipped the image-id check,
then green once that path falls through to export. Install, recovery,
Darwin, and disk-admission tests stayed green (61 passed). The first
pull-request run failed the docs ownership gate: `model_clients.py` maps to
`docs/model-gateway.md`, which now states the reuse rule. Full suites,
Vitest, Docker builds, and workflow lint are left to PR CI.

## CIP-023 - find identical-gateway client donors after prune removes SHA tags (2026-11-02) - VALIDATING

CIP-022 never printed `reused verified model clients for identical image` on
organic main deploys. Gateway ihash retags still paid the two export
containers. Newest reuse-class run
[41398557000](https://github.com/joemccann/radon/actions/runs/41398557000)
(job 125126218366) retagged
`radon-model-gateway:ihash-ac5fae3d…` as `6288d75f…` and still promoted at
+127.6s after pull start at +23.1s, about 89s of export after services stop.

CIP-022 inspects only `ghcr.io/joemccann/radon-model-gateway:<donor SHA>`.
Prepull prune drops SHA tags that are not the target or green line 1, and
podman may list the remaining image as `localhost/ghcr.io/…`. Donor inspect
then misses even when the image id matches.

Evidence, attempt-1 mixed successes whose last authorizing gate was the
coverage ratchet (python/gateway ihash reuse), deploy job wall:

| Run | Clock | Deploy job | py_img |
|---|---|---|---|
| [41398557000](https://github.com/joemccann/radon/actions/runs/41398557000) | 434s | 222s (job 125126218366) | 26s |
| [41391233021](https://github.com/joemccann/radon/actions/runs/41391233021) | 431s | 202s (job 125103864138) | 37s |
| [41384454171](https://github.com/joemccann/radon/actions/runs/41384454171) | 424s | 217s (job 125082972385) | 21s |
| [41373985501](https://github.com/joemccann/radon/actions/runs/41373985501) | 442s | 223s (job 125051090424) | 24s |
| [41385544124](https://github.com/joemccann/radon/actions/runs/41385544124) | 471s | 256s (job 125086356509) | 22s |

Ten percent of the 434s clock is 43s. Skipping the ~89s export on an image-id
hit clears 15s and 10%. A changed image id still exports. Runner minutes do
not increase. Queue on these runs is 2–3s and is not part of the gain.

**Change.** After tag inspect finds no donor, list local images with
`--no-trunc` and accept an exact `ghcr.io/joemccann/radon-model-gateway:<40 hex>`
or `localhost/ghcr.io/…` name whose id matches. Linux receipts may record
that image id; a matching receipt is a donor when the SHA tag is gone.
Export writes the id so the next identical image does not need the tag.
A same-SHA reinstall still compares payload hashes and ignores a missing
id. `ihash-` and `:latest` are not donors. Existing SHA trees still fall
through to export. No `needs` edge, test inventory, coverage, health check,
stability window, rollback, or exact-SHA image admission change.

**Safety and revert trigger.** Fail closed to export. Revert if a reused
receipt's hash does not match the image export, if Darwin `current` moves
before commit, or if promotion succeeds without either a reuse line or the
two export containers.

| Job | Before | After | % change |
|---|---|---|---|
| Deploy to VPS | 222s | pending | TBD until 5 samples |

Before is the deploy job wall on run 41398557000 (job 125126218366), the
newest attempt-1 mixed success that paid the export. Acceptance remains five
comparable warm mixed ihash-reuse deploys before and five after: same-class
p50 at least 10% and 15s faster; p95 no worse than 5% or 15s; cold p50 no
worse than 10%; runner minutes no more than 20% higher. Status `VALIDATING`.

**Verification.** `cloud/tests/test_model_clients_reuse.py` was red (4 failed:
images-list donor, receipt image_id donor, image_id kwarg) then green (9
passed in that file; 57 passed with install/dedupe/recovery/darwin). Workflow
YAML unchanged. Full suites, Vitest, Docker builds, and workflow lint are
left to PR CI.

## CIP-024 - reuse model clients when the payload hash matches (2026-11-03) - VALIDATING

CIP-022/023 reuse only when the gateway image id matches. A python-image
rebuild (CIP-020 miss) still exports the CLI payload even when vendor-clis
and the four exported `model_gateway` helpers did not change, because
`FROM runtime AS model-gateway` gives the new image a new id.

Evidence, attempt-1 mixed python-rebuild, deploy SSH logs
(`gh run view --log --job`), offsets from the first log line:

| Run | Attempt | Clock | Deploy job | Python image | Client promotion |
|---|---|---|---|---|---|
| [41487857404](https://github.com/joemccann/radon/actions/runs/41487857404) | 1 | 860s | 233s (job 125428712620) | 407s (gateway build 224s) | ~86s export after control-plane (clients promoted +130s) |

The comparable before sample is that attempt-1 success. Its critical path is
the python-image job ending at +507s, then prestage/prepull 111s, then
deploy. The 86s export sits inside Deploy via SSH (222s) after services
stop, so it moves the primary clock. Queue on that run is 2s and is not
part of the gain. Ten percent of last-night's rebuild p50 (749s) is 75s;
86s clears 15s and 10%. An ihash-reuse deploy already skips the rebuild
and is a different class. A payload miss still exports. Runner minutes do
not increase.

**Change.** The gateway build stamps
`radon.model-clients.payload-sha256` from
`scripts/ci/model_client_payload_inputs.py` (`docker/app/Dockerfile.python`,
vendor-clis, chart-runtime lock, exported helpers). The Dockerfile is hashed
because the exported `node` and the CLI installs run on its pinned base
images; a digest bump alone must not reuse old clients. `reuse_identical_image_clients` still prefers an
image-id donor; on a miss it inspects that label and clones a verified
donor whose label matches. Empty, missing or malformed labels export. No
new receipt keys (avoids the CIP-023 schema fight). No `needs` edge, test
inventory, coverage, health check, stability window, rollback, or
exact-SHA image admission change. The first labeled rebuild after merge
still exports (no labeled donor yet); later rebuilds with the same payload
skip.

**Safety and revert trigger.** Fail closed to export. `:latest` and
`ihash-` tags are not donors. Revert if a reused receipt's hash does not
match a payload-identical image export, if Darwin `current` moves before
commit, or if promotion succeeds without either a reuse line or the two
export containers.

| Job | Before | After | % change |
|---|---|---|---|
| Deploy to VPS | 233s | pending | TBD until 5 samples |

Before is the deploy job wall on run 41487857404 (job 125428712620), the
newest attempt-1 mixed python-rebuild that paid the 86s export. Acceptance
remains five comparable mixed python-rebuild deploys before and five after:
same-class p50 at least 10% and 15s faster; p95 no worse than 5% or 15s;
cold p50 no worse than 10%; runner minutes no more than 20% higher. The
before set has one attempt-1 rebuild success in the newest window, not
five. Status `VALIDATING`.

**Verification.** `scripts/tests/test_cip024_model_client_payload.py` was
red (hasher and LABEL missing) then green (5 passed).
`cloud/tests/test_model_clients_reuse.py` gained three payload-label tests
that were red then green; image-id miss without a label still exports.
Related scripts (39) and cloud gateway/reuse (26) stayed green. Full
suites, Vitest, Docker builds, and workflow lint are left to PR CI.

## CIP-025 - keep torch cached across scripts-only python rebuilds (2026-11-05) - VALIDATING

`FROM runtime AS model-gateway` inherited `COPY scripts ./scripts`, so every
scripts-only python-image miss rebuilt Chronos/torch and re-exported the
gateway. Mixed rebuild
[41949521130](https://github.com/joemccann/radon/actions/runs/41949521130)
(job 126990250055) is the comparable before sample: clock 788s, python image
408s, gateway step 232s (`pip` 38.7s at +118s, export 79.4s). Sibling
rebuilds 41946994935 (790s/415s), 41944557269 (707s/358s), 41924285373
(819s/411s), 41911098537 (783s/388s). Ten percent of the 788s clock is 79s.
Caching torch on a scripts-free `runtime-deps` parent is expected to drop
the gateway step by about 120s when vendor-clis are unchanged, which clears
15s and 10%. A vendor-clis or Dockerfile.python change still rebuilds torch.
Ihash retags are a different class. Runner minutes do not increase.

**Change.** `runtime-deps` holds python, browsers, charts, and the logs
directory. `runtime` and `model-gateway` copy `scripts/` after that base.
The gateway copies scripts after the torch lock. Exact SHA tags, smokes,
bounds check, payload LABEL, Darwin-before-python, and fail-closed reuse
are unchanged. No `needs` edge, test inventory, coverage, health check,
stability window, rollback, or exact-SHA image admission change.

**Safety and revert trigger.** Revert if a scripts-only main rebuild still
runs `pip install ... requirements-model-gateway.txt` instead of CACHED, if
the gateway image ships without `scripts/`, or if the python image CMD/user
## CIP-026 - skip client disk bounds when the payload already passed (2026-11-06) - VALIDATING

Scripts-only python/gateway rebuilds still run the production client export
inside `Enforce pinned model client disk bounds` even though
`export_from_image` only reads vendor-clis, Darwin, `node`, and the four
`model_gateway` helpers — the same files `model_client_payload_inputs.py`
hashes. CIP-025 (open #1432) caches torch layers; it does not skip this
export.

Evidence, attempt-1 mixed rebuild python-image steps (`gh run view --json
jobs` plus job logs):

| Run | Clock | Python image | Gateway build | Bounds | Deploy |
|---|---|---|---|---|---|
| [42142783710](https://github.com/joemccann/radon/actions/runs/42142783710) | 741s | 368s (job 127647258925) | 202s | 77s | 235s |
| [42141085036](https://github.com/joemccann/radon/actions/runs/42141085036) | 828s | 417s | 240s | 77s | 281s |
| [42065978857](https://github.com/joemccann/radon/actions/runs/42065978857) | 788s | 393s | 223s | 79s | 234s |
| [41949521130](https://github.com/joemccann/radon/actions/runs/41949521130) | 788s | 408s | 232s | 80s | 233s |
| [41946994935](https://github.com/joemccann/radon/actions/runs/41946994935) | 790s | 415s | 237s | 79s | 239s |

Newest mixed-rebuild p50 clock is 789s (n=10). Bounds p50 is 79s on those
rebuilds (linux 1621822708 bytes + darwin 700866560 in 77s on
42142783710). Ten percent of 789s is 79s. Queue is 2–3s and is not part of
the gain. Ihash runs already skip the step (`reuse-gateway` hit). A payload
that has never been checked still measures; the first rebuild after merge
writes `pbounds-<64 hex>` and later identical payloads skip. Runner minutes
fall with the skipped export.

**Change.** After gateway smoke, inspect
`ghcr.io/joemccann/radon-model-gateway:pbounds-<payload>`. A hit skips the
export. A missing tag, empty payload, or malformed hash measures. Main
records the tag with `imagetools create` from the exact SHA after a passing
check. Pull requests that edit `GATEWAY_UNHASHED` (workflow or
`model_clients.py` pins) do not consult the receipt. `:latest` and
`ihash-` are not donors. `pbounds-` is not a deploy tag. Smoke, Darwin
before python, exact SHA publish, health, recovery, rollback, and the
40-second stability window stay.

**Safety and revert trigger.** Fail closed to measure. Revert if a
scripts-only main rebuild with an unchanged payload hash still runs
`check_model_client_bounds.py`, if a pin-edit PR skips the check, if a
`pbounds-` tag is used as a deploy image, or if the python image CMD/user
smokes disappear.

| Job | Before | After | % change |
|---|---|---|---|
| Exact app images / Build python image | 408s | pending | TBD until 5 samples |

Before is the python-image job wall on run 41949521130 (job 126990250055).
Acceptance remains five comparable mixed python-rebuild deploys before and
five after: same-class p50 at least 10% and 15s faster; p95 no worse than
5% or 15s; cold p50 no worse than 10%; runner minutes no more than 20%
higher. Status `VALIDATING`.

**Verification.** `cloud/tests/test_model_gateway_image.py::test_gateway_torch_layer_does_not_follow_copy_scripts`
was red (`FROM runtime-deps` missing) then green. Cloud image contracts 145
passed / 2 skipped; scripts payload/hash tests 60 passed. YAML unchanged.
Full suites, Vitest, Docker builds, and workflow lint are left to PR CI.
| Exact app images / Build python image | 368s | pending | TBD until 5 samples |

Before is the python-image job wall on run 42142783710 (job 127647258925),
the newest attempt-1 mixed rebuild that paid the 77s export. Acceptance
remains five comparable mixed python-rebuilds whose payload hash already
has a `pbounds-` receipt, before and after: same-class p50 at least 10% and
15s faster; p95 no worse than 5% or 15s; cold p50 no worse than 10%; runner
minutes no more than 20% higher. The first after-run still measures.
Status `VALIDATING`.

**Verification.** `scripts/tests/test_cip026_payload_bounds_reuse.py` was
red (10 failed: missing reuse/record steps) then green (11 passed).
Related scripts (51) and cloud bounds/images (61) stayed green. YAML
parses. Full suites, Vitest, Docker builds, and workflow lint are left to
PR CI.

## CIP-027 - publish python and gateway images as sibling jobs (2026-11-07) - VALIDATING

Scripts-rebuild mixed runs still serialize the python publish and the
gateway publish on one `python-image` runner. The targets do not share a
`needs` edge: python is `FROM runtime AS python`, gateway is `FROM
runtime-deps AS model-gateway`. CIP-025 cached torch; CIP-026 skipped the
bounds export; neither overlap the two publishes.

Evidence, attempt-1 mixed scripts-rebuild python-image steps (`gh run view
--json jobs` plus job logs). Queue 2s is excluded from the gain:

| Run | Clock | Python image | Python publish | Gateway publish | Exact app images |
|---|---|---|---|---|---|
| [42314939571](https://github.com/joemccann/radon/actions/runs/42314939571) | 531s | 212s (job 128225458846) | 51s | 115s | 273s |
| [42312549679](https://github.com/joemccann/radon/actions/runs/42312549679) | 490s | 184s | 43s | 103s | 234s |
| [42299953372](https://github.com/joemccann/radon/actions/runs/42299953372) | 527s | 214s | 51s | 113s | 275s |
| [42287093673](https://github.com/joemccann/radon/actions/runs/42287093673) | 532s | 203s | 49s | 112s | 264s |

Newest mixed scripts-rebuild p50 clock is 529s (n=4; 10% is 53s). On
42314939571 the python job spent 51s publishing python then 115s
publishing gateway (`load: true` tarball 53s with torch CACHED), so Exact
app images authorized at 273s. Overlapping those publishes is expected to
cut the app-images tail by about 59s (gateway job wall ~153s including
startup, vs 212s serial), which clears 15s and approaches 10% of the 529s
clock. Ihash retags (42298095410, python-image 29s) and full torch
rebuilds (42284827311, 42265873092) are different classes. Runner-seconds
on 42314939571 were 3205s; the extra sibling preamble is well under 20%.

**Change.** `gateway-image` is a sibling of `python-image` and
`node-image`. Both python and gateway `needs: darwin-clients`; neither
needs the other; node still has no needs. Exact SHA tags, `load: true`,
smokes, CIP-026 `pbounds-` skip, ihash receipts, Darwin-before-publish,
and fail-closed reuse stay. Deploy still waits on the whole
`app-images.yml` reusable workflow. No test inventory, coverage, health
check, stability window, rollback, or exact-SHA image admission change.

**Safety and revert trigger.** Revert if a main rebuild publishes gateway
before Darwin finishes, if either image loses its 40-character SHA tag,
if smoke or bounds skip the built image, or if deploy no longer waits for
gateway. Do not retry CIP-022/023/024 client-reuse.

| Job | Before | After | % change |
|---|---|---|---|
| Exact app images / Build python image | 212s | pending | TBD until 5 samples |

Before is the python-image job wall on run 42314939571 (job 128225458846),
which still included the 115s gateway publish. Acceptance remains five
comparable mixed scripts-rebuild deploys before and after: same-class p50
at least 10% and 15s faster; p95 no worse than 5% or 15s; cold p50 no
worse than 10%; runner minutes no more than 20% higher. Status
`VALIDATING`.

**Verification.** `cloud/tests/test_cip027_parallel_gateway_image.py` was
red (3 failed: missing `gateway-image` job) then green (4 passed).
Related cloud image contracts 147 passed / 2 skipped; scripts image/gate
tests 73 passed. YAML parses. Full suites, Vitest, Docker builds, and
workflow lint are left to PR CI.

## CIP-028 - install torch before vendor CLIs on the gateway image (2026-11-08) - VALIDATING

CIP-027 split `gateway-image` onto its own runner. Scripts-only mixed
rebuilds after that merge still ran `pip install` for torch even though
runtime-deps was CACHED and CIP-025 already moved `COPY scripts` after
the lock. `COPY --from=vendor-clis` and `COPY --from=vendor-clis-darwin`
still sat above the lock, so a sibling runner that missed those CLI
layers rebuilt torch too.

Evidence, attempt-1 mixed scripts-rebuild gateway jobs (`gh run view
--json jobs` plus job logs). Queue 2s is excluded from the gain. Ihash
42393074525 (gateway 25s reuse) is a different class.

| Run | Clock | Gateway job | Torch pip | load:true tarball | Deploy |
|---|---|---|---|---|---|
| [42421162278](https://github.com/joemccann/radon/actions/runs/42421162278) | 617s | 268s (job 128549861709) | Collecting torch at +58s | 71.3s | 222s |
| [42406241392](https://github.com/joemccann/radon/actions/runs/42406241392) | 648s | 203s (job 128504683523) | pip install at +22s | 82.3s | 303s |

Newest mixed scripts-rebuild p50 clock after CIP-027 is 617s (n=2; 10% is
62s). On 42421162278 runtime-deps layers were CACHED at 22:34:34, then
`install-antigravity` and `pip install ... torch==2.12.1+cpu` still ran.
The files in that merge were `scripts/ci/check_model_cli_transport.py`
and its test — not the torch lock. Moving the lock to immediately follow
`FROM runtime-deps` is expected to drop the ~40s pip plus the Darwin
extract that currently busts it, about 60–80s of the 268s gateway job
once a later identical lock hits cache. The first after-run still
measures (new layer digest). `load: true` tarball 71–82s stays; that is
a separate candidate. Runner minutes fall with the skipped pip.

**Change.** `model-gateway` copies `requirements-model-gateway.txt` and
runs the hashed torch install before `COPY --from=vendor-clis`, Darwin
clients, or `COPY scripts`. Exact SHA tags, smokes, CIP-026 `pbounds-`
skip, Darwin-before-publish, `load: true`, health, recovery, rollback,
and the 40-second stability window stay. No `needs` edge, test
inventory, coverage, or exact-SHA image admission change.

**Safety and revert trigger.** Fail closed to build. Revert if a
scripts-only main rebuild with an unchanged `requirements-model-gateway.txt`
still runs `pip install ... torch==2.12.1+cpu`, if the gateway image
ships without `/opt/radon-clis` or `/opt/radon-darwin`, or if python
CMD/user smokes disappear.

| Job | Before | After | % change |
|---|---|---|---|
| Exact app images / Build gateway image | 268s | pending | TBD until 5 samples |

Before is the gateway-image job wall on run 42421162278 (job
128549861709). Acceptance remains five comparable mixed scripts-rebuild
deploys whose torch lock is unchanged, before and after: same-class p50
at least 10% and 15s faster; p95 no worse than 5% or 15s; cold p50 no
worse than 10%; runner minutes no more than 20% higher. The first
after-run still measures. Status `VALIDATING`.

**Verification.** `cloud/tests/test_cip028_torch_before_vendor_clis.py`
was red (1 failed: vendor-clis COPY before torch) then green (2 passed).
Related cloud image contracts 135 passed / 2 skipped; scripts payload
tests 39 passed. YAML parses. Full suites, Vitest, Docker builds, and
workflow lint are left to PR CI.

## CIP-029 - skip the gateway docker-load tarball on main publish (2026-11-09) - VALIDATING

Main gateway rebuilds still set `load: true` so the next step can
`docker run --pull=never`. That export is the job tail after torch.
CIP-028 (open #1465) moves torch before vendor-clis; it does not remove
the tarball. Dockerfile.python already smokes chronos/torch as `USER
radon` with `--network=none`.

Evidence, attempt-1 mixed scripts-rebuild gateway steps (`gh run view
--json jobs` plus job logs). Queue 2s is excluded from the gain:

| Run | Clock | Gateway image | Load tarball | Torch pip |
|---|---|---|---|---|
| [42507490215](https://github.com/joemccann/radon/actions/runs/42507490215) | 725s | 320s (job 128813422372) | 137s (`#53`/`#55` 18:00:39Z–18:02:56Z) | 28s |
| [42506516243](https://github.com/joemccann/radon/actions/runs/42506516243) | 668s | 262s | present | present |
| [42421162278](https://github.com/joemccann/radon/actions/runs/42421162278) | 617s | 268s | 71.3s | 58s collect |

Newest mixed scripts-rebuild p50 clock in the 2026-11-08 window is 611s
(n=8 rebuilds; 10% is 61s). On 42507490215 the load tarball is 137s of
the 320s gateway wall, after Exact app images authorized deploy. Skipping
that export on main is expected to cut the gateway job by about 71–137s,
which clears 15s and 10%. Pull requests still `load: true` (they cannot
push). A pbounds miss pulls the exact SHA before the bounds checker.
Ihash retags (42530306829, gateway 23s) are a different class. Runner
minutes fall with the skipped export.

**Change.** Gateway `load:` is true only when the run is not a main
push. Main smoke prints that the image build already ran the forecast
assertions and exits 0. PR smoke keeps `docker run --pull=never`. Bounds
`docker image inspect`s the exact SHA and `docker pull`s only on a miss.
Exact SHA tags, Darwin-before-publish, CIP-026 `pbounds-` skip, ihash
receipts, and fail-closed reuse stay. No `needs` edge, test inventory,
coverage, health check, stability window, rollback, or exact-SHA image
admission change. Do not retry CIP-022/023/024 client-reuse.

**Safety and revert trigger.** Revert if a main rebuild publishes a
gateway SHA that fails `docker run --pull=never` of that tag, if a PR
rebuild skips the local docker-run smoke, if bounds runs without a local
image, or if deploy no longer waits for gateway.

| Job | Before | After | % change |
|---|---|---|---|
| Exact app images / Build gateway image | 320s | pending | TBD until 5 samples |

Before is the gateway-image job wall on run 42507490215 (job
128813422372). Acceptance remains five comparable mixed scripts-rebuild
deploys before and after: same-class p50 at least 10% and 15s faster;
p95 no worse than 5% or 15s; cold p50 no worse than 10%; runner minutes
no more than 20% higher. Status `VALIDATING`.

**Verification.** `cloud/tests/test_cip029_gateway_skip_load.py` was red
(3 failed: unconditional `load: true`) then green (4 passed). Related
cloud image/bounds tests 36 passed; scripts CIP-026 11 passed. YAML
parses. Full suites, Vitest, Docker builds, and workflow lint are left
to PR CI.

## CIP-030 - skip a second podman pull when the SHA set is already local (2026-11-16) - VALIDATING

Production `ENGINE` is podman. `image_matches_registry` returned 1
immediately because `docker buildx imagetools` does not exist there, so
every deploy's `prepull_app_images` re-pulled python, node, and gateway
after the gated Prepull job had already fetched the SHA tags.

Evidence, attempt-1 main deploys (`gh run view --json jobs` plus job
logs). Queue 2s is excluded from the gain:

| Run | Class | Clock | Deploy | Gateway re-pull after Prepull |
|---|---|---|---|---|
| [43675533211](https://github.com/joemccann/radon/actions/runs/43675533211) | mixed, warm | 349s | 153s (job 132695469001) | 38s (`Trying to pull` 04:13:24Z, local-store fallback 04:14:02Z) |
| [43671158271](https://github.com/joemccann/radon/actions/runs/43671158271) | mixed, warm | 633s | 237s (job 132682814703) | 102s (+21.3s to Turso probe +123.5s) |
| [43630752169](https://github.com/joemccann/radon/actions/runs/43630752169) | python-only | 428s | 226s (job 132557498370) | 96s (+18.9s to +115.4s) |

Newest clean mixed clocks are 349s and 369s (43675009863). Mixed
successful excluding the 22751s lock-queued run 43639529262: clock p50
453s / p95 749s (n=28). 10% of 349s is 35s; 10% of 453s is 45s. Skipping
the second layer fetch is expected to cut 38-102s of Deploy wall, which
clears 15s and 10% of the clean clock. A confirmed digest mismatch still
pulls. An unreachable registry with the SHA set already local does not.
No `latest` fallback. Runner minutes fall with the skipped pull.

**Change.** `image_matches_registry` uses `manifest inspect` on podman
and `buildx imagetools` on docker. Return 0 for a matching digest
(including a `localhost/` RepoDigests prefix), 1 for a confirmed rebuilt
tag, and 2 when the registry is unreachable. `cmd_pull <sha>` skips the
second layer fetch when all three SHA images are local unless any probe
returns 1. Missing images still pull. Exact SHA tags, 40-second
stability window, health, recovery, rollback, and fail-closed admission
stay. Do not retry CIP-022/023/024 client-reuse.

**Safety and revert trigger.** Revert if a deploy skips the pull when
any of the three SHA images is missing, if a confirmed registry digest
mismatch keeps a stale local image, or if runtime starts lose the
offline `image_available` fallback.

| Job | Before | After | % change |
|---|---|---|---|
| Deploy to VPS | 153s | pending | TBD until 5 samples |

Before is the Deploy to VPS job wall on run 43675533211 (job
132695469001). Acceptance remains five comparable mixed warm deploys
before and after: same-class p50 at least 10% and 15s faster; p95 no
worse than 5% or 15s; cold p50 no worse than 10%; runner minutes no more
than 20% higher. Status `VALIDATING`.

**Verification.** `cloud/tests/test_cip030_podman_pull_skip.py` was red
(3 failed: matching/localhost/unreachable still issued `pull`) then
green (4 passed). Related prune/runtime pull contracts 62 passed / 135
deselected. `bash -n` on the runtime script. Full suites, Vitest, Docker
builds, and workflow lint are left to PR CI.

## CIP-031 - rest shard distributes per test, not per module (2026-11-17) - VALIDATING

Warm mixed deploys still wait on `pytest (rest)` before coverage and
prestage. `--dist loadfile` keeps each module on one worker, so two
runner suites set the shard floor even though they already lead the
collection list. CIP-030 (open #1585) skips a second podman pull; it
does not split those modules.

Evidence, attempt-1 mixed warm rest jobs (`gh run view --json jobs`
plus junit from run 44017827310 artifact `pytest-coverage-rest`).
Queue 2s is excluded from the gain:

| Run | Clock | Rest job | Pytest step | run_loop | security_hooks |
|---|---|---|---|---|---|
| [44017827310](https://github.com/joemccann/radon/actions/runs/44017827310) | 385s | 119s (job 133819978797) | 105.67s / 2482 passed | 81.16s | 52.86s |
| [44014036689](https://github.com/joemccann/radon/actions/runs/44014036689) | 361s | 134s | — | — | — |
| [44008732244](https://github.com/joemccann/radon/actions/runs/44008732244) | 356s | 118s | — | — | — |
| [43675009863](https://github.com/joemccann/radon/actions/runs/43675009863) | 369s | 133s | — | — | — |

Newest mixed-warm p50 clock is 365s (n=4; 10% is 37s). On 44017827310
junit sum is 231.2s across 4 workers (balanced wall ≈58s) but loadfile
serialized 81s + 53s. Both modules use function-scoped `tmp_path`
sandboxes, the same shape as cloud `heavy`. Switching only rest to
`--dist load` is expected to cut the rest job by about 40s (119s →
~75s). `scripts-npsz` (106s) then sets the python gate with coverage
(~20s), so gates fall from 164s toward ~130s (~34s of the 365s clock).
Letter shards stay loadfile. No new shard (CIP-009 slot cap). Runner
minutes fall with the shorter rest job.

**Change.** `py-tests` matrix rows carry `xdist`. rest is
`-n auto --dist load`; the other eight shards stay
`-n auto --dist loadfile`. Shard globs, lead modules, coverage
combine, deploy `needs`, health, recovery, rollback, and the
40-second stability window stay.

**Safety and revert trigger.** Revert if rest flakes from xdist load
in the first five main runs, if any letter shard loses loadfile, or if
the shard union no longer equals recursive collection.

| Job | Before | After | % change |
|---|---|---|---|
| pytest (rest) | 119s | pending | TBD until 5 samples |

Before is the rest job wall on run 44017827310 (job 133819978797).
Acceptance remains five comparable mixed-warm deploys before and after:
same-class p50 at least 10% and 15s faster; p95 no worse than 5% or
15s; cold p50 no worse than 10%; runner minutes no more than 20%
higher. Status `VALIDATING`.

**Verification.** `scripts/tests/test_cip031_rest_load.py` was red
(2 failed: missing `xdist` / rest still loadfile) then green (3
passed). Related shard contracts 64 passed; path filter and gate
integrity 68 passed. YAML parses. Full suites, Vitest, Docker builds,
and workflow lint are left to PR CI.

## CIP-032 - skip apt-get when the image jobs already have sshd (2026-11-19) - VALIDATING

Python and gateway image jobs always `apt-get update` then install
openssh-server so `check_model_transport.py` can see `/usr/sbin/sshd`.
GitHub ubuntu-24.04 already has that file. The install is a no-op after a
network index refresh.

Evidence, attempt-1 main image jobs (`gh run view --json jobs` plus job
logs). Queue 2-3s is excluded from the gain:

| Run | Class | Clock | Job | apt-get until "already the newest" |
|---|---|---|---|---|
| [44386917407](https://github.com/joemccann/radon/actions/runs/44386917407) | mixed, gateway rebuild | 591s | gateway 211s (job 135094530935) | 43.6s (`apt-get update` 20:03:41Z, already-newest 20:04:24Z). Gateway was the last required gate. |
| [44357745454](https://github.com/joemccann/radon/actions/runs/44357745454) | mixed, python rebuild | 410s | python 135s (job 134990848552) | 66.6s |
| [44336305147](https://github.com/joemccann/radon/actions/runs/44336305147) | mixed, gateway rebuild | 571s | gateway 226s (job 134914462737) | 10.9s |

Newest mixed successful clocks (n=10, 44127208355..44386917407) p50 456s /
p95 582s. Gateway rebuilds are the last required job on 10 of 27 mixed
runs. Skipping the no-op apt is expected to cut 11-67s of those image
jobs. On 44386917407 that is 43.6s of the 211s gateway wall after Exact
app images authorized deploy, which clears 15s. A runner without
`/usr/sbin/sshd` still apt-gets. The transport check still runs. Runner
minutes fall with the skipped index refresh.

**Change.** Both image verify steps test `[ ! -f /usr/sbin/sshd ]` before
`apt-get`. Missing file still updates and installs. `check_model_transport.py`
still runs either way. No `needs` edge, test inventory, coverage, health
check, stability window, rollback, or exact-SHA image admission change.
Do not retry CIP-022/023/024 client-reuse. CIP-031 (open #1597) is the
rest-shard `--dist load` change; this does not touch pytest.

**Safety and revert trigger.** Revert if a python or gateway image job
skips the transport check, if a runner without `/usr/sbin/sshd` fails to
install openssh-server, or if deploy no longer waits for Exact app images.

| Job | Before | After | % change |
|---|---|---|---|
| Exact app images / Build gateway image | 211s | pending | TBD until 5 samples |

Before is the gateway-image job wall on run 44386917407 (job
135094530935). Acceptance remains five comparable mixed gateway-rebuild
deploys before and after: same-class p50 at least 10% and 15s faster;
p95 no worse than 5% or 15s; cold p50 no worse than 10%; runner minutes
no more than 20% higher. Status `VALIDATING`.

**Verification.** `cloud/tests/test_cip032_skip_sshd_apt.py` was red
(1 failed: unconditional `apt-get update`) then green (3 passed). Related
CIP-027/029/disk tests 16 passed. YAML parses. Full suites, Vitest, Docker
builds, and workflow lint are left to PR CI.

## CIP-033 - skip the python docker-load tarball on main publish (2026-11-19) - VALIDATING

Main python rebuilds still set `load: true` so the next step can
`docker run --pull=never`. That export is the job tail after the image
build's own playwright smoke. CIP-032 skipped the sshd apt no-op; it does
not remove the tarball. Dockerfile.python already smokes playwright as
`USER radon`.

Evidence, attempt-1 mixed python-rebuild steps (`gh run view --json jobs`
plus job logs). Queue 2s is excluded from the gain:

| Run | Clock | Python image | Load tarball | Post-build docker run |
|---|---|---|---|---|
| [44357745454](https://github.com/joemccann/radon/actions/runs/44357745454) | 410s | 135s (job 134990848552) | 10.8s (`exporting to docker image format` 17:24:00Z–17:24:11Z) | ~9s |
| [44386917407](https://github.com/joemccann/radon/actions/runs/44386917407) | 591s | 79s (job 135094530994) | 16.6s | ~8s |

Load plus the duplicate smoke is 20-25s of the python rebuild. Skipping
that export on main is expected to cut the python job by about 20s, which
clears 15s. Pull requests still `load: true` (they cannot push). Exact SHA
tags, Darwin-before-publish, CIP-032 sshd skip, ihash receipts, and
fail-closed reuse stay. No `needs` edge, test inventory, coverage, health
check, stability window, rollback, or exact-SHA image admission change.

**Change.** Python `load:` is true only when the run is not a main push.
Main smoke prints that the image build already ran the playwright
assertions and exits 0. PR smoke keeps `docker run --pull=never`.

**Safety and revert trigger.** Revert if a main rebuild publishes a python
SHA that fails `docker run --pull=never` of that tag, if a PR rebuild
skips the local docker-run smoke, or if deploy no longer waits for Exact
app images.

| Job | Before | After | % change |
|---|---|---|---|
| Exact app images / Build python image | 135s | pending | TBD until 5 samples |

Before is the python-image job wall on run 44357745454 (job
134990848552). Acceptance remains five comparable mixed python-rebuild
deploys before and after: same-class p50 at least 10% and 15s faster;
p95 no worse than 5% or 15s; cold p50 no worse than 10%; runner minutes
no more than 20% higher. Status `VALIDATING`.

**Verification.** `cloud/tests/test_cip033_python_skip_load.py` was red
(2 failed: unconditional `load: true`) then green (3 passed). Related
CIP-027/029/032/disk tests 19 passed. YAML parses. Full suites, Vitest,
Docker builds, and workflow lint are left to PR CI.

## CIP-034 - cache-from the previous gateway SHA on scripts-only rebuilds (2026-11-20) - VALIDATING

Scripts-only mixed rebuilds still pip-install torch and re-export the
gateway even though CIP-028 put the lock before vendor CLIs and
runtime-deps layers are CACHED. The GHA docker cache is gone (Actions
cache listing is uv/bun only). `buildcache` imported in 0.3s and did
not supply the torch layer.

Evidence, attempt-1 mixed scripts-rebuild gateway steps (`gh run view
--json jobs` plus job logs). Queue 2–3s is excluded from the gain:

| Run | Clock | Gateway job | Torch pip | Export layers | Last required gate |
|---|---|---|---|---|---|
| [44612924566](https://github.com/joemccann/radon/actions/runs/44612924566) | 543s | 206s (job 135874396489) | 36.8s | 49.8s | gateway |
| [44610736666](https://github.com/joemccann/radon/actions/runs/44610736666) | 631s | 202s | present | present | gateway |
| [44386917407](https://github.com/joemccann/radon/actions/runs/44386917407) | 591s | 211s | present | present | gateway |
| [43996903765](https://github.com/joemccann/radon/actions/runs/43996903765) | 760s | 228s | 43.6s | 50.5s | gateway |

Newest mixed scripts-rebuild p50 clock among those gateway-wall runs is
591s (n=4; 10% is 59s). On 44612924566 torch + export are 86.6s of the
171s build step after Exact app images authorized deploy. Cache-from
the previous 40-hex SHA image is expected to reuse torch and skip the
full layer export, about 60–80s of the 206s gateway job. A missing,
all-zero, or non-40-hex `github.event.before` keeps buildcache only.
`:latest` is not a cache donor. Ihash retags (gateway 26–40s) are a
different class. Runner minutes fall with the skipped pip.

**Change.** Gateway `cache-from` starts with
`ghcr.io/joemccann/radon-model-gateway:${{ github.event.before }}` when
that value is a real 40-hex SHA, then the existing buildcache and GHA
scopes. Exact SHA tags, Darwin-before-publish, CIP-026 `pbounds-` skip,
CIP-029 skip-load, ihash receipts, health, recovery, rollback, and the
40-second stability window stay. No `needs` edge, test inventory,
coverage, or exact-SHA image admission change.

**Safety and revert trigger.** Fail closed to build. Revert if a
scripts-only main rebuild with an unchanged torch lock still runs
`pip install ... torch==2.12.1+cpu`, if a pull request or first-push
empty before SHA is used as a registry ref, if `:latest` becomes a
cache or deploy donor, or if deploy no longer waits for gateway.

| Job | Before | After | % change |
|---|---|---|---|
| Exact app images / Build gateway image | 206s | pending | TBD until 5 samples |

Before is the gateway-image job wall on run 44612924566 (job
135874396489). Acceptance remains five comparable mixed scripts-rebuild
deploys whose torch lock is unchanged, before and after: same-class p50
at least 10% and 15s faster; p95 no worse than 5% or 15s; cold p50 no
worse than 10%; runner minutes no more than 20% higher. The first
after-run still measures. Status `VALIDATING`.

**Verification.** `cloud/tests/test_cip034_gateway_image_cache_from.py`
was red (3 failed: missing previous-SHA cache step) then green (3
passed). Related cloud gateway image contracts 32 passed. YAML parses.
Full suites, Vitest, Docker builds, and workflow lint are left to PR
CI.

## CIP-035 - copy scripts/ after the Next build in the node image (2026-11-20) - VALIDATING

`COPY scripts/ ./scripts` sits above `bun run build`, so a scripts-only
push invalidates the Next layer even though the compile reads only
`scripts/config/market_holidays.json` and
`scripts/config/market_early_closes.json`
(`web/lib/marketCalendar.ts`). Other `scripts/` imports under `web/`
are tests, which `.dockerignore` already excludes.

Evidence, mixed run
[44594349045](https://github.com/joemccann/radon/actions/runs/44594349045)
job 135808679573 (`gh run view --json jobs` plus the node image log).
Queue is excluded from the gain:

| Step | Wall |
|---|---|
| bun install (root + web) | CACHED |
| playwright install | 16.9s (uncached; separate from this COPY) |
| COPY scripts/ | 4.1s |
| bun run build (Turbopack 20.0s compile) | 24.7s |
| export layers / cache-to / push | 8.0s / 12.1s / 84.3s |
| node job wall | 171s, last image gate (gateway 122s) |

CIP-002 deferred this move. After CIP-034 the gateway job is expected
to drop, so the 171s node job becomes the image authorizer on
scripts-only mixed deploys. Copying the two holiday tables before
`COPY web/` + `bun run build`, then the rest of `scripts/` after the
build, is expected to cache the 24.7s Next layer whenever holidays and
`web/` are unchanged. Playwright cache misses stay CIP-036. Exact SHA
tags, health, recovery, rollback, and the 40-second stability window
stay. Runner minutes fall with the skipped compile.

**Change.** `docker/app/Dockerfile.node` copies the two holiday JSON
files before `COPY web/` and `bun run build`, then `COPY scripts/`
after the `.next/cache` cleanup and before `USER radon`. bun install
and playwright install stay ahead of the holiday COPY. No `needs`
edge, test inventory, coverage, or exact-SHA image admission change.

**Safety and revert trigger.** Revert if a scripts-only main rebuild
with unchanged holiday tables and `web/` still runs
`next build --experimental-build-mode=compile` for ~20s, if the image
drops `scripts/` (newsfeed / relay need the tree), or if Next compile
starts importing any other path under `scripts/`.

| Job | Before | After | % change |
|---|---|---|---|
| Exact app images / Build node image | 171s | pending | TBD until 5 samples |

Before is the node-image job wall on run 44594349045 (job
135808679573). Acceptance remains five comparable mixed scripts-only
deploys whose holiday tables and `web/` are unchanged, before and
after: same-class p50 at least 10% and 15s faster; p95 no worse than
5% or 15s; cold p50 no worse than 10%; runner minutes no more than
20% higher. The first after-run still measures. Status `VALIDATING`.

**Verification.** `cloud/tests/test_cip035_node_scripts_after_build.py`
was red (2 failed: holiday COPY missing) then green (2 passed).
Related `test_app_images.py` + `test_app_plane_cutover_safety.py` 109
passed / 2 skipped. Full suites, Vitest, Docker builds, and workflow
lint are left to PR CI.

## CIP-036 - cache-from the previous node SHA on rebuilds (2026-11-20) - VALIDATING

The node job already reads `radon-node:buildcache` plus GHA scope.
Scripts-only mixed run 44594349045 still missed earlier layers:
buildcache imported in 0.8s, then playwright install ran 16.9s and
`bun run build` ran 24.7s. Actions cache listing is uv/bun only.

Evidence, attempt-1 mixed run
[44594349045](https://github.com/joemccann/radon/actions/runs/44594349045)
job 135808679573. Queue is excluded from the gain. CIP-035 moves
`COPY scripts/` after the Next build so those layers can hit; this
experiment supplies the previous 40-hex SHA image as cache-from so
they actually do. A missing, all-zero, or non-40-hex
`github.event.before` keeps buildcache only. `:latest` is not a cache
donor. Ihash retags are a different class.

Expected: playwright 16.9s plus the CIP-035 Next layer reuse when
holidays and `web/` are unchanged, about 40s of the 171s node job.
After CIP-034 the node job is more often the image authorizer.
Runner minutes fall with the skipped install and compile.

**Change.** Node `Select image cache` prepends
`ghcr.io/joemccann/radon-node:${{ github.event.before }}` when that
value is a real 40-hex SHA, then the existing buildcache inspect and
GHA scope. Exact SHA tags, health, recovery, rollback, and the
40-second stability window stay. No `needs` edge, test inventory,
coverage, or exact-SHA image admission change. Python cache selection
is unchanged.

**Safety and revert trigger.** Fail closed to build. Revert if a
scripts-only main rebuild with unchanged bun.lock / playwright still
runs `playwright install chromium`, if a pull request or first-push
empty before SHA is used as a registry ref, if `:latest` becomes a
cache or deploy donor, or if deploy no longer waits for the node
image.

| Job | Before | After | % change |
|---|---|---|---|
| Exact app images / Build node image | 171s | pending | TBD until 5 samples |

Before is the node-image job wall on run 44594349045 (job
135808679573). Acceptance remains five comparable mixed scripts-only
deploys, before and after: same-class p50 at least 10% and 15s
faster; p95 no worse than 5% or 15s; cold p50 no worse than 10%;
runner minutes no more than 20% higher. The first after-run still
measures. Status `VALIDATING`.

**Verification.** `cloud/tests/test_cip036_node_image_cache_from.py`
was red (1 failed: missing BEFORE_SHA) then green (3 passed). Related
image workflow contracts 115 passed / 2 skipped. YAML parses. Full
suites, Vitest, Docker builds, and workflow lint are left to PR CI.

## CIP-037 - rest steals leftover tests across workers (2026-11-22) - VALIDATING

Warm mixed deploys still wait on `pytest (rest)` before coverage and
prestage. CIP-031 switched rest to `--dist load` so two runner modules
could split; load still left them on two workers. CIP-032..036 (open
#1617, #1629) target image jobs, which finish before this python gate.

Evidence, attempt-1 mixed warm rest jobs (`gh run view --json jobs`
plus junit from run 44979169331 artifact `pytest-coverage-rest`).
Queue 3s is excluded from the gain:

| Run | Clock | Rest job | Pytest step | run_loop | security_hooks |
|---|---|---|---|---|---|
| [44979169331](https://github.com/joemccann/radon/actions/runs/44979169331) | 427s | 175s (job 137075708225) | 159.67s / 2597 passed | 90.17s | 69.83s |
| [44966227759](https://github.com/joemccann/radon/actions/runs/44966227759) | 447s | 165s | — | — | — |
| [44881154065](https://github.com/joemccann/radon/actions/runs/44881154065) | 374s | 151s | — | — | — |
| [44880631751](https://github.com/joemccann/radon/actions/runs/44880631751) | 378s | 147s | — | — | — |

Newest clean mixed-warm p50 clock is 430s (n=10; 10% is 43s). On
44979169331 junit sum is 275.1s across 4 workers (balanced wall ≈69s)
plus 22s collection, but load serialized 90s + 70s. Switching rest to
`--dist worksteal` (pytest-xdist 3.8.0) is expected to cut the rest
job toward ~110s (22s collect + ~69-90s exec). Letter shards stay
loadfile. No new shard (CIP-009 slot cap). Runner minutes fall with
the shorter rest job. If rest falls to the scripts-ac / scripts-rs
wall (~128s jobs, collection-bound), the python gate drops from 216s
toward ~165s.

**Change.** `py-tests` rest `xdist` is `-n auto --dist worksteal`.
The other eight shards stay `-n auto --dist loadfile`. Shard globs,
lead modules, coverage combine, deploy `needs`, health, recovery,
rollback, and the 40-second stability window stay.

**Safety and revert trigger.** Revert if rest flakes from xdist
worksteal in the first five main runs, if any letter shard loses
loadfile, or if the shard union no longer equals recursive
collection.

| Job | Before | After | % change |
|---|---|---|---|
| pytest (rest) | 175s | pending | TBD until 5 samples |

Before is the rest job wall on run 44979169331 (job 137075708225).
Acceptance remains five comparable mixed-warm deploys before and after:
same-class p50 at least 10% and 15s faster; p95 no worse than 5% or
15s; cold p50 no worse than 10%; runner minutes no more than 20%
higher. Status `VALIDATING`.

**Verification.** `scripts/tests/test_cip037_rest_worksteal.py` was red
(1 failed: rest still load) then green (4 passed). Related shard
contracts 136 passed. YAML parses. Full suites, Vitest, Docker builds,
and workflow lint are left to PR CI.

## CIP-038 - batch install-units tip reads (2026-11-25) - VALIDATING

Warm mixed deploys still spend the last minutes in `Deploy via SSH`.
After the 40-second stability window, the next largest slice is
`install-units`, which installed nothing (`unchanged=158 skipped=30`)
and still walked every timer-owned unit with its own `git cat-file blob`
and `sha256sum`. Images and the python gate finish before this step, so
the walk is on the critical path. Queue delay is excluded from the gain.

Evidence, Deploy via SSH logs (`gh run view --log`), gap from
`model clients promoted` to `install-units: installed=`:

| Run | Deploy job | Job wall | install-units | Result |
|---|---|---|---|---|
| [45183187555](https://github.com/joemccann/radon/actions/runs/45183187555) | 137724020382 | 163s | 34.1s | unchanged=158 |
| [45181898751](https://github.com/joemccann/radon/actions/runs/45181898751) | — | 160s | 34.7s | unchanged=158 |
| [45179451125](https://github.com/joemccann/radon/actions/runs/45179451125) | — | 169s | 34.9s | unchanged=158 |
| [45109521405](https://github.com/joemccann/radon/actions/runs/45109521405) | — | 125s | 21.1s | unchanged=158 |
| [45180408426](https://github.com/joemccann/radon/actions/runs/45180408426) | — | 131s | 22.3s | unchanged=158 |
| [44979169331](https://github.com/joemccann/radon/actions/runs/44979169331) | — | 155s | 33.2s | unchanged=158 |
| [45072047330](https://github.com/joemccann/radon/actions/runs/45072047330) | — | 167s | 36.8s | updated=2 |

Healthy mixed-warm push-to-deploy p50 is 406s (n=10; 10% is 41s). One
`git cat-file --batch` plus an isolated SHA-256 of the same tip blobs
is expected to cut the unchanged walk from ~34s toward 2-4s, about 30s
of deploy SSH and of the primary clock. That may miss the 10% clock bar
on its own; acceptance waits for five after-runs. Runner seconds fall
by about the same 30s (no new job). The 40-second stability window,
exact-SHA image checks, rollback journal, and non-cancelling deploy
concurrency stay.

**Change.** `install_manifest_units` still classifies control-plane,
excluded, release-managed, and symlinked units first. The rest are read
from the root provision store in one `cat-file --batch`. An unchanged
unit (tip blob hash, live hash, and manifest digest all equal) is not
promoted. A changed unit is copied from that blob, then re-hashed and
`systemd-analyze` verified before promote. A missing tip blob or a
digest mismatch is skipped. Batch failure falls back to the per-unit
`cat-file blob` path. No `needs` edge, test inventory, coverage, or
exact-SHA admission change.

**Safety and revert trigger.** Revert if a main deploy skips a unit
whose tip blob differs from the installed body, installs a body that is
not the tip blob, follows a symlink, or loses the per-unit fallback when
`cat-file --batch` fails.

| Job | Before | After | % change |
|---|---|---|---|
| Deploy to VPS | 163s | pending | TBD until 5 samples |

Before is the Deploy to VPS job wall on run 45183187555 (job
137724020382), whose install-units phase was 34.1s. Acceptance remains
five comparable mixed-warm deploys before and after: same-class p50 at
least 10% and 15s faster; p95 no worse than 5% or 15s; cold p50 no
worse than 10%; runner minutes no more than 20% higher. Status
`VALIDATING`.

**Verification.** `cloud/tests/test_cip038_install_units_batch.py` was
red (batch path absent: per-unit `cat-file` still ran, fallback message
missing) then green. Related `test_install_units.py` covers promote,
mismatch, symlink, and control-plane skips on the batch path. Full
## CIP-039 - read the client payload label from image inspect JSON (2026-11-26) - VALIDATING

CIP-024 compares `radon.model-clients.payload-sha256` with
`image inspect --format '{{index .Config.Labels "..."}}'`. Nine successful
main deploys still printed `model clients staged from exact CI image`.
The published gateway config for `6dd0418dea2ea8059eee17f3a11d3c72015e952c`
(config blob `sha256:0c761a98183420663c28d931d493d36827a6785e9af758cc23f5724e2b6e102f`)
carries that label at `f97da6b2177474da954357a2d9bdab76da07dfc5a9c663452094bed2ebe3a11e`.
Podman, the host engine, prints `<no value>` for that Go template even when
default `image inspect` JSON has `Config.Labels`. CIP-038 (open #1659)
batches install-units; it does not touch this export.

Evidence, attempt-1 deploy SSH logs, seconds from "exact image pair is
local" to the staging line. Queue is 2-3s on these runs and is not part
of the gain:

| Run | Clock | Deploy job | Staging gap |
|---|---|---|---|
| [45638350375](https://github.com/joemccann/radon/actions/runs/45638350375) | 436s | 180s (job 139292529004) | 32.8s |
| [45183187555](https://github.com/joemccann/radon/actions/runs/45183187555) | 385s | 163s | 22.3s |
| [45181898751](https://github.com/joemccann/radon/actions/runs/45181898751) | 385s | 160s | 21.4s |
| [45180408426](https://github.com/joemccann/radon/actions/runs/45180408426) | 415s | 131s | 21.7s |
| [45179451125](https://github.com/joemccann/radon/actions/runs/45179451125) | 420s | 169s | 22.8s |
| [45111366441](https://github.com/joemccann/radon/actions/runs/45111366441) | 392s | 162s | 18.1s |
| [45109521405](https://github.com/joemccann/radon/actions/runs/45109521405) | 361s | 125s | 18.0s |
| [45072047330](https://github.com/joemccann/radon/actions/runs/45072047330) | 643s | 167s | 19.9s |
| [44979169331](https://github.com/joemccann/radon/actions/runs/44979169331) | 427s | 155s | 20.3s |

Staging-gap p50 is 21.4s (n=9, all misses). Mixed successful clock p50 is
417s (n=20); 10% is 42s. Replacing the export with a verified hardlink is
expected to cut about 18-30s of Deploy to VPS, which clears 15s and is
about 5% of the mixed clock. Acceptance may therefore stay unmet after
five samples. A missing donor tag still exports. Runner minutes fall with
the shorter deploy. The deploy job syncs the control plane before
`stage-model-clients`, so the merge deploy installs this reader before it
stages.

**Change.** `_payload_label` reads default `image inspect` JSON
(`Config.Labels`, else top-level `Labels` when `Config.Labels` is absent).
Missing, malformed, or unequal labels still export. Image-id reuse, receipt
keys, exact SHA admission, clone digest checks, health, recovery, rollback,
and the 40-second stability window stay. No `needs` edge and no test
inventory change.

**Safety and revert trigger.** Fail closed to export. Revert if a reused
receipt hash does not match an export of a payload-identical image, if a
missing or malformed label reuses, or if five after-runs with an unchanged
payload and a local donor tag still print `staged from exact CI image`.

| Job | Before | After | % change |
|---|---|---|---|
| Deploy to VPS | 180s | pending | TBD until 5 samples |

Before is the deploy job wall on run 45638350375 (job 139292529004).
Acceptance remains five comparable mixed deploys before and five after:
same-class p50 at least 10% and 15s faster; p95 no worse than 5% or 15s;
cold p50 no worse than 10%; runner minutes no more than 20% higher. The
expected save clears 15s and not 10% of the 417s mixed p50. Status
`VALIDATING`.

**Verification.** `cloud/tests/test_cip039_payload_label_json.py` was red
(3 failed: template `<no value>` still missed a JSON label) then green
(6 passed). Related reuse, stage, and install tests 46 passed. Full
suites, Vitest, Docker builds, and workflow lint are left to PR CI.

## CIP-040 - reuse clients from a stored payload hash after donor prune (2026-11-29) - VALIDATING

CIP-039 reads `radon.model-clients.payload-sha256` from default image
inspect JSON. Four successful main deploys after that merge still printed
`model clients staged from exact CI image`. The gap from "exact release
image set already local" to that line is the export:

| Run | Deploy job | Staging gap |
|---|---|---|
| [46103923321](https://github.com/joemccann/radon/actions/runs/46103923321) | 151s (job 140853166344) | 18.5s |
| [46101745659](https://github.com/joemccann/radon/actions/runs/46101745659) | 130s | 18.5s |
| [46101115277](https://github.com/joemccann/radon/actions/runs/46101115277) | 155s | 19.3s |
| [46099802029](https://github.com/joemccann/radon/actions/runs/46099802029) | 159s (job 140840212416) | 19.0s |

Those gateway builds used the same payload hash
`3f3f55460fb82516a1576d0fac60859a55940646c89029bc39776904ef394567`.
Prepull prune removes donor SHA tags while the client receipts remain.
CIP-039 only compares labels by inspecting the donor image, so a pruned
tag is a miss and export still runs. Receipts recorded `image_id` only.
`_verify_linux_release` rejected any other extra key.

Comparable warm mixed clocks, most recent ten successful deploys excluding
queue-saturated [46097380725](https://github.com/joemccann/radon/actions/runs/46097380725)
(clock 782s; first-job queue was 16s and `pytest (scripts-rs)` ended at
447s): 312, 335, 358, 368, 385, 410, 415, 437, 506, 526. p50 398s, p95 517s.
Run IDs: 46099243781, 46101745659, 46099802029, 46103923321, 46093432055,
46091788653, 46101115277, 46098550012, 46090938858, 46096104017. Queue on
these runs is 1-3s and is not part of the gain. 10% of 398s is 40s. Cutting
the export is about 18s, which clears 15s and not 10%.

**Change.** Export writes the inspected payload label onto the Linux receipt
(`install_from_tar(..., payload_sha256=)` from `_optional_payload_label`
only). When the donor tag is gone, reuse matches that stored hash to the
requested image's JSON label and clones. A present donor image stays
authoritative: a missing or different live label does not fall back to the
receipt. A missing, malformed, or unequal hash still exports. Exact SHA
admission, clone digest checks, the 40-second stability window, rollback,
and health checks stay. No `needs` edge and no test inventory change.
`model_clients.py` is control-plane, so sync installs it before
`stage-model-clients`. The merge deploy still exports (old receipts lack
the field) and writes it. Later same-payload deploys are the after-sample.

**Safety and revert trigger.** Fail closed to export. Revert if a reused
receipt hash does not match an export of a payload-identical image, if a
missing or malformed label reuses, if a present donor with a different live
label reuses from the receipt, or if five post-merge deploys that already
have a stored payload hash and an unchanged payload still print
`staged from exact CI image`.

| Job | Before | After | % change |
|---|---|---|---|
| Deploy to VPS | 151s | pending | TBD until 5 samples |

Before is the deploy job wall on run 46103923321 (job 140853166344).
Acceptance remains five comparable warm mixed deploys before and five after
the first receipt that stores the field: same-class p50 at least 10% and
15s faster; p95 no worse than 5% or 15s; cold p50 no worse than 10%;
runner minutes no more than 20% higher. The expected save clears 15s and
not 10% of the 398s mixed p50. Runner minutes fall with the shorter deploy.
Status `VALIDATING`.

**Verification.** `cloud/tests/test_cip040_payload_receipt_reuse.py` was red
(pruned donor still missed; `payload_sha256` was an unexpected keyword)
then green. Related reuse, stage, install, recovery, and dedupe tests
80 passed. Full suites, Vitest, Docker builds, and workflow lint are left
to PR CI.

## CIP-041 - read the payload hash when Config.Labels is empty (2026-12-02) - VALIDATING

CIP-039 and CIP-040 are on main. Seven successful deploys after the CIP-040
merge still printed `model clients staged from exact CI image`. The gap
from `exact release image set already local` to that line is the export:

| Run | Deploy job | Staging gap |
|---|---|---|
| [46799456884](https://github.com/joemccann/radon/actions/runs/46799456884) | 196s (job 143183368622) | 28.6s |
| [46791929864](https://github.com/joemccann/radon/actions/runs/46791929864) | 169s | 26.8s |
| [46752867466](https://github.com/joemccann/radon/actions/runs/46752867466) | 167s | 23.3s |
| [46751418713](https://github.com/joemccann/radon/actions/runs/46751418713) | 193s | 26.3s |
| [46747020475](https://github.com/joemccann/radon/actions/runs/46747020475) | 138s | 20.8s |
| [46682260470](https://github.com/joemccann/radon/actions/runs/46682260470) | 204s | 44.3s |
| [46574736921](https://github.com/joemccann/radon/actions/runs/46574736921) | 170s | 28.8s |

Staging-gap median 26.8s. Those gateway builds passed
`MODEL_CLIENTS_PAYLOAD_SHA256=3f3f55460fb82516a1576d0fac60859a55940646c89029bc39776904ef394567`
(run 46799456884, build-arg line). Podman v5 inspect JSON keeps
`Config.Labels`, top-level `Labels`, and manifest `Annotations` as separate
maps. CIP-039 uses `Config.Labels` whenever that value is a dict, so an
empty map hides a hash the other maps hold. A present donor with no live
hash still refuses the receipt, so the miss repeats on every deploy.
Prepull keeps the green-line tag, so the donor image is usually still local.

Comparable warm mixed clocks, most recent ten successful deploys, excluding
failed and cancelled runs and queue-degraded
[46555391443](https://github.com/joemccann/radon/actions/runs/46555391443)
(clock 1366s; deploy started about 15 minutes after prepull),
[46558417241](https://github.com/joemccann/radon/actions/runs/46558417241)
(clock 536s; shard start spread about 2 minutes), and
[46568202485](https://github.com/joemccann/radon/actions/runs/46568202485)
(clock 487s; prepull started about 2 minutes after the last gate):
369, 376, 383, 393, 403, 411, 417, 423, 425, 444. p50 407s, p95 444s.
Run IDs: 46799456884, 46791929864, 46752867466, 46751418713, 46747020475,
46682260470, 46574736921, 46573820067, 46573001024, 46572114812. Queue on
these runs is 2-3s and is not part of the gain. Deploy job walls on the
same runs: 196, 169, 167, 193, 138, 204, 170, 175, 170, 169; p50 170s.
Runner-seconds p50 3293. Gateway job walls 89-123s with layers `CACHED`
on 46799456884 (one 25s reuse). Node image walls 97-141s, warm versus the
250-340s cold proxy. 10% of 407s is 41s. Cutting the export is about 27s,
which clears 15s and not 10%.

**Change.** `_label_from_inspect_json` reads a valid
`radon.model-clients.payload-sha256` from `Config.Labels`, top-level
`Labels`, or `Annotations`. An empty `Config.Labels` map no longer hides
the other two. A missing hash, a present non-digest, or two sources that
disagree still export. A present donor with no live hash still does not
fall back to the receipt. A successful reuse stamps the live hash onto the
cloned receipt so a later pruned tag can match. The gateway build also sets
that hash as an OCI manifest annotation
(`manifest:radon.model-clients.payload-sha256`), the same value as the
existing build-arg. The python image is not stamped. Exact SHA admission,
clone digest checks, the 40-second stability window, rollback, and health
checks stay. No `needs` edge and no test inventory change.
`model_clients.py` is control-plane, so sync installs the reader before
`stage-model-clients`. Images built before this annotation still reuse when
top-level `Labels` or `Config.Labels` already holds the hash. The first
deploy of an annotation-only image still exports and writes the receipt.
Later same-payload deploys are the after-sample.

**Safety and revert trigger.** Fail closed to export. Revert if a reused
receipt hash does not match an export of a payload-identical image, if a
missing or malformed label reuses, if disagreeing sources reuse, if a
present donor with no live hash reuses from the receipt, or if five
post-merge deploys with an unchanged payload and a readable live hash still
print `staged from exact CI image`.

| Job | Before | After | % change |
|---|---|---|---|
| Deploy to VPS | 170s | pending | TBD until 5 samples |

Before is the deploy-job p50 on the ten warm mixed runs above.
Acceptance remains five comparable warm mixed deploys before and five after
the reader is on the host: same-class p50 at least 10% and 15s faster; p95
no worse than 5% or 15s; cold p50 no worse than 10%; runner minutes no more
than 20% higher. The expected save clears 15s and not 10% of the 407s mixed
p50. Runner minutes fall with the shorter deploy. Status `VALIDATING`.

**Verification.** `cloud/tests/test_cip041_payload_annotation_reuse.py` was
red (empty `Config.Labels` hid a top-level hash; an annotation-only hash
missed; a disagreeing annotation still reused) then green.
`scripts/tests/test_cip041_payload_annotation.py` was red (gateway build
had no manifest annotation) then green. Related reuse, stage, install,
recovery, and dedupe tests passed. Full suites, Vitest, Docker builds, and
workflow lint are left to PR CI.

## CIP-042 - reuse clients when pulled gateway tags share a registry digest (2026-12-03) - VALIDATING

CIP-041 is on main. The reader was installed before staging on
[47011883865](https://github.com/joemccann/radon/actions/runs/47011883865)
(`sync-control-plane: installed_sha=a11497b57b42ca79cd419e540fb9669fae74595e`
at 2026-12-03T01:32:59Z) and was already current on
[47015554454](https://github.com/joemccann/radon/actions/runs/47015554454)
(`Control-plane bundle is already current`, `installed_sha=f75115fea15f78473ecebaefeb2ed4e332e1dc0c`
at 2026-12-03T01:59:27Z). Both still printed
`model clients staged from exact CI image`. The gap from
`exact release image set already local` to that line is the export:

| Run | Deploy job | Staging gap |
|---|---|---|
| [47015554454](https://github.com/joemccann/radon/actions/runs/47015554454) | 205s (job 143945568802) | 33.4s (01:59:31.641Z to 02:00:05.081Z) |
| [47011883865](https://github.com/joemccann/radon/actions/runs/47011883865) | 193s | 21.5s (01:33:03.963Z to 01:33:25.415Z) |
| [47010383007](https://github.com/joemccann/radon/actions/runs/47010383007) | 149s | 34.6s |
| [47008682151](https://github.com/joemccann/radon/actions/runs/47008682151) | 167s | 21.5s |
| [47007111349](https://github.com/joemccann/radon/actions/runs/47007111349) | 179s | 29.7s |
| [47005323432](https://github.com/joemccann/radon/actions/runs/47005323432) | 140s | 23.2s |
| [47003982413](https://github.com/joemccann/radon/actions/runs/47003982413) | 144s | 24.8s |
| [47002467386](https://github.com/joemccann/radon/actions/runs/47002467386) | 146s | 31.7s |
| [47001319531](https://github.com/joemccann/radon/actions/runs/47001319531) | 133s | 23.0s |
| [46998907848](https://github.com/joemccann/radon/actions/runs/46998907848) | 176s | 27.4s |

Staging-gap median 26.1s. Those two latest gateway jobs skipped the build:
run 47015554454 job 143944387674 reused in 7s; run 47011883865 job
143931945877 reused in 8s. Run 47010383007 job 143926832648 rebuilt in 75s
and recorded the input hash those later hits retagged. Image-id reuse did
not fire across the two retags, so `{{.Id}}` is not a stable identity for
that pair. Another inspect-map read of the payload label is not this
experiment. The pull already records the shared registry digest in
`RepoDigests`, the field `image_matches_registry` compares to the registry.

Comparable warm mixed clocks, most recent ten successful deploys. Queue on
these runs is 2-3s and is not part of the gain. Node image walls are
92-143s, warm versus the 250-340s cold proxy. Excluded from this window:
queue-gap [46568202485](https://github.com/joemccann/radon/actions/runs/46568202485)
(clock 487s; prestage started about 95s after pytest coverage finished) and
every failed or cancelled run. [47001319531](https://github.com/joemccann/radon/actions/runs/47001319531)
stays in: Vitest shard 6/8 ran 210s from a normal start, so the 439s clock
is work, not queue. Clocks: 359, 362, 364, 371, 390, 416, 417, 418, 439,
462. p50 403s, p95 462s. Run IDs: 47015554454, 47011883865, 47010383007,
47008682151, 47007111349, 47005323432, 47003982413, 47002467386,
47001319531, 46998907848. Deploy job walls on the same runs: 205, 193, 149,
167, 179, 140, 144, 146, 133, 176; p50 158s, p95 205s. Runner-seconds p50
3183. 10% of 403s is 40s. Cutting the export is about 26s, which clears 15s
and not 10%.

Python-only n=1 ([46745724546](https://github.com/joemccann/radon/actions/runs/46745724546),
clock 385s) is not compared. Reliability, not a performance sample:
[47013482031](https://github.com/joemccann/radon/actions/runs/47013482031)
failed `pytest (rest)` and skipped deploy;
[47000145813](https://github.com/joemccann/radon/actions/runs/47000145813),
[46748307532](https://github.com/joemccann/radon/actions/runs/46748307532)
(clock 957s, gates 818s, degraded),
[46571108503](https://github.com/joemccann/radon/actions/runs/46571108503),
and [46566663152](https://github.com/joemccann/radon/actions/runs/46566663152)
failed the workflow while deploy succeeded. CIP-041 stays `VALIDATING`:
two after-runs still exported. Do not add another label-map reader.

**Change.** After the image-id miss, reuse matches the requested image's
live `RepoDigests` (`image inspect --format '{{json .RepoDigests}}'` on the
exact SHA tag, localhost-prefixed only when the canonical name is absent)
against a donor tag's live digests, or against the donor receipt only when
that tag is not local. A present donor with a different, missing, foreign,
or malformed digest does not use its receipt. Export and a successful reuse
stamp the live digests on the new receipt so a later pruned tag can match.
A caller cannot supply the list. Exact SHA admission, clone digest checks,
the 40-second stability window, rollback, and health checks stay. No `needs`
edge and no test inventory change. `model_clients.py` is control-plane, so
sync installs the reader before `stage-model-clients`. The merge deploy
still exports (old receipts lack `repo_digests`) and writes the field.
Later same-digest deploys are the after-sample. If both SHA tags are still
local, a live digest intersection can reuse on the first deploy after the
reader is installed.

**Not shipped.** Scheduled-unit sync returns 64 on allowlisted control-plane
`radon-subscription-tokens.service` in every saved deploy log. On
47015554454 the walk from the green marker (02:01:41.999Z) to the refusal
(02:01:54.314Z) is 12.3s, inside the deploy job and therefore on the clock,
and under 15s. Skipping that unit and continuing the walk can add the
remaining units. No CIP id allocated. Caddy reload timed out on 1 of 18
saved deploy logs (47015554454, 02:01:57Z to 02:02:33Z). Not recurring.

**Safety and revert trigger.** Fail closed to export. Revert if a reused
receipt digest does not match an export of a digest-identical image, if a
missing, foreign, or malformed digest reuses, if a present donor with a
different live digest reuses from the receipt, or if five post-merge
ihash-retag deploys whose receipts already store a shared digest still print
`staged from exact CI image`.

| Job | Before | After | % change |
|---|---|---|---|
| Deploy to VPS | 158s | pending | TBD until 5 samples |

Before is the deploy-job p50 on the ten warm mixed runs above.
Acceptance remains five comparable warm mixed deploys before and five after
the reader is on the host: same-class p50 at least 10% and 15s faster; p95
no worse than 5% or 15s; cold p50 no worse than 10%; runner minutes no more
than 20% higher. The expected save clears 15s and not 10% of the 403s mixed
p50. Runner minutes fall with the shorter deploy. Status `VALIDATING`.

**Verification.** `cloud/tests/test_cip042_repo_digest_reuse.py` was red
(shared digest still missed; `repo_digests` was an unexpected keyword) then
green. Related reuse, stage, annotation, install, recovery, dedupe, and
Darwin tests: 55 passed, then 54 passed. No workflow YAML or shell changed.
`git diff --check` clean. Full suites, Vitest, Docker builds, and workflow
lint are left to PR CI.

## CIP-043 - pause xdist-controller coverage during collection (2026-12-10) - VALIDATING

**CIP-042 status.** `REJECTED` for the time claim. Do not rewrite the
2026-12-03 entry above. Every saved deploy log after that date still prints
`model clients staged from exact CI image`, including
[48403229781](https://github.com/joemccann/radon/actions/runs/48403229781),
[48373073858](https://github.com/joemccann/radon/actions/runs/48373073858)
(python image job 21s, gateway image job 27s, still exported),
[48150393320](https://github.com/joemccann/radon/actions/runs/48150393320)
(exact image set already local at 20:13:33.095Z, export line at
20:13:56.052Z, 23s),
[48148222175](https://github.com/joemccann/radon/actions/runs/48148222175),
[48144984151](https://github.com/joemccann/radon/actions/runs/48144984151),
[48141681886](https://github.com/joemccann/radon/actions/runs/48141681886),
and [48138424477](https://github.com/joemccann/radon/actions/runs/48138424477).
The path fails closed to export. Deploy-job p50 on the warm window below is
153s against the CIP-042 before p50 of 158s, so the miss is not a slowdown.
No revert. Do not ship another label or digest reader.

**Audit.** Marker `0b40de6bca97d16bcced21b2cf61f7abf7f57a73`. Measured
`origin/main` through `091fb42982636e3a0998964f711bdf5df7ad6ec2` (run
48403229781). Commits after the marker change the Playwright image tag and
the node/python Dockerfiles for the patched Node driver. They do not change
`deploy.needs`. No open `ci-performance/` pull request. Next free id was
CIP-043. Classic branch protection returned 404 (admin). Ruleset
`main-review` has no required status checks. `deploy.needs` on the pin still
lists secret-scan, changes, app-images, contract-cloud-tests,
contract-script-tests, contract-root-tests, web-tests, web-coverage,
py-tests, py-coverage, cloud-tests, perimeter-smoke, stage-release, and
prepull-images. Lint and Playwright stay outside that closure.

**Sample.** Warm mixed, successful `Deploy to VPS`, node image job under
180s, gateway image job under 220s, clock under 500s. Excluded from this
window: cold gateway
[48403229781](https://github.com/joemccann/radon/actions/runs/48403229781)
(clock 578s, gateway 282s) and
[48358480897](https://github.com/joemccann/radon/actions/runs/48358480897)
(clock 772s, gateway 356s); slow node
[48369143167](https://github.com/joemccann/radon/actions/runs/48369143167)
(clock 496s, node 206s); degraded
[47969853850](https://github.com/joemccann/radon/actions/runs/47969853850)
(clock 856s) and
[47929369996](https://github.com/joemccann/radon/actions/runs/47929369996)
(clock 522s); cancelled
[47935516220](https://github.com/joemccann/radon/actions/runs/47935516220)
and
[47932861539](https://github.com/joemccann/radon/actions/runs/47932861539).
Deploy-failed
[48371203539](https://github.com/joemccann/radon/actions/runs/48371203539)
and deploy-skipped
[48367618229](https://github.com/joemccann/radon/actions/runs/48367618229)
count as reliability, not as clock samples. Three of the ten below have a
workflow failure only on non-gating Playwright; the deploy job succeeded, so
they stay in the production clock. Queue on the cited success run is 3s
(workflow `2026-12-08T20:09:05Z`, secret scan started `20:09:08Z`) and is
not part of the gain.

Most recent ten, clocks 322, 329, 365, 365, 391, 392, 395, 400, 401, 424.
Linear p50 392s, p95 414s. Run IDs: 48373073858, 48150393320, 48148222175,
48144984151, 48141681886, 48138424477, 47936390875, 47933770678,
47930867781, 47927912670. Deploy walls on the same runs: 153, 147, 182,
153, 160, 152, 117, 166, 162, 127. p50 153s, p95 175s. Runner-seconds p50
3223, p95 3278. 10% of 392s is 39s.

**Bottleneck.** On
[48150393320](https://github.com/joemccann/radon/actions/runs/48150393320)
the clock is 395s. `pytest (scripts-npsz)` job 147775876341 ends at
20:12:04Z, 24s after `pytest (rest)`. The pytest step is 20:09:41.901Z to
20:11:58.762Z (137s). The session banner is 20:10:43.366Z, 62s after the
step starts and before any test. `pytest (scripts-rs)` job 147775875890
spends 53s the same way (20:09:44.697Z to 20:10:38.020Z) inside a 91s step.
pytest-cov 7.1.0 starts DistMaster coverage in
`pytest_load_initial_conftests` and does not set `controller.started`.
The controller then imports the shard on one core while branch coverage
traces those imports. Workers start their own coverage and write the files
the ratchet combines. Coverage ratchet then runs 27s, prestage 31s, deploy
147s. Critical path is npsz, then the ratchet, then prestage, then deploy.

**Hypothesis.** Pausing DistMaster coverage after `pytest_configure` and
before collection removes the serial import trace. Workers and a serial run
keep tracing. Local collect-only of the npsz file set (3257 tests, Mac,
diagnostic only) dropped from 13.0s with coverage to 5.9s paused, matching
a no-coverage collect. Serial coverage stayed at 10.7s. If the Linux
fraction is similar, the 62s npsz collection window shrinks by about 30s.
On 48150393320 the next required shard is only 24s behind, so the
critical-path save on that run is about 24s, not 30s. Across the warm
window npsz is not always the tail (node image jobs are 92-133s while npsz
jobs are 93-155s), so blended clock save is 0-25s. That clears 15s on a
python-tail run and does not clear 10% of the 392s p50. Disclose that.
Runner-seconds should fall with the shorter shards. No new shard.

**Not shipped.** Another model-client identity probe (CIP-022 through
CIP-042). The 40-second stability window. Starting prestage before the
coverage ratchet (that drops a `needs` edge). Scheduled-unit sync exit 64
stays under 15s. Playwright duration is off the deploy path.

**Change.** `pause_controller_coverage` runs from the root `pytest_configure`
before collection. It returns without pausing on a worker, on a serial run,
and when coverage is absent. DistMaster is treated as tracing when
`cov._started` is set, because `DistMaster.start()` does not set
`controller.started`. No workflow, shard membership, cache key, image tag,
or deploy path change. The 40-second stability window, exact SHA admission,
rollback, health checks, and `deploy.needs` stay.

**Safety and revert trigger.** Do not lower the ratchet. Revert if the
pytest coverage ratchet fails or the combined product percentage drops, if
a worker coverage row for `scripts/ci/coverage_controller.py` is 0% under
xdist, or if five comparable after-runs show the python gate p50 slower by
more than 15s. `Coverage.stop()` is idempotent, so `DistMaster.finish()`
may stop again.

| Job | Before | After | % change |
|---|---|---|---|
| pytest (scripts-npsz) | 155s | pending | TBD until 5 samples |

Before is the job wall of `pytest (scripts-npsz)` on run 48150393320
(job 147775876341), the python-tail sample. Acceptance remains five
comparable warm mixed before-runs and five after-runs: same-class p50 at
least 10% and 15s faster; p95 no worse than 5% or 15s; cold p50 no worse
than 10%; runner-seconds no more than 20% higher. The expected save clears
15s only when a covered shard is strictly the tail, and does not clear 10%
of the 392s mixed p50. Status `VALIDATING`.

**Verification.** `scripts/tests/test_cip043_controller_coverage.py` was red
(`ModuleNotFoundError` for `ci.coverage_controller`) then green (7 passed).
The worker subprocess asserts the helper row is not 0% under `-n 2 --cov`.
No workflow YAML or shell changed. `git diff --check` clean. Full suites,
Vitest, Docker builds, and workflow lint are left to PR CI. There is no
node, Docker, or actionlint on this machine.

## CIP-044 - link the Darwin payload after the gateway Linux smokes (2026-12-11) - VALIDATING

**CIP-043 status.** Still `VALIDATING`. Do not rewrite the 2026-12-10 entry.
Warm successful-deploy clocks after that merge, excluding the cold gateway
run [48590611549](https://github.com/joemccann/radon/actions/runs/48590611549)
(clock 480s, gateway job 238s) and the queued prestage run
[48586554715](https://github.com/joemccann/radon/actions/runs/48586554715)
(clock 425s; prestage started 61s after the gateway job ended): 342, 369,
377, 396, 403, 410. n=6, linear p50 387s, against the before p50 of 392s.
That is not a 10% and 15s win. No revert. Do not allocate another
coverage-pause experiment.

**CIP-042 status.** Remains `REJECTED` for the time claim. No revert. Do
not ship another label or digest reader.

**Audit.** Previous marker `0b40de6bca97d16bcced21b2cf61f7abf7f57a73` was
stale: `origin/main` is `357445d9d20ba5546290e87ea8567dac0ce1f999` (run
48671480989). No open `ci-performance/` pull request. Next free id is
CIP-044. `deploy.needs` still lists secret-scan, changes, app-images,
contract-cloud-tests, contract-script-tests, contract-root-tests,
web-tests, web-coverage, py-tests, py-coverage, cloud-tests,
perimeter-smoke, stage-release, and prepull-images. Lint and Playwright
stay outside that closure. Ruleset `main-review` has no required status
checks. Classic branch protection is admin-only and was not compared.

**Sample.** Warm mixed, successful `Deploy to VPS`, node image job under
180s, gateway image job under 220s, clock under 500s. Queue on the cited
runs is 2-3s and is not part of the gain. Excluded from this window: cold
gateway [48590611549](https://github.com/joemccann/radon/actions/runs/48590611549)
(clock 480s, gateway 238s),
[48403229781](https://github.com/joemccann/radon/actions/runs/48403229781)
(clock 578s, gateway 282s), and
[48358480897](https://github.com/joemccann/radon/actions/runs/48358480897)
(clock 772s, gateway 356s); queued prestage
[48586554715](https://github.com/joemccann/radon/actions/runs/48586554715)
(gateway ended at 207s, prestage started at 268s). Workflow conclusion is
often `failure` only because non-gating Playwright fails; those deploys
stay in the production clock.

Most recent ten, clocks 342, 365, 369, 377, 395, 396, 400, 401, 403, 410.
Linear p50 396s, p95 407s. Run IDs: 48671480989, 48670190465, 48669433632,
48668038432, 48666490189, 48589503557, 48373073858, 48150393320,
48148222175, 48144984151. Deploy walls on the same runs: 149, 155, 121,
154, 142, 146, 153, 147, 182, 153. p50 151s, p95 170s. Runner-seconds p50
2799, p95 3258. 10% of 396s is 40s.

**Bottleneck.** On
[48671480989](https://github.com/joemccann/radon/actions/runs/48671480989)
the clock is 396s. `Build gateway image` job 149599342063 runs 23:23:01Z
to 23:24:30Z (89s) and ends at 213s, 30s after pytest coverage (183s) and
55s after the node image (158s). The build step is 23:23:11Z to 23:24:17Z
(66s). Log line `#51` marks
`COPY --from=vendor-clis-darwin /opt/radon-darwin /opt/radon-darwin`
CACHED at 23:23:14.212Z, then extracts that parent until 23:23:55.228Z
(41.2s) so the uncached `COPY scripts` can run. Scripts copy is 3.3s, the
version check 0.4s, the transport smoke 5.6s, the forecast smoke 4.8s,
image export 5.6s, cache export 7.6s. The Linux smokes do not read
`/opt/radon-darwin`. On
[48668038432](https://github.com/joemccann/radon/actions/runs/48668038432)
the gateway job also ends last among the gates (209s versus coverage
174s). On the other warm runs in this window the node image or the
coverage ratchet ends later, so this extract is not on the clock.

**Hypothesis.** A `COPY --link` of the Darwin payload after those smokes
keeps `/opt/radon-darwin` in the published image and lets `COPY scripts`
parent on the Linux CLI snapshot. The linked layer's cache does not depend
on the scripts parent, so a scripts miss can reuse the cached Darwin blob
instead of downloading and extracting it on a fresh runner. On
48671480989 the gate slack is 30s, so the clock can fall by about 30s on
that shape and not by the full 41.2s. On 48668038432 the slack is 35s.
Elsewhere the expected clock save is 0. Blended p50 is not expected to
clear 10% of 396s. Disclose that. Runner-seconds should fall with the
shorter gateway job. The first build after merge misses the scripts-layer
cache once, because its parent digest changes, and may re-upload the
Darwin blob once if the linked layer digest is new.

**Not shipped.** Another model-client identity probe. Registry
`image_available` still probes the registry before the local image; the
failed-probe wait is about 12s and under 15s. Scheduled-unit sync still
fails `invalid manifest digest for radon-cta-sync.service` after the
40-second window, about 5s. The node image build step was 102s on
48666490189 (job 149581044339) and that job was the gate tail by 15s on
that one run only. No per-layer log, so no id allocated. The 40-second
stability window stays.

**Change.** In the `model-gateway` stage, `COPY scripts` now follows the
Linux CLI install. The Darwin copy moves to after `PY_FORECAST`, as
`USER root` then `COPY --link --from=vendor-clis-darwin`, then `USER radon`.
The version, transport, and forecast smokes still run as `radon` and still
read only `/opt/radon-clis`. Torch still precedes both CLI copies. Exact
SHA tags, the 40-second stability window, rollback, health checks, and
`deploy.needs` stay. No `latest` fallback is added.

**Safety and revert trigger.** Revert if the image smoke or the Darwin
codesign job fails, if the published image lacks `/opt/radon-darwin`, if
the default user is not `radon`, or if five comparable after-runs that
rebuild the gateway with scripts changed and the other layers CACHED show
the build step no faster than 66s or the warm mixed clock p50 worse by
more than 15s. A wash that moves the 41.2s extract into export is a
revert.

| Job | Before | After | % change |
|---|---|---|---|
| Build gateway image | 89s | pending | TBD until 5 samples |

Before is the job wall of `Build gateway image` on run 48671480989
(job 149599342063, 23:23:01Z to 23:24:30Z). Acceptance remains five
comparable warm mixed before-runs and five after-runs: same-class p50 at
least 10% and 15s faster; p95 no worse than 5% or 15s; cold p50 no worse
than 10%; runner-seconds no more than 20% higher. The expected save clears
15s only when the gateway job is strictly the gate tail, and does not
clear 10% of the 396s mixed p50. Status `VALIDATING`.

**Verification.** `cloud/tests/test_cip044_darwin_link_layer.py` was red
(`ValueError: substring not found` for the linked copy) then green.
Related gateway, Darwin, torch-order, and payload-hasher tests: 36 passed
in `cloud/tests`, then 60 passed, then 28 passed in `scripts/tests`. No
workflow YAML or shell changed. `git diff --check` clean. Full suites,
Vitest, Docker builds, and workflow lint are left to PR CI. There is no
node, Docker, or actionlint on this machine.

## CIP-045 - stop MarketDesk job tests paying Gemini retry backoff (2026-12-17) - VALIDATING

**CIP-043 status.** Still `VALIDATING`. Do not rewrite the 2026-12-10 entry.
The CIP-044 note still stands: six warm clocks after that merge had linear
p50 387s against the before p50 of 392s. That is not a 10% and 15s win.
Later clocks are confounded by CIP-044 and then by the Gemini backoff
below, so this night does not accept or reject it. No revert. Do not
allocate another coverage-pause experiment.

**CIP-044 status.** Still `VALIDATING`. Do not rewrite the 2026-12-11 entry.
Gateway job walls on warm runs after that merge are often 18-34s when
scripts are unchanged, and 88-117s when they are not. The job is not the
gate tail in this window, so the Darwin-link hypothesis has no five-run
gateway-tail after-sample. No revert. Do not allocate another Darwin-layer
experiment.

**CIP-042 status.** Remains `REJECTED` for the time claim. No revert. Do
not ship another label or digest reader. On
[49991217293](https://github.com/joemccann/radon/actions/runs/49991217293)
the deploy log still prints `model clients staged from exact CI image` at
06:26:54Z, 27s after the exact image set was already local (06:26:27Z).

**Audit.** Marker `d4037f0888d0d066f194a8f068c8859bc6e5069a`. Measured
`origin/main` through `21cff5903c3f08a6124a1a3b167f9701cc482a61` (run
49991217293). No open `ci-performance/` pull request. Next free id is
CIP-045. `deploy.needs` still lists secret-scan, changes, app-images,
contract-cloud-tests, contract-script-tests, contract-root-tests,
web-tests, web-coverage, py-tests, py-coverage, cloud-tests,
perimeter-smoke, stage-release, and prepull-images. Lint and Playwright
stay outside that closure. Ruleset `main-review` has no required status
checks. Classic branch protection returned HTTP 404 (admin). Actions cache
list has 16 entries; uv and bun keys are present on `refs/heads/main`.

**Sample.** Warm mixed, successful `Deploy to VPS`, node image job under
180s, gateway image job under 220s, no shard start later than 60s after
workflow `createdAt`. Queue on these runs is 2-3s and is not part of the
gain. Excluded from this window: cold gateway
[49729900629](https://github.com/joemccann/radon/actions/runs/49729900629)
(clock 607s, gateway 284s); slow node
[49659804867](https://github.com/joemccann/radon/actions/runs/49659804867)
(clock 408s, node 193s); queued
[49851679855](https://github.com/joemccann/radon/actions/runs/49851679855)
(clock 616s, a shard started 162s after `createdAt`) and
[49645563908](https://github.com/joemccann/radon/actions/runs/49645563908)
(clock 591s, a shard started 318s after `createdAt`). Workflow conclusion
is `failure` on every retained run because non-gating Playwright fails;
the deploy job succeeded on all 30, so those deploys stay in the
production clock. No rollback in the window.

Warm mixed, most recent ten, clocks 348, 349, 356, 360, 372, 378, 384,
405, 406, 444. Linear p50 375s, p95 425s. Run IDs: 49991217293,
49714227572, 49440794546, 49439818461, 49433505811, 49134012323,
48862759671, 48861804871, 48860932437, 48859088981. That window mixes the
Gemini-backoff runs with the earlier shape, so it is not the experiment
baseline.

**Experiment baseline.** Seven warm mixed deploys after
`d4037f088` turned the decisions overlay on and before tonight. Clocks
444, 445, 451, 460, 467, 481, 485. Linear p50 460s, p95 484s. Run IDs:
49991217293, 49858415888, 49856232489, 49854017556, 49849728770,
49847806644, 49845632349. `pytest (scripts-jm)` job walls on the same
runs: 217, 220, 262, 231, 216, 230, 229. p50 229s, p95 253s. Deploy walls:
147, 142, 112, 124, 149, 158, 154. p50 147s, p95 157s. Runner-seconds p50
2928. 10% of 460s is 46s. The ten warm runs before that merge (clocks 316
to 406, p50 366s, scripts-jm p50 106s) are the prior shape, not the
before-sample for this change.

**Bottleneck.** On
[49991217293](https://github.com/joemccann/radon/actions/runs/49991217293)
the clock is 444s. `pytest (scripts-jm)` job 154095159867 runs 06:21:28Z
to 06:25:05Z (217s). The pytest step is 201s and reports 2646 passed in
200.19s. Coverage ratchet then runs 21s, prestage 34s, deploy 147s.
Critical path is scripts-jm, then the ratchet, then prestage, then deploy.
The next required gate, `pytest (cloud al)`, ends 94s earlier. Junit in
artifact `pytest-coverage-scripts-jm` attributes 156.7s to
`scripts/tests/test_marketdesk_job.py` (2.4s on
[49659804867](https://github.com/joemccann/radon/actions/runs/49659804867),
84.76s session). About 80 tests gained 1.50s, and the multi-article tests
gained 3.00s, 4.50s, 7.50s, or 10.50s. That is
`BACKOFF_S = (0.5, 1.0, 2.0)` in `scripts/research/gemini_decisions.py`:
the job passes its env into `relevance()`, the filter calls `classify()`,
CI has no gateway, and the retryable miss sleeps 0.5s + 1.0s per call.
`--dist loadfile` keeps the module on one worker, so reordering cannot
split it. The filter suite already passes `RADON_GEMINI_DECISIONS=off`.
The job harness did not.

**Hypothesis.** Setting that flag on the job harness env makes `classify()`
return `kill_switch` before `_call()`. Admission assertions stay. The
overlay suite still owns retries, and it already stubs `_sleep`. On the
seven baseline runs, scripts-jm exceeds the next required gate by 94, 63,
111, 97, 84, 100, and 77 seconds (median 94s). Predicted warm mixed p50
about 366s, which is 94s and 20% under 460s. That clears 15s and 10%.
Runner-seconds fall by about the scripts-jm job reduction (~120s, about
4% of 2928). The first after-runs are the validation. If the module only
returns to the 112s pytest step measured on
[49714227572](https://github.com/joemccann/radon/actions/runs/49714227572)
(before the backoff, after the image-budget tests), the median excess is
still about 77s.

**Not shipped.** Another model-client identity probe. The 40-second
stability window. Scheduled-unit sync still fails after the marker
(06:28:22Z to 06:28:27Z on 49991217293, about 5s). The second
`git fetch origin main` inside deploy is under 15s. `pytest (rest)` is
work-bound (262.6s of junit time, job 104s, already `--dist worksteal`).
`pytest (scripts-npsz)` slowest module is 27.7s. Neither is a safe
recurring cut once scripts-jm stops holding the gate.

**Change.** `ENV` in `scripts/tests/test_marketdesk_job.py` sets
`RADON_GEMINI_DECISIONS=off`. Every `run_cycle` in that file passes `ENV`.
Production default stays on. Exact SHA tags, the 40-second stability
window, rollback, health checks, shard membership, and `deploy.needs` stay.
No `latest` fallback is added.

**Safety and revert trigger.** Revert if a job test fails because it
required the overlay to be on, if `test_gemini_decisions.py` no longer
covers the retry, or if five comparable warm mixed after-runs show the
scripts-jm pytest step still at least 150s or the warm mixed clock p50
worse by more than 15s.

| Job | Before | After | % change |
|---|---|---|---|
| pytest (scripts-jm) | 229s | pending | TBD until 5 samples |

Before is the job-wall p50 of `pytest (scripts-jm)` on the seven warm
runs listed above. Acceptance remains five comparable warm mixed
before-runs and five after-runs: same-class p50 at least 10% and 15s
faster; p95 no worse than 5% or 15s; cold p50 no worse than 10%;
runner-seconds no more than 20% higher. The expected save clears both
bars on the warm mixed clock. Cold samples in this window are n=2, so
cold acceptance stays unmeasured; the change does not touch image layers.
Status `VALIDATING`.

**Verification.** `test_job_harness_does_not_call_the_live_gemini_gateway`
was red (`assert [1] == []`, the cycle called the gateway) then green.
`scripts/tests/test_marketdesk_job.py`: 120 passed in 1.00s.
`scripts/tests/test_gemini_decisions.py` and
`scripts/tests/test_marketdesk_filter.py`: 59 passed in 1.69s. No workflow
YAML or shell changed. `git diff --check` clean. Full suites, Vitest,
Docker builds, and workflow lint are left to PR CI. There is no node,
Docker, or actionlint on this machine.

## CIP-046 - stop install-units spawning basename per control-plane target (2026-12-19) - VALIDATING

**CIP-045 status.** Still `VALIDATING`. Do not rewrite the 2026-12-17 entry.
Warm successful-deploy clocks after that merge, excluding queued runs
[50028685182](https://github.com/joemccann/radon/actions/runs/50028685182)
(clock 628s; `pytest (scripts-npsz)` started 337s after `createdAt`) and
[50064062947](https://github.com/joemccann/radon/actions/runs/50064062947)
(clock 654s, attempt 2; `pytest (rest)` started 306s after `createdAt`):
321, 339, 374. n=3, linear p50 339s, against the before p50 of 460s.
`pytest (scripts-jm)` job walls on those runs are 101s, 90s, and 86s,
against the before p50 of 229s. That is not yet five after-runs. No
revert. Do not allocate another Gemini-backoff experiment.

**CIP-044 status.** Still `VALIDATING`. Gateway reuse still skips the
build on these warm runs (5-6s). The job is not the gate tail. No revert.

**CIP-043 status.** Still `VALIDATING`. No revert. Do not allocate another
coverage-pause experiment.

**CIP-042 status.** Remains `REJECTED` for the time claim. No revert. Do
not ship another label or digest reader. On
[50012063527](https://github.com/joemccann/radon/actions/runs/50012063527)
the deploy log still prints `model clients staged from exact CI image` at
38.8s, 24.2s after `exact release image set already local` (14.6s). The
same gap is 27.3s on
[50027147481](https://github.com/joemccann/radon/actions/runs/50027147481)
and 24.0s on
[50040188067](https://github.com/joemccann/radon/actions/runs/50040188067).
That export stays `BLOCKED`: more than three identity probes missed, and
the path still fails closed to export.

**Audit.** Marker `c96538293db69dbddf40be7e0dcacb586a21fbb6`. Measured
`origin/main` through `25fba2b138a006655e8616645c9cf49d8a48e4a2` (run
50439854800). The only commit after the marker is a codemap refresh.
No open `ci-performance/` pull request. Next free id is CIP-046.
`deploy.needs` still lists secret-scan, changes, app-images,
contract-cloud-tests, contract-script-tests, contract-root-tests,
web-tests, web-coverage, py-tests, py-coverage, cloud-tests,
perimeter-smoke, stage-release, and prepull-images. Lint and Playwright
stay outside that closure. Ruleset `main-review` has no required status
checks. Classic branch protection is admin-only and was not compared.
Actions cache list has 16 entries; uv and bun keys are present on
`refs/heads/main`.

**Sample.** Warm mixed, successful `Deploy to VPS`, node image job under
180s, gateway image job under 220s, no shard start later than 60s after
workflow `createdAt`. Queue on these runs is 2s and is not part of the
gain. Excluded from this window: queued
[50028685182](https://github.com/joemccann/radon/actions/runs/50028685182)
and
[50064062947](https://github.com/joemccann/radon/actions/runs/50064062947);
deploy-skipped
[50439854800](https://github.com/joemccann/radon/actions/runs/50439854800)
(Vitest shard 3/8 failed an assertion; deploy correctly did not start).
Workflow conclusion is `failure` on the retained runs because non-gating
Playwright fails; the deploy job succeeded, so those deploys stay in the
production clock. No rollback in the window.

Warm mixed after CIP-045, clocks 321, 339, 374. n=3, linear p50 339s.
Run IDs: 50012063527, 50040188067, 50027147481. Deploy walls on the same
runs: 109, 115, 138. p50 115s. Runner-seconds 2663, 2652, 2717. 10% of
339s is 34s. n=3 is short of five before-runs; these are the only
comparable clocks that exist after CIP-045.

**Bottleneck.** On
[50012063527](https://github.com/joemccann/radon/actions/runs/50012063527)
the clock is 321s. `pytest (scripts-ac)` ends at 153s, coverage ratchet
at 179s, prestage at 208s, deploy at 321s. Deploy via SSH is 102s. The
40-second stability window ends at 100.9s of that log. Before it,
`install-units` prints the first malformed-manifest line at 44.8s and
`installed=0 updated=0 unchanged=158` at 59.8s (15.0s). The same gap is
16.4s on 50027147481 (69.4s to 85.8s) and 15.1s on 50040188067 (47.0s to
62.1s). Twenty ignored lines match the twenty drop-in and `.path` rows
the manifest regex does not install. The gaps between those clusters
match `control_plane_unit_name` spawning `basename` for each of about
seventy `CONTROL_PLANE_TARGETS` on each of about 158 units. The batch
blob read after that loop is under 1s (`installed=` follows the last
ignored line by 0.8s). `pytest (scripts-npsz)` is work-bound on
50027147481 (slowest call 7.37s inside a 138s pytest step) and is not a
reorder candidate. The model-client export (24s) stays blocked as above.

**Hypothesis.** Building the control-plane basename list once with
`${target##*/}` removes the spawns and keeps the same matches, including
the timer rule. Expected critical-path save is about 15s on every
successful deploy, before the stability window. That clears 15s and does
not clear 10% of the 339s warm mixed p50. Disclose that. Runner-seconds
fall by about the same 15s (under 1% of 2663). No new shard, no `needs`
change, no unit skipped that was installed before.

**Not shipped.** Another model-client identity probe. The 40-second
stability window. Scheduled-unit sync still fails `invalid manifest
digest for radon-cta-sync.service` after the window (about 4s). The
second `git fetch origin main` inside deploy is under 15s. Shard
rebalance of work-bound `scripts-npsz`.

**Change.** `control_plane_unit_name` reads a list filled once by
`_load_control_plane_unit_names`. Exact SHA tags, the 40-second stability
window, rollback, health checks, shard membership, and `deploy.needs`
stay. No `latest` fallback is added.

**Safety and revert trigger.** Revert if a control-plane unit or its
timer is installed by `install-units`, if a non-control-plane unit in
the manifest is skipped as control-plane, or if five comparable warm
mixed after-runs show the deploy clock p50 worse by more than 15s.

| Job | Before | After | % change |
|---|---|---|---|
| Deploy to VPS | 115s | pending | TBD until 5 samples |

Before is the deploy-job wall median of runs 50012063527 (109s),
50040188067 (115s), and 50027147481 (138s). Acceptance remains five
comparable warm mixed before-runs and five after-runs: same-class p50 at
least 10% and 15s faster; p95 no worse than 5% or 15s; cold p50 no worse
than 10%; runner-seconds no more than 20% higher. Only three comparable
before-runs exist after CIP-045. The expected save clears 15s on the
deploy critical path and does not clear 10% of the 339s mixed p50.
Status `VALIDATING`.

**Verification.** `cloud/tests/test_cip046_install_units_basename.py` was
red (`assert 'basename' not in` the classifier body) then green.
`cloud/tests/test_install_units.py` and that contract: 29 passed.
`bash -n cloud/scripts/deploy-root-helper.sh` passed. No workflow YAML
changed. `git diff --check` clean. Full suites, Vitest, Docker builds,
and workflow lint are left to PR CI. There is no node, Docker, or
actionlint on this machine.

## CIP-047 - batch stop-clean systemctl show probes (2026-12-20) - VALIDATING

**CIP-046 status.** Still `VALIDATING`. Do not rewrite the 2026-12-19 entry.
The install-units malformed-to-installed gap is now 0.4s on
[50502018511](https://github.com/joemccann/radon/actions/runs/50502018511)
(72.2s to 72.6s) and 0.3s on
[50501055321](https://github.com/joemccann/radon/actions/runs/50501055321)
(70.5s to 70.8s). Before-samples remain the three deploy walls 109s, 115s,
and 138s. That is not yet five after-runs. No revert. Do not allocate
another basename experiment.

**CIP-045 status.** Still `VALIDATING`. Do not rewrite the 2026-12-17 entry.
No revert. Do not allocate another Gemini-backoff experiment.

**CIP-044 status.** Still `VALIDATING`. Gateway reuse still skips the build
on these warm runs. The job is not the gate tail. No revert.

**CIP-043 status.** Still `VALIDATING`. No revert. Do not allocate another
coverage-pause experiment.

**CIP-042 status.** Remains `REJECTED` for the time claim. No revert. Do
not ship another label or digest reader. On
[50502018511](https://github.com/joemccann/radon/actions/runs/50502018511)
the deploy log still prints `model clients staged from exact CI image` at
37.1s, 28.9s after `exact release image set already local` (8.2s). The
same gap is 27.6s on
[50501055321](https://github.com/joemccann/radon/actions/runs/50501055321)
and 21.2s on
[50501531615](https://github.com/joemccann/radon/actions/runs/50501531615).
That export stays `BLOCKED`.

**Audit.** Marker `25fba2b138a006655e8616645c9cf49d8a48e4a2`. Measured
`origin/main` through `a54ab76ffb10b5bd16ba0d91d3787798844b599e` (run
50502018511). CIP-046 merged in that range via PR #1816. No open
`ci-performance/` pull request. Next free id is CIP-047.
`deploy.needs` still lists secret-scan, changes, app-images,
contract-cloud-tests, contract-script-tests, contract-root-tests,
web-tests, web-coverage, py-tests, py-coverage, cloud-tests,
perimeter-smoke, stage-release, and prepull-images. Lint and Playwright
stay outside that closure. Ruleset `main-review` has no required status
checks. Classic branch protection returned 404 (admin) and was not
compared. Actions cache list includes uv and bun keys on `refs/heads/main`,
last accessed 2026-12-20.

**Sample.** Warm mixed, successful `Deploy to VPS`, queue to the first
job 2-3s, no shard start later than 60s after workflow `createdAt`, and
no prestage start more than 30s after the pytest coverage ratchet.
Queue is not part of the gain. Excluded from this window: queued
[50498658712](https://github.com/joemccann/radon/actions/runs/50498658712)
(clock 636s; first job 48s after `createdAt`) and
[50028685182](https://github.com/joemccann/radon/actions/runs/50028685182)
(clock 628s); degraded
[50497439853](https://github.com/joemccann/radon/actions/runs/50497439853)
(clock 489s; prestage started 273s after `createdAt`) and
[50499881678](https://github.com/joemccann/radon/actions/runs/50499881678)
(clock 375s; prestage started 45s after the coverage ratchet).
Deploy-skipped
[50439854800](https://github.com/joemccann/radon/actions/runs/50439854800)
is a reliability sample (Vitest assertion failure; deploy correctly did
not start). Workflow conclusion is `failure` on the retained runs because
non-gating Playwright fails; the deploy job succeeded.

Clean warm mixed clocks 306, 307, 337, 347. n=4, linear p50 322s, p95
347s. Run IDs: 50501531615, 50500414466, 50501055321, 50502018511.
Runner-seconds 2671, 2593, 2756, 2702. 10% of 322s is 32s. n=4 is short
of five. Cache was warm (setup-uv install 1-2s on 50502018511).

**Bottleneck.** On payload-restart deploys the clock after the gates is
the deploy SSH step. Image builds finish before pytest coverage on these
runs, so they are not the tail. Pytest steps are work-bound (121s inside
a 140s `pytest (scripts-npsz)` job on 50502018511); the longest shard
exceeds the next required job by under 15s. Between the last
`captured_pacing_sources` line and `HEAD is now` there is no log line.
That gap is 17.1s on 50502018511 (39.7s to 56.8s), 17.1s on 50501055321
(37.7s to 54.8s), and 17.2s on 50499881678 (37.7s to 54.9s). Promote-in-place
runs have no pacing lines and reach `HEAD is now` 0.1s after the promote
log, so the git reset is not the gap. The code in the gap is
`snapshot_active_units` and `stop_release_consumers`, each walking the
inventory with one `systemctl show` per unit. A contract inventory of 44
units spawned 84 shows before this change. The 40-second stability window
remains after that gap (76.6s class of wait; 73.5s to 115.0s on
50502018511). The model-client export (21-29s) stays blocked as above.

**Hypothesis.** One batched `systemctl show` per 40 units, for the
snapshot and for the already-inactive confirmation, removes those spawns.
Units that are not yet inactive still use `wait_for_unit_state`. Expected
critical-path save is about 15s on payload-restart deploys only. It does
not apply to promote-in-place. It clears 15s of the 134s payload-restart
deploy-job median and does not clear 10% of the 322s mixed clock p50.
Disclose that. Runner-seconds are unchanged: the spawns are on the VPS,
inside the existing deploy job. No new shard, no `needs` change, no unit
skipped that was stopped before.

**Not shipped.** Another model-client identity probe. The 40-second
stability window. Moving the export into prepull (deploy already waits
for that job, and prepull may not start before the full gate set).
Shard rebalance of work-bound pytest. Node image build time, which ends
before pytest coverage on the clean warm runs.

**Change.** `show_unit_states` reads `Id`, `ActiveState`, and `Type` in
chunks of 40. `snapshot_active_units` and `wait_until_inactive` use it.
A missing unit, an empty state, or a failed show returns 69 and does not
delete the replica. A unit that is still stopping, including a leftover
`radon-research.service`, still uses `wait_for_unit_state`. Exact SHA
tags, the 40-second stability window, rollback, health checks, shard
membership, and `deploy.needs` stay. No `latest` fallback is added.

**Safety and revert trigger.** Revert if a payload-restart deploy stops
services that were not inactive, if a missing unit is treated as
inactive, if the research stop budget is no longer 150s, or if five
comparable warm mixed after-runs show the deploy clock p50 worse by more
than 15s.

| Job | Before | After | % change |
|---|---|---|---|
| Deploy to VPS | 134s | pending | TBD until 5 samples |

Before is the deploy-job wall median of payload-restart runs
50499881678 (128s), 50502018511 (134s), and 50501055321 (135s).
Promote-in-place walls on 50501531615 (93s) and 50500414466 (86s) are
not in that median; this change does not run on that path. Acceptance
remains five comparable warm mixed before-runs and five after-runs:
same-class p50 at least 10% and 15s faster; p95 no worse than 5% or
15s; cold p50 no worse than 10%; runner-seconds no more than 20% higher.
Only four clean warm clocks exist after CIP-046. The expected save
clears 15s on payload-restart deploys and does not clear 10% of the
322s mixed p50. Status `VALIDATING`.

**Verification.** `cloud/tests/test_cip047_batch_systemctl_show.py` was
red (84 `systemctl show` calls, bound 8) then green, including a 44-unit
inventory that crosses the 40-unit chunk. The missing-record case
returns 69 before any stop. A unit that is still deactivating still
gets a per-unit wait. `cloud/tests/test_deploy_corrections.py -k
TestRootHelper`: 38 passed, 1 skipped. `cloud/tests/test_research_deploy.py`:
passed, including the 150s / 60s / 0s bounds. `bash -n
cloud/scripts/deploy-root-helper.sh` passed. No workflow YAML changed.
`git diff --check` clean. Full suites, Vitest, Docker builds, and
workflow lint are left to PR CI. There is no node, Docker, or actionlint
on this machine.
