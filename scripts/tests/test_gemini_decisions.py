"""Gemini Decision 2 overlay: cache, cap, kill switch, fallback, mapping."""
from __future__ import annotations

from types import SimpleNamespace
from pathlib import Path
import sys

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
from research import gemini_decisions as gd  # noqa: E402
from research import marketdesk_filter as mf  # noqa: E402
from research import novelty  # noqa: E402
from research import publish  # noqa: E402

WORDS = ("QQQ SPX implied volatility spread widened to ten percent while retail call demand in mega cap tech fell "
         "to a six month low and put demand rose to a one year high ahead of earnings ")
PAGES = {1: "SEB Nordic Alert 14 December 2026\n" + WORDS * 2}
SUMMARY = ["Macro rates note ahead of a central bank week."]


class APIError(Exception):
    def __init__(self, code, text=""):
        self.code = code
        super().__init__(text or f"HTTP {code}")


class FakeClient:
    def __init__(self, responses=None, errors=None):
        self.calls = []
        self.decisions = self
        self._responses = list(responses or [])
        self._errors = list(errors or [])

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self._errors:
            raise self._errors.pop(0)
        if self._responses:
            return self._responses.pop(0)
        return _decision()


def _decision(*, publisher="SEB", identifiable=0.99, about=0.002, scope="macro_rates_fx_credit",
              worth=1.9, ticker=None, tokens=3625):
    answers = {
        "publisher": SimpleNamespace(type="choice", choice=publisher, confidence=0.999),
        "publisher_identifiable": SimpleNamespace(type="noul", noul=identifiable, confidence=0.99),
        "about_named_company": SimpleNamespace(type="noul", noul=about, confidence=0.99),
        "scope": SimpleNamespace(type="choice", choice=scope, confidence=0.9),
        "publish_worthy": SimpleNamespace(type="score", score=worth, confidence=0.8),
    }
    if ticker is not None:
        answers["subject_ticker"] = SimpleNamespace(type="choice", choice=ticker, confidence=0.95)
    return SimpleNamespace(answers=answers, usage=SimpleNamespace(total_input_tokens=tokens, total_output_tokens=0))


def _env(**extra):
    data = {"GEMINI_API_KEY": "test-key", "RADON_GEMINI_DECISIONS": "on"}
    data.update(extra)
    return data


def _classify(tmp_path, client, **kwargs):
    gd._new_client = lambda key: client
    gd._sleep = lambda _s: None
    kwargs.setdefault("title", "Cautious markets ahead of a central bank intensive week")
    kwargs.setdefault("file_name", "nordic-alert.pdf")
    kwargs.setdefault("excerpt", PAGES[1][:200])
    kwargs.setdefault("pages", PAGES)
    kwargs.setdefault("root", tmp_path)
    kwargs.setdefault("env", _env())
    try:
        return gd.classify(**kwargs)
    finally:
        gd._new_client = None
        gd._sleep = __import__("time").sleep


def test_missing_key_falls_back_without_a_client(tmp_path):
    gd._new_client = lambda key: (_ for _ in ()).throw(AssertionError("client must not be built"))
    try:
        result = gd.classify(title="x", root=tmp_path, env={"RADON_GEMINI_DECISIONS": "on"})
    finally:
        gd._new_client = None
    assert result.skipped == "missing_key" and result.calls == 0 and result.answers == {}


def test_kill_switch_falls_back_even_with_a_key(tmp_path):
    client = FakeClient()
    result = _classify(tmp_path, client, env=_env(RADON_GEMINI_DECISIONS="off"))
    assert result.skipped == "kill_switch" and client.calls == [] and result.answers == {}


def test_cap_reached_falls_back_on_the_next_doc(tmp_path):
    client = FakeClient(responses=[_decision(tokens=12_000), _decision(tokens=12_000)])
    env = _env(RADON_GEMINI_DECISIONS_DAILY_USD="0.001")
    first = _classify(tmp_path, client, env=env, content_hash="a" * 64)
    second = _classify(tmp_path, client, env=env, content_hash="b" * 64,
                      title="Another note", file_name="other.pdf")
    assert first.skipped is None and first.calls == 1
    assert second.skipped == "cap" and len(client.calls) == 1


def test_cache_hit_does_not_call_again(tmp_path):
    client = FakeClient(responses=[_decision()])
    first = _classify(tmp_path, client, content_hash="c" * 64)
    second = _classify(tmp_path, client, content_hash="c" * 64)
    assert first.cached is False and first.calls == 1
    assert second.cached and second.calls == 0 and len(client.calls) == 1
    assert second.answers["publisher"]["choice"] == "SEB"


def test_api_error_falls_back_after_bounded_retries(tmp_path):
    client = FakeClient(errors=[APIError(429), APIError(503), APIError(500)])
    result = _classify(tmp_path, client, content_hash="d" * 64)
    assert result.skipped == "error" and result.answers == {}
    assert len(client.calls) == 3


def test_non_retryable_error_falls_back_without_retrying(tmp_path):
    client = FakeClient(errors=[APIError(400, "API_KEY_INVALID")])
    result = _classify(tmp_path, client)
    assert result.skipped == "error" and len(client.calls) == 1


