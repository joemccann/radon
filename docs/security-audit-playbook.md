# Radon Security Audit Playbook

A reusable, extensible process for auditing Radon's security. Re-run it on a
cadence (quarterly + before major releases) and **add to it** as the app grows.

## Assets

| Asset | Purpose |
|---|---|
| `.claude/workflows/security-audit.mjs` | The audit engine. Fans out one finder per dimension, adversarially verifies every finding, runs a completeness + regression critic. Returns structured JSON. |
| `scripts/security/gen_security_report.py` | Deterministic JSON → HTML report renderer. |
| `docs/security-audit-playbook.md` | This file — methodology, dimension catalog, regression invariants, audit log. |
| `docs/security-approved-tools.md` | Tool versions the nightly security loops were last checked against (informational since 2026-09-19; only gitleaks is still pinned, in CI) and how each is re-derived. |
| `docs/security-audit-<date>.html` | One rendered report per run. **This repo is PUBLIC — the report enumerates the attack surface and quotes secret/topology strings, so it is gitignored (`docs/security-audit-*.html`) and MUST be filed in the private `radon-cloud:security-archive`, never committed here.** |

## How to run

1. **Audit** (in Claude Code): `Workflow({ name: "security-audit", args: { repoRoot: "<clone root>" } })`.
   The Workflow runtime has no filesystem or environment, so pass the clone
   root (`node .claude/workflows/resolveRepoRoot.mjs --print`; the nightly
   runner exports it as `$RADON_REPO_ROOT`). Without it, each agent uses its
   own `git rev-parse --show-toplevel`. Subset:
   `args: { focus: ["authn-authz","sqli"] }`. Extend on the fly:
   `args: { extraDimensions: [{ key, label, scope }] }`.
2. **Capture** the workflow's returned JSON (the Workflow tool writes it to the
   task-output file).
3. **Render**:
   `python3 scripts/security/gen_security_report.py <task-output.json> docs/security-audit-<date>.html --date <date> [--fixes fixes.json]`
   (`--fixes` is an optional list of `{id,sev,title,finding,fix,files[],tests}`
   documenting patches you shipped for that run.)
4. **Triage & patch** — see policy below. **Re-verify** every patch with red/green tests.
5. **Record** the run in the Audit Log table + update memories/lessons.

## Dimension catalog

Edit the `DIMENSIONS` array in the workflow to extend. Keep each scope concrete:
name the files to read and the exact weaknesses to hunt.

1. `authn-authz` — Clerk/JWT, middleware default-deny, trusted-local bypass, ALLOWED_USER_IDS, IDOR, admin routes
2. `sqli` — every db.execute / hrana_execute / cursor.execute call site; parameterization
3. `cmd-path-ssrf` — subprocess/PI allowlists, spawn, path traversal in file routes, SSRF in server fetch
4. `secrets` — leakage to client/logs/errors, committed secrets, git history
5. `client-xss` — dangerouslySetInnerHTML, CSP, security headers, CORS, open redirect
6. `api-idor-validation` — input validation, mass assignment, IDOR, rate limiting on mutating routes
7. `vps-infra-deploy` — GitHub Actions, Docker, Caddy, SSH/deploy, exposed ports, SHA-pinning
8. `dependencies` — npm/pip audit, runtime-reachability triage, lockfile integrity
9. `websocket-relay` — ticket auth, forwarding-header trust, origin check, subscription limits, maxPayload
10. `data-pii` — share routes (all 5 pairs), demo isolation + demo-mirror scripts, account figures reachable without authz
11. `cloud-archive` — Backblaze B2 portfolio cold-archive: bucket/object ACL, delete-before-verify data loss, S3 credential leakage
12. `regression` — re-checks that every durable invariant below still holds (report ONLY on regression)

## Durable regression invariants (re-checked every run)

Each fixed issue becomes an invariant the `regression` dimension verifies. **Add a
line here whenever you ship a security fix.**

- **WS relay trust** — `scripts/lib/wsTrust.js:shouldSkipTicketValidation` must
  return false when a forwarding header is present (Caddy proxies `/ws*` to
  loopback, so peer address alone is untrustworthy). The relay must call it.
  (`feedback_ws_relay_trust_forwarding_headers`)
- **Share-content allowlist** — the 5 `*/share/content` routes serve ONLY
  `tweet-<type>-<date>[-card-N].html` from directly inside `data/share_cards/`, scoped per
  type. Never widen to arbitrary paths.
  (`feedback_share_content_allowlist_not_arbitrary_reports`, `web/lib/shareReportPath.ts`)
- **Anonymous readers rooted in a shared writable mount serve regular files only** —
  `data/` is a multi-writer read-write bind mount, so a lexical allowlist on the name
  does not bound what a name resolves to. Both `*/share/content` readers open the final
  component with `O_NOFOLLOW` and serve only when the descriptor is a regular file
  (`web/lib/shareReportPath.ts:readRegularShareCardFile`, `scripts/api/server.py:share_content`).
  When a served directory moves, ask who else can write the new location.
  (`web/tests/share-card-regular-file.test.ts`, `scripts/tests/test_share_cards_dir.py`)
- **Every text the publisher sends to a public surface is scrubbed at the publisher** —
  the `_radonpub` daemon is the one process holding the GitHub token, so the draft PR
  title and body pass through `_scrub` (`scripts/runner/publisher.py:_gh_draft`) exactly
  as the private report does; a request validator that checks shape alone is not a
  scrub. The log store takes one datagram as one line (`runner_logd.py:ingest_payload`),
  and the serve loop bounds every connection so one idle client cannot hold the socket.
  (`scripts/tests/test_runner_publisher.py`, `scripts/tests/test_runner_logd.py`)
- **A market-only snapshot may still carry an account-derived field** — the demo mirror
  copies whole payloads, so a per-service meta count of the open-position book
  (`universe.counts.portfolio`) rode into the demo database inside a flow snapshot.
  `stripAccountDerivedFields` (`scripts/db/mirror_market_snapshots_to_demo.js`) is the
  mirror-side chokepoint; a new producer that folds account state into a shared
  snapshot table must be added there, not trusted to the table allowlist. The strip
  fails closed: a payload whose private-name tag (`universe.private_tickers`) is not an
  array of names, or whose per-ticker entries are not objects naming their ticker, is
  dropped whole, so a legacy or reshaped row cannot carry a name the strip could not
  classify. (`scripts/lib/demoMirrorReliability.test.js`)
