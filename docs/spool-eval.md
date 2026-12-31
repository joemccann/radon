# Spool evaluation (manual, offline)

`scripts/research/spool_eval.py` is an optional hand-run script. It captures
Polymarket markets, optionally asks a pinned loopback Spool swarm for YES
probabilities, and scores Brier loss against resolved outcomes. It is not
wired into trading, sizing, the model gateway, scheduled jobs, or any
launchd/systemd unit.

Spool itself is **not** vendored into this repo and is **not** a Radon
runtime dependency. Keep a separate checkout.

## Setup

Spool runs best on Linux with a loopback llama.cpp or vLLM server. Do not
enable OpenRouter, Hugging Face Jobs, rented GPUs, or any paid remote
compute path from this script. `VLLM_BASE_URL` must be a loopback URL.

Spool's chat UI defaults to port 3000. Do not use port 3000: that is <!-- pragma: allowlist secret -->
Radon's terminal on port 3000. If you start Spool's UI, bind <!-- pragma: allowlist secret -->
it to another port.

Pin the checkout to the reviewed commit:

```bash
git clone https://github.com/matt-quant-heads-io/spool.git /opt/spool
git -C /opt/spool checkout 7ca885a56ba408444b84cdc7463a742425912a55
# Build Spool in that checkout per its README (venv, requirements, cargo).
export SPOOL_DIR=/opt/spool
export VLLM_BASE_URL=http://[::1]:8000/v1
```

The eval script refuses to run inference unless `git -C "$SPOOL_DIR" rev-parse HEAD`
equals `7ca885a56ba408444b84cdc7463a742425912a55`.

Write snapshots and results only to a private directory **outside** this
repo working tree. Paths inside the repo are refused.

## Capture (default, dry-run)

No model calls. Discovers markets with `scripts/clients/polymarket_client.py`,
or accepts `--link` / `--snapshot`.

```bash
python3.13 scripts/research/spool_eval.py \
  --out /var/lib/radon-eval/spool \
  --discover
```

```bash
python3.13 scripts/research/spool_eval.py \
  --out /var/lib/radon-eval/spool \
  --link 'https://polymarket.com/event/<event>/<market>'
```

```bash
python3.13 scripts/research/spool_eval.py \
  --out /var/lib/radon-eval/spool \
  --snapshot /var/lib/radon-eval/nvda.json
```

## Inference

`--infer` is required. Defaults: 16 agents (hard cap 32), 2 slots (hard
cap 4), 600s timeout. Spool's own CLI defaults are 10,000 agents and 256
slots, so this script always passes `--count` and `--slots`. Questions
are capped at 300 characters and notes at 550. Notes must be short public
text.

```bash
python3.13 scripts/research/spool_eval.py \
  --out /var/lib/radon-eval/spool \
  --snapshot /var/lib/radon-eval/spool/snapshot.json \
  --infer \
  --spool-dir "$SPOOL_DIR" \
  --agents 16 \
  --slots 2
```

The script invokes `python -m spool.research` in the pinned checkout.
Spool writes swarm votes and a solo review to `agents.jsonl`. Those
values are 0-100 percentages and are converted to 0-1 before they are
compared with the Polymarket midpoint.

After the swarm finishes, the script runs a matched-compute baseline:
one loopback model, self-consistency samples, same total token budget as
the swarm. Untrained independent-vote swarms often lose their edge once
compute is matched (s3, arXiv 2611.08615).

## Scoring

Supply resolved outcomes as JSON (`{"<market id>": 1}` or `0`):

```bash
python3.13 scripts/research/spool_eval.py \
  --out /var/lib/radon-eval/spool \
  --score \
  --outcomes /var/lib/radon-eval/outcomes.json
```

The report includes Brier scores, runtime, and token usage for:

1. the swarm
2. the solo review
3. the matched-compute single-model baseline
4. the Polymarket midpoint

Never commit research data, snapshots, or run logs.
