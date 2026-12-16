"""Gemini Decision 2 overlay: cache, cap, kill switch, fallback, mapping."""
from __future__ import annotations

from types import SimpleNamespace
from pathlib import Path
import json
import sys
import time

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
HARTNETT = (
    "Michael Hartnett. Hyperscaler capex leaves the index undervalued on an FCF valuation. "
    "Positioning is the story, not a single-name rating."
)
BOFA_FOLDERS = ["2026", "November", "Nov 21", "BofA"]


class APIError(Exception):
    def __init__(self, code, text=""):
        self.code = code
        super().__init__(text or f"HTTP {code}")


class TextError(Exception):
    pass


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
              worth=1.9, ticker=None, tokens=3625, about_conf=0.99):
    answers = {
        "publisher": SimpleNamespace(type="choice", choice=publisher, confidence=0.999),
        "publisher_identifiable": SimpleNamespace(type="noul", noul=identifiable, confidence=0.99),
        "about_named_company": SimpleNamespace(type="noul", noul=about, confidence=about_conf),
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


@pytest.fixture(autouse=bool(1))
def _reset_gemini_clocks():
    gd._cycle_t0 = 0.0
    gd._now = time.monotonic
    gd._wall = time.time
    gd._sleep = time.sleep
    gd._new_client = None
    yield
    gd._cycle_t0 = 0.0
    gd._now = time.monotonic
    gd._wall = time.time
    gd._sleep = time.sleep
    gd._new_client = None


def _classify(tmp_path, client, **kwargs):
    gd._new_client = lambda key: client
    gd._sleep = lambda _s: None
    kwargs.setdefault("title", "Cautious markets ahead of a central bank intensive week")
    kwargs.setdefault("file_name", "nordic-alert.pdf")
    kwargs.setdefault("excerpt", PAGES[1][:200])
    kwargs.setdefault("pages", PAGES)
    kwargs.setdefault("root", tmp_path)
    kwargs.setdefault("env", _env())
    return gd.classify(**kwargs)


def test_missing_key_falls_back_without_a_client(tmp_path):
    gd._new_client = lambda key: (_ for _ in ()).throw(AssertionError("client must not be built"))
    result = gd.classify(title="x", root=tmp_path, env={"RADON_GEMINI_DECISIONS": "on"})
    assert result.skipped == "missing_key" and result.calls == 0 and result.answers == {}


def test_kill_switch_falls_back_even_with_a_key(tmp_path):
    client = FakeClient()
    result = _classify(tmp_path, client, env=_env(RADON_GEMINI_DECISIONS="off"))
    assert result.skipped == "kill_switch" and client.calls == [] and result.answers == {}


def test_cap_reached_falls_back_on_the_next_doc(tmp_path):
    client = FakeClient(responses=[_decision(tokens=12_000), _decision(tokens=12_000)])
    env = _env(RADON_GEMINI_DECISIONS_DAILY_USD="0.003")
    first = _classify(tmp_path, client, env=env, content_hash="a" * 64)
    second = _classify(tmp_path, client, env=env, content_hash="b" * 64,
                      title="Another note", file_name="other.pdf")
    assert first.skipped is None and first.calls == 1
    assert second.skipped == "cap" and len(client.calls) == 1


def test_pre_call_cap_check_blocks_the_crossing_request(tmp_path):
    client = FakeClient(responses=[_decision(tokens=12_000)])
    result = _classify(tmp_path, client, env=_env(RADON_GEMINI_DECISIONS_DAILY_USD="0.001"))
    assert result.skipped == "cap" and client.calls == []


def test_failed_call_counts_conservatively_against_the_cap(tmp_path):
    client = FakeClient(errors=[APIError(400, "no")])
    env = _env(RADON_GEMINI_DECISIONS_DAILY_USD="0.003")
    first = _classify(tmp_path, client, env=env, content_hash="a" * 64)
    second = _classify(tmp_path, client, env=env, content_hash="b" * 64,
                      title="Another note", file_name="other.pdf")
    assert first.skipped == "error"
    assert second.skipped == "cap"
    assert len(client.calls) == 1


def test_missing_usage_charges_the_conservative_floor(tmp_path):
    client = FakeClient(responses=[_decision(tokens=0)])
    result = _classify(tmp_path, client, content_hash="z" * 64)
    assert result.skipped is None
    assert result.audit["cost_usd"] == gd.CONSERVATIVE_USD


def test_cache_hit_does_not_call_again(tmp_path):
    client = FakeClient(responses=[_decision()])
    first = _classify(tmp_path, client, content_hash="c" * 64)
    second = _classify(tmp_path, client, content_hash="c" * 64)
    assert first.cached is False and first.calls == 1
    assert second.cached and second.calls == 0 and len(client.calls) == 1
    assert second.answers["publisher"]["choice"] == "SEB"
    stored = json.loads((tmp_path / gd.CACHE_NAME).read_text())
    assert any(k.startswith("gemini-decision-2:2:") for k in stored["cache"])


def test_cache_write_failure_still_returns_answers(tmp_path, monkeypatch):
    client = FakeClient(responses=[_decision()])
    monkeypatch.setattr(gd, "atomic_save", lambda *a, **k: (_ for _ in ()).throw(OSError("disk")))
    result = _classify(tmp_path, client, content_hash="w" * 64)
    assert result.skipped is None and result.answers["publisher"]["choice"] == "SEB"


def test_corrupt_cache_misses_and_still_calls(tmp_path):
    (tmp_path / gd.CACHE_NAME).write_text("{not-json")
    client = FakeClient(responses=[_decision()])
    result = _classify(tmp_path, client, content_hash="k" * 64)
    assert result.skipped is None and result.calls == 1


def test_corrupt_spend_file_is_treated_as_capped(tmp_path):
    (tmp_path / gd.SPEND_NAME).write_text("{not-json")
    client = FakeClient()
    result = _classify(tmp_path, client, content_hash="k" * 64)
    assert result.skipped == "cap" and client.calls == []


def test_recent_error_is_not_resent_this_hour(tmp_path):
    client = FakeClient(errors=[APIError(400, "API_KEY_INVALID")])
    first = _classify(tmp_path, client, content_hash="d" * 64)
    second = _classify(tmp_path, client, content_hash="d" * 64)
    assert first.skipped == "error" and second.skipped == "recent_error"
    assert len(client.calls) == 1


def test_api_error_falls_back_after_bounded_retries(tmp_path):
    client = FakeClient(errors=[APIError(429), APIError(503), APIError(500)])
    result = _classify(tmp_path, client, content_hash="d" * 64)
    assert result.skipped == "error" and result.answers == {}
    assert len(client.calls) == 3


def test_non_retryable_error_falls_back_without_retrying(tmp_path):
    client = FakeClient(errors=[APIError(400, "API_KEY_INVALID")])
    result = _classify(tmp_path, client)
    assert result.skipped == "error" and len(client.calls) == 1


def test_retry_matcher_uses_status_codes_not_bare_digits():
    assert gd._retryable(APIError(429))
    assert gd._retryable(APIError(503))
    assert not gd._retryable(APIError(400))
    assert not gd._retryable(TextError("file 429.txt line 500 of 1500"))
    assert gd._retryable(type("ReadTimeout", (Exception,), {})("deadline"))


def test_doc_budget_stops_retries(tmp_path):
    clock = {"t": 0.0}
    gd._now = lambda: clock["t"]
    client = FakeClient()

    def create(**kwargs):
        client.calls.append(kwargs)
        clock["t"] = 21.0
        raise APIError(429)

    client.create = create
    client.decisions = client
    result = _classify(tmp_path, client, content_hash="b" * 64)
    assert result.skipped == "error"
    assert len(client.calls) == 1


def test_sdk_http_options_bound_timeout_and_disable_retries():
    import inspect
    src = inspect.getsource(gd._default_client)
    assert "timeout=HTTP_TIMEOUT_MS" in src
    assert "attempts=SDK_RETRY_ATTEMPTS" in src
    assert gd.HTTP_TIMEOUT_MS == 15_000
    assert gd.SDK_RETRY_ATTEMPTS == 1


def test_happy_path_maps_typed_answers_onto_identity_and_equity():
    answers = gd.normalize_answers(_decision().answers)
    mapped = gd.map_answers(answers)
    assert mapped.publisher == "SEB"
    assert mapped.skip_equity
    assert mapped.scope == "macro_rates_fx_credit"
    assert mapped.about_named_company < 0.5
    assert mapped.publish_worthy == 1.9


def test_missing_about_noul_does_not_skip_equity():
    answers = gd.normalize_answers(_decision().answers)
    del answers["about_named_company"]
    assert not gd.map_answers(answers).skip_equity


def test_low_confidence_about_does_not_skip_equity():
    answers = gd.normalize_answers(_decision(about=0.01, about_conf=0.2).answers)
    assert not gd.map_answers(answers).skip_equity


def test_questions_do_not_ask_for_a_ticker():
    assert "subject_ticker" not in gd.build_questions()


def test_non_pdf_bytes_are_skipped(tmp_path):
    client = FakeClient()
    result = _classify(tmp_path, client, pdf_bytes=b"<html>not a pdf</html>")
    assert result.skipped == "not_pdf" and client.calls == []


def _filter_decide(tmp_path, *, pages=PAGES, title="Nordic Alert", index=None, book=None,
                   env=None, summary=SUMMARY, **kwargs):
    return mf.decide(
        article_id="X1QXmb4BfDO", title=title,
        folders=kwargs.pop("folders", ["2026", "December", "Dec 14", "Amundi"]),
        folder_date="2026-12-14",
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


def test_gemini_does_not_drop_off_book_before_equity_admission(tmp_path, monkeypatch):
    client = FakeClient(responses=[_decision(about=0.96, scope="single_company", ticker="ACME")])
    monkeypatch.setattr(gd, "_new_client", lambda key: client)
    monkeypatch.setattr(gd, "_sleep", lambda _s: None)
    text = "The Flow Show\nAcme Corp (ACME) Rating: BUY Price Target $50. Shares look undervalued."
    decision = _filter_decide(tmp_path, env=_env(), content_hash="f" * 64,
                              title="The Flow Show", folders=BOFA_FOLDERS, pages={1: text},
                              summary=[text], book=frozenset({"MU"}))
    assert decision.outcome == "dropped"
    assert decision.reason_code == "EQUITY_RESEARCH_NOT_IN_BOOK"
    assert decision.review["equity_admission"].get("source") != "gemini"


def test_skip_equity_does_not_bypass_always_publish(tmp_path, monkeypatch):
    client = FakeClient(responses=[_decision(about=0.01)])
    monkeypatch.setattr(gd, "_new_client", lambda key: client)
    monkeypatch.setattr(gd, "_sleep", lambda _s: None)
    text = "The Flow Show\nAcme Corp (ACME) Rating: BUY Price Target $50. Shares look undervalued."
    decision = _filter_decide(tmp_path, env=_env(), content_hash="g" * 64,
                              title="The Flow Show", folders=BOFA_FOLDERS, pages={1: text},
                              summary=[text], book=frozenset({"MU"}))
    assert decision.review["always_publish"]
    assert decision.outcome == "dropped"
    assert decision.reason_code == "EQUITY_RESEARCH_NOT_IN_BOOK"
    assert decision.review["equity_admission"].get("source") != "gemini"


def test_skip_equity_does_not_bypass_db_positioning(tmp_path, monkeypatch):
    client = FakeClient(responses=[_decision(about=0.01)])
    monkeypatch.setattr(gd, "_new_client", lambda key: client)
    monkeypatch.setattr(gd, "_sleep", lambda _s: None)
    decision = _filter_decide(
        tmp_path, env=_env(), content_hash="h" * 64, title="DB Positioning Data",
        folders=["2026", "November", "Nov 21", "Deutsche Bank"],
        pages={1: "DB positioning data\n" + HARTNETT}, summary=[HARTNETT], book=frozenset())
    assert decision.review["force_include"] and not decision.review["always_publish"]
    assert decision.review["equity_admission"].get("source") != "gemini"
    assert decision.outcome == "publish"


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


def test_begin_cycle_is_called_from_the_job():
    import inspect
    from research import marketdesk_job as job
    source = inspect.getsource(job._scrape)
    assert "gemini_decisions.begin_cycle()" in source