- **The deliver check-name floor is the union of the verified head and the forge's `main`** —
  the head's workflow files are the agent's own branch, and everything in the clone
  (config, refs, object store; `git show` does not hash-verify what it reads) plus the
  bot's global git config is agent-writable during the phase. The post-run hook fetches
  `main` fresh from the configured URL into a scratch repository it creates, with global
  and system config off, and requires every name those blobs promise too, so deleting a
  job cannot shrink "every check" (`scripts/runner/hooks/security_post.sh:forge_main_check_names`).
  (`scripts/tests/test_runner_security_hooks.py`)
- **AUTH_EXEMPT_PATHS** — must NOT contain `/docs` or `/openapi.json` (trusted-local
  only); pinned by `test_health_payload.py` + `test_route_authz_matrix.py`.
  (`feedback_auth_exempt_paths_double_pin`)
- **Auth-exempt internal endpoints self-gate** — an exempt path whose only
  legitimate caller is a same-host daemon (the relay's `/ws-ticket/validate`)
  must apply `is_trusted_local_request()` inside the handler, before any
  side effect, because Caddy's `/api/ib/*` mount makes every exempt path
  world-reachable. Pinned by `test_ws_ticket_validate_local_only.py`.
- **A green verdict pins the full check-name set** — every path that turns a
  PR head's checks into "ready to merge" (`nightly_deliver.classify_checks` in
  the watch step, `deliver_urls_verified` in `security_post.sh`) compares the
  rollup against `expected_pull_request_check_names()` from the workflow files
  and treats a missing name as pending. An all-green rollup is not a green
  suite: the PR-body check lands in seconds, long before the pytest and Vitest
  shards register. Unreadable expectations fail closed. Pinned by
  `test_nightly_deliver.py` and `test_runner_security_hooks.py`.
- **Middleware perimeter** — default-deny (`if(!isPublicRoute)`), ALLOWED_USER_IDS
  operator gate, the `/api` matcher always running, `PUBLIC_SHARE_API_ROUTES` a
  FIXED explicit list (no `/api/**/share` regex).
  (`feedback_middleware_is_the_perimeter`, `project_prod_perimeter_operator_allowlist`)
- **Mutating Next API calls are same-origin.** `web/middleware.ts` calls
  `sameOriginMutationResponse` before the session gate, and `requireRouteAccess`
  calls `decideSameOriginMutation`. The only browser `Sec-Fetch-Site` value that
  passes is `same-origin`. `none` is rejected. When that header is absent,
  `Origin` has to match the allowlist in `web/lib/sameOrigin.ts`.
  (`web/tests/same-origin-mutation.test.ts`)
- **Trust-scoped surfaces** — `/health` and `/api/service-health` must never emit
  account IDs, IB topology, or secret-shaped error strings to anonymous callers
  (service-health runs `scrubSecrets`).
  (`feedback_health_endpoint_public_leak_and_trust_chokepoint`)
- **No Next.js spawn with user args**; subprocess + PI exec allowlists intact.
- **Hosted MCP env isolation** — `radon-mcp.service` (the one unit terminating
  anonymous internet traffic) loads only `/etc/radon/mcp.env` (Clerk verification
  inputs, `ALLOWED_USER_IDS`, `RADON_MCP_*`), never `/etc/radon/env`, and runs
  sandboxed with `/etc/radon/env` inaccessible.
  (`cloud/tests/test_systemd_services.py::TestHostedMcp`, `cloud/tests/test_deploy_resilience.py`)
- **Hosted MCP resource bounds** — POST `/mcp` bodies over `MAX_REQUEST_BYTES` are
  413'd before parsing, an unknown-kid JWKS refetch is limited to one per
  `JWKS_REFRESH_COOLDOWN_SECONDS`, and every upstream read runs off the event loop.
  (`scripts/tests/test_mcp_hosted.py`)
