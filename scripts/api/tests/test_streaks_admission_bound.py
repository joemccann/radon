"""The FastAPI streaks handler bounds concurrent ladder runs itself.

The 20/min rate limit lives only in the Next.js route; the handler is also
reachable through the public ``/api/ib/*`` mount and from the assistant, so
N distinct tickers in flight must not each open a vendor ladder. The bound
is handler-local (mirrors ``routes/model_gateway._bridge_inflight``).
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException

SCRIPTS_DIR = Path(__file__).resolve().parent.parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))


def _closes(n: int) -> dict[str, float]:
    return {f"2026-{7 + i // 28:02d}-{i % 28 + 1:02d}": 100.0 + i for i in range(n)}


class TestGlobalInflightBound:
    def test_one_more_distinct_ticker_than_the_bound_is_refused_with_429(self):
        from api.routes import streaks as streaks_mod

        started = asyncio.Event()
        release = asyncio.Event()
        calls = {"n": 0}

        async def _blocking_ib(request, symbol):
            calls["n"] += 1
            started.set()
            await release.wait()
            return _closes(30)

        async def _drive():
            with patch.object(streaks_mod, "_read_cached_envelope", return_value=None), \
                 patch.object(streaks_mod, "_fetch_ib_closes", new=_blocking_ib), \
                 patch.object(streaks_mod, "_write_cached_closes"), \
                 patch.object(streaks_mod, "MAX_INFLIGHT_LADDERS", 2):
                request = MagicMock()
                first = asyncio.ensure_future(streaks_mod.daily_streaks("AAA", request))
                second = asyncio.ensure_future(streaks_mod.daily_streaks("BBB", request))
                await asyncio.sleep(0.05)
                with pytest.raises(HTTPException) as refused:
                    await streaks_mod.daily_streaks("CCC", request)
                release.set()
                results = await asyncio.gather(first, second)
            return refused.value, results

        refused, results = asyncio.run(_drive())
        assert refused.status_code == 429
        assert refused.headers.get("Retry-After")
        assert calls["n"] == 2, "the refused lookup must not open a ladder"
        assert all(r["source"] == "ib" for r in results)

    def test_a_coalesced_same_ticker_lookup_does_not_consume_a_slot(self):
        from api.routes import streaks as streaks_mod

        release = asyncio.Event()

        async def _blocking_ib(request, symbol):
            await release.wait()
            return _closes(30)

        async def _drive():
            with patch.object(streaks_mod, "_read_cached_envelope", return_value=None), \
                 patch.object(streaks_mod, "_fetch_ib_closes", new=_blocking_ib), \
                 patch.object(streaks_mod, "_write_cached_closes"), \
                 patch.object(streaks_mod, "MAX_INFLIGHT_LADDERS", 1):
                request = MagicMock()
                first = asyncio.ensure_future(streaks_mod.daily_streaks("AAA", request))
                await asyncio.sleep(0.05)
                second = asyncio.ensure_future(streaks_mod.daily_streaks("AAA", request))
                await asyncio.sleep(0.05)
                release.set()
                return await asyncio.gather(first, second)

        results = asyncio.run(_drive())
        assert [r["source"] for r in results] == ["ib", "ib"]

    def test_slots_are_released_after_the_ladder_finishes(self):
        from api.routes import streaks as streaks_mod

        async def _fast_ib(request, symbol):
            return _closes(30)

        async def _drive():
            with patch.object(streaks_mod, "_read_cached_envelope", return_value=None), \
                 patch.object(streaks_mod, "_fetch_ib_closes", new=_fast_ib), \
                 patch.object(streaks_mod, "_write_cached_closes"), \
                 patch.object(streaks_mod, "MAX_INFLIGHT_LADDERS", 1):
                request = MagicMock()
                out = []
                for symbol in ("AAA", "BBB", "CCC"):
                    out.append(await streaks_mod.daily_streaks(symbol, request))
                return out

        results = asyncio.run(_drive())
        assert all(r["source"] == "ib" for r in results)
        from api.routes import streaks as streaks_mod
        assert streaks_mod._ladders_inflight == 0
