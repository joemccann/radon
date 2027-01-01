# Spool evaluation

`scripts/research/spool_eval_job.py` is the scheduled host job. It captures
Polymarket stock contracts, runs the pinned Spool swarm, runs a matched-compute
baseline, reads resolutions from Polymarket, and scores Brier loss. The
read-only page is `/research/spool`. Nothing here trades, sizes, or calls the
model gateway.

Joe McCann approved the VPS deploy. `radon-spool-eval.timer` is installed and
enabled. The first scheduled run was 06:22 UTC on Dec 31.

## Host budget

The app VPS has 2 vCPU, no GPU, 7.6 GiB RAM, and about 15G free disk. The job
uses CPU llama.cpp, not vLLM.

Model: `Qwen/Qwen3.5-2B`, the default Spool peer model, as `Qwen3.5-2B-Q4_K_M.gguf`
(about 1.28 GB). Path: `/var/lib/radon/spool-eval/models/Qwen3.5-2B-Q4_K_M.gguf`.

llama.cpp is installed as a bundle in `/usr/local/lib/llama.cpp-b13774`, with a <!-- pragma: allowlist secret -->
`/usr/local/bin/llama-server` symlink. The job defaults to the bundle binary. <!-- pragma: allowlist secret -->
The server listens only on `127.0.0.1:8361` for the duration of the job, then <!-- pragma: allowlist secret -->
stops. Port 3000 stays the Radon terminal. <!-- pragma: allowlist secret -->

systemd limits on `radon-spool-eval.service`:

- `CPUQuota=50%`
- `MemoryMax=2G`
- `Nice=10`
- `IOSchedulingClass=idle`
- `TimeoutStartSec=16200`

Preflight skips the run, writes `status.json`, and records `service_health`
when free disk is under 4 GiB, available RAM is under 2560 MiB, or the model
file is missing.

Spool checkout: `/var/lib/radon/spool` at
`7ca885a56ba408444b84cdc7463a742425912a55`. The Spool build needs rustup stable.
Ubuntu's cargo 1.75 is too old. Results: `SPOOL_EVAL_DIR=/var/lib/radon/spool-eval`.

## Results page mount

`radon-nextjs` runs in a container. `radon-app-runtime` bind-mounts
`/var/lib/radon/spool-eval` read-only at the same path inside that container.
The container process runs as the radon uid and gid. A `radon:radon` directory
at `0700` is readable by that user. The runtime creates the directory at `0750`
when it is missing, so a missing tree shows the page empty state instead of
failing the Next.js start. The job writes the directory on the host.

## Child environment

The unit loads `/etc/radon/env`, which holds production credentials. Spool and
llama.cpp are third-party code, so neither inherits it. Both get only toolchain
and locale variables plus `SPOOL_BACKEND`, `SPOOL_BIN`, `SPOOL_IN_FLIGHT` and
`SPOOL_MODEL`. Spool also gets `PYTHONPATH` and the loopback `VLLM_BASE_URL`.
`VLLM_API_KEY` and `SPOOL_<ROLE>_URL` are withheld, so the loopback server must
not require a key. The children still run as `radon` and can read files that
user can read.

## Schedule

`radon-spool-eval.timer` fires daily at 06:20 UTC, after the 05:40 portfolio
archive and before the 07:00 forecast. Discovery reads Polymarket events tagged
`stocks` and keeps only contracts pinned Spool accepts: an active binary
Yes/No stock question, a two-sided quote, midpoint between 0.04 and 0.96, and
spread at most 0.20. The limit applies after that filter. Each market directory
is idempotent: a scored market is skipped, a partial capture resumes at the
missing step, and an incomplete `spool-run` directory is cleared so a failed
market can retry. A valid `agents.jsonl` is kept.
A retry captures the price again, so Polymarket is never scored on an older
price than the swarm read. One unavailable market is recorded and the rest
continue.

Under the unit's half-core CPU cap one market takes most of an hour, so a run
forecasts a few markets, not every one discovered. No market starts more than
two hours into the run, and `TimeoutStartSec` covers the last one, so the job
always writes `status.json` itself. The baseline uses Spool's request shape with
model thinking off: with it on, Qwen3.5 spends the whole reply before answering.

Before preflight and discovery, each run looks up every saved unscored market by
its ID, because discovery lists open markets only. A settled market is scored
once, from the saved forecast, without inference. The outcome must be closed
and not in a UMA `proposed` or `disputed` state, and `baseline.json`
`completed_at` must precede both `endDate` and `closedTime`. A market that
settled without such a forecast counts as an error and is never scored.
`status.json` `counts` reports `captured`, `scored`, `pending` and `error`,
where captured is the sum of the other three. Read those before the Brier
comparison: errors are missing from it.

If no discovered market succeeds,
or discovery is empty and nothing was newly scored, the job writes
`status.json` with `state` `error`. Scheduled inference writes `capture.json`
with `mode` `infer`. llama.cpp uses context size 8192 so Spool's rules text
fits, and a 256 MiB prompt cache (`--cache-ram`) so a run over several markets
stays under `MemoryMax`. Its default is 8192 MiB.

## Deploy

The deploy control-plane sync installs the updated `radon-app-runtime`. The
unit-install step installs `radon-spool-eval.service` and
`radon-spool-eval.timer` from `cloud/config/installed-units.sha256`, then <!-- pragma: allowlist secret -->
reloads systemd. It does not restart services other than the normal deploy
restart of `radon-nextjs`, which is required for the new read-only bind.

1. Provision the pinned checkout and model before the next timer fire:
   `git clone https://github.com/matt-quant-heads-io/spool.git /var/lib/radon/spool`
   `git -C /var/lib/radon/spool checkout 7ca885a56ba408444b84cdc7463a742425912a55`
   Install rustup stable, then build Spool in that checkout.
   The llama.cpp bundle lives in `/usr/local/lib/llama.cpp-b13774`, and <!-- pragma: allowlist secret -->
   `/usr/local/bin/llama-server` points at it. Place the GGUF at the model path <!-- pragma: allowlist secret -->
   above.
2. Set `SPOOL_EVAL_DIR=/var/lib/radon/spool-eval` for the Next.js service.
3. Keep `/var/lib/radon/spool-eval` owned by `radon:radon` at `0700` or `0750`.

## Disable

```bash
systemctl disable --now radon-spool-eval.timer
systemctl stop radon-spool-eval.service
```

The llama.cpp process is a child of the oneshot and stops with the unit.

## Manual override

The scheduled job writes outcomes itself. A hand run can still pass
`--outcomes`. Manual commands stay here, not on the page.

```bash
python3.13 scripts/research/spool_eval.py --out /var/lib/radon/spool-eval --discover
python3.13 scripts/research/spool_eval_job.py
```

Never commit research data, model files, or run logs.
