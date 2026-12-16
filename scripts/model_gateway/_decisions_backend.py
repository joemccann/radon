"""Gemini Decision 2 transport. Credentials and the SDK stay in this process."""
from __future__ import annotations

from typing import Any, Callable
import os

from .client import GatewayError

MODEL = "gemini-decision-2"
HTTP_TIMEOUT_MS = 15_000
SDK_RETRY_ATTEMPTS = 1
RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})
MAX_PARTS = 8
MAX_TEXT = 200_000
MAX_DOCUMENT_B64 = 4_000_000
MAX_QUESTIONS = 16
MAX_CRITERIA = 80

_new_client: Callable[[str], Any] | None = None


def _client(api_key: str):
    from google import genai
    from google.genai import types
    factory = _new_client
    if factory is not None:
        return factory(api_key)
    return genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(
            api_version="v1beta",
            timeout=HTTP_TIMEOUT_MS,
            retry_options=types.HttpRetryOptions(attempts=SDK_RETRY_ATTEMPTS),
        ),
    )


def create(payload: dict) -> dict:
    key = str(os.environ.get("GEMINI_API_KEY", "") or "").strip()
    if not key or any(c in key for c in "\r\n"):
        raise GatewayError("missing_credentials", "Decision model is unavailable", 503)
    model = payload.get("model", MODEL)
    if model != MODEL:
        raise ValueError("unsupported decision model")
    parts = _input(payload.get("input"))
    questions = _questions(payload.get("questions"))
    try:
        # decisions holds the API client, not this wrapper. A temporary is
        # freed at attribute lookup and Client.__del__ closes the HTTP session
        # before create() sends.
        client = _client(key)
        response = client.decisions.create(model=model, input=parts, questions=questions)
    except GatewayError:
        raise
    except Exception as exc:  # noqa: BLE001 - map provider faults to a safe envelope
        raise _wrap(exc) from exc
    if isinstance(response, dict):
        answers, usage = response.get("answers"), response.get("usage")
    else:
        answers, usage = getattr(response, "answers", None), getattr(response, "usage", None)
    return {"answers": _answers(answers), "usage": _usage(usage)}


def _input(value: Any) -> list[dict]:
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_PARTS:
        raise ValueError("invalid decision input")
    parts = []
    for item in value:
        if not isinstance(item, dict) or item.get("type") not in {"text", "document"}:
            raise ValueError("invalid decision part")
        if item["type"] == "text":
            text = item.get("text")
            if not isinstance(text, str) or not text or len(text) > MAX_TEXT:
                raise ValueError("invalid decision text")
            parts.append({"type": "text", "text": text})
            continue
        data = item.get("data")
        mime = item.get("mime_type")
        if (not isinstance(data, str) or not data or len(data) > MAX_DOCUMENT_B64
                or mime != "application/pdf"):
            raise ValueError("invalid decision document")
        parts.append({"type": "document", "data": data, "mime_type": mime})
    return parts


def _questions(value: Any) -> dict:
    if not isinstance(value, dict) or not 1 <= len(value) <= MAX_QUESTIONS:
        raise ValueError("invalid decision questions")
    out = {}
    for name, spec in value.items():
        if not isinstance(name, str) or not name.isidentifier() or not isinstance(spec, dict):
            raise ValueError("invalid decision question")
        kind = spec.get("type")
        instructions = spec.get("instructions")
        if kind not in {"noul", "choice", "score"} or not isinstance(instructions, str) or len(instructions) > 4_000:
            raise ValueError("invalid decision question")
        blob = {"type": kind, "instructions": instructions}
        if "criteria" in spec:
            blob["criteria"] = _criteria(spec.get("criteria"))
        extra = set(spec) - {"type", "instructions", "criteria"}
        if extra:
            raise ValueError("invalid decision question")
        out[name] = blob
    return out


def _criteria(value: Any) -> Any:
    if isinstance(value, dict):
        if not 1 <= len(value) <= MAX_CRITERIA:
            raise ValueError("invalid decision criteria")
        out = {}
        for key, text in value.items():
            if not isinstance(key, str) or not 1 <= len(key) <= 128 or not isinstance(text, str) or len(text) > 1_000:
                raise ValueError("invalid decision criteria")
            out[key] = text
        return out
    if isinstance(value, list):
        if not 1 <= len(value) <= MAX_CRITERIA:
            raise ValueError("invalid decision criteria")
        levels = []
        for item in value:
            if not isinstance(item, str) or not item or len(item) > 1_000:
                raise ValueError("invalid decision criteria")
            levels.append(item)
        return levels
    raise ValueError("invalid decision criteria")


def _answers(raw: Any) -> dict:
    if not raw:
        return {}
    try:
        items = dict(raw).items()
    except Exception:
        return {}
    out = {}
    for name, value in items:
        blob = _as_dict(value)
        if not blob or not isinstance(name, str):
            continue
        out[name] = {k: blob[k] for k in
                     ("type", "noul", "choice", "score", "confidence", "probabilities") if k in blob}
    return out


def _usage(raw: Any) -> dict:
    blob = _as_dict(raw)
    out = {}
    for key in ("total_input_tokens", "prompt_token_count", "total_output_tokens", "total_tokens"):
        if key in blob:
            try:
                out[key] = int(blob[key] or 0)
            except (TypeError, ValueError):
                continue
    return out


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
    if resp is not None and not isinstance(resp, BaseException):
        return _status_code(resp)
    return None


def _wrap(exc: BaseException) -> GatewayError:
    code = _status_code(exc)
    if code in RETRYABLE_STATUS:
        return GatewayError("http_" + str(code), "Decision model is unavailable", code)
    name = type(exc).__name__.lower()
    if "timeout" in name:
        return GatewayError("timeout", "Decision model is unavailable", 504)
    return GatewayError("api_error", "Decision model is unavailable", 502)
