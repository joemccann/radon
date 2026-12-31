# Documentation index

Durable facts have one owner. `docs/owners.json` maps path globs to that
owner. This file is the human index. Do not copy signal math or env-var
tables into the root README.

Archived session artifacts live in [`docs/archive/`](archive/).

## Start here

| Topic | Doc |
|-------|-----|
| Developer runbook, gates, calculations | [`CLAUDE.md`](../CLAUDE.md) |
| Authoring toolchain (agents, verification) | [`DEVELOPMENT.md`](../DEVELOPMENT.md) |
| Operator contributing rules: require owner review for CI workflow changes | [`CONTRIBUTING.md`](../CONTRIBUTING.md) |
| Test rules: red/green, worker budget, gated actions at the wire | [`docs/testing.md`](testing.md) |
| Cross-cutting lessons, loaded in every Claude Code session | [`.claude/rules/lessons.md`](../.claude/rules/lessons.md) |
| Security reports | [`SECURITY.md`](../SECURITY.md) |
| Product principles | [`docs/PRODUCT.md`](PRODUCT.md) |
| Design principles | [`docs/DESIGN.md`](DESIGN.md) |
| Threat model and approval policy | [`docs/SECURITY.md`](SECURITY.md) |
| Code review guide | [`REVIEW.md`](../REVIEW.md) |
| Support policy (unsupported clones) | [`SUPPORT.md`](../SUPPORT.md) |
| External service prerequisites, with links to topology and credential recovery owners. Production secrets load only from `/etc/radon/env`. `/home/radon/radon-cloud/.env` is retired. Anthropic, OpenAI and xAI run on subscriptions only; their prepaid keys are never read. Gemini Decision 2 reads `GEMINI_API_KEY` on the model gateway only | [`docs/external-services.md`](external-services.md) |
| TradingView integration (alert webhook ingress + operator runbook, read-only MCP client, ladder placement) | [`docs/tradingview-integration.md`](tradingview-integration.md) |
| Knowledge embeddings, backfill and retrieval verification | [`docs/knowledge-embeddings.md`](knowledge-embeddings.md) |
| CLI commands | [`docs/scripts-reference.md`](scripts-reference.md) |
| Python script map | [`scripts/README.md`](../scripts/README.md) |

## Operations and cloud

- [Dedicated GPU host deployment](gpu-host-deployment.md): GEX45 bootstrap, private vLLM runtime, commissioning and rollback.

