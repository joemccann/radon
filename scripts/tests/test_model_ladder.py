"""Shared model ladder: Joe order, failover, text JSON and vision paths."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

# T-498: file-backed subscriptions are opt-in synthetic fixtures.
pytestmark = pytest.mark.usefixtures("isolated_model_credentials")

from model_gateway import engine as model_ladder
from model_gateway.engine import (
    MODEL_LADDER_ORDER,
    MODEL_LADDER_TIERS,
    ModelLadderExhausted,
    ModelResponseError,
    accept_distill_payload,
    accept_tags_payload,
    complete_multimodal_json,
    complete_text_json,
    extract_via_vision,
    wired_providers,
)


@pytest.fixture(autouse=True)
def _hermetic_auth_home(monkeypatch, tmp_path):
    # Ladder auth discovery falls back to Path.home(); keep host auth files
    # (~/.claude, ~/.codex, ~/.grok) out of these hermetic-env tests.
    monkeypatch.setenv("HOME", str(tmp_path / "hermetic-home"))
    monkeypatch.setattr(
        Path, "home", classmethod(lambda cls: tmp_path / "hermetic-home")
    )


ROWS = [{"underlying": "E-Mini S&P 500 Index", "position_today": 0.45}]
OBJ = {"candidates": [{"title": "test"}]}
PROMPT = "extract"
PNG = b"\x89PNG-fake"


class _Resp:
    def __init__(self, status_code: int, payload):
        self.status_code = status_code
        if isinstance(payload, str):
            self.text = payload
            self._json = None
        else:
            self._json = payload
            self.text = json.dumps(payload)

    def json(self):
        if self._json is not None:
            return self._json
        return json.loads(self.text)


def _anthropic_ok(rows=None):
    return _Resp(200, {"content": [{"type": "text", "text": json.dumps(rows or ROWS)}]})


def _anthropic_obj_ok(obj=None):
    return _Resp(
        200,
        {
            "stop_reason": "end_turn",
            "content": [{"type": "text", "text": json.dumps(obj or OBJ)}],
        },
    )


def _openai_ok(rows=None):
    return _Resp(200, {"choices": [{"message": {"content": json.dumps(rows or ROWS)}}]})


def _openai_obj_ok(obj=None):
    return _Resp(200, {"choices": [{"message": {"content": json.dumps(obj or OBJ)}}]})


def _credit_low():
    return _Resp(
        400,
        {
            "error": {
                "message": (
                    "Your credit balance is too low to access the Anthropic API. "
                    "Please go to Plans & Billing to upgrade or purchase credits."
                ),
            }
        },
    )


# Subscriptions only (2026-10-26): every subscription rung is wired by a
# synthetic grant, never a prepaid key. Grok and Codex grants are files that
# conftest only lets the ladder read under this test's tmp_path, so the
# autouse fixture below fills these dicts in place per test (parametrize
# arguments hold the same objects).
ALL_KEYS: dict[str, str] = {}
GROK_ENV: dict[str, str] = {}
CODEX_ENV: dict[str, str] = {}


@pytest.fixture(autouse=True)
def _subscription_grants(tmp_path):
    home = tmp_path / "grant-home"
    (home / ".grok").mkdir(parents=True)
    (home / ".grok" / "auth.json").write_text(json.dumps({"access_token": "grok-grant"}))
    (home / ".codex").mkdir()
    (home / ".codex" / "auth.json").write_text(json.dumps(
        {"auth_mode": "chatgpt", "tokens": {"access_token": "codex-grant", "account_id": "acct"}}
    ))
    no_files = tmp_path / "no-grants"
    ALL_KEYS.clear()
    ALL_KEYS.update({
        "CLAUDE_CODE_OAUTH_TOKEN": "sk-ant-oat-test",
        "HOME": str(home),
        "CODEX_HOME": str(home / ".codex"),
        "NVIDIA_API_KEY": "nvapi-test",
        "CEREBRAS_API_KEY": "csk-test",
    })
    GROK_ENV.clear()
    GROK_ENV.update({"HOME": str(home), "CODEX_HOME": str(no_files)})
    CODEX_ENV.clear()
    CODEX_ENV.update({"HOME": str(no_files), "CODEX_HOME": str(home / ".codex")})
    yield


class _Router:
    def __init__(self, routes: dict):
        self.routes = routes
        self.calls: list[str] = []

    def __call__(self, url, *, headers=None, json=None, timeout=None, stream=False):
        self.calls.append(url)
        for needle, resp in self.routes.items():
            if needle in url:
                return resp() if callable(resp) else resp
        return _Resp(599, {"error": {"message": f"unmocked {url}"}})


class _StreamingResponse:
    """Production-shaped response: parsing before streaming is a test failure."""

    def __init__(self, payload: dict, *, chunks: list[bytes] | None = None):
        self.status_code = 200
        self._chunks = chunks or [json.dumps(payload).encode()]
        self.closed = False

    def iter_content(self, _chunk_size):
        return iter(self._chunks)

    @property
    def text(self):
        pytest.fail("response text was materialized before enforcing the byte cap")

    def json(self):
        pytest.fail("response JSON was materialized before enforcing the byte cap")

    def close(self):
        self.closed = True


class TestLadderContract:
    def test_order_is_joes_exact_bands(self):
        assert MODEL_LADDER_ORDER == (
            "antigravity",
            "anthropic",
            "grok",
            "cursor",
            "codex",
            "nvidia",
            "cerebras",
        )
        assert MODEL_LADDER_TIERS["nvidia"] == "nvidia"
        assert MODEL_LADDER_TIERS["cerebras"] == "cerebras"

    def test_cursor_is_never_wired(self):
        assert "cursor" not in wired_providers(ALL_KEYS)


class TestVisionPath:
    def test_anthropic_credit_falls_to_grok(self):
        router = _Router(
            {"api.anthropic.com": _credit_low(), "api.x.ai": _openai_ok()}
        )
        result = extract_via_vision(PNG, PROMPT, env=ALL_KEYS, post=router)
        assert result.provider == "grok"
        assert result.rows == ROWS

    @pytest.mark.parametrize(
        ("env", "needle", "payload"),
        [
            ({"CLAUDE_CODE_OAUTH_TOKEN": "a"}, "api.anthropic.com", {"content": [{"type": "text", "text": json.dumps(ROWS)}]}),
            (GROK_ENV, "api.x.ai", {"choices": [{"message": {"content": json.dumps(ROWS)}}]}),
            ({"NVIDIA_API_KEY": "n"}, "integrate.api.nvidia.com", {"choices": [{"message": {"content": json.dumps(ROWS)}}]}),
            ({"CEREBRAS_API_KEY": "c"}, "api.cerebras.ai", {"choices": [{"message": {"content": json.dumps(ROWS)}}]}),
        ],
    )
    def test_every_vision_provider_streams_and_closes_before_parsing(self, env, needle, payload):
        response = _StreamingResponse(payload)
        calls = []

        def post(url, **kwargs):
            calls.append((url, kwargs))
            assert needle in url
            return response

        assert extract_via_vision(PNG, PROMPT, env=env, post=post).rows == ROWS
        assert calls[0][1]["stream"] is True
        assert response.closed

    def test_oversized_vision_streaming_response_never_materializes_text_or_json(self):
        response = _StreamingResponse(
            {}, chunks=[b"x" * 17, b"x" * 17]
        )

        with pytest.raises(ModelResponseError, match="exceeds limit"):
            extract_via_vision(
                PNG, PROMPT,
                env={"CLAUDE_CODE_OAUTH_TOKEN": "a"},
                post=lambda *_args, **_kwargs: response,
                max_response_bytes=32,
            )
        assert response.closed


class TestTextJsonPath:
    def test_anthropic_credit_falls_to_grok_for_json(self):
        router = _Router(
            {"api.anthropic.com": _credit_low(), "api.x.ai": _openai_obj_ok()}
        )
        result = complete_multimodal_json(
            "evaluate",
            env=ALL_KEYS,
            post=router,
            stream_anthropic=False,
        )
        assert result.provider == "grok"
        assert result.data == OBJ

    def test_success_whose_content_mentions_billing_words_is_accepted(self):
        # Research and distill content routinely says "capacity", "quota",
        # "billing", "rate limit" or "overloaded". A 200 answer is judged by its
        # envelope, never by the words the model wrote.
        obj = {
            "summary": (
                "Refinery capacity is overloaded; the export quota and a billing "
                "dispute hit after the Fed rate limit talk. Credit balance too low."
            )
        }
        router = _Router(
            {"api.anthropic.com": _anthropic_obj_ok(obj), "api.x.ai": _openai_obj_ok()}
        )
        result = complete_multimodal_json(
            "evaluate", env=ALL_KEYS, post=router, stream_anthropic=False
        )
        assert result.provider == "anthropic"
        assert result.data == obj
        assert router.calls == [c for c in router.calls if "api.anthropic.com" in c]

    def test_openai_shaped_success_mentioning_quota_is_accepted(self):
        obj = {"summary": "OPEC quota cuts and pipeline capacity limits."}
        router = _Router({"api.x.ai": _openai_obj_ok(obj)})
        result = complete_multimodal_json(
            "evaluate",
            env=GROK_ENV,
            post=router,
            stream_anthropic=False,
        )
        assert result.provider == "grok"
        assert result.data == obj

    def test_200_error_envelope_still_falls_through_as_quota(self):
        quota_200 = _Resp(
            200, {"error": {"message": "You exceeded your current quota", "type": "insufficient_quota"}}
        )
        router = _Router({"api.anthropic.com": quota_200, "api.x.ai": _openai_obj_ok()})
        result = complete_multimodal_json(
            "evaluate", env=ALL_KEYS, post=router, stream_anthropic=False
        )
        assert result.provider == "grok"
        assert "anthropic:quota_or_billing" in result.attempted

    def test_incomplete_anthropic_raises_response_error(self):
        router = _Router(
            {
                "api.anthropic.com": _Resp(
                    200,
                    {
                        "stop_reason": "max_tokens",
                        "content": [{"type": "text", "text": "{}"}],
                    },
                )
            }
        )
        with pytest.raises(ModelResponseError, match="complete"):
            complete_multimodal_json(
                "evaluate",
                env={"CLAUDE_CODE_OAUTH_TOKEN": "a"},
                post=router,
                stream_anthropic=False,
            )

    @pytest.mark.parametrize(
        ("stop_reason", "expected_reason"),
        [
            ("max_tokens", "max_tokens"),
            ("stop_sequence", "stop_sequence"),
            ("tool_use", "tool_use"),
            ("pause_turn", "pause_turn"),
            ("refusal", "refusal"),
            ("model_context_window_exceeded", "model_context_window_exceeded"),
            (None, "missing"),
            ("private-token-and-source", "other"),
            (["private-token-and-source"], "other"),
            ({"private-token-and-source": True}, "other"),
        ],
    )
    def test_incomplete_anthropic_reports_only_allowlisted_stop_reason(self, stop_reason, expected_reason):
        payload = {
            "stop_reason": stop_reason,
            "usage": {"input_tokens": 123, "output_tokens": 6000,
                      "private-token-and-source": "must-never-appear"},
            "content": [{"type": "text", "text": "private-token-and-source"}],
        }
        router = _Router({"api.anthropic.com": _Resp(200, payload)})
        with pytest.raises(ModelResponseError) as caught:
            complete_multimodal_json(
                "private-prompt", env={"CLAUDE_CODE_OAUTH_TOKEN": "a"},
                post=router, stream_anthropic=False,
            )
        assert caught.value.code == "incomplete"
        assert str(caught.value) == (
            "Research reviewer did not finish a complete response "
            f"(stop_reason={expected_reason}; input_tokens=123; output_tokens=6000)"
        )
        assert "private-token-and-source" not in str(caught.value)
        assert "private-prompt" not in str(caught.value)
        assert router.calls == ["https://api.anthropic.com/v1/messages"]

    def test_incomplete_anthropic_missing_stop_reason_and_usage_are_unknown(self):
        payload = {"content": [{"type": "text", "text": "{}"}]}
        with pytest.raises(ModelResponseError) as caught:
            complete_multimodal_json(
                "evaluate", env={"CLAUDE_CODE_OAUTH_TOKEN": "a"},
                post=_Router({"api.anthropic.com": _Resp(200, payload)}), stream_anthropic=False,
            )
        assert str(caught.value) == (
            "Research reviewer did not finish a complete response "
            "(stop_reason=missing; input_tokens=unknown; output_tokens=unknown)"
        )

    @pytest.mark.parametrize(
        ("usage", "expected_input", "expected_output"),
        [
            ({"input_tokens": 0, "output_tokens": 1_000_000_000}, "0", "1000000000"),
            ({"input_tokens": True, "output_tokens": False}, "unknown", "unknown"),
            ({"input_tokens": -1, "output_tokens": 1_000_000_001}, "unknown", "unknown"),
            ({"input_tokens": "123", "output_tokens": "private-token-and-source"}, "unknown", "unknown"),
            ({"input_tokens": 1.5, "output_tokens": None}, "unknown", "unknown"),
            ({}, "unknown", "unknown"),
            (None, "unknown", "unknown"),
            (["private-token-and-source"], "unknown", "unknown"),
        ],
    )
    def test_incomplete_anthropic_reports_only_bounded_integer_usage(self, usage, expected_input, expected_output):
        payload = {
            "stop_reason": "max_tokens",
            "usage": usage,
            "content": [{"type": "text", "text": "{}"}],
        }
        with pytest.raises(ModelResponseError) as caught:
            complete_multimodal_json(
                "evaluate", env={"CLAUDE_CODE_OAUTH_TOKEN": "a"},
                post=_Router({"api.anthropic.com": _Resp(200, payload)}), stream_anthropic=False,
            )
        assert str(caught.value) == (
            "Research reviewer did not finish a complete response "
            f"(stop_reason=max_tokens; input_tokens={expected_input}; output_tokens={expected_output})"
        )
        assert "private-token-and-source" not in str(caught.value)

    @pytest.mark.parametrize(("stop_reason", "require_end_turn"), [
        ("end_turn", True), ("max_tokens", False),
    ])
    def test_complete_or_nonrequiring_call_has_no_terminal_diagnostic(self, stop_reason, require_end_turn):
        payload = {"stop_reason": stop_reason, "usage": {"input_tokens": 123, "output_tokens": 6000},
                   "content": [{"type": "text", "text": json.dumps(OBJ)}]}
        result = complete_multimodal_json(
            "evaluate", env={"CLAUDE_CODE_OAUTH_TOKEN": "a"},
            post=_Router({"api.anthropic.com": _Resp(200, payload)}),
            stream_anthropic=False, require_end_turn=require_end_turn,
        )
        assert result.data == OBJ
        assert result.provider == "anthropic"

    @pytest.mark.parametrize(
        ("env", "needle", "payload"),
        [
            ({"CLAUDE_CODE_OAUTH_TOKEN": "a"}, "api.anthropic.com", {"stop_reason": "end_turn", "content": [{"type": "text", "text": json.dumps(OBJ)}]}),
            (GROK_ENV, "api.x.ai", {"choices": [{"message": {"content": json.dumps(OBJ)}}]}),
            ({"NVIDIA_API_KEY": "n"}, "integrate.api.nvidia.com", {"choices": [{"message": {"content": json.dumps(OBJ)}}]}),
            ({"CEREBRAS_API_KEY": "c"}, "api.cerebras.ai", {"choices": [{"message": {"content": json.dumps(OBJ)}}]}),
        ],
    )
    def test_every_text_provider_streams_and_closes_before_parsing(self, env, needle, payload):
        response = _StreamingResponse(payload)
        calls = []

        def post(url, **kwargs):
            calls.append((url, kwargs))
            assert needle in url
            return response

        assert complete_multimodal_json("evaluate", env=env, post=post).data == OBJ
        assert calls[0][1]["stream"] is True
        assert response.closed

    def test_oversized_streaming_response_never_materializes_text_or_json(self):
        response = _StreamingResponse(
            {}, chunks=[b"x" * 17, b"x" * 17]
        )

        with pytest.raises(ModelResponseError, match="exceeds limit"):
            complete_multimodal_json(
                "evaluate",
                env={"CLAUDE_CODE_OAUTH_TOKEN": "a"},
                post=lambda *_args, **_kwargs: response,
                max_response_bytes=32,
            )
        assert response.closed


class TestMultimodalReviewFailover:
    def test_incomplete_anthropic_falls_through_to_the_next_live_rung(self):
        """One incomplete Anthropic reply must not abort while another provider is live.

        2026-11-24 21:44Z: radon-marketdesk.service exited 1 in 18s with
        marketdesk-research last_error ending in
        "Gateway returned an incomplete or invalid model response".
        The gateway had anthropic, grok and codex live. require_end_turn
        raised ModelResponseError("incomplete") and _run_ladder re-raised
        it before the next rung. A sole incomplete provider still fails
        closed; it does not accept the partial JSON.
        """
        router = _Router(
            {
                "api.anthropic.com": _Resp(
                    200,
                    {
                        "stop_reason": "max_tokens",
                        "content": [{"type": "text", "text": "{}"}],
                    },
                ),
                "api.x.ai": _openai_obj_ok(),
            }
        )
        result = complete_multimodal_json(
            "evaluate",
            env={"CLAUDE_CODE_OAUTH_TOKEN": "a", **GROK_ENV},
            post=router,
            stream_anthropic=True,
            read_timeout=120.0,
            max_response_bytes=2_000_000,
            require_end_turn=True,
        )
        assert result.provider == "grok"
        assert result.data == OBJ
        assert any("api.anthropic.com" in url for url in router.calls)
        assert any("api.x.ai" in url for url in router.calls)
        assert "anthropic:incomplete" in result.attempted

    def test_incomplete_anthropic_logs_stop_reason_and_token_counts(self, caplog):
        """2026-12-20: every MarketDesk cycle logged only "failed incomplete", so
        max_tokens could not be told apart from a refusal or a missing stop_reason."""
        router = _Router(
            {
                "api.anthropic.com": _Resp(
                    200,
                    {
                        "stop_reason": "max_tokens",
                        "usage": {"input_tokens": 41000, "output_tokens": 3000},
                        "content": [{"type": "text", "text": "{}"}],
                    },
                ),
                "api.x.ai": _openai_obj_ok(),
            }
        )
        with caplog.at_level("WARNING"):
            complete_multimodal_json(
                "evaluate",
                env={"CLAUDE_CODE_OAUTH_TOKEN": "a", **GROK_ENV},
                post=router,
                stream_anthropic=True,
                read_timeout=120.0,
                max_response_bytes=2_000_000,
                require_end_turn=True,
            )
        lines = [r.getMessage() for r in caplog.records if "provider=anthropic" in r.getMessage()]
        assert any(
            "failed incomplete" in line
            and "stop_reason=max_tokens; input_tokens=41000; output_tokens=3000" in line
            for line in lines
        ), lines

    def test_oversized_anthropic_stream_falls_through_to_the_next_live_rung(self):
        oversized = _StreamingResponse({}, chunks=[b"x" * 17, b"x" * 17])
        calls: list[str] = []

        def post(url, **kwargs):
            calls.append(url)
            if "api.anthropic.com" in url:
                return oversized
            if "api.x.ai" in url:
                return _openai_obj_ok()
            return _Resp(599, {"error": {"message": "unmocked"}})

        result = complete_multimodal_json(
            "evaluate",
            env={"CLAUDE_CODE_OAUTH_TOKEN": "a", **GROK_ENV},
            post=post,
            stream_anthropic=True,
            read_timeout=120.0,
            max_response_bytes=32,
            require_end_turn=True,
        )
        assert result.provider == "grok"
        assert result.data == OBJ
        assert oversized.closed
        assert any("api.x.ai" in url for url in calls)
        assert "anthropic:response_too_large" in result.attempted

    def test_reviewer_falls_through_anthropic_credit(self):
        router = _Router(
            {"api.anthropic.com": _credit_low(), "api.x.ai": _openai_obj_ok()}
        )
        result = complete_multimodal_json(
            "evaluate", env={"CLAUDE_CODE_OAUTH_TOKEN": "a", **GROK_ENV}, post=router,
            stream_anthropic=True, read_timeout=120.0, max_response_bytes=2_000_000, require_end_turn=True,
        )
        assert result.data == OBJ

    def test_exhausted_message_is_safe(self):
        router = _Router({"api.anthropic.com": _credit_low()})
        with pytest.raises(ModelLadderExhausted) as exc:
            complete_multimodal_json(
                "evaluate",
                env={"CLAUDE_CODE_OAUTH_TOKEN": "a"},
                post=router,
                stream_anthropic=False,
            )
        assert "credit_balance" in str(exc.value)
        assert "top up" not in str(exc.value).lower()


class TestAnthropicHttpxStream:
    def test_httpx_post_rejects_stream_kwarg(self):
        import httpx

        with pytest.raises(TypeError, match="unexpected keyword argument 'stream'"):
            httpx.post("https://example.invalid", json={}, timeout=0.1, stream=True)

    def test_default_adapter_streams_via_client_send_not_httpx_post(self, monkeypatch):
        """A caller without post= uses the default adapter, which must not use httpx.post(stream=)."""
        import httpx

        closed: list[str] = []
        post_calls: list[dict] = []

        def guarded_post(*_args, **kwargs):
            post_calls.append(kwargs)
            if "stream" in kwargs:
                raise TypeError("post() got an unexpected keyword argument 'stream'")
            raise AssertionError("non-stream httpx.post should not run on the default streaming path")

        class Response:
            status_code = 200

            def iter_bytes(self, _chunk_size):
                yield json.dumps(
                    {
                        "stop_reason": "end_turn",
                        "content": [{"type": "text", "text": json.dumps(OBJ)}],
                    }
                ).encode()

            def close(self):
                closed.append("response")

        class Client:
            def __init__(self, **_kwargs):
                pass

            def build_request(self, method, url, *, headers, json, timeout):
                assert method == "POST"
                assert "api.anthropic.com" in url
                assert timeout == (10.0, 120.0)
                return object()

            def send(self, request, *, stream):
                assert stream is True
                return Response()

            def close(self):
                closed.append("client")

        monkeypatch.setattr(httpx, "post", guarded_post)
        monkeypatch.setattr(httpx, "Client", Client)
        result = complete_multimodal_json("evaluate", env={"CLAUDE_CODE_OAUTH_TOKEN": "a", "ANTHROPIC_MODEL": "claude-test"}, stream_anthropic=True, read_timeout=120.0, max_response_bytes=2_000_000, require_end_turn=True)
        assert result.data == OBJ
        assert post_calls == []
        # The request releases the response and leaves the pooled client open.
        assert closed == ["response"]
        model_ladder.close_http_client()
        assert closed == ["response", "client"]


class TestCodexTokenParam:
    def test_grok_compat_path_keeps_max_tokens(self):
        captured: list[dict] = []

        def post(url, *, headers=None, json=None, timeout=None, stream=False):
            captured.append(json)
            return _openai_obj_ok()

        result = complete_multimodal_json(
            "evaluate",
            env=GROK_ENV,
            post=post,
            stream_anthropic=False,
        )
        assert result.provider == "grok"
        assert captured[0]["max_tokens"] == 6000
        assert "max_completion_tokens" not in captured[0]


class TestCompleteTextJson:
    def test_cerebras_is_not_attempted_when_anthropic_wins(self):
        router = _Router(
            {
                "api.anthropic.com": _anthropic_obj_ok({"tags": ["PUTS", "OPTIONS", "POSITIONING"]}),
                "api.cerebras.ai": _openai_obj_ok({"tags": ["SHOULD", "NOT", "WIN"]}),
            }
        )
        result = complete_text_json(
            "tag this",
            env=ALL_KEYS,
            post=router,
            accept=accept_tags_payload,
        )
        assert result.provider == "anthropic"
        assert result.data["tags"] == ["PUTS", "OPTIONS", "POSITIONING"]
        assert not any("cerebras" in url for url in router.calls)
        assert any("api.anthropic.com" in url for url in router.calls)

    def test_cerebras_is_last_after_earlier_keyed_failures(self):
        router = _Router(
            {
                "api.anthropic.com": _credit_low(),
                "api.x.ai": _Resp(429, {"error": {"message": "rate limit"}}),
                "api.openai.com": _Resp(500, {"error": {"message": "overloaded"}}),
                "generativelanguage.googleapis.com": _Resp(403, {"error": {"message": "quota"}}),
                "integrate.api.nvidia.com": _Resp(401, {"error": {"message": "auth"}}),
                "api.cerebras.ai": _openai_obj_ok(
                    {"summary": "What fixed the relay?", "tickers": ["spy"]}
                ),
            }
        )
        result = complete_text_json(
            "distill this",
            env=ALL_KEYS,
            post=router,
            accept=accept_distill_payload,
        )
        assert result.provider == "cerebras"
        assert [url for url in router.calls if "cerebras" in url]
        first_cerebras = next(i for i, url in enumerate(router.calls) if "cerebras" in url)
        assert first_cerebras == len(router.calls) - 1

    def test_no_keyed_provider_raises_exhausted(self):
        def must_not_post(*_args, **_kwargs):
            raise AssertionError("ladder posted with no keys")

        with pytest.raises(ModelLadderExhausted, match="no keyed provider"):
            complete_text_json("tag this", env={}, post=must_not_post)

    def test_accept_rejects_short_tag_list_and_walks_on(self):
        router = _Router(
            {
                "api.anthropic.com": _anthropic_obj_ok({"tags": ["ONLY", "TWO"]}),
                "api.x.ai": _openai_obj_ok({"tags": ["MACRO", "FED", "RATES"]}),
            }
        )
        result = complete_text_json(
            "tag this",
            env={"CLAUDE_CODE_OAUTH_TOKEN": "a", **GROK_ENV},
            post=router,
            accept=accept_tags_payload,
        )
        assert result.provider == "grok"
        assert result.data["tags"] == ["MACRO", "FED", "RATES"]


class TestCerebrasModelId:
    def test_default_is_the_newest_flagship_not_a_pinned_id(self, tmp_path, monkeypatch):
        from model_gateway.engine import _model_for
        from model_gateway.latest import select_latest_flagship

        models = [
            {"id": "qwen-3.8-27b", "created": 10},
            {"id": "qwen-3.9-72b", "created": 20},
            {"id": "llama-4-scout-17b-16e-instruct", "created": 30},
        ]
        assert select_latest_flagship("cerebras", models)["id"] == "qwen-3.9-72b"
        path = tmp_path / "llm_models.json"
        path.write_text(json.dumps({"models": [{"provider": "cerebras", "model_id": "qwen-3.9-72b"}]}))
        monkeypatch.setattr("model_gateway.latest._catalog_path", lambda: path)
        vision = _model_for("cerebras", {}, kind="vision")
        text = _model_for("cerebras", {}, kind="text")
        assert "llama-4-scout" not in vision
        assert "llama-4-scout" not in text
        assert vision == text == "qwen-3.9-72b"
        assert _model_for("cerebras", {"CEREBRAS_MODEL": "operator-pin"}) == "operator-pin"

    def test_reviewer_path_uses_the_catalog_id(self, tmp_path, monkeypatch):
        path = tmp_path / "llm_models.json"
        path.write_text(json.dumps({"models": [{"provider": "cerebras", "model_id": "qwen-3.9-72b"}]}))
        monkeypatch.setattr("model_gateway.latest._catalog_path", lambda: path)
        captured: list[dict] = []

        def post(url, *, headers=None, json=None, timeout=None, stream=False):
            captured.append(json)
            assert "api.cerebras.ai" in url
            return _openai_obj_ok()

        result = complete_multimodal_json(
            "evaluate",
            env={"CEREBRAS_API_KEY": "csk-test"},
            post=post,
            stream_anthropic=False,
        )
        assert result.provider == "cerebras"
        assert captured[0]["model"] == "qwen-3.9-72b"
        assert "llama-4-scout" not in captured[0]["model"]
        assert captured[0]["reasoning_effort"] == "none"


class TestSubscriptionAuthPreference:
    def test_anthropic_oauth_preferred_over_prepaid_api_key(self):
        from model_gateway.engine import _auth_for

        auth = _auth_for(
            "anthropic",
            {
                "CLAUDE_CODE_OAUTH_TOKEN": "oauth-sub-token",
                "ANTHROPIC_API_KEY": "sk-ant-prepaid",
            },
        )
        assert auth is not None
        assert auth.kind == "subscription"
        assert auth.token == "oauth-sub-token"
        assert auth.mechanism == "CLAUDE_CODE_OAUTH_TOKEN"

    def test_subscription_token_wires_anthropic_without_prepaid(self):
        assert "anthropic" in wired_providers({"CLAUDE_CODE_OAUTH_TOKEN": "oauth"})

    def test_codex_auth_json_preferred_over_openai_api_key(self, tmp_path):
        from model_gateway.engine import _auth_for

        codex_home = tmp_path / "codex"
        codex_home.mkdir()
        (codex_home / "auth.json").write_text(
            json.dumps({"tokens": {"access_token": "codex-sub-token"}}),
            encoding="utf-8",
        )
        auth = _auth_for(
            "codex",
            {"CODEX_HOME": str(codex_home), "OPENAI_API_KEY": "sk-openai-prepaid", "RADON_LADDER_ALLOW_PREPAID": "1"},
        )
        assert auth is not None
        assert auth.kind == "subscription"
        assert auth.token == "codex-sub-token"

    def test_grok_auth_json_preferred_over_xai_api_key(self, tmp_path):
        from model_gateway.engine import _auth_for

        home = tmp_path / "home"
        (home / ".grok").mkdir(parents=True)
        (home / ".grok" / "auth.json").write_text(
            json.dumps({"access_token": "grok-sub-token"}),
            encoding="utf-8",
        )
        auth = _auth_for(
            "grok",
            {"HOME": str(home), "XAI_API_KEY": "xai-prepaid", "RADON_LADDER_ALLOW_PREPAID": "1"},
        )
        assert auth is not None
        assert auth.kind == "subscription"
        assert auth.token == "grok-sub-token"

    def test_google_is_antigravity_only_no_key_no_oauth_token_under_any_flag(self):
        # Operator 2026-09-18: only the Antigravity CLI, never Google API keys or tokens.
        assert "antigravity" not in wired_providers({"GOOGLE_API_KEY": "goog-test"})
        assert "antigravity" not in wired_providers(
            {"GEMINI_API_KEY": "g", "GOOGLE_API_KEY": "goog-test", "RADON_LADDER_ALLOW_PREPAID": "1"}
        )
        assert "antigravity" not in wired_providers({"GEMINI_OAUTH_TOKEN": "gem-oauth"})

    def test_anthropic_subscription_sends_oauth_beta_header(self):
        captured: list[dict] = []

        def post(url, *, headers=None, json=None, timeout=None, stream=False):
            captured.append(headers or {})
            return _anthropic_obj_ok()

        result = complete_multimodal_json(
            "evaluate",
            env={"CLAUDE_CODE_OAUTH_TOKEN": "oauth-sub"},
            post=post,
            stream_anthropic=False,
        )
        assert result.provider == "anthropic"
        assert captured[0].get("anthropic-beta") == "oauth-2025-04-20"
        # The grant is a Bearer, never an x-api-key (401 live on 2026-09-18).
        assert captured[0].get("authorization") == "Bearer oauth-sub"
        assert "x-api-key" not in captured[0]
        assert captured[0].get("user-agent", "").startswith("claude-cli/")

    def test_anthropic_subscription_leads_system_with_the_claude_code_identity(self):
        # The Messages API answers a bare 429 to a Claude Max grant unless the
        # system prompt opens with the Claude Code identity block (live probe
        # 2026-09-18: 200 with it, 429 without, same token).
        bodies: list[dict] = []

        def post(url, *, headers=None, json=None, timeout=None, stream=False):
            bodies.append(json or {})
            return _anthropic_obj_ok()

        complete_multimodal_json(
            "evaluate",
            system="You are Radon.",
            env={"CLAUDE_CODE_OAUTH_TOKEN": "oauth-sub"},
            post=post,
            stream_anthropic=False,
        )
        system = bodies[0]["system"]
        assert isinstance(system, list)
        assert system[0]["text"].startswith("You are Claude Code, Anthropic's official CLI for Claude.")
        assert system[1] == {"type": "text", "text": "You are Radon."}

    def test_prepaid_anthropic_key_is_never_sent_even_with_the_retired_flag(self):
        # Subscriptions only (2026-10-26): no x-api-key path exists.
        with pytest.raises(ModelLadderExhausted):
            complete_multimodal_json(
                "evaluate",
                system="You are Radon.",
                env={"ANTHROPIC_API_KEY": "sk-ant", "RADON_LADDER_ALLOW_PREPAID": "1"},
                post=lambda *a, **k: pytest.fail("a prepaid Anthropic key was sent"),
                stream_anthropic=False,
                providers=("anthropic",),
            )

    def test_anthropic_headers_refuse_a_non_subscription_credential(self):
        with pytest.raises(ValueError):
            model_ladder._anthropic_headers("sk-ant", subscription=False)


class TestGrokGrantLiveShape:
    """~/.grok/auth.json as the grok CLI writes it: entries keyed by
    "<issuer>::<client_id>" with the OIDC token under `key` (the flat
    access_token shape older tests used never matched production)."""

    def _write(self, tmp_path, expires_at: str):
        home = tmp_path / "home"
        (home / ".grok").mkdir(parents=True)
        (home / ".grok" / "auth.json").write_text(json.dumps({
            "https://auth.x.ai::b1a00492-0000-0000-0000-000000000000": {
                "key": "grok-oidc-grant", "auth_mode": "oidc", "refresh_token": "r",
                "expires_at": expires_at, "oidc_issuer": "https://auth.x.ai",
            }
        }))
        return home

    def test_reads_the_key_of_a_live_entry(self, tmp_path):
        auth = model_ladder._auth_for("grok", {"HOME": str(self._write(tmp_path, "2099-01-01T00:00:00Z"))})
        assert auth is not None and auth.kind == "subscription" and auth.token == "grok-oidc-grant"

    def test_skips_an_expired_entry(self, tmp_path):
        assert model_ladder._auth_for("grok", {"HOME": str(self._write(tmp_path, "2020-01-01T00:00:00Z"))}) is None


class TestCodexSubscriptionGoesThroughChatGpt:
    """api.openai.com meters the prepaid wallet and rejects the ChatGPT grant
    ("no credits remaining", live 2026-09-18); chatgpt.com's codex Responses
    endpoint accepts it with the account id, streaming only."""

    def _codex_home(self, tmp_path):
        codex_home = tmp_path / "codex"
        codex_home.mkdir()
        (codex_home / "auth.json").write_text(
            json.dumps({"auth_mode": "chatgpt", "tokens": {"access_token": "codex-grant", "account_id": "acct-1"}})
        )
        return codex_home

    @staticmethod
    def _completed_response(value):
        events = [
            {'type': 'response.created', 'response': {'id': 'r1'}},
            {'type': 'response.output_text.delta', 'delta': json.dumps(value)},
            {'type': 'response.completed', 'response': {'status': 'completed'}},
        ]
        return _StreamingResponse({}, chunks=[b''.join(
            b'data: ' + json.dumps(event).encode() + b'\n\n' for event in events
        )])

    def test_auth_carries_the_account_id(self, tmp_path):
        auth = model_ladder._auth_for("codex", {"CODEX_HOME": str(self._codex_home(tmp_path))})
        assert auth is not None
        assert auth.kind == "subscription"
        assert auth.account_id == "acct-1"

    def test_text_completion_streams_from_chatgpt_with_the_account_id(self, tmp_path):
        seen: list[tuple[str, dict, dict]] = []
        sse = b"".join(
            [
                b'data: {"type":"response.created","response":{"id":"r1"}}\n\n',
                b'data: {"type":"response.output_text.delta","delta":"{\\"ok\\": "}\n\n',
                b'data: {"type":"response.output_text.delta","delta":"true}"}\n\n',
                b'data: {"type":"response.completed","response":{"status":"completed","usage":{"input_tokens":3,"output_tokens":2}}}\n\n',
            ]
        )

        def post(url, *, headers=None, json=None, timeout=None, stream=False):
            seen.append((url, headers or {}, json or {}))
            return _StreamingResponse({}, chunks=[sse])

        env = {"CODEX_HOME": str(self._codex_home(tmp_path)), "RADON_LADDER_NO_AUTH_FILES": "0"}
        result = complete_text_json(
            "evaluate",
            system="You are Radon.",
            env=env,
            post=post,
        )
        assert result.provider == "codex"
        assert result.model == model_ladder._model_for(
            "codex", env, kind="text", auth_kind="subscription",
        )
        assert result.model != "gpt-6.1-sol"
        assert result.data == {"ok": True}
        url, headers, body = seen[0]
        assert url == "https://chatgpt.com/backend-api/codex/responses"
        assert headers["authorization"] == "Bearer codex-grant"
        assert headers["chatgpt-account-id"] == "acct-1"
        assert body["stream"] is True
        assert body['store'] is False
        assert body['model'] == result.model
        assert body["instructions"] == "You are Radon."
        assert body["input"][0]["content"][-1] == {"type": "input_text", "text": "evaluate"}

    def test_codex_cache_picks_the_newer_flagship(self, tmp_path, monkeypatch):
        home = tmp_path / "cache-home"
        folder = home / ".codex"
        folder.mkdir(parents=True)
        (folder / "models_cache.json").write_text(json.dumps({"models": [
            {"slug": "gpt-5.5", "created": 1},
            {"slug": "gpt-5.6-sol", "created": 2},
            {"slug": "gpt-5.6-luna", "created": 9},
        ]}))
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
        assert model_ladder._model_for("codex", {}, kind="text", auth_kind="subscription") == "gpt-5.6-sol"

    def test_prepaid_openai_key_never_reaches_api_openai_com(self):
        router = _Router({"api.openai.com": _openai_obj_ok()})
        with pytest.raises(ModelLadderExhausted):
            complete_text_json(
                "evaluate",
                env={"OPENAI_API_KEY": "sk-openai", "RADON_LADDER_ALLOW_PREPAID": "1"},
                post=router,
                providers=("codex",),
            )
        assert router.calls == []

    @pytest.mark.parametrize('call_kind', ['text', 'research_image', 'vision_extract'])
    @pytest.mark.parametrize('overrides', [
        {},
        {'OPENAI_MODEL': 'operator-general-model'},
        {'OPENAI_VISION_MODEL': 'operator-vision-model'},
        {'OPENAI_MODEL': 'operator-general-model', 'OPENAI_VISION_MODEL': 'operator-vision-model'},
    ])
    def test_subscription_defaults_and_explicit_model_precedence(self, tmp_path, call_kind, overrides):
        env = {'CODEX_HOME': str(self._codex_home(tmp_path)), 'RADON_LADDER_NO_AUTH_FILES': '0',
               'OPENAI_API_KEY': 'sk-wallet-must-not-be-used', 'RADON_LADDER_ALLOW_PREPAID': '1'}
        endpoint = 'https://chatgpt.com/backend-api/codex/responses'
        env.update(overrides)
        expected_model = model_ladder._model_for(
            "codex", env, kind="text" if call_kind == "text" else "vision", auth_kind="subscription",
        )
        seen = []
        value = ROWS if call_kind == 'vision_extract' else OBJ
        def post(url, *, headers=None, json=None, timeout=None, stream=False):
            seen.append((url, headers or {}, json or {}))
            assert url == endpoint, 'model resolution must not change the authentication route'
            return self._completed_response(value)
        if call_kind == 'text':
            result = complete_text_json('evaluate', env=env, post=post, providers=('codex',))
            assert result.data == OBJ
        elif call_kind == 'research_image':
            result = complete_multimodal_json('evaluate', images=[('PDF chart', PNG)], env=env,
                                              post=post, providers=('codex',))
            assert result.data == OBJ
        else:
            result = extract_via_vision(PNG, PROMPT, env=env, post=post)
            assert result.rows == ROWS
        assert result.provider == 'codex' and result.model == expected_model
        assert len(seen) == 1 and seen[0][2]['model'] == expected_model
        _, headers, body = seen[0]
        assert headers['authorization'] == 'Bearer codex-grant'
        assert headers['chatgpt-account-id'] == 'acct-1'
        assert 'sk-wallet-must-not-be-used' not in json.dumps([headers, body])
        assert body['stream'] is True and body['store'] is False
        images = [item for item in body['input'][0]['content'] if item['type'] == 'input_image']
        assert len(images) == (0 if call_kind == 'text' else 1)

    def test_subscription_failure_does_not_fall_back_to_prepaid_openai(self, tmp_path):
        seen = []
        env = {'CODEX_HOME': str(self._codex_home(tmp_path)), 'RADON_LADDER_NO_AUTH_FILES': '0',
               'OPENAI_API_KEY': 'sk-wallet-must-not-be-used', 'NVIDIA_API_KEY': 'nvapi-fallback'}
        def post(url, **kwargs):
            seen.append(url)
            assert 'api.openai.com' not in url
            if 'chatgpt.com' in url:
                return _Resp(400, {'error': {'message': 'model not supported with ChatGPT account'}})
            return _openai_obj_ok()
        result = complete_multimodal_json('evaluate', images=[('PDF chart', PNG)], env=env, post=post,
                                          providers=('codex', 'nvidia'))
        assert result.provider == 'nvidia' and len(seen) == 2

    @pytest.mark.parametrize('flag', [None, '1'])
    def test_api_key_never_sends_request_with_or_without_the_retired_flag(self, flag):
        env = {'OPENAI_API_KEY': 'sk-wallet-must-not-be-used'}
        if flag is not None:
            env['RADON_LADDER_ALLOW_PREPAID'] = flag
        with pytest.raises(ModelLadderExhausted):
            complete_multimodal_json('evaluate', images=[('PDF chart', PNG)],
                                      env=env,
                                      providers=('codex',),
                                      post=lambda *args, **kwargs: pytest.fail('prepaid keys are never sent'))


class TestAntigravityRungRunsThroughTheCli:
    """The Antigravity grant lacks the generativelanguage scope (403 live), so
    the antigravity rung shells out to `agy -p` and never calls HTTP."""

    def _home(self, tmp_path):
        home = tmp_path / "home"
        (home / ".gemini" / "antigravity-cli").mkdir(parents=True)
        (home / ".gemini" / "antigravity-cli" / "antigravity-oauth-token").write_text(
            json.dumps({"token": {"access_token": "a", "refresh_token": "r", "expiry": "2099-01-01T00:00:00Z"}})
        )
        (home / ".local" / "bin").mkdir(parents=True)
        agy = home / ".local" / "bin" / "agy"
        agy.write_text("#!/bin/sh\nexit 0\n")
        agy.chmod(0o755)
        return home

    def test_wired_when_the_cli_and_grant_are_present(self, tmp_path):
        env = {"HOME": str(self._home(tmp_path))}
        auth = model_ladder._auth_for("antigravity", env)
        assert auth is not None
        assert auth.kind == "subscription"
        assert auth.mechanism == "antigravity_cli"
        assert "antigravity" in wired_providers(env)

    def test_not_wired_without_the_cli(self, tmp_path):
        home = self._home(tmp_path)
        (home / ".local" / "bin" / "agy").unlink()
        assert "antigravity" not in wired_providers({"HOME": str(home)})

    def test_text_completion_shells_out_to_agy_print_mode(self, tmp_path, monkeypatch):
        home = self._home(tmp_path)
        calls: list[list[str]] = []

        def fake_run(argv, **kwargs):
            calls.append(list(argv))
            import subprocess as sp
            return sp.CompletedProcess(argv, 0, stdout=json.dumps({"status": "SUCCESS", "response": '{"ok": true}\n'}), stderr="")

        monkeypatch.setattr(model_ladder.subprocess, "run", fake_run)
        router = _Router({})  # any HTTP call is an unmocked 599
        result = complete_text_json(
            "evaluate",
            system="You are Radon.",
            env={"HOME": str(home), "ANTIGRAVITY_MODEL": "gemini-3.8-flash-low"},
            post=router,
        )
        assert result.provider == "antigravity"
        assert result.data == {"ok": True}
        assert router.calls == []
        argv = calls[0]
        assert argv[0] == str(home / ".local" / "bin" / "agy")
        assert "-p" in argv and "--output-format" in argv and "json" in argv
        assert argv[argv.index("--model") + 1] == "gemini-3.8-flash-low"
        prompt = argv[argv.index("-p") + 1]
        assert "You are Radon." in prompt and "evaluate" in prompt

    def test_default_prefers_antigravity_over_available_anthropic(self, tmp_path, monkeypatch):
        home = self._home(tmp_path)
        import subprocess as sp
        monkeypatch.setattr(model_ladder.subprocess, "run", lambda argv, **kwargs:
                            sp.CompletedProcess(argv, 0, stdout=json.dumps(
                                {"status": "SUCCESS", "response": '{"ok": true}'}), stderr=""))
        router = _Router({"api.anthropic.com": _anthropic_obj_ok()})
        result = complete_text_json("evaluate", env={"HOME": str(home), "CLAUDE_CODE_OAUTH_TOKEN": "a"}, post=router)
        assert result.provider == "antigravity"
        assert result.attempted == ("antigravity:ok",)
        assert router.calls == []

    @pytest.mark.parametrize("failure", ["RESOURCE_EXHAUSTED", "quota exceeded", "unavailable"])
    def test_antigravity_exhaustion_advances_to_anthropic(self, tmp_path, monkeypatch, failure):
        home = self._home(tmp_path)
        import subprocess as sp
        monkeypatch.setattr(model_ladder.subprocess, "run", lambda argv, **kwargs:
                            sp.CompletedProcess(argv, 1, stdout="", stderr=failure))
        result = complete_text_json("evaluate", env={"HOME": str(home), "CLAUDE_CODE_OAUTH_TOKEN": "a"},
                                    post=_Router({"api.anthropic.com": _anthropic_obj_ok()}))
        assert result.provider == "anthropic"
        assert result.attempted[0].startswith("antigravity:")
        assert result.attempted[-1] == "anthropic:ok"

    @pytest.mark.parametrize("winner", ["codex", "nvidia", "cerebras"])
    def test_default_cascade_continues_after_grok_spending_limit(self, monkeypatch, winner):
        calls = []
        monkeypatch.setattr(model_ladder, "_auth_for", lambda name, env:
                            model_ladder.AuthMaterial("synthetic", "subscription", "fixture"))
        def call(name, *args, **kwargs):
            calls.append(name)
            if name == winner:
                return 200, "", {"choices": [{"message": {"content": '{"ok": true}'}}]}
            if name == "grok":
                return 402, "personal-team-blocked:spending-limit", None
            return 429, "quota exhausted", None
        monkeypatch.setattr(model_ladder, "_call_text_provider", call)
        result = complete_text_json("evaluate", env={})
        expected = ["antigravity", "anthropic", "grok", "codex", "nvidia", "cerebras"]
        assert calls == expected[:expected.index(winner)+1]
        assert result.provider == winner
        assert any(item.startswith("grok:") for item in result.attempted)
        assert result.data == {"ok": True}

    @pytest.mark.parametrize("failure", [False, True])
    def test_isolated_antigravity_copies_only_grant_and_cleans_up(self, tmp_path, monkeypatch, failure):
        import subprocess as sp
        home = self._home(tmp_path)
        original = (home / model_ladder._ANTIGRAVITY_TOKEN_RELPATH).read_bytes()
        (home / ".gemini/antigravity-cli/host-project").write_text("must not be copied")
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setenv("RADON_ANTIGRAVITY_ISOLATED", "1")
        monkeypatch.setenv("TURSO_AUTH_TOKEN", "must-not-leak")
        monkeypatch.setenv("XDG_CONFIG_HOME", str(home / "host-config"))
        seen = []

        def fake_run(argv, **kwargs):
            private = Path(kwargs["env"]["HOME"])
            seen.append(private)
            assert private != home and kwargs["cwd"] == str(private)
            assert (private / model_ladder._ANTIGRAVITY_TOKEN_RELPATH).read_bytes() == original
            assert not (private / ".gemini/antigravity-cli/host-project").exists()
            assert (private / model_ladder._ANTIGRAVITY_TOKEN_RELPATH).stat().st_mode & 0o777 == 0o600
            assert "TURSO_AUTH_TOKEN" not in kwargs["env"]
            assert kwargs["env"]["XDG_CONFIG_HOME"].startswith(str(private))
            assert "--sandbox" in argv and "--disable-slash-commands" in argv
            assert argv[argv.index("--mode") + 1] == "plan"
            (private / model_ladder._ANTIGRAVITY_TOKEN_RELPATH).write_text("cli-refreshed-copy")
            if failure:
                raise sp.TimeoutExpired(argv, 1)
            return sp.CompletedProcess(argv, 0, stdout=json.dumps({"response": '{"ok": true}'}), stderr="")

        monkeypatch.setattr(model_ladder.subprocess, "run", fake_run)
        if failure:
            with pytest.raises(RuntimeError, match="network:TimeoutExpired"):
                model_ladder._antigravity_complete("agy", {}, "", "", "evaluate", [])
        else:
            assert model_ladder._antigravity_complete("agy", {}, "", "", "evaluate", [])[0] == 200
        assert seen and all(not private.exists() for private in seen)
        assert (home / model_ladder._ANTIGRAVITY_TOKEN_RELPATH).read_bytes() == original

    @pytest.mark.parametrize("invalid", ["empty", "oversized", "symlink", "missing", "directory", "fifo"])
    def test_isolated_antigravity_refuses_invalid_seed(self, tmp_path, monkeypatch, invalid):
        home = self._home(tmp_path)
        seed = home / model_ladder._ANTIGRAVITY_TOKEN_RELPATH
        if invalid == "empty":
            seed.write_bytes(b"")
        elif invalid == "oversized":
            seed.write_bytes(b"x" * 65_537)
        else:
            seed.unlink()
            if invalid == "directory":
                seed.mkdir()
            elif invalid == "fifo":
                os.mkfifo(seed)
            elif invalid == "symlink":
                other = tmp_path / "other-grant"
                other.write_text("must not be followed")
                seed.symlink_to(other)
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setenv("RADON_ANTIGRAVITY_ISOLATED", "1")
        monkeypatch.setattr(model_ladder.tempfile, "tempdir", str(tmp_path))
        monkeypatch.setattr(model_ladder.subprocess, "run", lambda *args, **kwargs: pytest.fail("invalid seed reached CLI"))
        with pytest.raises(RuntimeError, match="network:"):
            model_ladder._antigravity_complete("agy", {}, "", "", "evaluate", [])
        assert list(tmp_path.glob("radon-agy-*")) == []

    def test_gemini_is_not_a_rung_and_gemini_model_is_ignored(self, tmp_path, monkeypatch):
        assert "gemini" not in MODEL_LADDER_ORDER
        assert "gemini" not in MODEL_LADDER_TIERS
        home = self._home(tmp_path)
        assert "gemini" not in wired_providers({"HOME": str(home)})
        assert model_ladder._auth_for("gemini", {"HOME": str(home)}) is None
        calls: list[list[str]] = []

        def fake_run(argv, **kwargs):
            calls.append(list(argv))
            import subprocess as sp
            return sp.CompletedProcess(argv, 0, stdout=json.dumps({"status": "SUCCESS", "response": '{"ok": true}'}), stderr="")

        monkeypatch.setattr(model_ladder.subprocess, "run", fake_run)
        result = complete_text_json(
            "evaluate",
            env={"HOME": str(home), "GEMINI_MODEL": "gemini-3.8-flash-low"},
            post=_Router({}),
        )
        assert result.provider == "antigravity"
        assert "--model" not in calls[0]

    def test_images_skip_the_rung(self, tmp_path, monkeypatch):
        home = self._home(tmp_path)
        monkeypatch.setattr(model_ladder.subprocess, "run", lambda *a, **k: pytest.fail("agy must not run for images"))
        router = _Router({"integrate.api.nvidia.com": _openai_obj_ok()})
        result = complete_multimodal_json(
            "evaluate",
            images=[("chart", b"png")],
            env={"HOME": str(home), "NVIDIA_API_KEY": "nv"},
            post=router,
        )
        assert result.provider == "nvidia"


class TestPrepaidMissDoesNotExhaustWhenAlternatesExist:
    def test_prepaid_anthropic_skipped_nvidia_wins_by_default(self):
        """Hetzner prepaid-only: skip sub rungs; do not burn ANTHROPIC_API_KEY."""
        router = _Router(
            {
                "api.anthropic.com": _credit_low(),
                "integrate.api.nvidia.com": _openai_obj_ok(),
            }
        )
        result = complete_multimodal_json(
            "evaluate",
            env={"ANTHROPIC_API_KEY": "sk-ant-empty", "NVIDIA_API_KEY": "nvapi-test"},
            post=router,
            stream_anthropic=False,
        )
        assert result.provider == "nvidia"
        assert not any("api.anthropic.com" in url for url in router.calls)

    def test_subscription_credit_falls_to_nvidia_when_keyed(self):
        router = _Router(
            {
                "api.anthropic.com": _credit_low(),
                "integrate.api.nvidia.com": _openai_obj_ok(),
            }
        )
        result = complete_multimodal_json(
            "evaluate",
            env={
                "CLAUDE_CODE_OAUTH_TOKEN": "oauth-sub",
                "NVIDIA_API_KEY": "nvapi-test",
            },
            post=router,
            stream_anthropic=False,
        )
        assert result.provider == "nvidia"
        assert "credit_balance" in " ".join(result.attempted)

    def test_only_nvidia_keyed_is_attempted(self):
        router = _Router({"integrate.api.nvidia.com": _openai_obj_ok()})
        result = complete_multimodal_json(
            "evaluate",
            images=[("page", PNG)],
            env={"NVIDIA_API_KEY": "nvapi-test"},
            post=router,
            stream_anthropic=False,
        )
        assert result.provider == "nvidia"
        assert result.model == model_ladder._model_for("nvidia", {"NVIDIA_API_KEY": "nvapi-test"}, kind="vision")

    def test_subscription_anthropic_wins_without_prepaid(self):
        router = _Router({"api.anthropic.com": _anthropic_obj_ok()})
        result = complete_multimodal_json(
            "evaluate",
            env={"CLAUDE_CODE_OAUTH_TOKEN": "oauth-sub"},
            post=router,
            stream_anthropic=False,
        )
        assert result.provider == "anthropic"


class TestNvidiaVisionDefaultAndFallback:
    def test_default_is_the_newer_release_and_not_a_second_pinned_id(self, tmp_path, monkeypatch):
        from model_gateway.engine import _model_for, _nvidia_vision_models
        from model_gateway.latest import select_latest_flagship

        models = [
            {"id": "nvidia/nemotron-3-ultra-550b-a55b", "created": 10, "input_modalities": ["text", "image"]},
            {"id": "nvidia/nemotron-3.6-ultra-600b", "created": 20, "input_modalities": ["text", "image"]},
            {"id": "meta/llama-3.2-90b-vision-instruct", "created": 30, "input_modalities": ["text", "image"]},
        ]
        assert select_latest_flagship("nvidia", models, kind="vision")["id"] == "nvidia/nemotron-3.6-ultra-600b"
        path = tmp_path / "llm_models.json"
        path.write_text(json.dumps({"models": [{"provider": "nvidia", "model_id": "nvidia/nemotron-3.6-ultra-600b"}]}))
        monkeypatch.setattr("model_gateway.latest._catalog_path", lambda: path)
        assert _model_for("nvidia", {}, kind="vision") == "nvidia/nemotron-3.6-ultra-600b"
        assert _nvidia_vision_models({}) == ("nvidia/nemotron-3.6-ultra-600b",)
        assert "meta/llama-3.2-11b-vision-instruct" not in _nvidia_vision_models({})

    def test_nvidia_vision_model_override_honored(self):
        from model_gateway.engine import _nvidia_vision_models

        models = _nvidia_vision_models(
            {"NVIDIA_VISION_MODEL": "meta/llama-3.2-90b-vision-instruct"}
        )
        assert models == ("meta/llama-3.2-90b-vision-instruct",)

    def test_a_failed_latest_does_not_send_a_stale_second_model(self):
        calls: list[str] = []

        def post(url, *, headers=None, json=None, timeout=None, stream=False):
            calls.append((json or {}).get("model", ""))
            return _Resp(500, {"error": {"message": "timeout"}})

        with pytest.raises(ModelLadderExhausted):
            complete_multimodal_json(
                "evaluate",
                images=[("page", PNG)],
                env={"NVIDIA_API_KEY": "nvapi-test", "NVIDIA_VISION_MODEL": "nvidia/nemotron-3.6-ultra-600b"},
                post=post,
                stream_anthropic=False,
            )
        assert calls == ["nvidia/nemotron-3.6-ultra-600b"]


class TestNoPrepaidByDefault:
    """Subscription rungs never meter prepaid wallets (no opt-in exists)."""

    PREPAID_ONLY = {
        "ANTHROPIC_API_KEY": "sk-ant-prepaid",
        "XAI_API_KEY": "xai-prepaid",
        "OPENAI_API_KEY": "sk-openai-prepaid",
        "GEMINI_API_KEY": "gem-prepaid",  # dead key: must never wire anything
        "NVIDIA_API_KEY": "nvapi-test",
    }

    def test_prepaid_only_does_not_wire_subscription_rungs(self):
        wired = wired_providers(self.PREPAID_ONLY)
        assert "anthropic" not in wired
        assert "grok" not in wired
        assert "codex" not in wired
        assert "antigravity" not in wired
        assert "nvidia" in wired

    def test_prepaid_only_text_path_uses_nvidia_without_sub_http(self):
        router = _Router({"integrate.api.nvidia.com": _openai_obj_ok({"tags": ["A", "B", "C"]})})

        def refuse_sub(url, *, headers=None, json=None, timeout=None, stream=False):
            for forbidden in (
                "api.anthropic.com",
                "api.x.ai",
                "api.openai.com",
                "generativelanguage.googleapis.com",
            ):
                if forbidden in url:
                    raise AssertionError(f"prepaid-only must not call {forbidden}")
            return router(url, headers=headers, json=json, timeout=timeout, stream=stream)

        result = complete_text_json(
            "tag this",
            env=self.PREPAID_ONLY,
            post=refuse_sub,
            accept=accept_tags_payload,
        )
        assert result.provider == "nvidia"
        assert result.model == model_ladder._model_for("nvidia", self.PREPAID_ONLY, kind="text")
        assert any("integrate.api.nvidia.com" in url for url in router.calls)

    def test_retired_allow_prepaid_flag_wires_nothing(self):
        env = {**self.PREPAID_ONLY, "RADON_LADDER_ALLOW_PREPAID": "1"}
        wired = wired_providers(env)
        assert "anthropic" not in wired
        assert "grok" not in wired
        assert "codex" not in wired
        assert "antigravity" not in wired
        assert "nvidia" in wired

    def test_subscription_still_preferred_when_present_with_allow_prepaid(self):
        from model_gateway.engine import _auth_for

        auth = _auth_for(
            "anthropic",
            {
                "CLAUDE_CODE_OAUTH_TOKEN": "oauth-sub-token",
                "ANTHROPIC_API_KEY": "sk-ant-prepaid",
                "RADON_LADDER_ALLOW_PREPAID": "1",
            },
        )
        assert auth is not None
        assert auth.kind == "subscription"
        assert auth.token == "oauth-sub-token"


class TestNvidiaTextDefault:
    def test_default_text_model_comes_from_the_catalog(self, tmp_path, monkeypatch):
        from model_gateway.engine import _model_for

        path = tmp_path / "llm_models.json"
        path.write_text(json.dumps({"models": [{"provider": "nvidia", "model_id": "nvidia/nemotron-3.6-ultra-600b"}]}))
        monkeypatch.setattr("model_gateway.latest._catalog_path", lambda: path)
        assert _model_for("nvidia", {}, kind="text") == "nvidia/nemotron-3.6-ultra-600b"
        assert "nemotron-3-super-120b" not in _model_for("nvidia", {}, kind="text")

    def test_nvidia_text_model_override_honored(self):
        from model_gateway.engine import _model_for

        assert (
            _model_for(
                "nvidia",
                {"NVIDIA_TEXT_MODEL": "nvidia/llama-3.1-nemotron-70b-instruct"},
                kind="text",
            )
            == "nvidia/llama-3.1-nemotron-70b-instruct"
        )
        assert (
            _model_for(
                "nvidia",
                {"NVIDIA_MODEL": "nvidia/llama-3.1-nemotron-70b-instruct"},
                kind="text",
            )
            == "nvidia/llama-3.1-nemotron-70b-instruct"
        )

    def test_unset_catalog_does_not_invent_a_snapshot(self):
        from model_gateway.engine import _model_for

        assert _model_for("nvidia", {}, kind="vision") == ""
        assert _model_for("anthropic", {}, kind="text") == ""
        assert _model_for("grok", {}) == "grok-latest"
        assert _model_for("antigravity", {}) == ""
        assert _model_for("grok", {"XAI_MODEL": "grok-4.6"}) == "grok-4.6"


class TestNoAuthFilesFlag:
    """RADON_LADDER_NO_AUTH_FILES=1 disables every file-based auth discovery.

    Credential-free loops pass a scrubbed env, but the implicit Path.home()
    fallback still discovered host auth files; the flag makes discovery
    env-var-only so their children stay keyless.
    """

    def _seeded_home(self, tmp_path):
        home = tmp_path / "home"
        (home / ".claude").mkdir(parents=True)
        (home / ".claude" / ".credentials.json").write_text(
            json.dumps({"claudeAiOauth": {"accessToken": "claude-file-token"}}),
            encoding="utf-8",
        )
        (home / ".codex").mkdir()
        (home / ".codex" / "auth.json").write_text(
            json.dumps({"tokens": {"access_token": "codex-file-token"}}),
            encoding="utf-8",
        )
        (home / ".grok").mkdir()
        (home / ".grok" / "auth.json").write_text(
            json.dumps({"access_token": "grok-file-token"}),
            encoding="utf-8",
        )
        return home

    def test_flag_blocks_all_home_auth_file_discovery(self, tmp_path):
        from model_gateway.engine import _auth_for

        home = self._seeded_home(tmp_path)
        env = {"HOME": str(home), "RADON_LADDER_NO_AUTH_FILES": "1"}
        assert _auth_for("anthropic", env) is None
        assert _auth_for("codex", env) is None
        assert _auth_for("grok", env) is None
        assert wired_providers(env) == ()

    def test_flag_blocks_explicit_file_paths_too(self, tmp_path):
        from model_gateway.engine import _auth_for

        home = self._seeded_home(tmp_path)
        token_file = tmp_path / "oauth.txt"
        token_file.write_text("claude-file-oauth", encoding="utf-8")
        env = {
            "RADON_LADDER_NO_AUTH_FILES": "1",
            "CLAUDE_CODE_OAUTH_TOKEN_FILE": str(token_file),
            "CLAUDE_CONFIG_DIR": str(home / ".claude"),
            "CODEX_HOME": str(home / ".codex"),
        }
        assert _auth_for("anthropic", env) is None
        assert _auth_for("codex", env) is None

    def test_env_var_tokens_still_wire_under_flag(self, tmp_path):
        home = self._seeded_home(tmp_path)
        env = {
            "HOME": str(home),
            "RADON_LADDER_NO_AUTH_FILES": "1",
            "CLAUDE_CODE_OAUTH_TOKEN": "oauth-env",
        }
        wired = wired_providers(env)
        assert "anthropic" in wired

    def test_without_flag_file_discovery_unchanged(self, tmp_path):
        from model_gateway.engine import _auth_for

        home = self._seeded_home(tmp_path)
        auth = _auth_for("grok", {"HOME": str(home)})
        assert auth is not None
        assert auth.token == "grok-file-token"


class TestAntigravityCliEnvIsolation:
    """The agy binary is an unpinned third-party CLI in radon-writable
    ~/.local/bin. Services load /etc/radon/env, so a full-environment
    passthrough would hand it every Radon secret (Turso, Pushover, metered
    keys). The subprocess gets only the allowlist, PATH, and the caller's
    explicit env."""

    def test_subprocess_env_excludes_ambient_secrets(self, monkeypatch):
        monkeypatch.setenv("TURSO_AUTH_TOKEN", "secret-turso")
        monkeypatch.setenv("PUSHOVER_TOKEN", "secret-pushover")
        monkeypatch.setenv("XAI_API_KEY", "secret-xai")
        seen = {}

        def fake_run(argv, **kwargs):
            seen.update(kwargs["env"])

            class R:
                returncode = 0
                stdout = json.dumps({"response": "ok", "status": "SUCCESS"})
                stderr = ""

            return R()

        monkeypatch.setattr(model_ladder.subprocess, "run", fake_run)
        status, text, _ = model_ladder._antigravity_complete(
            "agy", {}, "gemini-3-pro", "", "hi", []
        )
        assert status == 200 and text == "ok"
        assert "TURSO_AUTH_TOKEN" not in seen
        assert "PUSHOVER_TOKEN" not in seen
        assert "XAI_API_KEY" not in seen
        assert "PATH" in seen

    def test_caller_env_still_reaches_the_cli(self, monkeypatch):
        seen = {}

        def fake_run(argv, **kwargs):
            seen.update(kwargs["env"])

            class R:
                returncode = 0
                stdout = json.dumps({"response": "ok", "status": "SUCCESS"})
                stderr = ""

            return R()

        monkeypatch.setattr(model_ladder.subprocess, "run", fake_run)
        model_ladder._antigravity_complete(
            "agy", {"HOME": "/tmp/fake-home", "RADON_LADDER_NO_AUTH_FILES": "1"}, "", "", "hi", []
        )
        assert seen.get("HOME") == "/tmp/fake-home"
        assert seen.get("RADON_LADDER_NO_AUTH_FILES") == "1"


# --- NVIDIA rate limits (2026-09-30) -------------------------------------------
# The NVIDIA key is shared with the nightly fx loops and limited per key. The
# ladder paces its NVIDIA calls through scripts/nvidia_rate_limit.py, skips the
# rung (never waits long, never hammers) when the budget is spent, and reports
# a 401/403 loudly with a redacted body snippet.


class _FakeLimiter:
    def __init__(self, allow=True):
        self.allow = allow
        self.events: list = []

    def acquire(self, max_wait):
        self.events.append(("acquire", max_wait))
        return self.allow

    def note_429(self, retry_after):
        self.events.append(("429", retry_after))

    def note_auth_failure(self, status):
        self.events.append(("auth", status))

    def note_success(self):
        self.events.append(("ok",))


class TestNvidiaRateLimits:
    ENV = {"NVIDIA_API_KEY": "nvapi-test", "CEREBRAS_API_KEY": "csk-test"}

    def _run(self, monkeypatch, router, limiter):
        monkeypatch.setattr(model_ladder, "_nvidia_limiter", lambda env, post: limiter)
        return complete_text_json("evaluate", env=self.ENV, post=router,
                                  providers=("nvidia", "cerebras"))

    def test_a_spent_budget_skips_nvidia_without_a_request(self, monkeypatch):
        router = _Router({"api.cerebras.ai": _openai_obj_ok()})
        limiter = _FakeLimiter(allow=False)
        result = self._run(monkeypatch, router, limiter)
        assert result.provider == "cerebras"
        assert not any("nvidia" in url for url in router.calls)
        assert "nvidia:rate_limited_local" in result.attempted

    def test_a_429_records_a_cooldown_and_falls_through(self, monkeypatch):
        router = _Router({"integrate.api.nvidia.com": _Resp(429, {"error": "Too Many Requests"}),
                          "api.cerebras.ai": _openai_obj_ok()})
        limiter = _FakeLimiter()
        result = self._run(monkeypatch, router, limiter)
        assert result.provider == "cerebras"
        assert ("429", None) in limiter.events
        assert sum("nvidia" in url for url in router.calls) == 1, "a 429 is never retried in place"

    def test_a_403_is_logged_loudly_with_a_redacted_snippet(self, monkeypatch, caplog):
        body = {"detail": "Authorization failed for Bearer nvapi-SECRETSECRETSECRET"}
        router = _Router({"integrate.api.nvidia.com": _Resp(403, body),
                          "api.cerebras.ai": _openai_obj_ok()})
        limiter = _FakeLimiter()
        with caplog.at_level("WARNING", logger=model_ladder.logger.name):
            result = self._run(monkeypatch, router, limiter)
        assert result.provider == "cerebras"
        assert ("auth", 403) in limiter.events
        errors = [r for r in caplog.records if r.levelname == "ERROR"]
        assert errors and "NVIDIA AUTHORIZATION FAILED" in errors[0].getMessage()
        text = caplog.text
        assert "Authorization failed" in text
        assert "SECRETSECRET" not in text

    def test_success_resets_the_429_streak(self, monkeypatch):
        router = _Router({"integrate.api.nvidia.com": _openai_obj_ok()})
        limiter = _FakeLimiter()
        result = self._run(monkeypatch, router, limiter)
        assert result.provider == "nvidia"
        assert limiter.events[0][0] == "acquire" and ("ok",) in limiter.events

    def test_non_200_bodies_are_logged_as_a_short_snippet(self, caplog):
        router = _Router({"api.cerebras.ai": _Resp(500, "upstream exploded " + "z" * 600)})
        with caplog.at_level("WARNING", logger=model_ladder.logger.name), pytest.raises(ModelLadderExhausted):
            complete_text_json("evaluate", env={"CEREBRAS_API_KEY": "csk-test"}, post=router,
                               providers=("cerebras",))
        assert "upstream exploded" in caplog.text
        assert "z" * 300 not in caplog.text

    def test_injected_posts_are_never_paced(self):
        assert model_ladder._nvidia_limiter({}, _Router({})) is None

    def test_the_network_post_uses_the_shared_host_limiter(self, tmp_path):
        env = {"RADON_NVIDIA_RATE_STATE": str(tmp_path / "rate.json")}
        limiter = model_ladder._nvidia_limiter(env, model_ladder._default_post)
        assert limiter is not None and limiter.path == tmp_path / "rate.json"


class TestCodexRateLimitCooldown:
    """A Codex 429 must not be retried on the next article or oneshot.

    ``clients.provider_cooldown`` stores the provider and an expiry. After the
    gateway cutover the module had no caller, so every 5-minute MarketDesk
    oneshot hit Codex again (docs/dropbox-research.md).
    """

    def test_a_429_skips_codex_on_the_next_call(self, tmp_path):
        from clients import provider_cooldown

        env = {
            **CODEX_ENV,
            "CEREBRAS_API_KEY": "csk-test",
            "RADON_PROVIDER_COOLDOWN_STATE": str(tmp_path / "cooldown.json"),
        }
        # Body has no "rate limit" marker so classification stays http_429,
        # which is not a dead-rung code. A new oneshot also has an empty
        # _dead_until; only the persisted cooldown can skip the second call.
        first_router = _Router({
            "chatgpt.com": _Resp(429, "try again in 2 days"),
            "api.cerebras.ai": _openai_obj_ok(),
        })
        first = complete_text_json(
            "evaluate", env=env, post=first_router, providers=("codex", "cerebras"),
        )
        assert first.provider == "cerebras"
        assert "codex:http_429" in first.attempted
        assert sum("chatgpt.com" in url for url in first_router.calls) == 1

        provider_cooldown.clear_process_state()
        model_ladder._dead_until.clear()

        second_router = _Router({
            "chatgpt.com": _Resp(599, {"error": {"message": "codex was called again"}}),
            "api.cerebras.ai": _openai_obj_ok(),
        })
        second = complete_text_json(
            "evaluate", env=env, post=second_router, providers=("codex", "cerebras"),
        )
        assert second.provider == "cerebras"
        assert "codex:rate_limited_cooldown" in second.attempted
        assert not any("chatgpt.com" in url for url in second_router.calls)

    def test_a_bare_429_does_not_skip_the_next_call(self, tmp_path):
        from clients import provider_cooldown

        env = {
            **CODEX_ENV,
            "CEREBRAS_API_KEY": "csk-test",
            "RADON_PROVIDER_COOLDOWN_STATE": str(tmp_path / "cooldown.json"),
        }
        first_router = _Router({
            "chatgpt.com": _Resp(429, "too many requests"),
            "api.cerebras.ai": _openai_obj_ok(),
        })
        first = complete_text_json(
            "evaluate", env=env, post=first_router, providers=("codex", "cerebras"),
        )
        assert first.provider == "cerebras"
        assert "codex:http_429" in first.attempted

        provider_cooldown.clear_process_state()
        model_ladder._dead_until.clear()

        second_router = _Router({
            "chatgpt.com": _Resp(429, "too many requests"),
            "api.cerebras.ai": _openai_obj_ok(),
        })
        second = complete_text_json(
            "evaluate", env=env, post=second_router, providers=("codex", "cerebras"),
        )
        assert second.provider == "cerebras"
        assert "codex:http_429" in second.attempted
        assert "codex:rate_limited_cooldown" not in second.attempted
        assert sum("chatgpt.com" in url for url in second_router.calls) == 1


@pytest.mark.parametrize("payload", [[], None, "catalog", {"models": 7}, {"models": {"x": 1}}])
def test_malformed_catalog_shape_is_unavailable(tmp_path, monkeypatch, payload):
    from model_gateway.latest import stored_model_id

    path = tmp_path / "llm_models.json"
    path.write_text(json.dumps(payload))
    monkeypatch.setattr("model_gateway.latest._catalog_path", lambda: path)
    assert stored_model_id("anthropic") == ""
