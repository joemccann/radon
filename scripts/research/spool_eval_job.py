#!/usr/bin/env python3
"""Scheduled Spool evaluation job for the Radon app host.

Scores saved forecasts whose markets have settled, then runs capture, inference
and the matched-compute baseline on newly discovered markets. Starts a loopback llama.cpp server only for the duration of the run.
Does not trade, size, or call the model gateway.
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional

_SCRIPT_DIR = Path(__file__).resolve().parent
_SCRIPTS_DIR = _SCRIPT_DIR.parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from clients.polymarket_client import PolymarketClient  # noqa: E402

from research import spool_eval as se  # noqa: E402

PINNED_COMMIT = se.PINNED_COMMIT
DEFAULT_OUT = Path("/var/lib/radon/spool-eval")
DEFAULT_SPOOL = Path("/var/lib/radon/spool")
DEFAULT_MODEL = Path("/var/lib/radon/spool-eval/models/Qwen3.5-2B-Q4_K_M.gguf")
LLAMA_HOST = "127.0.0.1"  # pragma: allowlist secret
LLAMA_PORT = 8361
LLAMA_CONTEXT = 8192
LLAMA_THREADS = 1
# Match Spool --slots. llama.cpp's -np -1 sizes slots from host RAM, and those
# slots are charged to the oneshot cgroup (MemoryMax=2G), not to MemAvailable.
LLAMA_PARALLEL = 2
# b13774 --cache-ram default is 8192 MiB. That prompt cache grows for the whole
# swarm and is charged to the same cgroup. 128 MiB keeps a shared rules prefix
# and still leaves the documented 1.28 GiB model plus process headroom under 2G.
LLAMA_CACHE_RAM_MIB = 128
MIN_DISK_BYTES = 4 * 1024 * 1024 * 1024
MIN_RAM_BYTES = 2560 * 1024 * 1024
NEXT_HOUR_UTC = 6
NEXT_MINUTE_UTC = 20
# Gamma leaves the UMA status empty on markets settled without a UMA vote.
CONFIRMED_UMA_STATUSES = (None, "", "resolved")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _now_iso() -> str:
    return _now().isoformat().replace("+00:00", "Z")


def next_run_at(now: Optional[datetime] = None) -> str:
    current = now or _now()
    candidate = current.replace(hour=NEXT_HOUR_UTC, minute=NEXT_MINUTE_UTC, second=0, microsecond=0)
    if candidate <= current:
        candidate = candidate + timedelta(days=1)
    return candidate.isoformat().replace("+00:00", "Z")


def mem_available_bytes(meminfo: str) -> int:
    for line in meminfo.splitlines():
        if line.startswith("MemAvailable:"):
            parts = line.split()
            return int(parts[1]) * 1024
    return 0


def preflight(
    *,
    disk_path: Path,
    model_path: Path,
    disk_usage: Callable[[str], Any] = shutil.disk_usage,
    meminfo_text: Optional[str] = None,
) -> Optional[str]:
    usage = disk_usage(str(disk_path))
    if usage.free < MIN_DISK_BYTES:
        return f"skip: free disk {usage.free} is below {MIN_DISK_BYTES}"
    text = meminfo_text if meminfo_text is not None else Path("/proc/meminfo").read_text(encoding="utf-8")
    available = mem_available_bytes(text)
    if available < MIN_RAM_BYTES:
        return f"skip: available RAM {available} is below {MIN_RAM_BYTES}"
    if not model_path.is_file():
        return f"skip: model file missing at {model_path}"
    return None


def write_status(out_dir: Path, **fields: Any) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)  # pragma: allowlist secret
    payload = {
        "last_run_at": _now_iso(),
        "next_run_at": next_run_at(),
        "state": fields.get("state", "ok"),
        "error": fields.get("error"),
        "counts": fields.get("counts"),
        "detail": fields.get("detail"),
    }
    (out_dir / "status.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return payload


def record_health(state: str, error: Optional[dict] = None) -> None:
    try:
        from db.writer import record_service_health
    except Exception:
        return
    try:
        record_service_health("spool-eval", state, error=error)
    except Exception:
        return


def parse_jsonish(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return value
    return value


def resolved_outcome(market: dict) -> Optional[int]:
    if not market.get("closed"):
        return None
    if market.get("umaResolutionStatus") not in CONFIRMED_UMA_STATUSES:
        return None
    outcomes = parse_jsonish(market.get("outcomes"))
    prices = parse_jsonish(market.get("outcomePrices") or market.get("outcome_prices"))
    if not isinstance(outcomes, list) or not isinstance(prices, list) or "Yes" not in outcomes:
        return None
    try:
        yes = float(prices[outcomes.index("Yes")])
    except (TypeError, ValueError, IndexError):
        return None
    if yes >= 0.99:
        return 1
    if yes <= 0.01:
        return 0
    return None


def market_dir(root: Path, market_id: str) -> Path:
    safe = "".join(ch for ch in market_id if ch.isalnum() or ch in "-_")
    if not safe:
        raise se.EvalError("market id is empty")
    return root / safe


def _timestamp(value: Any) -> Optional[datetime]:
    try:
        parsed = datetime.fromisoformat(str(value or ""))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def require_pre_close_forecast(dest: Path, live: dict) -> None:
    """Refuse a forecast that could have seen the answer.

    Settlement (closedTime) can trail the market's end by days, and an early
    resolution can precede it, so the earlier of the two is the cutoff.
    """
    baseline_path = dest / "baseline.json"
    if not baseline_path.is_file():
        raise se.EvalError("Market settled without a complete forecast")
    baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
    completed = _timestamp(baseline.get("completed_at"))
    if completed is None:
        raise se.EvalError("Saved forecast has no completion time")
    ends = [ts for ts in (_timestamp(live.get("endDate")), _timestamp(live.get("closedTime"))) if ts]
    if not ends:
        raise se.EvalError("Settled market has no end time")
    if completed >= min(ends):
        raise se.EvalError("Forecast finished after the market ended")


def score_if_settled(dest: Path, market_id: str, client: PolymarketClient) -> bool:
    live = client.get_market(market_id)  # pragma: allowlist secret
    outcome = resolved_outcome(live)  # pragma: allowlist secret
    if outcome is None:
        return False
    require_pre_close_forecast(dest, live)
    outcomes_path = dest / "outcomes.json"
    outcomes_path.write_text(json.dumps({market_id: outcome}) + "\n", encoding="utf-8")
    se.score_run(dest, outcomes_path)
    return True


def saved_market_dirs(root: Path) -> list[Path]:
    return sorted(path.parent for path in root.glob("*/capture.json"))


def reconcile_saved(root: Path, client: PolymarketClient) -> list[dict]:
    """Score every saved, unscored market that has settled, without inference.

    Discovery lists open markets only, so a market that settles between runs is
    reachable only through its saved ID.
    """
    rows = []
    for dest in saved_market_dirs(root):
        if (dest / "score.json").is_file():
            continue
        try:
            capture = json.loads((dest / "capture.json").read_text(encoding="utf-8"))
            market_id = str(capture["markets"][0]["id"])
            state = "scored" if score_if_settled(dest, market_id, client) else "pending"
            rows.append({"id": dest.name, "state": state})
        except Exception as exc:
            rows.append({"id": dest.name, "state": "error", "error": str(exc)})
    return rows


def count_saved(root: Path, error_ids: set[str]) -> dict:
    """captured = scored + pending + error, over every saved market."""
    saved = saved_market_dirs(root)
    unscored = [dest.name for dest in saved if not (dest / "score.json").is_file()]
    errors = sum(name in error_ids for name in unscored)
    return {
        "captured": len(saved),
        "scored": len(saved) - len(unscored),
        "pending": len(unscored) - errors,
        "error": errors,
    }


def run_market(
    *,
    root: Path,
    market: dict,
    client: PolymarketClient,
    spool_dir: Path,
    infer: bool,
) -> str:
    market_id = str(market.get("id") or "")
    dest = market_dir(root, market_id)
    if (dest / "score.json").is_file():
        return "skipped"
    dest.mkdir(parents=True, exist_ok=True)  # pragma: allowlist secret
    if not (dest / "capture.json").is_file():
        se.write_capture(
            dest,
            [market],
            mode="infer" if infer else "dry-run",
            inference=infer,  # pragma: allowlist secret
        )
    if infer and not (dest / "spool-run" / "agents.jsonl").is_file():
        question = se.validate_question(str(market.get("question") or ""))
        se.run_spool(
            spool_dir=spool_dir,
            out_dir=dest,
            snapshot=dest / "snapshot.json" if (dest / "snapshot.json").is_file() else None,
            link=str(market.get("url") or ""),
            agents=16,
            slots=LLAMA_PARALLEL,
            question=question,
            notes="",
            timeout_s=se.DEFAULT_TIMEOUT_S,
            backend="llama",
        )
        capture_path = dest / "capture.json"
        if capture_path.is_file():
            capture = json.loads(capture_path.read_text(encoding="utf-8"))
            capture["mode"] = "infer"
            capture["inference"] = True  # pragma: allowlist secret
            capture_path.write_text(json.dumps(capture, indent=2) + "\n", encoding="utf-8")
    if infer and (dest / "spool-run" / "metadata.json").is_file() and not (dest / "baseline.json").is_file():
        meta = json.loads((dest / "spool-run" / "metadata.json").read_text(encoding="utf-8"))
        baseline = se.run_matched_compute(
            question=str(market.get("question") or ""),
            midpoint=market.get("midpoint"),
            token_budget=se.token_total(meta.get("usage") or {}),
            base_url=os.environ.get("VLLM_BASE_URL", f"http://{LLAMA_HOST}:{LLAMA_PORT}/v1"),
            timeout_s=se.DEFAULT_TIMEOUT_S,
        )
        baseline["completed_at"] = _now_iso()
        (dest / "baseline.json").write_text(json.dumps(baseline, indent=2) + "\n", encoding="utf-8")
    if (dest / "baseline.json").is_file() and not (dest / "score.json").is_file():
        return "scored" if score_if_settled(dest, market_id, client) else "inferred"
    if (dest / "score.json").is_file():
        return "scored"
    return "captured"


def wait_for_llama(url: str, timeout_s: int = 60) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as resp:
                if resp.status == 200:
                    return
        except Exception:
            time.sleep(0.5)
    raise se.EvalError("llama.cpp server did not become ready")


def llama_server_command(model_path: Path, llama_bin: str) -> list[str]:
    """Argv that stays inside the oneshot MemoryMax.

    Host MemAvailable is the preflight signal. It is not the cgroup limit.
    --fit off stops llama.cpp from expanding unset sizes to host device memory.
    --cache-ram and -np replace the 8192 MiB / auto-slot defaults.
    """
    return [
        llama_bin,
        "-m",
        str(model_path),
        "--host",
        LLAMA_HOST,
        "--port",
        str(LLAMA_PORT),
        "-c",
        str(LLAMA_CONTEXT),
        "-t",
        str(LLAMA_THREADS),
        "--fit",
        "off",
        "-np",
        str(LLAMA_PARALLEL),
        "--cache-ram",
        str(LLAMA_CACHE_RAM_MIB),
    ]


def start_llama(model_path: Path, llama_bin: str) -> subprocess.Popen:
    return subprocess.Popen(
        llama_server_command(model_path, llama_bin),
        env=se.third_party_environment(),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def stop_llama(proc: Optional[subprocess.Popen]) -> None:
    if proc is None or proc.poll() is not None:
        return
    proc.send_signal(signal.SIGTERM)
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()


def run_job(
    *,
    out_dir: Path,
    spool_dir: Path,
    model_path: Path,
    llama_bin: str,
    client: Optional[PolymarketClient] = None,
    start_server: bool = True,  # pragma: allowlist secret
) -> dict:
    out_dir = se.resolve_out_dir(out_dir)
    proc = None
    own_client = client is None
    client = client or PolymarketClient()
    reconciled: list[dict] = []
    results: list[dict] = []

    def report(state: str, error: Optional[str] = None) -> dict:
        error_ids = {str(row["id"]) for row in reconciled + results if row["state"] == "error"}
        return write_status(
            out_dir,
            state=state,
            error=error,
            counts=count_saved(out_dir, error_ids),
            detail={"reconciled": reconciled, "markets": results},
        )

    try:
        reconciled.extend(reconcile_saved(out_dir, client))
        reason = preflight(disk_path=out_dir if out_dir.exists() else out_dir.parent, model_path=model_path)
        if reason:
            status = report("skipped", reason)
            record_health("ok", error={"message": reason})
            return status
        se.verify_spool_checkout(spool_dir)
        markets = se.discover_markets(client, limit=8)
        if start_server and markets:
            proc = start_llama(model_path, llama_bin)
            os.environ["VLLM_BASE_URL"] = f"http://{LLAMA_HOST}:{LLAMA_PORT}/v1"
            wait_for_llama(f"http://{LLAMA_HOST}:{LLAMA_PORT}/health")
        succeeded = 0
        for market in markets:
            try:
                state = run_market(
                    root=out_dir,
                    market=market,
                    client=client,
                    spool_dir=spool_dir,
                    infer=True,  # pragma: allowlist secret
                )
            except Exception as exc:
                results.append({"id": market.get("id"), "state": "error", "error": str(exc)})
                continue
            results.append({"id": market.get("id"), "state": state})
            if state in {"inferred", "scored", "skipped", "captured"}:
                succeeded += 1
        newly_scored = any(row["state"] == "scored" for row in reconciled)
        if succeeded == 0 and (markets or not newly_scored):
            message = "no market succeeded"
            report("error", message)
            record_health("error", error={"message": message})
            raise se.EvalError(message)
        status = report("ok")
        record_health("ok")
        return status
    except se.EvalError as exc:
        if str(exc) != "no market succeeded":
            report("error", str(exc))
            record_health("error", error={"message": str(exc)})
        raise
    except Exception as exc:
        report("error", str(exc))
        record_health("error", error={"message": str(exc)})
        raise
    finally:
        stop_llama(proc)
        if own_client:
            client.close()


def main(argv: Optional[list[str]] = None) -> int:
    out_dir = Path(os.environ.get("SPOOL_EVAL_DIR", str(DEFAULT_OUT)))
    spool_dir = Path(os.environ.get("SPOOL_DIR", str(DEFAULT_SPOOL)))
    model_path = Path(os.environ.get("SPOOL_MODEL_PATH", str(DEFAULT_MODEL)))
    llama_bin = os.environ.get("LLAMA_SERVER_BIN", "/usr/local/lib/llama.cpp-b13774/llama-server")  # pragma: allowlist secret
    try:
        status = run_job(out_dir=out_dir, spool_dir=spool_dir, model_path=model_path, llama_bin=llama_bin)
        print(json.dumps(status))
        return 0
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
