"""PERF-094: health-daemon Turso reads must reuse one TCP socket.

``/status`` reads ``service_health`` and ``external_probe`` on every cache
miss. ``urllib.request.urlopen`` opened a new socket for each pipeline.
ThreadingHTTPServer handles each poll on a new thread, and the IB chip polls
that route every 15s.
"""
from __future__ import annotations

import json
import socket
import threading
import time

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from health_service import turso_http


def _pipeline_body() -> bytes:
    return json.dumps({
        "results": [
            {
                "type": "ok",
                "response": {
                    "type": "execute",
                    "result": {
                        "cols": [{"name": name} for name in turso_http.SERVICE_HEALTH_COLUMNS],
                        "rows": [],
                    },
                },
            },
            {"type": "ok", "response": {"type": "close"}},
        ]
    }).encode("utf-8")


def _serve(handler):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def _stop(server, thread):
    server.shutdown()
    thread.join(timeout=2)
    turso_http.close_keepalive()


def _point(monkeypatch, server):
    host, port = server.server_address
    monkeypatch.setenv("TURSO_DB_URL", "http://%s:%s" % (host, port))
    monkeypatch.setenv("TURSO_AUTH_TOKEN", "token")
    turso_http.close_keepalive()


def _ok_handler(connections, body):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def setup(self):
            super().setup()
            connections["n"] += 1

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            self.rfile.read(length)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            return

    return Handler


def test_five_status_pairs_reuse_one_tcp_connection(monkeypatch):
    connections = {"n": 0}
    body = _pipeline_body()
    server, thread = _serve(_ok_handler(connections, body))
    _point(monkeypatch, server)
    try:
        for _ in range(5):
            health = turso_http.fetch_service_health(timeout=2.5)
            probe = turso_http.fetch_external_probe(timeout=2.5)
            assert health["state"] == "ok"
            assert probe is None
        assert connections["n"] <= 1, (
            "TCP connections %s for 5 service_health + external_probe pairs" % connections["n"]
        )
    finally:
        _stop(server, thread)


def test_status_threads_share_one_tcp_connection(monkeypatch):
    """Each /status runs on its own thread. A thread-local pool would not hit this."""
    connections = {"n": 0}
    body = _pipeline_body()
    server, thread = _serve(_ok_handler(connections, body))
    _point(monkeypatch, server)
    errors = []

    def one_status():
        try:
            health = turso_http.fetch_service_health(timeout=2.5)
            probe = turso_http.fetch_external_probe(timeout=2.5)
            assert health["state"] == "ok"
            assert probe is None
        except Exception as exc:  # noqa: BLE001 - collected for the assertion below
            errors.append(exc)

    workers = [threading.Thread(target=one_status) for _ in range(5)]
    try:
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=5)
        assert not errors, errors
        assert all(not worker.is_alive() for worker in workers)
        assert connections["n"] <= 1, (
            "TCP connections %s for 5 cross-thread status pairs" % connections["n"]
        )
    finally:
        _stop(server, thread)


def test_stale_socket_retries_one_select(monkeypatch):
    connections = {"n": 0}
    posts_on_first = {"n": 0}
    body = _pipeline_body()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def setup(self):
            super().setup()
            connections["n"] += 1
            self.conn_n = connections["n"]

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            self.rfile.read(length)
            if self.conn_n == 1:
                posts_on_first["n"] += 1
                if posts_on_first["n"] > 1:
                    self.close_connection = True
                    try:
                        self.connection.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
                    self.connection.close()
                    return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            return

    server, thread = _serve(Handler)
    _point(monkeypatch, server)
    try:
        first = turso_http.fetch_service_health(timeout=2.5)
        second = turso_http.fetch_service_health(timeout=2.5)
        assert first["state"] == "ok"
        assert second["state"] == "ok"
        assert posts_on_first["n"] == 2, "the reused socket must be the one that went stale"
        assert connections["n"] == 2, (
            "TCP connections %s; a stale SELECT retries once" % connections["n"]
        )
    finally:
        _stop(server, thread)


def test_http_error_on_reused_socket_is_not_retried(monkeypatch):
    connections = {"n": 0}
    posts = {"n": 0}
    body = _pipeline_body()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def setup(self):
            super().setup()
            connections["n"] += 1

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            self.rfile.read(length)
            posts["n"] += 1
            if posts["n"] == 1:
                self.send_response(200)
                payload = body
            else:
                self.send_response(503)
                payload = b"{}"
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *_args):
            return

    server, thread = _serve(Handler)
    _point(monkeypatch, server)
    try:
        assert turso_http.fetch_service_health(timeout=2.5)["state"] == "ok"
        failed = turso_http.fetch_service_health(timeout=2.5)
        assert failed["state"] == "unknown"
        assert failed["detail"] == "http_503"
        assert posts["n"] == 2, "an HTTP error must not be sent again"
        assert connections["n"] == 1
    finally:
        _stop(server, thread)


def test_timeout_on_reused_socket_is_not_retried(monkeypatch):
    connections = {"n": 0}
    posts = {"n": 0}
    body = _pipeline_body()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def setup(self):
            super().setup()
            connections["n"] += 1

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            self.rfile.read(length)
            posts["n"] += 1
            if posts["n"] > 1:
                time.sleep(8)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            return

    server, thread = _serve(Handler)
    _point(monkeypatch, server)
    try:
        assert turso_http.fetch_service_health(timeout=2.5)["state"] == "ok"
        failed = turso_http.fetch_service_health(timeout=0.4)
        assert failed["state"] == "unknown"
        assert failed["detail"] == "TimeoutError"
        assert posts["n"] == 2, "a timeout must not be sent again"
        assert connections["n"] == 1
    finally:
        _stop(server, thread)
