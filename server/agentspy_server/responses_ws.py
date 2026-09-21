"""Transparent Responses WebSocket relay, one captured record per generation.

The UI's /ws remains separate. Frames are forwarded unchanged; interpretation
only creates the same records emitted by the HTTP/SSE proxy.
"""
import asyncio
import json
import logging
import time
from collections import deque

from starlette.websockets import WebSocketDisconnect
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

from .proxy import redact_headers

logger = logging.getLogger(__name__)
TERMINAL = {"response.completed", "response.failed", "response.incomplete", "response.cancelled", "error"}


async def relay(websocket):
    proxy = websocket.app.state.proxy
    if proxy.provider.name != "openai-responses":
        await websocket.close(code=1008)
        return
    upstream = proxy.upstream.replace("https://", "wss://", 1).replace("http://", "ws://", 1)
    url = upstream + websocket.url.path
    if websocket.url.query:
        url += "?" + websocket.url.query
    headers = {k: v for k, v in websocket.headers.items()
               if k.lower() not in {"host", "connection", "upgrade", "content-length"}
               and not k.lower().startswith("sec-websocket-")}
    protocols = websocket.scope.get("subprotocols") or None
    pending = {}
    saves = set()

    async def finish(key, error=None):
        queue = pending.get(key)
        if not queue:
            return
        record, collector = queue.popleft()
        if not queue:
            del pending[key]
        record["response"] = collector.finalize()
        if error:
            record["response"].update(stop_reason="interrupted", error={"message": error})
        record["timing"]["total_s"] = round(time.time() - record["timing"]["ts_start"], 3)
        # A downstream disconnect cancels the pump; persistence must outlive it.
        save = asyncio.create_task(proxy._emit_safe(record))
        saves.add(save)
        save.add_done_callback(saves.discard)
        await asyncio.shield(save)

    try:
        async with connect(url, additional_headers=headers, subprotocols=protocols,
                           max_size=None, proxy=None) as remote:
            await websocket.accept(subprotocol=remote.subprotocol)

            async def outgoing():
                while True:
                    frame = await websocket.receive()
                    if frame["type"] == "websocket.disconnect":
                        return
                    data = frame.get("text") if frame.get("text") is not None else frame.get("bytes")
                    try:
                        event = json.loads(data)
                    except (ValueError, TypeError):
                        event = {}
                    if isinstance(event, dict) and event.get("type") == "response.create":
                        key = event.get("stream_id", "default")
                        record = {"provider": proxy.provider.name, "transport": "websocket",
                                  "method": "WS", "path": websocket.url.path, "status": 101,
                                  "tag": websocket.headers.get("x-agentspy-tag"),
                                  "timing": {"ts_start": time.time()},
                                  "request": {"headers": redact_headers(websocket.headers),
                                              "body": event, "analysis": proxy.provider.analyze_request(event)}}
                        pending.setdefault(key, deque()).append((record, proxy.provider.stream_collector()))
                    await remote.send(data)

            async def incoming():
                async for data in remote:
                    if isinstance(data, str):
                        await websocket.send_text(data)
                    else:
                        await websocket.send_bytes(data)
                    try:
                        event = json.loads(data)
                    except (ValueError, TypeError):
                        continue
                    if not isinstance(event, dict):
                        continue
                    key = event.get("stream_id", "default")
                    entry = pending.get(key)
                    if entry:
                        record, collector = entry[0]
                        record["timing"].setdefault("ttfb_s", round(time.time() - record["timing"]["ts_start"], 3))
                        collector.feed(("data: " + json.dumps(event) + "\n\n").encode())
                        if event.get("type") in TERMINAL:
                            await finish(key)

            tasks = [asyncio.create_task(outgoing()), asyncio.create_task(incoming())]
            try:
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
    except (WebSocketDisconnect, ConnectionClosed):
        pass
    except Exception:
        logger.exception("agentspy: Responses WebSocket relay failed")
    finally:
        for key in list(pending):
            while key in pending:
                await finish(key, "WebSocket closed before response completion")
        if saves:
            await asyncio.gather(*list(saves), return_exceptions=True)
        try:
            await websocket.close()
        except RuntimeError:
            pass
