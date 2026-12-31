# Spool evaluation

`scripts/research/spool_eval_job.py` is the scheduled host job. It captures
Polymarket stock contracts, runs the pinned Spool swarm, runs a matched-compute
baseline, reads resolutions from Polymarket, and scores Brier loss. The
read-only page is `/research/spool`. Nothing here trades, sizes, or calls the
model gateway.

This pull request adds the code, units, and docs only. Do not install or enable
the timer until Joe McCann says yes. A merge to main would otherwise be a
separate deploy decision.

## Host budget

The app VPS has 2 vCPU, no GPU, 7.6 GiB RAM, and about 15G free disk. The job
uses CPU llama.cpp, not vLLM.

Model: `Qwen/Qwen3.5-2B`, the default Spool peer model, as `Qwen3.5-2B-Q4_K_M.gguf`
(about 1.28 GB). Path: `/var/lib/radon/spool-eval/models/Qwen3.5-2B-Q4_K_M.gguf`.

llama.cpp listens only on `127.0.0.1:8361` for the duration of the job, then <!-- pragma: allowlist secret -->
stops. Port 3000 stays the Radon terminal. <!-- pragma: allowlist secret -->

systemd limits on `radon-spool-eval.service`:

- `CPUQuota=50%`
- `MemoryMax=2G`
- `Nice=10`
- `IOSchedulingClass=idle`
- `TimeoutStartSec=3600`

Preflight skips the run, writes `status.json`, and records `service_health`
when free disk is under 4 GiB, available RAM is under 2560 MiB, or the model
file is missing.

Spool checkout: `/var/lib/radon/spool` at
`7ca885a56ba408444b84cdc7463a742425912a55`. Results: `SPOOL_EVAL_DIR=/var/lib/radon/spool-eval`.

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
archive and before the 07:00 forecast. Each market directory is idempotent:
a scored market is skipped, and a partial capture resumes at the missing step.

## Deploy and enable, after Joe says yes

These steps are not run by this pull request.

1. Merge only after Joe approves.
2. On the app host, install the reviewed units from `cloud/services/` through <!-- pragma: allowlist secret -->
   the normal control-plane unit install, then:
   `systemctl enable --now radon-spool-eval.timer`
3. Provision the pinned checkout and model before the first timer fire:
   `git clone https://github.com/matt-quant-heads-io/spool.git /var/lib/radon/spool`
   `git -C /var/lib/radon/spool checkout 7ca885a56ba408444b84cdc7463a742425912a55`
   Place `llama-server` at `/usr/local/bin/llama-server` and the GGUF at the <!-- pragma: allowlist secret -->
   model path above. Build Spool in that checkout per its README.
4. Set `SPOOL_EVAL_DIR=/var/lib/radon/spool-eval` for the Next.js service so
   `/research/spool` can read the results.
5. Remove the `not-installed:radon-spool-eval.*` lines from
   `cloud/config/drift-allowlist.conf` and record the installed hashes in <!-- pragma: allowlist secret -->
   `cloud/config/installed-units.sha256`. <!-- pragma: allowlist secret -->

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