def test_happy_path_maps_typed_answers_onto_identity_and_equity():
    answers = gd.normalize_answers(_decision().answers)
    mapped = gd.map_answers(answers, heuristic_publisher="Amundi", book_tickers=lambda: {"MU"})
    assert mapped.publisher == "SEB"
    assert mapped.skip_equity
    assert mapped.reason_code is None
    assert mapped.scope == "macro_rates_fx_credit"
    assert mapped.about_named_company < 0.5
    assert mapped.publish_worthy == 1.9


def test_single_name_off_book_ticker_maps_to_the_existing_drop():
    answers = gd.normalize_answers(_decision(about=0.96, scope="single_company", ticker="ACME").answers)
    mapped = gd.map_answers(answers, heuristic_publisher="Jefferies",
                            book_tickers=lambda: {"MU"})
    assert not mapped.skip_equity
    assert mapped.reason_code == "EQUITY_RESEARCH_NOT_IN_BOOK"
    assert mapped.subjects == ("ACME",)


def test_questions_omit_ticker_unless_the_title_looks_like_single_name():
    macro = gd.build_questions(file_name="Cautious markets 2026 12 14.pdf", excerpt="G10 CBs")
    assert "subject_ticker" not in macro
    named = gd.build_questions(file_name="Acme (ACME) initiation.pdf", excerpt="Price target $12")
    assert set(named["subject_ticker"]["criteria"]) >= {"ACME", "other"}


def test_calendar_years_are_not_ticker_candidates():
    assert gd.ticker_candidates("Inflation Expectations (2027)", "see 2026 outlook") == []


def test_non_pdf_bytes_are_skipped(tmp_path):
    client = FakeClient()
    result = _classify(tmp_path, client, pdf_bytes=b"<html>not a pdf</html>")
    assert result.skipped == "not_pdf" and client.calls == []


def _filter_decide(tmp_path, *, pages=PAGES, title="Nordic Alert", index=None, book=None,
                   env=None, summary=SUMMARY, **kwargs):
    return mf.decide(
        article_id="X1QXmb4BfDO", title=title,
        folders=["2026", "December", "Dec 14", "Amundi"], folder_date="2026-12-14",
        pages=pages, created=None, summary=summary, root=tmp_path,
        book_tickers=lambda: book, index=index or {}, env=env, **kwargs)


def test_duplicate_skip_does_not_call_gemini(tmp_path, monkeypatch):
    client = FakeClient()
    monkeypatch.setattr(gd, "_new_client", lambda key: client)
    fp = novelty.fingerprint(" ".join(PAGES[p] for p in sorted(PAGES)))
    decision = _filter_decide(tmp_path, index={"marketdesk:other": (fp, "SEB")}, env=_env())
    assert decision.outcome == "dropped" and decision.reason_code == "DUPLICATE_OF_PUBLISHED"
    assert client.calls == []
    assert (decision.review.get("gemini") or {}).get("skipped") is None


def test_filter_happy_path_overlays_publisher_and_skips_equity_regex(tmp_path, monkeypatch):
    client = FakeClient(responses=[_decision()])
    monkeypatch.setattr(gd, "_new_client", lambda key: client)
    monkeypatch.setattr(gd, "_sleep", lambda _s: None)
    decision = _filter_decide(tmp_path, env=_env(), content_hash="e" * 64)
    assert decision.outcome == "publish"
    assert decision.identity.publisher == "SEB"
    assert decision.identity.publisher_source == "gemini"
    assert decision.review["equity_admission"]["source"] == "gemini"
    assert client.calls and "subject_ticker" not in client.calls[0]["questions"]


def test_kill_switch_keeps_heuristic_publisher(tmp_path, monkeypatch):
    client = FakeClient()
    monkeypatch.setattr(gd, "_new_client", lambda key: client)
    decision = _filter_decide(tmp_path, env=_env(RADON_GEMINI_DECISIONS="off"))
    assert decision.identity.publisher == "Amundi"
    assert decision.identity.publisher_source == "folder"
    assert client.calls == []


def test_outcome_row_logs_tokens_and_cost():
    review = {
        "pipeline": "marketdesk", "audit": [], "posts": [], "figures": [],
        "identity": {"publisher": "SEB", "series": "nordic alert", "doc_type": "research",
                     "date": "2026-12-14", "date_source": "text"},
        "document": {"page_count": 2, "excerpt": "SEB Nordic Alert", "source_url": "https://marketdesk.ai/x"},
        "gemini": {"model": "gemini-decision-2", "sha256": "ab", "cached": False, "calls": 1,
                   "input_tokens": 3625, "cost_usd": 0.0003625, "input": "pdf2", "publisher": "SEB"},
    }
    work = {"key": "marketdesk:X1QXmb4BfDO", "folder_date": "2026-12-14",
            "metadata": {"id": "X1QXmb4BfDO", "name": "nordic-alert.pdf"}}
    context = __import__("json").loads(publish.outcome_row(work, review)["context_json"])
    assert context["gemini"]["input_tokens"] == 3625
    assert context["gemini"]["cost_usd"] == 0.0003625
    assert context["gemini"]["publisher"] == "SEB"
    assert context["gemini"]["model"] == "gemini-decision-2"
