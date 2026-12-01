"""PERF-076: model-gateway HTTP must reuse one TCP socket.

``_default_post`` used ``httpx.post`` for JSON bodies and a fresh
``httpx.Client`` for streams. Each call opened a new TCP (and TLS, on
provider hosts) handshake. Newsfeed tags, embeddings and chat all share
this adapter. Five sequential posts, and five sequential streams, on one
thread must share a keep-alive socket.
"""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from model_gateway import engine

_BODY = json.dumps({"ok": True}).encode()


def _serve(connections):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = 2

        def setup(self):
            super().setup()
            connections["n"] += 1

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(_BODY)))
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            self.wfile.write(_BODY)

        def log_message(self, *_args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def _stop(server, thread):
    closer = getattr(engine, "close_http_client", None)
    if closer:
        closer()
    server.shutdown()
    thread.join(timeout=2)


def test_five_sequential_posts_use_one_tcp_connection():
    connections = {"n": 0}
    server, thread = _serve(connections)
    host, port = server.server_address
    url = f"http://{host}:{port}/v1/messages"
    try:
        for index in range(5):
            status, _text, payload = engine._request(
                engine._default_post,
                url,
                {"content-type": "application/json"},
                {"n": index},
                timeout=5,
            )
            assert status == 200
            assert payload == {"ok": True}
        assert connections["n"] == 1, (
            f"TCP connections {connections['n']} for 5 sequential posts (want 1)"
        )
    finally:
        _stop(server, thread)


def test_five_sequential_streams_use_one_tcp_connection():
    connections = {"n": 0}
    server, thread = _serve(connections)
    host, port = server.server_address
    url = f"http://{host}:{port}/v1/messages"
    try:
        for index in range(5):
            status, text, payload = engine._request(
                engine._default_post,
                url,
                {"content-type": "application/json"},
                {"n": index},
                timeout=5,
                stream=True,
                max_bytes=4096,
            )
            assert status == 200
            assert payload == {"ok": True}
            assert "ok" in text
        assert connections["n"] == 1, (
            f"TCP connections {connections['n']} for 5 sequential streams (want 1)"
        )
    finally:
        _stop(server, thread)
