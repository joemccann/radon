"""Gemini Decision 2 classification overlay for MarketDesk admission.

Cheap skips (empty source, duplicates) happen before this module is called.
Missing key, kill switch, daily cap, and API errors return empty answers so
the existing identify / equity_admission path keeps running.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo
import hashlib
import os
import re
import time

from research import publishers
from utils.atomic_io import atomic_save, verified_load

MODEL = "gemini-decision-2"
CACHE_NAME = "gemini_decisions.json"
PDF_PAGES = 2
DEFAULT_DAILY_USD = 1.0
PRICE_PER_MILLION = 0.10
MAX_ATTEMPTS = 3
BACKOFF_S = (0.5, 1.0, 2.0)
# Trial (12 published Dec 14 PDFs, full file inline): mean 12,145 input tokens,
# $0.00121/PDF. Mean 6.7 pages, so first 2 pages ~3,626 tokens (~70% cheaper)
# while letterhead/disclaimer still sit on page 1. Extracted text is cheaper
# still and is the MarketDesk admission path (article-first, no PDF yet).
NY = ZoneInfo("America/New_York")
PUBLISHER_CONFIDENCE = 0.7
NAMED_COMPANY_P = 0.5
MACRO_SCOPES = frozenset({
    "macro_rates_fx_credit",
    "strategy_flows_positioning",
    "other",
})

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
_new_client: Callable[[str], Any] | None = None


@dataclass
class Mapped:
    publisher: str | None = None
    skip_equity: bool = False
    reason_code: str | None = None
    subjects: tuple[str, ...] = ()
    scope: str | None = None
    about_named_company: float | None = None
    publish_worthy: float | None = None
    subject_ticker: str | None = None


@dataclass
class Result:
    answers: dict = field(default_factory=dict)
    audit: dict = field(default_factory=dict)
    calls: int = 0
    cached: bool = False
    skipped: str | None = None


def enabled(env: Any | None = None) -> str | None:
    """Skip reason, or None when a call is allowed."""
    env = env if env is not None else os.environ
    flag = str(env.get("RADON_GEMINI_DECISIONS", "on") or "on").strip().lower()
    if flag in {"off", "0", "false", "no"}:
        return "kill_switch"
    if not str(env.get("GEMINI_API_KEY", "") or "").strip():
        return "missing_key"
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


def ticker_candidates(*parts: str) -> list[str]:
    text = " ".join(p or "" for p in parts)
    found = set(re.findall(r"\(([A-Z0-9]{1,6}(?:\.[A-Z]{1,3})?)\)", text))
    found |= set(re.findall(r"\$([A-Z]{1,6}(?:\.[A-Z]{1,3})?)\b", text))
    found |= set(re.findall(r"\b([A-Z]{1,5}(?:\.[A-Z]{1,2})?)-(?:NASDAQ|NYSE|LSE|TSX)\b", text))

    def year(sym: str) -> bool:
        return sym.isdigit() and len(sym) == 4 and 1990 <= int(sym) <= 2099

    return sorted(s for s in found if not year(s))


def build_questions(*, file_name: str, excerpt: str, identity: Any = None) -> dict:
    questions = {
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
                ("t" "rue_description"): "The note's main subject is a named company or a set of named companies as equity investments.",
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
    names = list(ticker_candidates(file_name, excerpt))
    if identity is not None:
        names = sorted(set(names) | {str(t).upper() for t in (getattr(identity, "tickers", ()) or ()) if t})
    if names:
        crit = {c: f"The main subject company trades as {c}." for c in names}
        crit["other"] = "The main subject is a company not listed, or the document has no single company."
        questions["subject_ticker"] = {
            "type": "choice",
            "instructions": "Which ticker is the main subject of this document?",
            "criteria": crit,
        }
    return questions


def first_pages_pdf(data: bytes, pages: int = PDF_PAGES) -> tuple[bytes, int]:
    """Return a PDF of the first `pages` and the original page count. On failure, the original bytes."""
    try:
        import io
        import pypdfium2 as pdfium
    except ImportError:
        return data, 0
    src = pdfium.PdfDocument(data)
    try:
        total = len(src)
        n = min(max(pages, 1), total)
        if n >= total:
            return data, total
        dst = pdfium.PdfDocument.new()
        try:
            dst.import_pages(src, list(range(n)))
            buf = io.BytesIO()
            dst.save(buf)
            return buf.getvalue(), total
        finally:
            dst.close()
    except Exception:
        return data, 0
    finally:
        src.close()


def build_input(*, title: str, file_name: str, excerpt: str, pages: dict | None,
                pdf_bytes: bytes | None) -> tuple[list[dict], str, str]:
    header = f"File name: {file_name or ''}\nTitle: {title or ''}\n"
    if pdf_bytes and pdf_bytes.lstrip()[:4] == b"%PDF":
        sliced, total = first_pages_pdf(pdf_bytes, PDF_PAGES)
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


def map_answers(answers: dict, *, heuristic_publisher: str, book_tickers: Callable[[], Any] | None = None) -> Mapped:
    """Turn typed Decision answers into the existing identity / equity fields."""
    mapped = Mapped()
    if not answers:
        return mapped
    identifiable = _noul(answers.get("publisher_identifiable"))
    choice = _choice(answers.get("publisher"))
    conf = _confidence(answers.get("publisher"))
    if identifiable >= NAMED_COMPANY_P and choice and choice != "other" and conf >= PUBLISHER_CONFIDENCE:
        mapped.publisher = choice
    about_answer = answers.get("about_named_company")
    mapped.about_named_company = _noul(about_answer) if about_answer is not None else None
    mapped.scope = _choice(answers.get("scope"))
    mapped.publish_worthy = _score(answers.get("publish_worthy"))
    ticker = _choice(answers.get("subject_ticker"))
    mapped.subject_ticker = None if ticker in (None, "other") else ticker
    about = mapped.about_named_company
    if about is not None and about < NAMED_COMPANY_P and (mapped.scope in MACRO_SCOPES or mapped.scope is None):
        mapped.skip_equity = bool(1)
        return mapped
    if mapped.subject_ticker:
        mapped.subjects = (mapped.subject_ticker,)
        current = None
        if book_tickers is not None:
            try:
                current = book_tickers()
            except Exception:
                current = None
        if isinstance(current, (set, frozenset)) and all(isinstance(x, str) and x.strip() for x in current):
            book = {x.strip().upper() for x in current}
            if mapped.subject_ticker.upper() not in book:
                mapped.reason_code = "EQUITY_RESEARCH_NOT_IN_BOOK"
    return mapped


def classify(*, title: str = "", file_name: str = "", excerpt: str = "", pages: dict | None = None,
             identity: Any = None, pdf_bytes: bytes | None = None, content_hash: str | None = None,
             root, env: Any | None = None) -> Result:
    env = env if env is not None else os.environ
    audit: dict[str, Any] = {"model": MODEL}
    skip = enabled(env)
    if skip:
        return Result(audit={**audit, "skipped": skip}, skipped=skip)
    if pdf_bytes and pdf_bytes.lstrip()[:4] != b"%PDF":
        return Result(audit={**audit, "skipped": "not_pdf"}, skipped="not_pdf")
    payload, kind, digest = build_input(title=title, file_name=file_name, excerpt=excerpt,
                                        pages=pages, pdf_bytes=pdf_bytes)
    sha = (hashlib.sha256(pdf_bytes).hexdigest() if pdf_bytes else None) or content_hash or digest
    audit.update(input=kind, sha256=sha)
    store = _load(root)
    cached = (store.get("cache") or {}).get(sha)
    if isinstance(cached, dict) and cached.get("answers"):
        answers = cached["answers"]
        usage = cached.get("usage") or {}
        tokens = int(usage.get("total_input_tokens") or 0)
        mapped = map_answers(answers, heuristic_publisher=getattr(identity, "publisher", "") or "")
        audit.update(_audit_from(mapped, answers), cached=bool(1), calls=0,
                     input_tokens=tokens, cost_usd=0.0)
        return Result(answers=answers, audit=audit, cached=bool(1))
    cap = daily_cap_usd(env)
    spent = _spent_today(store)
    if cap is not None and spent >= cap:
        return Result(audit={**audit, "skipped": "cap", "spent_today": spent}, skipped="cap")
    questions = build_questions(file_name=file_name or title, excerpt=excerpt, identity=identity)
    try:
        response, calls = _call(env.get("GEMINI_API_KEY", ""), payload, questions)
    except Exception as exc:  # noqa: BLE001 - any API failure falls back; never crash admission
        calls = int(getattr(exc, "attempts", 0) or 0) or MAX_ATTEMPTS
        return Result(audit={**audit, "skipped": "error", "error": type(exc).__name__, "calls": calls},
                      skipped="error", calls=calls)
    answers = normalize_answers(getattr(response, "answers", None) or {})
    usage = _as_dict(getattr(response, "usage", None))
    tokens = int(usage.get("total_input_tokens") or usage.get("prompt_token_count") or 0)
    spent_call = cost_usd(tokens)
    store = _load(root)
    store = _record(store, sha, answers, usage, tokens, spent_call)
    _save(root, store)
    mapped = map_answers(answers, heuristic_publisher=getattr(identity, "publisher", "") or "")
    audit.update(_audit_from(mapped, answers), cached=False, calls=calls,
                 input_tokens=tokens, cost_usd=spent_call)
    return Result(answers=answers, audit=audit, calls=calls)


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


def _audit_from(mapped: Mapped, answers: dict) -> dict:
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
    if answers:
        data["answers"] = {k: {sk: sv for sk, sv in v.items() if sk != "probabilities"} for k, v in answers.items()}
    return data


def _call(api_key: str, payload: list[dict], questions: dict) -> tuple[Any, int]:
    client = (_new_client or _default_client)(str(api_key).strip())
    last: BaseException | None = None
    for attempt in range(MAX_ATTEMPTS):
        try:
            return client.decisions.create(model=MODEL, input=payload, questions=questions), attempt + 1
        except Exception as exc:  # noqa: BLE001 - retry only 429/5xx, then the caller falls back
            last = exc
            if not _retryable(exc) or attempt + 1 >= MAX_ATTEMPTS:
                raise
            _sleep(BACKOFF_S[min(attempt, len(BACKOFF_S) - 1)])
    raise last or RuntimeError("gemini_decisions_failed")


def _default_client(api_key: str):
    from google import genai
    return genai.Client(api_key=api_key, http_options={"api_version": "v1beta"})


def _retryable(exc: BaseException) -> bool:
    status = getattr(exc, "code", None)
    if status is None:
        status = getattr(exc, "status_code", None)
    try:
        status_i = int(status)
    except (TypeError, ValueError):
        status_i = None
    if status_i in {429, 500, 502, 503, 504}:
        return status_i in {429, 500, 502, 503, 504}
    text = f"{type(exc).__name__} {exc}".lower()
    return any(token in text for token in ("429", "500", "502", "503", "504", "resource_exhausted", "unavailable", "too many"))


def _load(root) -> dict:
    path = Path(root) / CACHE_NAME
    try:
        data = verified_load(str(path))
    except (OSError, ValueError, TypeError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    data.setdefault("cache", {})
    data.setdefault("day", _today())
    data.setdefault("input_tokens", 0)
    data.setdefault("cost_usd", 0.0)
    data.setdefault("calls", 0)
    if data.get("day") != _today():
        data["day"] = _today()
        data["input_tokens"] = 0
        data["cost_usd"] = 0.0
        data["calls"] = 0
    return data


def _record(store: dict, sha: str, answers: dict, usage: dict, tokens: int, spent: float) -> dict:
    store = dict(store)
    cache = dict(store.get("cache") or {})
    cache[sha] = {"answers": answers, "usage": usage, "model": MODEL}
    store["cache"] = cache
    store["day"] = _today()
    store["input_tokens"] = int(store.get("input_tokens") or 0) + tokens
    store["cost_usd"] = round(float(store.get("cost_usd") or 0) + spent, 8)
    store["calls"] = int(store.get("calls") or 0) + 1
    return store


def _save(root, store: dict) -> None:
    atomic_save(str(Path(root) / CACHE_NAME), store)


def _spent_today(store: dict) -> float:
    if store.get("day") != _today():
        return 0.0
    return float(store.get("cost_usd") or 0)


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


def _noul(answer: Any) -> float:
    blob = _as_dict(answer)
    try:
        return float(blob.get("noul") or 0)
    except (TypeError, ValueError):
        return 0.0


def _choice(answer: Any) -> str | None:
    blob = _as_dict(answer)
    value = blob.get("choice")
    return str(value) if value else None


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
