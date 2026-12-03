"""T-620: /orders/modify must put the overnight flag on the ib_order_manage argv.

Dropping the flag left the outsideRth argv test green, so a stock limit
modify never reached the overnight session.
"""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient


def _post(monkeypatch, tmp_path, body: dict):
    from scripts.api import server
    from api import subprocess as bridge

    monkeypatch.setattr(server, "is_trusted_local_request", lambda _request: True)
    monkeypatch.setattr(server, "test_mode", False)
    monkeypatch.setattr(server, "_refuse_if_trading_halted", lambda: None)
    calls = []
    (tmp_path / "ib_order_manage.py").write_text("# mocked\n")
    monkeypatch.setattr(bridge, "SCRIPTS_DIR", tmp_path)
    monkeypatch.setattr(bridge, "_acquire_subprocess_slot", AsyncMock(return_value=True))
    monkeypatch.setattr(bridge, "_release_subprocess_slot", lambda: None)
    proc = SimpleNamespace(
        returncode=0,
        communicate=AsyncMock(return_value=(json.dumps({
            "status": "ok",
            "message": "modified",
            "replaced": True,
        }).encode(), b"")),
    )
    monkeypatch.setattr(bridge.asyncio, "create_subprocess_exec", AsyncMock(return_value=proc))

    async def fake_run(script, args, **kwargs):
        calls.append((script, list(args)))
        return await bridge.run_script(script, args, **kwargs)

    monkeypatch.setattr(server, "_run_ib_script_with_recovery", fake_run)
    response = TestClient(server.app).post("/orders/modify", json=body)
    return response, calls


def test_modify_appends_overnight(monkeypatch, tmp_path):
    response, calls = _post(monkeypatch, tmp_path, {
        "orderId": 42, "permId": 420042, "overnight": True,
    })
    assert response.status_code == 200, response.text
    assert calls[0][0] == "ib_order_manage.py"
    assert "--overnight" in calls[0][1]
    assert "--no-overnight" not in calls[0][1]


def test_modify_appends_no_overnight(monkeypatch, tmp_path):
    response, calls = _post(monkeypatch, tmp_path, {
        "orderId": 42, "permId": 420042, "overnight": False,
    })
    assert response.status_code == 200, response.text
    assert "--no-overnight" in calls[0][1]
    assert "--overnight" not in calls[0][1]


def test_modify_maps_include_overnight(monkeypatch, tmp_path):
    _response, calls = _post(monkeypatch, tmp_path, {
        "orderId": 42, "permId": 420042, "includeOvernight": True,
    })
    assert "--overnight" in calls[0][1]