- **CSP enforced (not Report-Only)** — `web/middleware.ts:buildCspWithNonce` ships a
  per-request nonce with NO `'unsafe-inline'`/`'unsafe-eval'` in `script-src`, and
  `next.config.mjs` emits NO CSP header. Must keep `worker-src 'self' blob:` and the
  Clerk host allowlist (NOT `'strict-dynamic'`, which blocks Clerk's loader).
  (`feedback_csp_strict_dynamic_breaks_clerk_loader`, `web/tests/csp-nonce.test.ts`)
- **Public unauth routes rate-limited** — the 5 `*/share` POST generators + GET
  `/api/share/pnl` call `rateLimit()` (`web/lib/rateLimit.ts`) before any heavy work.
  (`web/tests/rate-limit.test.ts`)
- **Unauthenticated render inputs are bounded, not just rate-limited** — a request
  limiter counts requests, not the cost of one request, so every caller-supplied
  value an image route hands to satori is bounded BEFORE layout: the strings by
  `clampCardText` (`web/lib/sharePnlHero.ts`) in BOTH dimensions — length, and character class.
  The character class matters because `next/og` always installs satori's
  `loadAdditionalAsset`, so a grapheme the bundled faces cannot resolve turns a
  render into an outbound fetch plus a process-wide cache entry keyed on the
  caller's text. A new unauthenticated renderer input without both bounds is a
  finding even when the route is rate-limited.
  (`web/tests/share-image-bounds.test.ts`, `web/tests/share-pnl-text-bounds.test.ts`)
- **Ops admin routes fail CLOSED** — `/api/admin/{stack/restart,ib/restart,
  ib/reset-backoff,services/[unit]/[action]}` call
  `requireRouteAccess(..., { operatorOnly: true })` and 403 when the allowlist is
  empty (middleware `isAuthorizedUser` fails OPEN by design; these must not
  inherit that). `admin/demo-users` is the one exception, gated by
  `requireDemoAdmin()` on `DEMO_ADMIN_USER_IDS`.
  (`web/tests/api-routes-smoke-admin.test.ts`)
- **CI supply chain** — third-party GitHub Actions SHA-pinned; the gitleaks binary
  download is SHA256-verified; `requirements.txt` pinned to the VPS's running
  versions. (`feedback_pin_requirements_to_vps_not_laptop`)
- **Weekly full-history secret scan** — `.github/workflows/gitleaks-history.yml`
  rescans the entire fetched history every Monday, pages via a `security`-labeled
  GitHub issue on failure, and never blocks a merge.
- **CORS explicit allowlist** — FastAPI CORS uses `allow_origins=[...]` (explicit
  hosts), NOT a `https://.*\.radon\.run` wildcard regex (which a subdomain
  takeover could ride). `allow_credentials` stays False.
  (`scripts/api/tests/test_cors_allowlist.py`)
- **Order idempotency** — `/api/orders/place` dedups concurrent/just-repeated
  identical placements (in-flight + short-TTL content hash, or an explicit
  client `idempotencyKey`) so a double-click never doubles a real-money position.
  (`web/lib/orders/orderIdempotency.ts`, `web/tests/order-place-idempotency-route.test.ts`)
- **Share allowlist filesystem pin** — `PUBLIC_SHARE_API_ROUTES` exactly matches the
  `*/share` + `*/share/content` route files on disk; a new share route can't ship
  unlisted (nor a listed route go missing).
  (`web/tests/middleware-share-allowlist.test.ts`)
- **New read admin routes gated** — `/api/admin/{host-metrics,slo,reliability,
  edge-health}` enforce operator authz and never leak host telemetry to a signed-in
  demo user, same as the mutating admin routes.
- **B2 archive delete-safety** — `scripts/archive_portfolio_snapshots.py` never
  deletes Turso snapshot rows before the B2 partition write is verified, never sets
  a public bucket/object ACL, never logs `RADON_ARCHIVE_S3_*` credentials, and
  never uploads a month partition rebuilt from an empty local directory over the
  remote object without merging the remote rows first (the host-local archive
  directory is ephemeral; the remote object is the only copy of pruned rows).
  (`scripts/tests/test_archive_portfolio_snapshots.py`)
- **Public repo hygiene** — the GitHub `radon` repo is PUBLIC. No secret may be
  committed; git *history* must stay clean (2026-07-05 sweep found creds pending
  rotation — verify purge status each run).
  (`project_public_repo_leak_sweep_2026_07_05`)
- **Stored-credential egress is vendor-pinned** — any validator/probe that sends a
  credential which the server merged from the SecretStore/env (not submitted by the
  caller) must hardcode or allowlist the vendor destination; a caller-supplied URL
  field is an egress decision, never preference (Turso: https + `*.turso.io` only).
  (`scripts/tests/test_credential_validators.py::TestTursoEgressPin`,
  `scripts/api/tests/test_credentials_routes.py::TestValidateEgressPin`)
- **Long-held validator threads are bounded** — any route that runs a vendor
  validator/probe off-loop (tens of seconds per call) caps what is in flight and
  refuses a repeat for the same target inside a cooldown with 429 + `Retry-After`;
  the refused request makes no vendor call.
  (`scripts/api/tests/test_credentials_routes.py::TestValidatorThrottle`)
- **Scan cooldowns are keyed on the route** — a cache miss inside a scan's
  cooldown window (different `preset`, explicit-ticker overwrite) is refused with
  429 + `Retry-After`, never re-spawned; a request parameter must not be able to
  open a fresh subprocess per distinct value.
  (`scripts/api/tests/test_leap_route.py::test_leap_cooldown_is_keyed_on_route_not_preset`,
  `scripts/api/tests/test_garch_convergence_route.py::test_garch_cooldown_is_keyed_on_route_not_preset`)
- **Spawn-and-persist forms are pinned as mutations** — a route whose parameter
  turns a cached read into a subprocess that writes Turso must expose that form as
  its own (method, path) pinned `mutate.*` in `assistant_catalog.py`, never as a
  query flag on a `read` pin (the assistant strips the query before matching).
  (`scripts/api/tests/test_assistant_catalog.py::TestAssistantCatalog::test_backtest_refresh_is_a_mutation_not_a_read`)
- **Path-interpolated symbols are validated at the boundary** — any query/path
  value that is interpolated into an outbound vendor URL path is matched against
  the module's existing ticker pattern and refused with 400 before any client is
  constructed.
  (`scripts/api/tests/test_internals_skew_history_route.py`)
- **Transient secret-bearing scratch files are gitignored** — any wrapper or
  script that stages a filtered copy of an env file (e.g. `web/.env.scrub`
  between create and rm in the nightly wrappers) must write it under a
  gitignored pattern, so a crash inside the window cannot leave a
  commit-visible secret file in a PR-opening clone. Pinned by
  `cloud/tests/test_env_example.py::TestGitignore`.
- **A unit that renders third-party content gets least-privilege env and network**
  — a container whose workload parses or renders untrusted external content
  (e.g. the newsfeed's sandbox-disabled Chromium) receives only the env keys
  its own code reads, never the full `/etc/radon/env` set, and runs on an
  isolated bridge network, never `--network host`. Pinned by
  `cloud/tests/test_app_runtime.py::test_run_newsfeed_env_file_carries_only_its_allowlisted_keys`
  and the per-unit network assertions in
  `test_run_allowlisted_unit_uses_host_net_and_radon_user`.
- **Root provisioning never dereferences a path an unprivileged account can replace**
  — `cloud/scripts/setup-vps.sh` runs as root; every chmod/chown of the env file passes `require_regular_file` (a symlink is refused, never followed)
  and every unit, drop-in, journald conf, Caddyfile, helper, sudoers and polkit
  install from the radon-owned checkout goes through `stage_from_checkout`
  (regular-file check, root-only 0600 staging copy, byte re-check, then install
  at the final mode). `/etc/radon` is root-owned (`root:radon 1770`), links under
  `/home/radon/.ssh` and at `/var/lib/radon/media` are refused,
  a one-shot `-L` check never guards a later path-based `chmod`/`setfacl`
  (root changes the media mode only through `chmod_dir_nofollow`, and every
  ACL change inside media, including the physical `-R -P` walks, runs as
  `radon`), and the Docker,
  NodeSource, and Caddy apt keys are fingerprint-pinned. The canonical env file is 0640 root:radon
  (group radon reads; the service account cannot rewrite it).
  Invariant: root never acts BY NAME inside a radon-owned directory
  (`/var/lib/radon` and everything under it). A check-then-use pair there is a
  race radon wins by renaming an entry. Root writes, chmods and renames there
  through an `O_NOFOLLOW` fd with `dir_fd` renames (`install_state_file`,
  bootstrap `atomic_install`, `chmod_dir_nofollow`); ACL changes inside
  `media/` run as radon, the owner. Pinned by
  `cloud/tests/test_refresh_control_plane.py::test_marker_publish_never_acts_on_a_radon_swappable_name`
  and `cloud/tests/test_caddy_media_group.py::test_grant_never_follows_a_media_dir_swapped_mid_grant`
  / `::test_grant_does_not_follow_media_swapped_for_a_link_after_the_check`.
  Corollary for container bind sources, where no fd can be handed to the
  engine: the engine resolves the source BY NAME when it mounts, so the
  verified device, inode, and inode generation (`FS_IOC_GETVERSION`, when the
  filesystem provides it) are recorded at validation and re-resolved as the
  last statement before the engine runs. A directory recreated at the same
  inode is still a different directory.
  (`radon-app-runtime` `resolve_bind_source` / `recheck_bind_sources`). That
  narrows the window to the engine's own mount; closing it needs an
  inode-pinned staging mount under a root-owned anchor and is an operator
  action. Pinned by
  `cloud/tests/test_app_runtime.py::test_run_refuses_a_bind_source_replaced_after_validation`
  and `::test_bind_source_recheck_is_the_last_step_before_the_engine`.
  Invariant: `radon` is NOT in the docker group (Docker socket access is
  root-equivalent). Gateway container operations go through the root-owned
  `radon-docker-gw` shim; `setup-vps.sh` strips any legacy membership and
  refuses to re-add it. Finding `radon` in group `docker` on a host is a
  defect, not an accepted risk.
  Invariant: `caddy` is NOT in the radon group. Group radon reads
  `/etc/radon/env` (0640 root:radon). Caddy serves `/var/lib/radon/media`
  via dedicated group `radon-media` and a parent traverse ACL; setup and
  `publish-caddy` migrate existing hosts.
  (`cloud/tests/test_caddy_media_group.py`)
  (`cloud/tests/test_setup_vps_privileged_paths.py`,
  `cloud/tests/test_grok_responder_env.py::test_root_never_operates_by_name_inside_radon_owned_trees`)
- **Startup never dies on stored data, and nothing unexportable persists** — a
  credential value `os.environ` cannot hold is refused at the validation
  chokepoint before any store write, and every boot-time env-export site skips
  and logs a row it cannot export instead of aborting the FastAPI lifespan.
  (`scripts/api/tests/test_credential_value_env_safety.py`)
- **Order-limit inputs fail closed** — a supplied quantity/price/strike that is
  not a finite parseable number refuses the order (never coerces to 0/None and
  skips a bound); a future with no valid contract multiplier refuses; a stock
  leg in a BAG never nulls the combo loss computation.
  A SELL BAG is short the legs it marks BUY. `combo_max_loss` performs that
  reversal from the envelope and must receive the original legs.
  `order_max_loss` reverses those legs once, for `_combo_expiry_loss` only.
  Handing the reversed legs to `combo_max_loss` prices the short as all-long
  and the loss as zero, and both Gate-3 guards then read zero.
  A leg with no action stays long. A leg labelled STK that also carries an
  expiry, a right, or a strike above zero is refused
  (`ORDER_COMBO_LEG_SEC_TYPE`) rather than skipped.
  A future placement binds `multiplier` from the qualified contract
  (`ib_place_order._bind_future_multiplier`). A request value that disagrees
  is refused, and a contract with no usable multiplier is refused. The limits
  check still refuses a future that arrives with no positive multiplier
  (`ORDER_FUTURE_MULTIPLIER`). A future modify keeps that order's contract
  multiplier.
  (`scripts/tests/test_order_limits_fail_open_inputs.py`,
  `scripts/tests/test_close_exemption_reservation.py`,
  `scripts/tests/test_future_multiplier_trust.py`)
- **Unattended agent push authority is enforced by git, not prompt text** — a
  push-capable Grok responder cycle installs the `fix/*`-only `pre-push` guard
  (no deletes, no tags) before launching the agent and stands down when it
  cannot; the PR helper refuses merge-shaped `gh` invocations by token scan;
  page-derived summaries are flattened before entering PR metadata.
  (`scripts/tests/test_grok_push_guard.py`)
- **Unattended agent input trust is enforced by the runner, not prompt text** —
  every nightly loop that reads its rolling-issue checkpoint gets it from a
  pre-run hook that keeps only owner, member and collaborator comments
  (`scripts/nightly_audit_context.py`); no prompt reads the public issue's
  comments itself, because a sentence telling the model to ignore untrusted
  authors is a probabilistic control over attacker-formatted text in the task
  position. (`scripts/tests/test_runner_prompt_checkpoint_trust.py`,
  `scripts/tests/test_runner_checkpoint_hook.py`)
- **An automated publish gate scans everything the push publishes** — the IR
  gate (`scripts/ir_push_gate.py`) scans every commit's own patch (not the
  aggregate diff), with `--text --no-textconv` so branch attributes cannot
  hide a blob, every added path and the branch name; content it cannot read
  as text refuses the push. Findings never echo the matched value.
  (`scripts/tests/test_ir_push_gate.py`)
- **Subscription credentials stop at the trust boundary of what consumes them**
  — an unpinned third-party agent CLI subprocess gets an explicit env
  allowlist, never `os.environ` (`subscription_tokens.CLI_ENV_ALLOWLIST`,
  `model_ladder._ANTIGRAVITY_CLI_ENV_ALLOWLIST`); operator credential dirs
  bind only into containers whose unit actually runs a ladder rung; secrets
  never ride a subprocess argv.
  (`scripts/tests/test_model_ladder.py`, `cloud/tests/test_app_runtime.py`,
  `scripts/tests/test_fetch_x_xai_token.py`)
- **A pooled socket is retired, never parked, when a response is left
  unconsumed** — both bounded Turso transports read a response under a hard
  byte ceiling, so an over-ceiling body leaves `http.client` mid-response; that
  connection is closed instead of returned to the thread-local pool, the
  truncated body is refused rather than parsed, and the request guard covers
  `http.client.HTTPException` (`CannotSendRequest` / `ResponseNotReady` are not
  `OSError`) so a socket poisoned by any route still takes the single
  reconnect instead of wedging that thread for the process lifetime.
  (`scripts/tests/test_hrana_keepalive_oversized_body.py`)

- **Every edge handle fronting an app process declares a body cap** — Caddy is
  the only size bound in front of Next.js: `web/middleware.ts` never reads the
  body, and almost every route handler calls `request.json()` with no size
  check, so whatever the edge forwards buffers whole in the single Node process
  that also serves the live trading UI. Each `handle` in `cloud/caddy/Caddyfile`
  that dials `127.0.0.1:3000` carries `request_body { max_size 12MB }` (12MB is
  the largest payload any route legitimately accepts, `/api/assistant*`), and
  `/api/ib/*`, `/mcp*` and the TradingView webhook keep their tighter caps. A
  new edge handle without a cap is a finding, not a default.
  (`cloud/tests/test_caddyfile.py::TestEveryNextjsHandleBoundsTheBody`)

- **A changed-path list is read NUL-separated, never line-split** — `git diff
  --name-only` C-quotes any path carrying a non-ASCII byte, a quote or a
  newline, so the emitted line is `".github/workflows/\303\251.yml"` and a
  prefix test against it matches nothing. The same root cause produced a
  publication-refusal bypass in `scripts/grok_fix_pickup.py` and a silently
  skipped CI gate in `scripts/ci/path_filter.py`. Every consumer passes `-z`
  and splits on NUL, and `--no-renames` with it: rename detection is on by
  default and a detected rename emits only the DESTINATION, so moving a
  protected file OUT of `.github/` showed the permitted destination alone, and
  moving a runtime file out of `scripts/` selected no python gate. A new
  `--name-only` call without both flags is a finding.
  (`scripts/tests/test_grok_fix_pickup.py`, `scripts/tests/test_path_filter.py`)
- **An unattended gate never judges a change to itself** — pull-request CI runs
  the candidate's own workflow files, so the release coordinator and the
  private bridge refuse review for any candidate whose base or head tree
  differs under `.github/` and leave it to a human merge. Any new automated
  merge or deploy authority must answer "can the candidate change the gate that
  judges it?" before it ships. (`scripts/tests/test_unattended_release.py`)

- **A risk guard prices on the field the executing path reads** — the notional
  cap, Gate 3 and the Kelly guard all preferred `limitPrice`, but a stop order
  is built as `StopOrder(stopPrice=...)` and its limit never reaches IB, so a
  decoy limit alongside a real stop bounded the order on a value with no
  effect. All three now share `order_limits.effective_order_price`, which takes
  the worse of the two prices for both stop forms: a stop order has no
  execution price, so neither supplied field may lower the bound. A schema that
  accepts a price field the placement funnel ignores is a finding whenever a
  cap reads it. (`scripts/tests/test_order_limits.py`,
  `scripts/tests/test_bankroll_pref_and_debit_loss.py`)
- **A demo quota is priced on what the request costs upstream, not on its
  method** — `POST /api/previous-close` reads prices, but one request reaches
  up to 30 symbols and each uncached symbol costs a quote plus a fallback, so
  it pays a dedicated fan-out tier instead of the ordinary-read ceiling. Not
  the producer tier either: it fires automatically off the price stream, and
  the producer daily bucket is shared with every scan, so a backfill burst
  would lock operator controls out for the day. An unresolvable symbol is
  remembered briefly, because the day cache stores only resolved closes and a
  replayed batch otherwise re-issued the whole fan-out; a source that failed
  rather than answered is never remembered. Every daily ceiling carries
  `Retry-After` so a refused client waits the window out instead of re-polling
  at its maximum backoff. (`web/tests/demo-rate-tier.test.ts`,
  `web/tests/previous-close-miss-cache.test.ts`, `web/tests/demo-gate.test.ts`)
- **The isolated Grok responder executes root-owned code (DS-2026-10-17-16).**
  `radon-grok-responder.service` runs
  `/usr/bin/python3.13 -E -S /usr/local/lib/radon/grok-responder/scripts/grok_page_responder.py`.
  That tree is installed root-owned by `install-grok-responder-code.sh` from
  the provision store (`setup-vps.sh`, every `install-units`, and responder
  account prepare/refresh). It is on `ReadOnlyPaths` and absent from
  `ReadWritePaths`. `/var/lib/radon-responder/repo` stays writable as the
  worktree (`RADON_GROK_REPO`); the service does not execute it. A host whose
  installed unit still points at the repo needs one
  `setup-grok-responder-account.sh` refresh from a trusted stage after this
  release is in the provision store. A green deploy alone does not swap that
  unit.
  (`cloud/tests/test_grok_responder_code.py`)

- **One value tokenizer for credential assignments.** `scripts/credential_redaction.py`
  tokenizes the value of a credential-named assignment ONCE and both the
  scrubber and the detector read that span. A family of single-purpose regexes,
  each modelling part of a quoted literal, is how six shapes published a
  credential or its tail at the same time: a value spanning more than one
  newline, an escaped quote before a triple-quote closer, a Python `r`/`b`/`u`/`f`
  prefix, punctuation inside an unquoted value, password-only URL userinfo, and
  a quoted cookie-pair value. A new shape is taught to the tokenizer, never to
  a seventh pattern, and the scanner must stay linear and backtrack-free
  because the publication gate runs it over text an outside contributor shapes.
  The scrubber redacts an unquoted value to the end of its line: a passphrase
  holds spaces, and stopping at the first one published every later word.
  Detection keeps the narrower whitespace-bounded span. A token that is already
  a complete redaction label stops the scrubber only when the line ends after
  it and the value has no continuation. More words on that line are a
  partial label (an earlier rule took the first word of a passphrase) and are still
  redacted. The scrubber does not re-tokenize that remainder. An `Authorization`
  value is redacted to the end of its line, whatever its scheme. An unquoted
  value also takes the following lines indented deeper than its key: a YAML
  plain scalar continues there, and a wrapper on the key line (a Python paren,
  a YAML tag or anchor) puts the value there. A quoted `Authorization` or
  `Cookie` value goes to the tokenizer, not the line-oriented header rules,
  so its continuation lines are redacted too. Blank lines inside a continued
  value belong to it, adjacent string literals on a line are one value, and
  a redaction label opts a value out only when it is the whole value or is
  followed by query structure whose key is itself a query parameter. A
  trailing backslash joins the next line, and a subscript target
  (`os.environ['NAME'] = ...`) is an assignment. Shell quoting is tokenized
  too: `$'...'` and `$"..."` are quoted values, an unquoted run touching a
  closed literal belongs to the same word up to whitespace or a shell
  metacharacter, and a `$(...)` value with heredocs runs through the exact
  terminator line of the last one (`<<-` strips leading tabs only). Only the
  assignment scan follows a heredoc; a helper that rescans from every wrapper
  must not, or one unterminated heredoc per line costs quadratic time.
  Explicit `+` concatenation joins literals like adjacency does, across a
  line break too, template and triple-quoted literals included, and the
  operator counts at EITHER end of that break: an expression may end a line
  with it or open the continuation line with it. The walk crosses the break
  only when an operator really follows, so an unrelated next statement still
  ends the value. A quoted
  heredoc word may hold any character but its quote. A type annotation (`NAME: str = ...`) is
  skipped to the initializer, a quoted or union one too, and a string prefix may open a triple-quoted
  value. A later-line literal close that the escaping grammar rejects is not a
  close: the value is unterminated through that line. A placeholder word
  inside a value exempts it only when no long component stays opaque
  without that word. A line-oriented header rule (`Authorization`, auth
  token, `Cookie`) leaves every quoted value to the tokenizer, prefixed and
  template literals included. The detector reads every quoted literal on the
  value line of an inline collection (`KEYS = ["<v>"]`, `tokens: {"a": "<v>"}`)
  once, so a shape the scrubber redacts is one the publication gate also
  detects. A commented excerpt (`# password:` then `#   <v>`) repeats its `#`
  lead on every line like a `> ` quote: when the key line carries that lead
  and the next non-bare line repeats it indented deeper, the line is the
  value, not a YAML comment. The gap is matched apart from the key so that
  walk reads each skipped line once. A gap line that carries the lead MARK
  without repeating the lead deeper is a comment in the gap, not the value:
  the value may repeat the lead on a LATER line, and falling through to the
  plain comment gap consumed that value line as one more comment, so the
  value was neither redacted nor reported and the publication gate approved
  it. The lead check re-reads only the region the gap regex already
  consumed; walking on past it cost one pass over the remainder PER
  credential key, because the gap cannot cross a bare CR. A gap line that is
  itself a credential key is not prose and ends the gap, so a credential
  nested in the gap is judged on its own rather than carried through the
  rewrite verbatim.
  (`scripts/tests/test_credential_redaction_value_tokenizer.py`)

- **The scrubber's own output reads clean to the publication gate.** A report
  is scrubbed and then gated, so a detector that reports the redaction label
  it just wrote refuses text holding no credential. The block and single-line
  rules collapse a value into a shape their own rule no longer matches; the
  next-line and triple-delimited rules keep the structure they matched, so
  `find_credential_shapes` excuses a body that is EXACTLY
  `[redacted-secret]`. That excuse is sound only while scrubbing such a body
  is a no-op, which keeps the scrub-implies-detect direction intact; a
  label-shaped prefix, a label with a tail and a label above a second line
  stay findings.
  (`scripts/tests/test_credential_redaction.py`)

- **Every line-break notion in the scrubber agrees on a lone carriage
  return.** `_end_of_line` and the value walk treat a bare `\r` as a break,
  so the line-start index must too. Counting only `\n` put every position of
  a CR-only document on line one, so each bracket-depth slice ran from byte
  zero and the whole scan went quadratic: one pasted CR-only document stalled
  the publication gate and every other `scrub_credential_text` call site. A
  CR-only linearity battery pins it.
  (`scripts/tests/test_credential_redaction_value_tokenizer.py`)

- **A redaction regex over attacker-shaped text starts each token once.** The
  journal redaction in `scripts/api/journal_entries.py` runs over every log
  line an anonymous request can plant. A keyed pattern whose prefix class is
  wider than its lookbehind (or has none) restarts at every offset of a long
  unbroken token and is quadratic in the line; a 4 KiB line cost seconds in
  the operator log view. Every pattern that begins with an open-ended
  character class anchors on a lookbehind that excludes that same class, or
  bounds the class, and the regression times each adversarial token shape
  at the redaction window. The same holds for a class AFTER the secret
  name: on a token built from the name itself every offset is a candidate,
  so an open-ended tail class is quadratic even behind a correct lookbehind;
  tail classes are bounded and the regression times secret-name-saturated
  tokens at a multiple of the window. Sibling keyed rules (`name: value`, `name=value`)
  tolerate the same whitespace around their separator, so a shell trace or
  repr that prints `name = value` is masked like the compact form.
  (`scripts/tests/test_control_service.py::TestRedaction`)

- **The diagnostic capture redacts env files fail closed.** systemd
  `EnvironmentFile`, python-dotenv and Next.js dotenv each have their own
  quoting, escape, separator and continuation grammar; mirroring them in
  `scripts/phase0_capture.sh` leaked one edge case per cycle. `redact_dotenv`
  prints only blank lines, comments, and single-line assignments with a
  non-secret name and a plain or simply quoted value. Any other line is
  redacted, and once a value might span lines the rest of the file is too.
  Unit files keep `redact`, which also redacts an `Environment=` value that
  carries a backslash escape. (`scripts/tests/test_phase0_capture.py`)

- **A redaction opt-out is decided on the WHOLE value.** The scrubber declines
  to rewrite a value it has already tagged, so repeated scrubbing is
  idempotent. That opt-out may never be a prefix test: a value whose prefix is
  a redaction label published its remainder verbatim, which is the same
  value-tail survival the tokenizer closed, in the one branch that declines to
  redact. An earlier rule may legitimately leave STRUCTURE after its label (the
  next URL query parameter), so the opt-out holds only when nothing after the
  label continues the value — no value-alphabet first character and no opaque
  literal in the remainder. Any future skip, allowlist or short-circuit in a
  sanitizer carries the same burden: prove it cannot be satisfied by a prefix
  of attacker-shaped text.
  (`scripts/tests/test_credential_redaction_value_tokenizer.py`)

- **An ignore rule for a credential FILE is path-independent.** A credential
  file holding a bare literal (a password read by path, no key name beside it)
  matches no gitleaks rule, as a local fixture confirms, so the root
  `.gitignore` is its only net. Retiring the subsystem that introduced such a
  file must not retire its net with it: the rule is written against the shape
  (`secrets/**/*.txt`), not against the subsystem's path, and no tracked file
  may become ignored by it. This was the second ignore-rule regression in three
  days.
  (`scripts/tests/test_gitignore_rules.py`)

- **A guard added at a chokepoint may not disable the contract that guards it.**
  A precondition check inserted upstream of a decision runs before the tests
  of that decision reach it, and a fixture that deliberately clears the
  check's escape hatch then turns its own assertions into a refusal. Three
  DUR-07 replica-default contracts stopped executing on every non-Linux host
  that way: they did not skip, they raised, so the nodes were permanently red
  on the runner and on every developer machine and a real regression in the
  retired-replica default would have read as that same known-red baseline,
  leaving one CI shard as the only place the contract held. A contract test
  pins the production precondition (platform, mode, identity) explicitly so
  the decision under test executes everywhere, and a guard added at a
  chokepoint carries the burden of proving every existing contract through it
  still reaches its subject. A permanently failing node is a missing control,
  never an accepted baseline.
  (`scripts/tests/test_db_replica_opt_in.py`)

- **A readiness check proves the wire path it certifies, or it proves nothing.**
  The nightly reviewer's readiness smoke called the model service's `chat`
  operation while the reviewer itself talks the `responses` protocol to a
  different provider on that service. The two share no route, so readiness
  returned `reviewer-ready` and the review then failed every batch: a whole
  audit window spent on a reviewer that could not answer, visible only by
  reading a batch log. A health, readiness or smoke control asserts against
  the same protocol, provider and model identity its subject uses, and reads
  the answer from the same output-text deltas a completed turn would show the
  reviewer. A token that appears only because the prompt was echoed is not
  that answer. A test pins that correspondence so the control cannot drift
  back to a cheaper route or a substring of the body. A green check on a
  neighbouring route is a missing control, not a passing one.
  (`scripts/tests/test_nightly_toolchain_update.py`)

- **A model's answer is untrusted input, and a choice answer is only one of the
  options the question offered.** The MarketDesk Decision overlay mapped the
  model's `choice` string straight onto the article's publisher identity, so a
  document that reached the model with its own instructions could name any
  publisher it liked, including one no question listed and one the downstream
  denylist does not know. The provider's own enum constraint was the only thing
  holding, and nothing in this repository asserted it. Every value a model
  returns is validated against the choices the caller actually offered, at the
  single place the answer becomes application state, and an answer to a question
  that was never asked is discarded rather than trusted by default. A test pins
  both halves: an off-menu answer maps to nothing, and a valid one still maps.
  (`scripts/tests/test_gemini_decisions.py`)

- **A hand-rolled stdlib HTTPS client verifies the peer certificate.** Four
  modules now build their own TLS client instead of sharing one, each
  re-deriving its context, and the count grows about one a quarter. The two
  pinned-certificate mTLS paths switch hostname checking off on purpose and
  bind the peer by CA; every other site keeps `ssl.create_default_context()`
  or passes no context at all, so `check_hostname` and `CERT_REQUIRED` hold.
  A repository-wide test pins the allowlist, so a copy-pasted
  `check_hostname = False`, `CERT_NONE` or `_create_unverified_context()`
  fails a gate instead of silently exposing an upstream bearer token.
  (`scripts/tests/test_tls_verification_invariant.py`)

## Triage & patch policy

- Severity = verifier-revised, real-world impact for a **single-operator** app, not
  raw scanner output. Adversarial verification routinely downgrades scanner
  "criticals" that don't apply to this app's default-deny architecture — trust it,
  but confirm the reasoning.
- Patch order: **exploitable** first, then defense-in-depth. Patch the safe,
  high-confidence ones with red/green tests; **defer** anything needing an
  environment-specific verification step (production build or deployed VPS configuration) and document it.
- **Do NOT auto-push.** `git push origin main` IS a production deploy (CI SSHes to
  Hetzner). Land perimeter/relay changes only on the operator's explicit go; after
  deploy, verify the relay + a real authed page render.
- Don't blind-bump a framework (next/@clerk) just because a scanner flags it —
  verify the exploit applies, then gate the bump on a full build + perimeter-smoke.
- **Never quote the literal you found.** An audit report describes a credential
  finding by naming the variable and its location, never by reproducing the
  value. Writing `TWS_PASSWORD=<the real value>` into a finding turns the report
  itself into the leak — and reports get committed. This is not hypothetical:
  the 2026-07-18 report did it, the value went into a PUBLIC repo, the secret
  scan flagged it, it was allowlisted as "already public, not a new exposure",
  and a later rebase renumbered that commit, orphaned the allowlist, failed the
  scan and silently skipped the deploy for hours. One quoted string, five hours
  of no deploys and a permanent history entry.

  This is enforced, not just requested: `scripts/security/gen_security_report.py`
  redacts credential literals inside `esc()`, which every rendered field passes
  through, so a finding cannot carry a value into the HTML no matter how it is
  worded or which field it lands in. The variable name and prose survive so the
  finding stays actionable. Verified both directions — the raw findings JSON
  trips gitleaks, the rendered report does not.
  Tests: `scripts/tests/test_security_report_redaction.py`.
  The canonical scrubber `scripts/credential_redaction.py` and the public
  issue/PR sanitizer also redact multi-line private-key blocks, including a
  block cut off before its END line. In the canonical scrubber a block closes
  only at the END marker that carries its own label, the rule the streaming
  log scrubber applies: an END line with another label is body text, so the
  lines after it stay inside the redaction. The scrubber and its detector
  drop NUL bytes before matching, as the streaming log scrubber does, so a
  marker or key split by a NUL is still the same shape to both. The public
  issue/PR sanitizer (`scripts/nightly_issue_format.sanitize`, the sink
  `scripts/github_pr_output.py` uses) closes at the first END line of any
  private-key label, so the lines after a foreign END stay in the body, and
  it does not drop NUL bytes before matching. Both cover cookie headers,
  session/CSRF keys and U, DU and F IB account ids. Cookie coverage is not just
  the raw `Set-Cookie: ...` header line: `cookie` is a credential key name in
  its own right, so a serialized header (`{"Cookie": "..."}`, a dict dump, an
  env line) is redacted and detected by the same generic assignment rules as
  any other credential-named key. Detection reads every `name=value` pair on a
  cookie header, not only the first, with no length cap. A quoted value may
  open on the key line and start on the next one, and a single-quoted value
  may double its quote. Both also share one triple-delimited
  assignment rule (`TOKEN = """` on one line, the value on the next), so a
  Python or TOML multi-line value is not mistaken for an empty two-quote value
  with its real credential left in the body. They also share the YAML
  block-scalar rule (`password: |`, the value on the following lines); an
  excerpt that is quoted (`> `) or commented (`# `) repeats that lead on every
  continuation line, and the body is still redacted. The scrubber's multi-line
  key alphabet includes `authorization`.
  The multi-line key alphabet is wider than the single-line one, because the
  prose the single-line rules protect is a SAME-LINE shape (`tests pass: 3`,
  `primary_key = "id"`). The canonical scrubber therefore also redacts a PLAIN
  value carried on the line after its key, with no block indicator, under that
  wider alphabet: the body is the run of more-indented plain lines, and a
  nested mapping, a sequence item, a blank line or a sibling at the header's
  indentation ends it, so report structure survives and each child key keeps
  its own verdict. The header may separate with `:` or `=`, and the comment
  lines the value tokenizer walks in the head gap are walked here too and
  kept, because a rotation note is not the credential. A QUOTED value
  opening on the next line stays with the
  value tokenizer, which follows it to its real close across the head gap;
  consuming its opening line alone published the continuation and released the
  streaming log follower's hold on it.
  The scrubber's own patterns are a denial-of-service surface, because the
  publication gate runs them over branch text an outside contributor shapes:
  every repeated character class in them is bounded, so a long run of
  identifier characters cannot drive a quadratic backtracking scan and stall
  the gate.

  A rule that runs BEFORE the assignment tokenizer may not consume a
  character the tokenizer's quoting depends on. The bearer rule deliberately
  runs first, so every character class in it excludes both quotes AND the
  backslash that escapes one: eating a closing quote, or the escape in front
  of one, moved where the value appeared to end and published its tail. That
  root cause has now shipped four times, each time as a different character
  or rule: the credential-query and database-URL rules were the fourth, their
  value runs ending only at whitespace or a quote and so eating the escape.
  A new pre-tokenizer rule carries the burden of proving it alters no quoting.

  The continuation rule follows the language, not just the indentation: an
  unclosed bracket joins the next line whatever its column, exactly like a
  trailing backslash, and a blank line inside a bracket is still inside it.
  A value that continues only because of indentation was the narrower rule,
  and a key line ending in `(` with the value at column zero escaped it.
  Indentation is measured after the excerpt lead the key line carries: a
  quoted (`> `) or bulleted (`- `) excerpt repeats that lead on every line,
  so from column zero a next-line value sat level with its key and the
  continuation stopped before it. A line carrying only the bare marker is
  blank. The detector reads a lead-only value token the same way, since the
  literal follows the repeated marker on that line.

  An egress scrub runs before any truncation, never after. Slicing a
  diagnostic to its last N characters can remove the `KEY=` or provider
  prefix every pattern keys on while keeping the secret's tail, so no rule
  matches what remains. Where the caller knows the credential values it
  passed (a validation subprocess's env overlay), it substitutes them by
  exact match first: an exact match needs no recognisable shape, which is the
  only thing that covers a bare password quoted by a third-party exception.

  Redaction is a backstop for the renderer, not a licence to put secrets in the
  JSON. If a value is genuinely needed to reproduce a finding, reference where
  it lives (`/etc/radon/env` on the broker, line N) and leave it there.

## Audit log

| Date | Dimensions | Raw → Confirmed (exploitable) | FP | Report | Notes |
|---|---|---|---|---|---|
| 2026-06-28 | 10 + critic | 58 → 48 (8) | 12 | `radon-cloud:security-archive/docs/security-audit-2026-06-28.html` | 8 fixes shipped (WS relay bypass, share-content disclosure, ws bump, /docs gate, service-health scrub, path guards, CI hardening, HSTS). Deferred next/@clerk bumps + VPS config. `radon-cloud:security-archive/tasks/security-audit-2026-06-28.md`. |
| 2026-06-29 | 11 + critic | 58 → 26 (**0**) | 34 | `radon-cloud:security-archive/docs/security-audit-2026-06-29.html` | Re-audit after the lower-priority block landed (CSP enforce, rate-limit, Actions SHA-pin, deps pin, media HSTS). **Zero exploitable** (24 info, 2 low). Critic confirmed all prior fixes intact. Closed the 2 lows + stale repo HSTS: gitleaks SHA256 check, admin routes fail-closed, `docker/caddy/Caddyfile` media HSTS. |
| 2026-07-18 | 12 (+`cloud-archive`) + critic | 38 → 31 (**1**) | 8 | `radon-cloud:security-archive/docs/security-audit-2026-07-18.html` (rendered locally; the repo is PUBLIC so the report is gitignored — file it in the private archive) | Post-B2-archive + share-route-proliferation audit. Playbook extended: new `cloud-archive` dimension, PUBLIC-repo framing, 4 new regression invariants (share allowlist FS pin, read-admin gating, B2 delete-safety, public-repo hygiene). The **1 exploitable/high is non-code**: real portfolio figures still resolvable in PUBLIC git history (HEAD-only scrub `772c6493`, no `filter-repo`). **7 fixes shipped** (preset traversal, rate-limit rightmost-XFF, `/admin/services` operator gate, secret-scrub broaden ×2 chokepoints, share-iframe sandbox, IBKR username redact at HEAD, prune docstring footgun). **Deferred to operator** (require VPS/history/rotation): git-history purge + **credential rotation** (VNC/IB/IBKR-username — still in history & closed PR #7 blob), `wsTrust`/relay 0.0.0.0 hardening, `menthorq/cta` Next.js `spawn`, CSP `https:` wildcard, `requirements-api.txt` ceilings, lockfile dedupe. |
