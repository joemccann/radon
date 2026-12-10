"""PERF-088: a healthy cloud Gateway probe opens one TCP connection.

``/health/lite`` runs every 5s and the recovery heartbeat every 15s. Each
call used to connect once to see the port, close, then connect again for
the API version exchange. The verdicts stay the same on one socket.
"""
from __future__ import annotations

import asyncio
import socket
import threading

from scripts.api import ib_gateway


def _serve(handler):
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", 0))
    server.listen(8)
    server.settimeout(2.0)
    port = server.getsockname()[1]
    accepted = {"n": 0}

    def _run():
        while True:
            try:
                conn, _addr = server.accept()
            except OSError:
                return
            accepted["n"] += 1
            try:
                handler(conn)
            finally:
                try:
                    conn.close()
                except OSError:
                    pass

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
    return server, port, accepted, thread


def _count_probe(monkeypatch, port):
    calls = {"n": 0}
    real = ib_gateway.socket.create_connection

    def counting(address, timeout=None):
        calls["n"] += 1
        return real(("127.0.0.1", port), timeout)

    monkeypatch.setattr(ib_gateway.socket, "create_connection", counting)
    return calls


def test_healthy_cloud_probe_opens_one_tcp_connection(monkeypatch):
    def handler(conn):
        conn.settimeout(1.0)
        try:
            conn.recv(64)
        except OSError:
            return
        conn.sendall(b"API\x00ok")

    server, port, accepted, _thread = _serve(handler)
    calls = _count_probe(monkeypatch, port)
    try:
        result = asyncio.run(ib_gateway._check_cloud())
    finally:
        server.close()

    assert result["port_listening"] is True
    assert result["upstream_dead"] is False
    assert result["service_state"] == "reachable"
    assert calls["n"] <= 1, f"cloud probe TCP connects {calls['n']} (want 1)"
    assert accepted["n"] <= 1


def test_protocol_wedge_stays_upstream_dead_on_one_connection(monkeypatch):
    """A listener that accepts and sends nothing is still upstream_dead."""

    def handler(conn):
        conn.settimeout(0.2)
        try:
            conn.recv(64)
        except OSError:
            return

    server, port, accepted, _thread = _serve(handler)
    calls = _count_probe(monkeypatch, port)
    try:
        result = asyncio.run(ib_gateway._check_cloud())
    finally:
        server.close()

    assert result["port_listening"] is True
    assert result["upstream_dead"] is True
    assert result["service_state"] == "unhealthy"
    assert calls["n"] <= 1, f"wedge probe TCP connects {calls['n']} (want 1)"
    assert accepted["n"] <= 1
