#!/usr/bin/env python3
"""Manual offline Spool evaluation against Polymarket midpoints.

Standalone research helper. Not imported by production pipelines, trading,
sizing, the model gateway, or any scheduled job.

Default mode is capture/dry-run. Pass --infer to invoke a separate loopback
Spool checkout pinned to PINNED_COMMIT via ``python -m spool.research``.
Spool is not vendored and is not a Radon runtime dependency.

Usage:
    python3.13 scripts/research/spool_eval.py --out /var/lib/radon-eval/spool --discover
    python3.13 scripts/research/spool_eval.py --out /var/lib/radon-eval/spool --link URL --infer --spool-dir /opt/spool
    python3.13 scripts/research/spool_eval.py --out /var/lib/radon-eval/spool --score --outcomes outcomes.json
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlsplit

_SCRIPT_DIR = Path(__file__).resolve().parent
_SCRIPTS_DIR = _SCRIPT_DIR.parent
_REPO_ROOT = _SCRIPTS_DIR.parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from clients.polymarket_client import PolymarketClient, midpoint_to_probability  # noqa: E402

PINNED_COMMIT = "7ca885a56ba408444b84cdc7463a742425912a55"
SPOOL_REPO = "https://github.com/matt-quant-heads-io/spool"
# spool/data.py COMPANIES at PINNED_COMMIT. from_link rejects any other name.
SPOOL_STOCK_COMPANIES = {
    "NVDA": "NVIDIA",
    "AAPL": "Apple",
    "TSLA": "Tesla",
    "MSFT": "Microsoft",
    "AMZN": "Amazon",
    "GOOGL": "Alphabet",
    "META": "Meta",
    "AMD": "AMD",
    "MU": "Micron",
    "PLTR": "Palantir",
    "INTC": "Intel",
    "NFLX": "Netflix",
    "COIN": "Coinbase",
    "SPCX": "SpaceX",
    "RKLB": "Rocket Lab",
    "ORCL": "Oracle",
    "AVGO": "Broadcom",
    "MSTR": "Strategy",
    "CRM": "Salesforce",
    "HOOD": "Robinhood",
    "ARM": "Arm Holdings",
    "TSM": "TSMC",
    "JPM": "JPMorgan",
    "UBER": "Uber",
}
# Sentences from spool/data.py Unavailable that mean this contract is not
# evaluable. An upstream "is unavailable. Please retry." is not in this list.
_SPOOL_CONTRACT_REFUSALS = (
    "Choose an active binary stock contract with a two-sided quote.",
    "No two-sided YES quote. Choose another market.",
    "The order book is stale. Waiting for a fresh quote.",
    "This contract has ended. Choose another market.",
    "This market has closed or paused. Select another contract.",
    "Market changed. Please refresh the market list.",
    "Order book does not match the selected contract.",
    "Polymarket returned a different event.",
    "No active stock markets with two-sided quotes.",
)
DEFAULT_AGENTS = 16
MAX_AGENTS = 32
MIN_AGENTS = 16
AGENT_MULTIPLE = 8
DEFAULT_SLOTS = 2
MAX_SLOTS = 4
DEFAULT_TIMEOUT_S = 600
QUESTION_LIMIT = 300
NOTE_LIMIT = 550
DISCOVER_LIMIT = 50

_SECRET_NOTE = re.compile(
    r"(api[_-]?key|secret|password|passwd|token\s*=|BEGIN [A-Z ]*PRIVATE KEY|sk-[A-Za-z0-9]{8,})",
    re.IGNORECASE,
)
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}  # pragma: allowlist secret
_BLOCKED_HOST_PARTS = (
    "openrouter.ai",
    "huggingface.co",
    "hf.co",
    "openai.com",
    "anthropic.com",
    "together.xyz",
    "groq.com",
)
# Spool and llama.cpp are third-party code: they get the toolchain, locale and
# local options, never the operator's tokens or a SPOOL_<ROLE>_URL endpoint override.
_THIRD_PARTY_ENV_ALLOWLIST = (
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TMPDIR",
    "VIRTUAL_ENV",
    "CARGO_HOME",
    "RUSTUP_HOME",
    "SPOOL_BACKEND",
    "SPOOL_BIN",
    "SPOOL_IN_FLIGHT",
    "SPOOL_MODEL",
)


class EvalError(Exception):
    """User-facing evaluation refusal."""


def percent_to_unit(value: Any) -> float:
    """Convert a Spool 0-100 percentage to a 0-1 probability."""
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise EvalError("Spool percentage must be numeric") from exc
    if number < 0 or number > 100:
        raise EvalError("Spool percentage must be between 0 and 100")
    return number / 100.0


def brier_score(probability: float, outcome: float) -> float:
    p = float(probability)
    o = float(outcome)
    if not 0.0 <= p <= 1.0:
        raise EvalError("Brier probability must be in [0, 1]")
    if o not in (0.0, 1.0):
        raise EvalError("Resolved outcome must be 0 or 1")
    return (p - o) ** 2


def mean_brier(probabilities: list[float], outcomes: list[float]) -> float:
    if not probabilities or len(probabilities) != len(outcomes):
        raise EvalError("Brier inputs must be non-empty and aligned")
    return sum(brier_score(p, o) for p, o in zip(probabilities, outcomes)) / len(probabilities)


def validate_agents(count: int) -> int:
    if type(count) is not int:
        raise EvalError("Agent count must be an integer")
    if count > MAX_AGENTS:
        raise EvalError(f"Agent count hard cap is {MAX_AGENTS}")
    if count < MIN_AGENTS or count % AGENT_MULTIPLE:
        raise EvalError(f"Agent count must be a multiple of {AGENT_MULTIPLE} from {MIN_AGENTS} to {MAX_AGENTS}")
    return count


def validate_slots(slots: int) -> int:
    if type(slots) is not int or slots < 1 or slots > MAX_SLOTS:
        raise EvalError(f"Concurrency slots must be an integer from 1 to {MAX_SLOTS}")
    return slots


def validate_question(question: str) -> str:
    text = (question or "").strip()
    if not text:
        raise EvalError("Question is required")
    if len(text) > QUESTION_LIMIT:
        raise EvalError(f"Question exceeds Spool's {QUESTION_LIMIT}-character limit")
    return text


def validate_notes(notes: str) -> str:
    text = notes or ""
    if len(text) > NOTE_LIMIT:
        raise EvalError(f"Notes exceed Spool's {NOTE_LIMIT}-character limit")
    if _SECRET_NOTE.search(text):
        raise EvalError("Notes must be short public notes")
    return text


def resolve_out_dir(path: Path | str, repo_root: Path | None = None) -> Path:
    root = (repo_root or _REPO_ROOT).resolve()
    out = Path(path).expanduser().resolve()
    try:
        out.relative_to(root)
    except ValueError:
        return out
    raise EvalError("Output directory must be outside the repo working tree")


def git_head(checkout: Path) -> str:
    try:
        result = subprocess.run(
            ["git", "-C", str(checkout), "rev-parse", "HEAD"],
            check=True,  # pragma: allowlist secret
            capture_output=True,  # pragma: allowlist secret
            text=True,  # pragma: allowlist secret
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        raise EvalError(f"Could not read Spool checkout HEAD: {exc}") from exc
    return result.stdout.strip()


def verify_spool_checkout(path: Path | str) -> str:
    checkout = Path(path).expanduser().resolve()
    if not checkout.is_dir():
        raise EvalError(f"Spool checkout not found: {checkout}")
    head = git_head(checkout)
    if head != PINNED_COMMIT:
        raise EvalError(
            f"Spool checkout HEAD {head} does not match pinned commit {PINNED_COMMIT}"
        )
    return head


def require_loopback_model_url(url: str) -> str:
    raw = (url or "").strip()
    if not raw:
        raise EvalError("VLLM_BASE_URL must point at a loopback llama.cpp or vLLM server")
    parts = urlsplit(raw)
    host = (parts.hostname or "").lower()
    if parts.scheme not in {"http", "https"} or host not in _LOOPBACK_HOSTS:
        raise EvalError("Model URL must be a loopback endpoint")
    if any(part in host for part in _BLOCKED_HOST_PARTS):
        raise EvalError("Model URL must be a loopback endpoint")
    return raw.rstrip("/")


def spool_command(
    *,
    spool_dir: Path,
    out_dir: Path,
    snapshot: Optional[Path],
    agents: int,
    slots: int,
    question: str,
    notes: str,
    python: str,
    link: str = "",
    backend: str = "llama",
) -> list[str]:
    validate_agents(agents)
    validate_slots(slots)
    cmd = [
        python,
        "-m",
        "spool.research",
        "--out",
        str(out_dir),
        "--count",
        str(agents),
        "--slots",
        str(slots),
        "--question",
        question,
        "--notes",
        notes,
        "--backend",
        backend,
    ]
    if snapshot is not None:
        cmd.extend(["--snapshot", str(snapshot)])
    elif link:
        cmd.extend(["--link", link])
    return cmd


def _parse_jsonish(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return value
    return value


def yes_token_id(market: dict) -> Optional[str]:
    outcomes = _parse_jsonish(market.get("outcomes"))
    tokens = _parse_jsonish(market.get("clobTokenIds") or market.get("clob_token_ids"))
    if isinstance(outcomes, list) and isinstance(tokens, list) and "Yes" in outcomes:
        idx = outcomes.index("Yes")
        if idx < len(tokens):
            return str(tokens[idx])
    token = market.get("token")
    return str(token) if token else None


def market_url(market: dict) -> str:
    if market.get("url"):
        return str(market["url"])
    slug = market.get("slug") or ""
    event = market.get("eventSlug") or market.get("event_slug") or slug
    if slug:
        return f"https://polymarket.com/event/{event}/{slug}"
    return ""


def parse_polymarket_link(link: str) -> tuple[str, str]:
    parts = urlsplit(link.strip())
    if parts.scheme != "https" or parts.netloc not in {"polymarket.com", "www.polymarket.com"}:
        raise EvalError("Use an HTTPS Polymarket event or market link")
    bits = [b for b in parts.path.split("/") if b]
    if len(bits) < 2 or bits[0] != "event":
        raise EvalError("Use an HTTPS Polymarket event or market link")
    event_slug = bits[1]
    market_slug = bits[2] if len(bits) > 2 else event_slug
    return event_slug, market_slug


def _candidate_from_gamma(market: dict, midpoint: Optional[float]) -> Optional[dict]:
    question = str(market.get("question") or "").strip()
    if not question or len(question) > QUESTION_LIMIT:
        return None
    token = yes_token_id(market)
    mid = midpoint_to_probability(midpoint)
    if mid is None:
        bid = market.get("bestBid")
        ask = market.get("bestAsk")
        try:
            if bid is not None and ask is not None:
                mid = midpoint_to_probability((float(bid) + float(ask)) / 2.0)
        except (TypeError, ValueError):
            mid = None
    return {
        "id": str(market.get("id") or ""),
        "question": question,
        "slug": market.get("slug") or "",
        "url": market_url(market),
        "token": token,
        "midpoint": mid,
    }


def is_spool_contract_refusal(exc: BaseException) -> bool:
    """True when Spool rejected this contract, not when the upstream failed."""
    text = str(exc)
    return any(sentence in text for sentence in _SPOOL_CONTRACT_REFUSALS)


def _spool_stock_ticker(question: str) -> Optional[str]:
    for symbol, company in SPOOL_STOCK_COMPANIES.items():
        if f"({symbol})" in question or re.search(
            r"\b" + re.escape(company) + r"\b", question, re.IGNORECASE
        ):
            return symbol
    return None


def spool_stock_contract(market: dict, event_slug: str) -> Optional[dict]:
    """A market pinned Spool from_link will accept, or None.

    Mirrors spool.data.contract at PINNED_COMMIT. A generic Gamma market
    fails that gate and python -m spool.research exits 1.
    """
    try:
        if not (
            market.get("active")
            and market.get("acceptingOrders")
            and not market.get("closed")
            and not market.get("archived")
        ):
            return None
        end = datetime.fromisoformat(str(market["endDate"]))
        if end.timestamp() <= time.time():
            return None
        question = str(market["question"])
        ticker = _spool_stock_ticker(question)
        if not ticker or not event_slug:
            return None
        outcomes = _parse_jsonish(market.get("outcomes"))
        tokens = _parse_jsonish(market.get("clobTokenIds") or market.get("clob_token_ids"))
        if not isinstance(outcomes, list) or not isinstance(tokens, list):
            return None
        if sorted(str(item) for item in outcomes) != ["No", "Yes"] or len(tokens) != 2:
            return None
        bid = float(market.get("bestBid") or 0)
        ask = float(market.get("bestAsk") or 1)
        if not 0 < bid <= ask < 1:
            return None
        slug = str(market.get("slug") or "")
        market_id = str(market.get("id") or "")
        if not slug or not market_id:
            return None
        yes = str(tokens[outcomes.index("Yes")])
    except (KeyError, TypeError, ValueError):
        return None
    return {
        "id": market_id,
        "question": question,
        "slug": slug,
        "url": f"https://polymarket.com/event/{event_slug}/{slug}",
        "token": yes,
        "midpoint": (bid + ask) / 2.0,
        "ticker": ticker,
    }


def discover_stock_markets(client: PolymarketClient, limit: int = 8) -> list[dict]:
    """Stock contracts the pinned Spool checkout can score.

    Spool lists Gamma /events?tag_slug=stocks, then keeps active binary
    company contracts with a two-sided quote. The generic /markets list
    is not that universe.
    """
    events = client.get_events(
        tag_slug="stocks",
        active="true",
        closed="false",
        limit=100,
        order="volume24hr",
        ascending="false",
    )
    found: list[dict] = []
    for event in events:
        if not isinstance(event, dict):
            continue
        event_slug = str(event.get("slug") or "")
        markets = event.get("markets") or []
        if not isinstance(markets, list):
            continue
        for item in markets:
            if not isinstance(item, dict):
                continue
            candidate = spool_stock_contract(item, event_slug)
            if not candidate:
                continue
            found.append(candidate)
            if len(found) >= limit:
                return found
    return found


def discover_markets(client: PolymarketClient, limit: int = DISCOVER_LIMIT) -> list[dict]:
    rows = client.get_markets(active=True, closed=False, limit=limit)  # pragma: allowlist secret
    found = []
    for market in rows:
        token = yes_token_id(market)
        midpoint = None
        if token:
            try:
                midpoint = client.get_midpoint(token)
            except Exception:
                midpoint = None
        candidate = _candidate_from_gamma(market, midpoint)
        if candidate:
            found.append(candidate)
    return found


def resolve_link(client: PolymarketClient, link: str) -> dict:
    _event, slug = parse_polymarket_link(link)
    rows = client.get_markets(active=True, closed=False, limit=200)  # pragma: allowlist secret
    match = None
    for market in rows:
        if market.get("slug") == slug or market_url(market).rstrip("/").endswith("/" + slug):
            match = market
            break
    if match is None:
        raise EvalError(f"No active Polymarket market matched {link}")
    token = yes_token_id(match)
    midpoint = client.get_midpoint(token) if token else None
    candidate = _candidate_from_gamma(match, midpoint)
    if not candidate:
        raise EvalError("Matched market question exceeds Spool's 300-character limit")
    candidate["url"] = link
    return candidate


def load_snapshot(path: Path) -> dict:
    doc = json.loads(path.read_text(encoding="utf-8"))
    market = doc.get("market") or {}
    book = doc.get("book") or {}
    midpoint = midpoint_to_probability(book.get("yes", market.get("approx")))
    question = str(market.get("question") or "")
    return {
        "id": str(market.get("id") or ""),
        "question": question,
        "slug": "",
        "url": market.get("url") or "",
        "token": market.get("token"),
        "midpoint": midpoint,
        "snapshot": doc,
    }


def read_swarm_and_solo(path: Path) -> tuple[float, float]:
    finals: list[float] = []
    solos: list[float] = []
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            if not line.strip():
                continue
            row = json.loads(line)
            final = row.get("final") or {}
            solo = row.get("solo") or {}
            if "p" not in final or "p" not in solo:
                raise EvalError("agents.jsonl is missing swarm final or solo review votes")
            finals.append(percent_to_unit(final["p"]))
            solos.append(percent_to_unit(solo["p"]))
    if not finals:
        raise EvalError("agents.jsonl has no swarm votes")
    return sum(finals) / len(finals), sum(solos) / len(solos)


def token_total(usage: dict) -> int:
    return int(usage.get("prompt_tokens") or 0) + int(usage.get("completion_tokens") or 0)


def sample_loopback_model(prompt: str, budget_left: int, *, base_url: str, timeout_s: int) -> dict:
    require_loopback_model_url(base_url)
    body = json.dumps(
        {
            "model": os.getenv("SPOOL_MODEL", "loopback"),
            "temperature": 0.65,
            "max_tokens": min(198, max(16, budget_left)),
            "messages": [
                {
                    "role": "system",
                    "content": "Return JSON {\"p\": <integer 0-100>, \"text\": <short reason>}.",
                },
                {"role": "user", "content": prompt},
            ],
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        base_url.rstrip("/") + "/chat/completions",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise EvalError(f"Loopback baseline model call failed: {exc}") from exc
    usage = payload.get("usage") or {}
    text = (((payload.get("choices") or [{}])[0].get("message") or {}).get("content")) or ""
    parsed = json.loads(text) if text.strip().startswith("{") else {}
    p = parsed.get("p")
    if type(p) is not int or not 0 <= p <= 100:
        raise EvalError("Baseline model did not return an integer p in 0-100")
    tokens = token_total(usage) or max(1, len(text.split()))
    return {"p": p, "tokens": tokens, "text": parsed.get("text") or text}


def run_matched_compute(
    *,
    question: str,
    midpoint: Optional[float],
    token_budget: int,
    base_url: str,
    timeout_s: int,
    sampler=None,
) -> dict:
    if token_budget <= 0:
        raise EvalError("Matched-compute baseline needs the swarm token budget")
    require_loopback_model_url(base_url)
    ask = sampler or sample_loopback_model
    prompt = (
        f"{question}\nPolymarket midpoint {midpoint if midpoint is not None else 'unknown'}. "
        "Give a YES probability from 0 to 100."
    )
    started = time.monotonic()
    samples: list[int] = []
    used = 0
    # Self-consistency samples until the swarm token budget is spent.
    while used < token_budget:
        row = ask(prompt, token_budget - used, base_url=base_url, timeout_s=timeout_s)
        samples.append(int(row["p"]))
        used += int(row["tokens"])
        if len(samples) > 256:
            break
    if not samples:
        raise EvalError("Matched-compute baseline produced no samples")
    probability = percent_to_unit(sum(samples) / len(samples))
    return {
        "probability": probability,
        "samples": samples,
        "tokens": used,
        "token_budget": token_budget,
        "runtime_s": round(time.monotonic() - started, 3),
    }


def third_party_environment() -> dict[str, str]:
    return {name: os.environ[name] for name in _THIRD_PARTY_ENV_ALLOWLIST if name in os.environ}


def spool_environment(spool_dir: Path, base_url: str) -> dict[str, str]:
    env = third_party_environment()
    env["PYTHONPATH"] = str(spool_dir) + os.pathsep + os.environ.get("PYTHONPATH", "")
    env["VLLM_BASE_URL"] = base_url
    return env


def run_spool(
    *,
    spool_dir: Path,
    out_dir: Path,
    snapshot: Optional[Path],
    link: str,
    agents: int,
    slots: int,
    question: str,
    notes: str,
    timeout_s: int,
    backend: str,
    python: Optional[str] = None,
) -> dict:
    verify_spool_checkout(spool_dir)
    base_url = require_loopback_model_url(os.environ.get("VLLM_BASE_URL", ""))
    run_dir = out_dir / "spool-run"
    if run_dir.exists():
        raise EvalError(f"Spool output already exists: {run_dir}")
    cmd = spool_command(
        spool_dir=spool_dir,
        out_dir=run_dir,
        snapshot=snapshot,
        agents=agents,
        slots=slots,
        question=question,
        notes=notes,
        python=python or sys.executable,
        link=link,
        backend=backend,
    )
    started = time.monotonic()
    try:
        completed = subprocess.run(
            cmd,
            cwd=str(spool_dir),
            env=spool_environment(spool_dir, base_url),
            timeout=timeout_s,
            check=False,
            capture_output=True,  # pragma: allowlist secret
            text=True,  # pragma: allowlist secret
        )
    except subprocess.TimeoutExpired as exc:
        raise EvalError(f"Spool inference timed out after {timeout_s}s") from exc
    if completed.returncode != 0:
        raise EvalError(completed.stderr.strip() or "Spool inference failed")
    return {
        "run_dir": str(run_dir),
        "runtime_s": round(time.monotonic() - started, 3),
        "stdout": completed.stdout,
    }


def _load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def score_run(run_dir: Path, outcomes_path: Path) -> dict:
    outcomes = _load_json(outcomes_path)
    capture = _load_json(run_dir / "capture.json")
    markets = capture.get("markets") or []
    if not markets:
        raise EvalError("capture.json has no markets to score")
    market = markets[0]
    market_id = str(market.get("id") or "")
    if market_id not in outcomes and market.get("url") not in outcomes:
        raise EvalError(f"No resolved outcome for market {market_id}")
    outcome = outcomes.get(market_id, outcomes.get(market.get("url")))
    agents_path = run_dir / "agents.jsonl"
    if not agents_path.is_file():
        agents_path = run_dir / "spool-run" / "agents.jsonl"
    swarm, solo = read_swarm_and_solo(agents_path)
    meta_path = run_dir / "metadata.json"
    if not meta_path.is_file():
        meta_path = run_dir / "spool-run" / "metadata.json"
    metadata = _load_json(meta_path) if meta_path.is_file() else {}
    baseline_path = run_dir / "baseline.json"
    if not baseline_path.is_file():
        raise EvalError("Matched-compute baseline.json is required for scoring")
    baseline = _load_json(baseline_path)
    midpoint = midpoint_to_probability(market.get("midpoint"))
    if midpoint is None:
        raise EvalError("Polymarket midpoint missing from capture")
    report = {
        "market_id": market_id,
        "outcome": outcome,
        "probabilities": {
            "swarm": swarm,
            "solo": solo,
            "matched_compute": float(baseline["probability"]),
            "polymarket": midpoint,
        },
        "brier": {
            "swarm": brier_score(swarm, outcome),
            "solo": brier_score(solo, outcome),
            "matched_compute": brier_score(float(baseline["probability"]), outcome),
            "polymarket": brier_score(midpoint, outcome),
        },
        "runtime_s": {
            "swarm": metadata.get("clock_s"),
            "solo": metadata.get("clock_s"),
            "matched_compute": baseline.get("runtime_s"),
            "polymarket": 0,
        },
        "tokens": {
            "swarm": token_total(metadata.get("usage") or {}),
            "solo": token_total(metadata.get("usage") or {}),
            "matched_compute": baseline.get("tokens"),
            "polymarket": 0,
        },
    }
    (run_dir / "score.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def write_capture(out_dir: Path, markets: list[dict], snapshot_src: Optional[Path] = None) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)  # pragma: allowlist secret
    payload = {
        "mode": "dry-run",
        "inference": False,
        "pinned_commit": PINNED_COMMIT,
        "markets": markets,
    }
    (out_dir / "capture.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    if snapshot_src is not None:
        (out_dir / "snapshot.json").write_bytes(snapshot_src.read_bytes())
    elif markets and markets[0].get("snapshot"):
        (out_dir / "snapshot.json").write_text(
            json.dumps(markets[0]["snapshot"], indent=2) + "\n", encoding="utf-8"
        )
    return payload


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, help="Private output directory outside the repo")  # pragma: allowlist secret
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--discover", action="store_true", help="Discover candidate markets via PolymarketClient")  # pragma: allowlist secret
    source.add_argument("--link", default="", help="Explicit Polymarket market link")
    source.add_argument("--snapshot", type=Path, help="Saved Spool snapshot JSON")
    parser.add_argument("--question", default="")
    parser.add_argument("--notes", default="")
    parser.add_argument("--agents", type=int, default=DEFAULT_AGENTS)
    parser.add_argument("--slots", type=int, default=DEFAULT_SLOTS)
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT_S)
    parser.add_argument("--backend", choices=("llama", "vllm"), default="llama")
    parser.add_argument("--spool-dir", default=os.getenv("SPOOL_DIR", ""))
    parser.add_argument("--infer", action="store_true", help="Required to run Spool inference")  # pragma: allowlist secret
    parser.add_argument("--score", action="store_true", help="Score saved results against resolved outcomes")  # pragma: allowlist secret
    parser.add_argument("--outcomes", type=Path, help="JSON map of market id or URL to 0/1")
    args = parser.parse_args(argv)
    try:
        validate_agents(args.agents)
        validate_slots(args.slots)
        if args.question:
            validate_question(args.question)
        validate_notes(args.notes)
    except EvalError as exc:
        parser.error(str(exc))
    return args


def main(argv: Optional[list[str]] = None) -> int:
    try:
        args = parse_args(argv)
        out_dir = resolve_out_dir(args.out)
        if args.score:
            if not args.outcomes:
                raise EvalError("--score requires --outcomes")
            report = score_run(out_dir, args.outcomes)
            print(json.dumps(report, indent=2))
            return 0

        markets: list[dict] = []
        snapshot_path: Optional[Path] = None
        link = args.link
        if args.snapshot:
            loaded = load_snapshot(args.snapshot)
            markets = [{k: v for k, v in loaded.items() if k != "snapshot"}]
            snapshot_path = args.snapshot
            link = loaded.get("url") or ""
        else:
            with PolymarketClient() as client:
                if args.link:
                    markets = [resolve_link(client, args.link)]
                else:
                    markets = discover_markets(client)
            if not markets:
                raise EvalError("No candidate markets found")

        write_capture(out_dir, markets, snapshot_src=snapshot_path)
        if not args.infer:
            print(json.dumps({"mode": "dry-run", "out": str(out_dir), "markets": len(markets)}))
            return 0

        if not args.spool_dir:
            raise EvalError("Pass --spool-dir or set SPOOL_DIR to the pinned Spool checkout")
        spool_dir = Path(args.spool_dir)
        verify_spool_checkout(spool_dir)
        question = validate_question(args.question or markets[0]["question"])
        notes = validate_notes(args.notes)
        snap = out_dir / "snapshot.json"
        infer_snapshot = snap if snap.is_file() else None
        run_spool(
            spool_dir=spool_dir,
            out_dir=out_dir,
            snapshot=infer_snapshot,
            link="" if infer_snapshot else link,
            agents=args.agents,
            slots=args.slots,
            question=question,
            notes=notes,
            timeout_s=args.timeout,
            backend=args.backend,
        )
        meta = _load_json(out_dir / "spool-run" / "metadata.json")
        budget = token_total(meta.get("usage") or {})
        baseline = run_matched_compute(
            question=question,
            midpoint=markets[0].get("midpoint"),
            token_budget=budget,
            base_url=os.environ.get("VLLM_BASE_URL", ""),
            timeout_s=args.timeout,
        )
        (out_dir / "baseline.json").write_text(json.dumps(baseline, indent=2) + "\n", encoding="utf-8")
        capture = _load_json(out_dir / "capture.json")
        capture["mode"] = "infer"
        capture["inference"] = True  # pragma: allowlist secret
        (out_dir / "capture.json").write_text(json.dumps(capture, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({"mode": "infer", "out": str(out_dir), "token_budget": budget}))
        return 0
    except EvalError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except SystemExit:
        raise
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