| Topic | Doc |
|-------|-----|
| Background services, watchdogs, env | [`docs/operations.md`](operations.md) |
| Unattended maintenance releases and toolchain recovery | [`docs/unattended-releases.md`](unattended-releases.md) · [`docs/nightly-toolchain-updates.md`](nightly-toolchain-updates.md) |
| Nightly agent runner (one clone, one prompt, one session) | [`docs/runner.md`](runner.md) |
| Runner scope, live-test limits, and outside stop | [`docs/runner-scope-and-stop.md`](runner-scope-and-stop.md) |
| Cloud architecture, Turso, laptop attach contract | [`docs/cloud-services.md`](cloud-services.md) |
| Network topology (private CI, app/broker, recovery SSH, isolated demo) | [`docs/spof-host-split.md`](spof-host-split.md) · [`docs/radon-network-topology.svg`](radon-network-topology.svg) |
| Retired beta.radon.run (do not recreate) | [`docs/cloud-services.md`](cloud-services.md#retired-betaradonrun-2026-08-20) |
| Monorepo cutover and rollback | [`docs/monorepo-cloud-migration.md`](monorepo-cloud-migration.md) |
| Cloud operating contract (short rules) | [`cloud/CLAUDE.md`](../cloud/CLAUDE.md) |
| Cloud control plane, deploy, app-runtime and model-gateway mechanics | [`docs/cloud-control-plane.md`](cloud-control-plane.md) |
| Incident cases and `/incident` | [`docs/incident-runbook.md`](incident-runbook.md) |
| Grok P1 auto-fix and live-deploy Pushover (VPS; laptop launchd off) | [`docs/grok-page-responder.md`](grok-page-responder.md) |

## Market data and strategies

| Topic | Doc |
|-------|-----|
| Regime and scanner indicator specs | [`docs/indicators/README.md`](indicators/README.md) |
| Newsfeed text-tagger SLM v1 (unwired; historical build spec) | [`docs/ml/newsfeed-slm-tagger.md`](ml/newsfeed-slm-tagger.md) |
| AI boom leading indicators | [`docs/ai-boom-leading-indicators.md`](ai-boom-leading-indicators.md) |
| AI infrastructure evidence, source verification and rollout | [Design](ai-infrastructure-plan.md) · [Collection](ai-infrastructure-operations.md) · [Verification](ai-infrastructure-verification.md). Demand D6 OpenDesign Arena is LLM/model-quality only, never GPU scarcity. Compute C5 Liquid Compute is a third-venue public GPU index, never the rental book |
| MarketDesk research ingest (5-minute scraper, voice copy, Dropbox outbox; replaces the shared-folder watcher) | [`docs/marketdesk-research.md`](marketdesk-research.md) · retired watcher: [`docs/dropbox-research.md`](dropbox-research.md) |
| Manual Spool evaluation against Polymarket (offline, hand-run, not a production pipeline) | [`docs/spool-eval.md`](spool-eval.md) |
| Historical social-voice provenance and share retirement | [`docs/joe-mccann-social-voice.md`](joe-mccann-social-voice.md) |
| Equibles market-structure API | [`docs/equibles-api.md`](equibles-api.md) |
| Strategy specs | [`docs/strategies.md`](strategies.md) |
| Systematic sleeve (quants.md ports): engine, registry, CLI, storage, execution bridge (outside the Four Gates; IB stock orders only when armed) | [`docs/quant-strategies.md`](quant-strategies.md) |
| VCG-R research notes | [`docs/cross_asset_volatility_credit_gap_spec_(VCG).md`](cross_asset_volatility_credit_gap_spec_%28VCG%29.md) |
| GARCH convergence | [`docs/strategy-garch-convergence.md`](strategy-garch-convergence.md) |
| Order risk: submission gate, closes, what-if margin and incident history | [`docs/order-risk.md`](order-risk.md) |
| Position math: signs, basis, daily change, return and price resolution | [`docs/position-math.md`](position-math.md) |
| Options structures | [`docs/options-structures.md`](options-structures.md) |
| Gate 4 (no naked shorts) re-enable runbook; gate disabled since 2026-04-30 | [`docs/naked-short-reenable.md`](naked-short-reenable.md) |
| Evaluation pipeline: 7 milestones, signal interpretation, intraday dark-pool interpolation | [`docs/evaluation.md`](evaluation.md) |
| HTML report templates and P&L card spec | [`docs/reports.md`](reports.md) |
| Kelly / Fortune's Formula | [`docs/risk/kelly-fortunes-formula.md`](risk/kelly-fortunes-formula.md) |
| Unusual Whales API | [`docs/unusual_whales_api.md`](unusual_whales_api.md) |
| Cloudflare Workers AI (Clairic report dates, off by default) | [`docs/external-services.md`](external-services.md) · [`docs/dropbox-research.md`](dropbox-research.md#clairic-report-dates-off-by-default) |

## IB and performance

| Topic | Doc |
|-------|-----|
| IB connection troubleshooting | [`docs/ib-connection-troubleshooting.md`](ib-connection-troubleshooting.md) |
| IB Gateway recovery: 2FA push lock, backoff ladder, watchdog self-heal state machine | [`docs/ib-gateway-recovery.md`](ib-gateway-recovery.md) |
| IB Flex sFTP setup (install) | [`docs/flex-sftp-setup.md`](flex-sftp-setup.md) |
| IB Flex transfers / TWR | [`docs/ib-flex-transfers-runbook.md`](ib-flex-transfers-runbook.md) |
| Performance reconstruction | [`docs/performance-reconstruction.md`](performance-reconstruction.md) |
| Position strategy groups (saved display layouts) | [`docs/position-strategy-groups.md`](position-strategy-groups.md) |
| Web components and runtime: panels, theme, sockets, L2 book, sync | [`docs/web-components.md`](web-components.md) |
| Chart system | [`docs/chart-system.md`](chart-system.md) |
| Brand identity: tokens, signal semantics, voice | [`docs/brand-identity.md`](brand-identity.md) |
| Public agent-design surface + eval scenarios | [`docs/design-evals.md`](design-evals.md) |
| iPhone app direction (foundation; not shipping) | [`docs/mobile/iphone-app-direction.md`](mobile/iphone-app-direction.md) |
| Short locate / borrow playbook | [`docs/short-locate-borrow.md`](short-locate-borrow.md) |
| Standalone AI service: app/pipeline and coding-agent interfaces, private auth, renewal and immutable upgrades | [`docs/model-gateway.md`](model-gateway.md) |
| OAuth subscription auth and Antigravity-first shared model ladder | [`docs/oauth-subscription-auth.md`](oauth-subscription-auth.md) |

## Glossary

| Term | Definition |
|------|------------|
| **Convexity** | Asymmetric payoff where expected upside materially exceeds downside |
| **CRI** | Crash Risk Index, composite crash-risk and CTA deleveraging model |
| **CTA** | Commodity Trading Advisor, typically systematic trend-following funds |
| **Dark Pool** | Private off-exchange venue used for institutional trading |
| **Edge** | A specific reason the market is mispricing an outcome |
| **GEX** | Gamma exposure surface across the options chain |
| **Kelly Criterion** | Position-sizing framework that scales exposure to edge and odds |
| **VCG-R** | Volatility-Credit Gap, VIX>28 + VCG>2.5σ risk-off trigger |
