"""Gemini Decision 2 classification overlay for MarketDesk admission.

Cheap skips (empty source, duplicates) happen before this module is called.
Missing key, kill switch, daily cap, timeouts, and API errors return empty
answers so the existing identify / equity_admission path keeps running.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo
import hashlib
import os
import time

from model_gateway.client import GatewayError, request as gateway_request
from research import publishers
from utils.atomic_io import atomic_save, verified_load

MODEL = "gemini-decision-2"
QUESTIONS_VERSION = 2
CACHE_NAME = "gemini_decisions.json"
SPEND_NAME = "gemini_decisions_spend.json"
PDF_PAGES = 2
DEFAULT_DAILY_USD = 1.0
PRICE_PER_MILLION = 0.10
# Conservative charge when usage is missing or the call failed, and the
# remaining-budget check before a call so a crossing request cannot blow the cap.
CONSERVATIVE_USD = 0.002
MAX_ATTEMPTS = 3
BACKOFF_S = (0.5, 1.0, 2.0)
HTTP_TIMEOUT_MS = 15_000
SDK_RETRY_ATTEMPTS = 1
DOC_BUDGET_S = 20.0
CYCLE_BUDGET_S = 60.0
FAIL_TTL_S = 3600
CACHE_MAX = 500
# Trial (12 published Dec 14 PDFs, full file inline): mean 12,145 input tokens,
# $0.00121/PDF. Mean 6.7 pages, so a 2-page slice is an estimated ~3,626 tokens
# (~70% cheaper) while letterhead still sits on page 1. Article-first
# MarketDesk admission sends extracted text, not PDF bytes.
NY = ZoneInfo("America/New_York")
PUBLISHER_CONFIDENCE = 0.7
NAMED_COMPANY_P = 0.5
SKIP_EQUITY_CONFIDENCE = 0.7
MACRO_SCOPES = frozenset({
    "macro_rates_fx_credit",
    "strategy_flows_positioning",
    "other",
})
RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})

SCOPE_OPTIONS = {
    "single_company": "Mainly about one named company or its stock (initiation, rating, price target, earnings, estimates).",
    "multi_company_sector": "Equity research covering several companies or a sector/industry, with stock calls on named companies.",
    "macro_rates_fx_credit": "Macroeconomics, central banks, rates, FX, sovereign or credit markets, commodities.",
    "strategy_flows_positioning": "Cross-asset or equity strategy, flows, positioning, market colour, thematic outlook.",
    "other": "Something else (calendar, conference agenda, digest of links, non-research).",
}
WORTH_LEVELS = [
    "Not worth posting: boilerplate, calendar, agenda, link digest, empty or unreadable document.",
    "Low value: routine data recap or duplicate with little new analysis.",
    "Useful: substantive research a markets reader would want in the feed.",
    "High value: clear actionable call, initiation, or major macro/strategy view.",
]

_sleep = time.sleep
_now = time.monotonic
_wall = time.time
_gateway_request = gateway_request
_cycle_t0 = 0.0


@dataclass
class Mapped:
    publisher: str | None = None
    skip_equity: bool = False
    scope: str | None = None
    about_named_company: float | None = None
    publish_worthy: float | None = None
    subject_ticker: str | None = None


@dataclass
class Result:
    answers: dict = field(default_factory=dict)
    audit: dict = field(default_factory=dict)
    mapped: Mapped | None = None
    calls: int = 0
    cached: bool = False
    skipped: str | None = None


def reset_cycle() -> None:
    """Clear the per-cycle clock. The first Gemini-eligible doc starts it."""
    global _cycle_t0
    _cycle_t0 = 0.0


def begin_cycle() -> None:
    """Back-compat alias used by older call sites. Prefer reset_cycle()."""
    reset_cycle()


def _start_cycle_if_needed() -> None:
    global _cycle_t0
    if not _cycle_t0:
        _cycle_t0 = _now()


def enabled(env: Any | None = None) -> str | None:
    """Skip reason, or None when a call is allowed."""
    env = env if env is not None else os.environ
    flag = str(env.get("RADON_GEMINI_DECISIONS", "on") or "on").strip().lower()
    if flag in {"off", "0", "false", "no"}:
        return "kill_switch"
    return None


def daily_cap_usd(env: Any | None = None) -> float | None:
    env = env if env is not None else os.environ
    raw = env.get("RADON_GEMINI_DECISIONS_DAILY_USD")
    if raw is None or str(raw).strip() == "":
        return DEFAULT_DAILY_USD
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_DAILY_USD
    return None if value <= 0 else value


def publisher_options() -> dict[str, str]:
    opts = {}
    for firm in publishers.PUBLISHERS:
        aliases = f" (aliases: {', '.join(firm.aliases[:4])})" if firm.aliases else ""
        opts[firm.canonical] = "Published by " + firm.canonical + aliases
    opts["other"] = "Published by a firm not listed above, or the publisher cannot be determined from the document."
    return opts


def build_questions() -> dict:
    return {
        "publisher": {
            "type": "choice",
            "instructions": "Which firm published this research document? Use the letterhead, logo text, disclaimers and analyst affiliations. The subject company of the note is not the publisher.",
            "criteria": publisher_options(),
        },
        "publisher_identifiable": {
            "type": "noul",
            "instructions": "Does the document identify the firm that published it (letterhead, logo, disclaimer, analyst emails)?",
        },
        "about_named_company": {
            "type": "noul",
            "instructions": "Is this document mainly about one or more specific named companies or their stocks?",
            "criteria": {
                "t" "rue_description": "The note's main subject is a named company or a set of named companies as equity investments.",
                "false_description": "The note is mainly about macro, rates, FX, credit, commodities, sectors in aggregate, strategy or flows; companies appear only as examples.",
            },
        },
        "scope": {
            "type": "choice",
            "instructions": "What is the overall scope of this research document?",
            "criteria": SCOPE_OPTIONS,
        },
        "publish_worthy": {
            "type": "score",
            "instructions": "How worthwhile is this document for a markets research feed?",
            "criteria": WORTH_LEVELS,
        },
    }


def first_pages_pdf(data: bytes, pages: int = PDF_PAGES) -> tuple[bytes, int]:
    """Return a PDF of the first `pages` and the original page count.

    On any failure return empty bytes so the caller sends extracted text instead
    of the full file.
    """
    src = None
    dst = None
    try:
        import io
        import pypdfium2 as pdfium
        src = pdfium.PdfDocument(data)
        total = len(src)
        n = min(max(pages, 1), total)
        if n >= total:
            return data, total
        dst = pdfium.PdfDocument.new()
        dst.import_pages(src, list(range(n)))
        buf = io.BytesIO()
        dst.save(buf)
        return buf.getvalue(), total
    except Exception:
        return b"", 0
    finally:
        for doc in (dst, src):
            if doc is None:
                continue
            try:
                doc.close()
            except Exception:
                pass


def build_input(*, title: str, file_name: str, excerpt: str, pages: dict | None,
                pdf_bytes: bytes | None) -> tuple[list[dict], str, str]:
    header = f"File name: {file_name or ''}\nTitle: {title or ''}\n"
    if pdf_bytes and pdf_bytes.lstrip()[:4] == b"%PDF":
        sliced, total = first_pages_pdf(pdf_bytes, PDF_PAGES)
        if sliced:
            import base64
            payload = [
                {"type": "text", "text": header},
                {"type": "document", "data": base64.b64encode(sliced).decode(), "mime_type": "application/pdf"},
            ]
            kind = "pdf" if total and total <= PDF_PAGES else "pdf2"
            return payload, kind, hashlib.sha256(pdf_bytes).hexdigest()
    text = header + "Excerpt:\n" + (excerpt or "")
    for number in sorted(pages or {})[:2]:
        text += f"\nPage {number}:\n{pages[number]}"
    digest = hashlib.sha256(text.encode()).hexdigest()
    return [{"type": "text", "text": text}], "text", digest


def cost_usd(input_tokens: int) -> float:
    return round(input_tokens * PRICE_PER_MILLION / 1_000_000, 8)


def _offered(questions: dict, name: str) -> frozenset[str]:
    """The option keys a choice question offered. Empty when it was never asked."""
    question = questions.get(name)
    criteria = question.get("criteria") if isinstance(question, dict) else None
    return frozenset(criteria) if isinstance(criteria, dict) else frozenset()


def map_answers(answers: dict) -> Mapped:
    """Turn typed Decision answers into publisher overlay and skip_equity."""
    mapped = Mapped()
    if not answers:
        return mapped
    questions = build_questions()
    identifiable = _noul(answers.get("publisher_identifiable"))
    choice = _choice(answers.get("publisher"), _offered(questions, "publisher"))
    conf = _confidence(answers.get("publisher"))
    if identifiable is not None and identifiable >= NAMED_COMPANY_P and choice and choice != "other" and conf >= PUBLISHER_CONFIDENCE:
        mapped.publisher = choice
    about_answer = answers.get("about_named_company")
    mapped.about_named_company = _noul(about_answer)
    scope_offered = _offered(questions, "scope")
    scope_answer = answers.get("scope")
    mapped.scope = _choice(scope_answer, scope_offered)
    mapped.publish_worthy = _score(answers.get("publish_worthy"))
    ticker = _choice(answers.get("subject_ticker"), _offered(questions, "subject_ticker"))
    mapped.subject_ticker = None if ticker in (None, "other") else ticker
    about = mapped.about_named_company
    about_conf = _confidence(about_answer)
    # A missing scope still skips. A choice the question did not offer must
    # not: that None is a rejection, and the equity regex is the fail-closed path.
    scope_permits_skip = mapped.scope in MACRO_SCOPES or (
        mapped.scope is None and not _rejected_choice(scope_answer, scope_offered)
    )
    if (about is not None and about < NAMED_COMPANY_P and about_conf >= SKIP_EQUITY_CONFIDENCE
            and scope_permits_skip):
        mapped.skip_equity = bool(1)
    return mapped


def classify(*, title: str = "", file_name: str = "", excerpt: str = "", pages: dict | None = None,
             identity: Any = None, pdf_bytes: bytes | None = None, content_hash: str | None = None,
             root, env: Any | None = None) -> Result:
    audit: dict[str, Any] = {"model": MODEL}
    try:
        return _classify(title=title, file_name=file_name, excerpt=excerpt, pages=pages,
                         identity=identity, pdf_bytes=pdf_bytes, content_hash=content_hash,
                         root=root, env=env, audit=audit)
    except Exception as exc:  # noqa: BLE001 - cache/input/API must never fail the article
        return Result(audit={**audit, "skipped": "error", "error": type(exc).__name__}, skipped="error")


def _classify(*, title, file_name, excerpt, pages, identity, pdf_bytes, content_hash, root, env, audit) -> Result:
    env = env if env is not None else os.environ
    skip = enabled(env)
    if skip:
        return Result(audit={**audit, "skipped": skip}, skipped=skip)
    if pdf_bytes and pdf_bytes.lstrip()[:4] != b"%PDF":
        return Result(audit={**audit, "skipped": "not_pdf"}, skipped="not_pdf")
    _start_cycle_if_needed()
    if _budget_left(_now()) <= 0:
        return Result(audit={**audit, "skipped": "budget"}, skipped="budget")
    try:
        payload, kind, digest = build_input(title=title, file_name=file_name, excerpt=excerpt,
                                            pages=pages, pdf_bytes=pdf_bytes)
    except Exception as exc:  # noqa: BLE001
        return Result(audit={**audit, "skipped": "error", "error": type(exc).__name__}, skipped="error")
    sha = (hashlib.sha256(pdf_bytes).hexdigest() if pdf_bytes else None) or content_hash or digest
    key = _cache_key(sha)
    audit.update(input=kind, sha256=sha)
    cache = _load_cache(root)
    cached = cache.get(key) if isinstance(cache.get(key), dict) else None
    if cached:
        until = float(cached.get("until") or 0)
        if cached.get("failed") and until > _wall():
            return Result(audit={**audit, "skipped": "recent_error", "cached": bool(1)},
                          skipped="recent_error", cached=bool(1))
        if cached.get("answers"):
            answers = cached["answers"]
            usage = cached.get("usage") or {}
            tokens = int(usage.get("total_input_tokens") or 0)
            mapped = map_answers(answers)
            audit.update(_audit_from(mapped), cached=bool(1), calls=0,
                         input_tokens=tokens, cost_usd=0.0)
            return Result(answers=answers, audit=audit, mapped=mapped, cached=bool(1))
    cap = daily_cap_usd(env)
    spend = _load_spend(root)
    if spend is None:
        return Result(audit={**audit, "skipped": "cap", "spent_today": "corrupt",
                             "spend_corrupt": bool(1)}, skipped="cap")
    spent = float(spend.get("cost_usd") or 0)
    if cap is not None and spent + CONSERVATIVE_USD > cap:
        return Result(audit={**audit, "skipped": "cap", "spent_today": spent}, skipped="cap")
    questions = build_questions()
    try:
        response, calls = _call(payload, questions)
    except GatewayError as exc:
        calls = int(getattr(exc, "attempts", 0) or 0) or 1
        reason = "missing_key" if exc.code == "missing_credentials" else "error"
        _remember_failure(root, key, spend)
        return Result(audit={**audit, "skipped": reason, "error": exc.code, "calls": calls},
                      skipped=reason, calls=calls)
    except Exception as exc:  # noqa: BLE001 - any API failure falls back; never crash admission
        calls = int(getattr(exc, "attempts", 0) or 0) or 1
        _remember_failure(root, key, spend)
        return Result(audit={**audit, "skipped": "error", "error": type(exc).__name__, "calls": calls},
                      skipped="error", calls=calls)
    answers = normalize_answers((response or {}).get("answers") or {})
    usage = _as_dict((response or {}).get("usage"))
    tokens = int(usage.get("total_input_tokens") or usage.get("prompt_token_count") or 0)
    charged_tokens, spent_call = _charge(tokens, failed=False)
    _remember_success(root, key, answers, usage, charged_tokens, spent_call, spend)
    mapped = map_answers(answers)
    audit.update(_audit_from(mapped), cached=False, calls=calls,
                 input_tokens=charged_tokens, cost_usd=spent_call)
    return Result(answers=answers, audit=audit, mapped=mapped, calls=calls)


def normalize_answers(answers: Any) -> dict:
    if not answers:
        return {}
    try:
        items = dict(answers).items()
    except Exception:
        return {}
    out = {}
    for name, raw in items:
        blob = _as_dict(raw)
        if not blob:
            continue
        out[str(name)] = {k: blob[k] for k in
                          ("type", "noul", "choice", "score", "confidence", "probabilities") if k in blob}
    return out


def _audit_from(mapped: Mapped) -> dict:
    data = {}
    if mapped.publisher:
        data["publisher"] = mapped.publisher
    if mapped.scope:
        data["scope"] = mapped.scope
    if mapped.about_named_company is not None:
        data["about_named_company"] = mapped.about_named_company
    if mapped.publish_worthy is not None:
        data["publish_worthy"] = mapped.publish_worthy
    if mapped.subject_ticker:
        data["subject_ticker"] = mapped.subject_ticker
    return data


def _call(payload: list[dict], questions: dict) -> tuple[dict, int]:
    last: BaseException | None = None
    doc_t0 = _now()
    timeout_s = HTTP_TIMEOUT_MS / 1000.0 + 1.0
    for attempt in range(MAX_ATTEMPTS):
        if _budget_left(doc_t0) <= 0:
            exc = last or TimeoutError("gemini_budget")
            setattr(exc, "attempts", attempt)
            raise exc
        try:
            reply = _gateway_request(
                "decisions",
                {"model": MODEL, "input": payload, "questions": questions},
                timeout_seconds=timeout_s,
            )
            if not isinstance(reply, dict):
                raise GatewayError("invalid_response", "Model service returned an invalid response", 502)
            return reply, attempt + 1
        except Exception as exc:  # noqa: BLE001 - retry only 429/5xx, then the caller falls back
            last = exc
            setattr(exc, "attempts", attempt + 1)
            if not _retryable(exc) or attempt + 1 >= MAX_ATTEMPTS:
                raise
            wait = BACKOFF_S[min(attempt, len(BACKOFF_S) - 1)]
            if _budget_left(doc_t0) <= wait:
                raise
            _sleep(wait)
    raise last or RuntimeError("gemini_decisions_failed")


def _status_code(exc: BaseException) -> int | None:
    for attr in ("code", "status_code", "status"):
        raw = getattr(exc, attr, None)
        if raw is None or isinstance(raw, bool):
            continue
        try:
            n = int(raw)
        except (TypeError, ValueError):
            continue
        if 100 <= n <= 599:
            return n
    resp = getattr(exc, "response", None)
    if resp is not None:
        return _status_code(resp) if not isinstance(resp, BaseException) else None
    return None


def _retryable(exc: BaseException) -> bool:
    if isinstance(exc, GatewayError):
        if exc.code in {"missing_credentials", "invalid_request", "forbidden"}:
            return False
        if exc.status in RETRYABLE_STATUS:
            return bool(1)
        if exc.code in {"timeout", "unavailable", "busy"}:
            return bool(1)
        return False
    code = _status_code(exc)
    if code is not None:
        return code in RETRYABLE_STATUS
    name = type(exc).__name__.lower()
    return "timeout" in name


def _cache_key(sha: str) -> str:
    return f"{MODEL}:{QUESTIONS_VERSION}:{sha}"


def _load_cache(root) -> dict:
    path = Path(root) / CACHE_NAME
    try:
        data = verified_load(str(path))
    except FileNotFoundError:
        return {}
    except Exception:
        return {}
    blob = data.get("cache") if isinstance(data, dict) else None
    return dict(blob) if isinstance(blob, dict) else {}


def _load_spend(root) -> dict | None:
    """Day spend. None means the file is corrupt: treat as capped."""
    path = Path(root) / SPEND_NAME
    if not path.exists():
        return {"day": _today(), "input_tokens": 0, "cost_usd": 0.0, "calls": 0}
    try:
        data = verified_load(str(path))
    except FileNotFoundError:
        return {"day": _today(), "input_tokens": 0, "cost_usd": 0.0, "calls": 0}
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    if data.get("day") != _today():
        return {"day": _today(), "input_tokens": 0, "cost_usd": 0.0, "calls": 0}
    try:
        return {
            "day": _today(),
            "input_tokens": int(data.get("input_tokens") or 0),
            "cost_usd": float(data.get("cost_usd") or 0),
            "calls": int(data.get("calls") or 0),
        }
    except (TypeError, ValueError):
        return None


def _save_cache(root, cache: dict) -> None:
    try:
        atomic_save(str(Path(root) / CACHE_NAME), {"cache": _prune(cache)})
    except Exception:
        return


def _save_spend(root, spend: dict) -> None:
    try:
        atomic_save(str(Path(root) / SPEND_NAME), spend)
    except Exception:
        return


def _prune(cache: dict) -> dict:
    if len(cache) <= CACHE_MAX:
        return cache
    ranked = sorted(cache.items(), key=lambda kv: float((kv[1] or {}).get("at") or 0), reverse=bool(1))
    return dict(ranked[:CACHE_MAX])


def _charge(tokens: int, *, failed: bool) -> tuple[int, float]:
    if failed or tokens <= 0:
        return 0, CONSERVATIVE_USD
    return tokens, cost_usd(tokens)


def _add_spend(spend: dict, tokens: int, usd: float) -> dict:
    return {
        "day": _today(),
        "input_tokens": int(spend.get("input_tokens") or 0) + int(tokens or 0),
        "cost_usd": round(float(spend.get("cost_usd") or 0) + usd, 8),
        "calls": int(spend.get("calls") or 0) + 1,
    }


def _remember_success(root, key: str, answers: dict, usage: dict, tokens: int, usd: float, spend: dict) -> None:
    cache = _load_cache(root)
    cache[key] = {"answers": answers, "usage": usage, "model": MODEL, "q": QUESTIONS_VERSION, "at": _wall()}
    _save_cache(root, cache)
    _save_spend(root, _add_spend(spend, tokens, usd))


def _remember_failure(root, key: str, spend: dict | None) -> None:
    cache = _load_cache(root)
    cache[key] = {"failed": bool(1), "until": _wall() + FAIL_TTL_S, "model": MODEL, "q": QUESTIONS_VERSION, "at": _wall()}
    _save_cache(root, cache)
    if spend is None:
        return
    charged = _add_spend(spend, 0, CONSERVATIVE_USD)
    _save_spend(root, charged)


def _budget_left(doc_t0: float) -> float:
    now = _now()
    doc_left = DOC_BUDGET_S - (now - doc_t0)
    if _cycle_t0:
        cycle_left = CYCLE_BUDGET_S - (now - _cycle_t0)
        return min(doc_left, cycle_left)
    return doc_left


def _today() -> str:
    return datetime.now(NY).date().isoformat()


def _as_dict(obj: Any) -> dict:
    if obj is None:
        return {}
    if isinstance(obj, dict):
        return obj
    dump = getattr(obj, "model_dump", None)
    if callable(dump):
        try:
            data = dump(mode="json")
        except TypeError:
            data = dump()
        return data if isinstance(data, dict) else {}
    out = {}
    for key in ("type", "noul", "choice", "score", "confidence", "probabilities",
                "total_input_tokens", "prompt_token_count", "total_output_tokens", "total_tokens"):
        if hasattr(obj, key):
            value = getattr(obj, key)
            if value is not None:
                out[key] = value
    return out


def _noul(answer: Any) -> float | None:
    blob = _as_dict(answer)
    if "noul" not in blob:
        return None
    try:
        return float(blob["noul"])
    except (TypeError, ValueError):
        return None


def _choice(answer: Any, offered: Any) -> str | None:
    """A choice answer, or None when it is not one of the options the question offered."""
    blob = _as_dict(answer)
    value = blob.get("choice")
    if not value:
        return None
    text = str(value)
    return text if text in offered else None


def _rejected_choice(answer: Any, offered: Any) -> bool:
    """True when a choice was given and it is not one of the options offered.

    R-754 / REL-343: None from a missing answer is not the same as None from
    a rejected one. The equity skip treats a missing scope as permission.
    """
    blob = _as_dict(answer)
    value = blob.get("choice")
    if not value:
        return False
    return str(value) not in offered


def _confidence(answer: Any) -> float:
    blob = _as_dict(answer)
    try:
        return float(blob.get("confidence") or 0)
    except (TypeError, ValueError):
        return 0.0


def _score(answer: Any) -> float | None:
    blob = _as_dict(answer)
    if "score" not in blob:
        return None
    try:
        return float(blob["score"])
    except (TypeError, ValueError):
        return None
