"""A client that goes away mid-stream must not lose the round trip.

Anthropic provider, real sockets (the TestClient never cancels the stream task).
The recording runs in the ``finally`` of the tee, inside a cancelled scope: every
``await`` added on that path (``prepare_record`` in a thread, for one) loses the
record unless the block is shielded — see ``ProxyForwarder``.
"""
import asyncio
import contextlib
import json
import socket
import threading
import time

import httpx
import pytest
import uvicorn
from starlette.applications import Starlette
from starlette.responses import StreamingResponse
from starlette.routing import Route

from agentspy_server.app import create_app


@contextlib.contextmanager
def live_server(app):
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
    thread = threading.Thread(target=lambda: server.run(sockets=[sock]), daemon=True)
    thread.start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.01)
    assert server.started
    try:
        yield f"http://127.0.0.1:{sock.getsockname()[1]}"
    finally:
        server.should_exit = True
        thread.join(5)
        sock.close()


def sse(name, data):
    return f"event: {name}\ndata: {json.dumps(data)}\n\n".encode()


def test_client_disconnect_mid_stream_still_records_the_round_trip(tmp_path):
    async def upstream(request):
        async def stream():
            yield sse("message_start", {"type": "message_start", "message": {
                "id": "msg_1", "model": "claude-x", "role": "assistant",
                "usage": {"input_tokens": 10, "output_tokens": 0}}})
            # The upstream keeps the stream open: the client leaves first (Esc).
            await asyncio.sleep(30)
        return StreamingResponse(stream(), media_type="text/event-stream")

    upstream_app = Starlette(routes=[Route("/v1/messages", upstream, methods=["POST"])])
    with live_server(upstream_app) as upstream_url:
        proxy = create_app(db_path=str(tmp_path / "disconnect.db"), upstream=upstream_url)
        with live_server(proxy) as proxy_url, httpx.Client(base_url=proxy_url) as client:
            body = {"model": "claude-x", "stream": True,
                    "messages": [{"role": "user", "content": "hi"}]}
            with client.stream("POST", "/v1/messages", json=body,
                               headers={"x-claude-code-session-id": "gone"}) as response:
                assert next(response.iter_lines()).startswith("event: ")
            for _ in range(300):
                sessions = client.get("/api/sessions").json()
                if sessions:
                    break
                time.sleep(0.01)
            assert sessions, "the interrupted round trip was not recorded"
            # who closed it is recorded, and the summary says the stream was cut
            session_id = sessions[0]["id"]
            for _ in range(300):
                events = client.get(f"/api/sessions/{session_id}/events").json()
                if events:
                    break
                time.sleep(0.01)
            rt = next(e for e in events if e["kind"] == "round_trip")
            assert rt["truncated"] == {"closed_by": "client", "blocks": []}
            detail = client.get(f"/api/events/{rt['id']}").json()
            assert detail["payload"]["response"]["closed_by"] == "client"
