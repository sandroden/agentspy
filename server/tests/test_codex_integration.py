"""End-to-end capture against local upstreams, without external API calls."""
import asyncio
import contextlib
import importlib.util
import json
from pathlib import Path
import threading
import time

import httpx
import pytest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import StreamingResponse
from starlette.routing import Route
from starlette.testclient import TestClient
from websockets.asyncio.server import serve

from agentspy_server.app import create_app


def response(rid='resp-1', text='Caffè ☕'):
    return {'id': rid, 'object': 'response', 'status': 'completed', 'output': [
        {'id': 'msg-' + rid, 'type': 'message', 'role': 'assistant', 'status': 'completed',
         'content': [{'type': 'output_text', 'text': text, 'annotations': []}]}],
        'usage': {'input_tokens': 100, 'input_tokens_details': {'cached_tokens': 60},
                  'output_tokens': 20, 'total_tokens': 120, 'output_tokens_details': {'reasoning_tokens': 10}}}


def wire_events(rid='resp-1', text='Caffè ☕'):
    r = response(rid, text)
    item = r['output'][0]
    return [
        {'type': 'response.created', 'response': {**r, 'status': 'in_progress', 'output': []}},
        {'type': 'response.output_item.added', 'output_index': 0, 'item': {**item, 'content': []}},
        {'type': 'response.output_text.delta', 'output_index': 0, 'content_index': 0, 'delta': text},
        {'type': 'response.output_item.done', 'output_index': 0, 'item': item},
        {'type': 'response.completed', 'response': r},
    ]


@pytest.fixture
def codex_env(monkeypatch):
    monkeypatch.setenv('AGENTSPY_PROVIDER', 'openai-responses')
    monkeypatch.setenv('AGENTSPY_RUNTIME', 'codex')


def wait_stats(client, sid, count):
    for _ in range(100):
        stats = client.get(f'/api/sessions/{sid}/stats').json()
        if len(stats) == count:
            return stats
        time.sleep(.01)
    pytest.fail(f'Expected {count} round trips for {sid}, got {stats}')


def test_http_capture_raw_normalized_tokens_artifacts_and_restart(tmp_path, codex_env):
    requests = []
    async def upstream(request: Request):
        body = await request.json()
        requests.append(body)
        rid = f'resp-{len(requests)}'
        async def stream():
            for event in wire_events(rid):
                yield ('data: ' + json.dumps(event, ensure_ascii=False) + '\n\n').encode()
        return StreamingResponse(stream(), media_type='text/event-stream')
    upstream_app = Starlette(routes=[Route('/v1/responses', upstream, methods=['POST'])])
    db = str(tmp_path / 'api.db')
    app = create_app(db_path=db, upstream='http://upstream')
    body = {'model': 'gpt-test', 'stream': True, 'instructions': 'Be useful.', 'input': [
        {'role': 'user', 'content': '# AGENTS.md instructions for /repo\n\nKeep changes small.'},
        {'role': 'user', 'content': 'hello'}], 'tools': [{'type': 'function', 'name': 'exec_command', 'parameters': {'type': 'object'}}]}
    headers = {'thread-id': 'A', 'authorization': 'Bearer secret-test', 'x-agentspy-tag': 'test',
               'x-codex-turn-metadata': json.dumps({'thread_id': 'A', 'turn_id': 't1', 'request_kind': 'turn'})}
    with TestClient(app) as client:
        async def replace_client():
            await app.state.client.aclose()
            app.state.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=upstream_app), base_url='http://upstream')
            app.state.proxy.client = app.state.client
        client.portal.call(replace_client)
        reply = client.post('/v1/responses', json=body, headers=headers)
        assert reply.status_code == 200
        expected = b''.join(('data: ' + json.dumps(e, ensure_ascii=False) + '\n\n').encode() for e in wire_events())
        assert reply.content == expected
        stats = wait_stats(client, 'A', 1)
        assert (stats[0]['input_tokens'], stats[0]['cache_read_tokens'], stats[0]['output_tokens']) == (40, 60, 20)
        event = client.get(f"/api/events/{stats[0]['event_id']}").json()
        assert event['payload']['request']['body'] == body == requests[0]
        assert event['payload']['request']['headers']['authorization'] == '<redacted>'
        assert event['payload']['request']['normalized']['messages'][1]['content'][0]['text'] == 'hello'
        artifact = client.get(f"/api/events/{stats[0]['event_id']}/artifact", params={'key': 'claude-md|/repo/AGENTS.md'}).json()
        assert 'Keep changes small.' in artifact['content']
        sessions = client.get('/api/sessions').json()
        assert [s['id'] for s in sessions] == ['A']
    # A fresh process can still resolve a previous response from the DB.
    app2 = create_app(db_path=db, upstream='http://upstream')
    with TestClient(app2) as client:
        async def replace_client2():
            await app2.state.client.aclose()
            app2.state.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=upstream_app), base_url='http://upstream')
            app2.state.proxy.client = app2.state.client
        client.portal.call(replace_client2)
        continued = {**body, 'previous_response_id': 'resp-1', 'input': [{'role': 'user', 'content': 'continue'}]}
        headers['x-codex-turn-metadata'] = json.dumps({'thread_id': 'A', 'turn_id': 't2', 'request_kind': 'turn'})
        client.post('/v1/responses', json=continued, headers=headers)
        stats = wait_stats(client, 'A', 2)
        assert stats[-1]['turn_index'] == 2
        event = client.get(f"/api/events/{stats[-1]['event_id']}").json()
        assert event['payload']['request']['normalized']['context_status'] == 'reconstructed'
        assert len(event['payload']['request']['normalized']['messages']) == 4


@contextlib.contextmanager
def websocket_upstream(handler):
    ready = threading.Event()
    state = {}
    async def run():
        async with serve(handler, '127.0.0.1', 0) as server:
            state['port'] = server.sockets[0].getsockname()[1]
            state['loop'] = asyncio.get_running_loop()
            state['stop'] = asyncio.Event()
            ready.set()
            await state['stop'].wait()
    thread = threading.Thread(target=lambda: asyncio.run(run()), daemon=True)
    thread.start()
    assert ready.wait(5)
    try:
        yield f"http://127.0.0.1:{state['port']}"
    finally:
        state['loop'].call_soon_threadsafe(state['stop'].set)
        thread.join(5)


def test_websocket_multiple_responses_and_disconnect(tmp_path, codex_env):
    received = []
    async def upstream(ws):
        async for frame in ws:
            received.append(frame)
            event = json.loads(frame)
            if event.get('input') == 'interrupt':
                await ws.send(json.dumps({'type': 'response.output_text.delta', 'delta': 'partial'}))
                await ws.close()
                return
            for response_event in wire_events(f'resp-{len(received)}'):
                await ws.send(json.dumps(response_event))
    with websocket_upstream(upstream) as url:
        app = create_app(db_path=str(tmp_path / 'ws.db'), upstream=url)
        with TestClient(app) as client:
            with client.websocket_connect('/v1/responses', headers={'thread-id': 'A', 'authorization': 'Bearer test'}) as ws:
                for i in range(2):
                    raw = json.dumps({'type': 'response.create', 'model': 'gpt-test', 'input': f'prompt-{i}'})
                    ws.send_text(raw)
                    for expected in wire_events(f'resp-{i + 1}'):
                        assert ws.receive_text() == json.dumps(expected)
                    assert received[-1] == raw
                    wait_stats(client, 'A', i + 1)
                ws.send_json({'type': 'response.create', 'model': 'gpt-test', 'input': 'interrupt'})
                assert json.loads(ws.receive_text())['delta'] == 'partial'
                stats = wait_stats(client, 'A', 3)
                last = client.get(f"/api/events/{stats[-1]['event_id']}").json()
                assert last['stop_reason'] == 'interrupted'
                assert last['payload']['response']['message']['content'][0]['text'] == 'partial'
                assert 'Bearer test' not in json.dumps(last)


def test_hook_config_merge_is_idempotent_and_preserves_existing_handlers():
    path = Path(__file__).resolve().parents[2] / 'hooks/codex/install.py'
    spec = importlib.util.spec_from_file_location('codex_hooks_install', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    config = {'hooks': {'Stop': [{'hooks': [{'type': 'command', 'command': 'existing'}]}]}, 'other': 1}
    merged = module.merge_hooks(config, 'agentspy-command')
    assert module.merge_hooks(merged, 'agentspy-command') == merged
    assert len(merged['hooks']['Stop']) == 2
    assert merged['hooks']['Stop'][0]['hooks'][0]['command'] == 'existing'
    assert merged['other'] == 1


@contextlib.contextmanager
def live_server(app):
    import socket
    import uvicorn
    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, log_level='error'))
    thread = threading.Thread(target=lambda: server.run(sockets=[sock]), daemon=True)
    thread.start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(.01)
    assert server.started
    try:
        yield f'http://127.0.0.1:{port}'
    finally:
        server.should_exit = True
        thread.join(5)
        sock.close()


@pytest.mark.skipif(__import__('os').environ.get('AGENTSPY_TEST_CODEX_CLI') != '1', reason='opt-in local Codex CLI smoke test')
def test_installed_codex_cli_through_launcher(tmp_path, codex_env):
    import os
    import subprocess
    received = []
    async def upstream(request):
        body = await request.json()
        received.append(body)
        async def stream():
            for e in wire_events(text='CODEX_PROXY_OK'):
                yield ('data: ' + json.dumps(e) + '\n\n').encode()
        return StreamingResponse(stream(), media_type='text/event-stream')
    app = Starlette(routes=[Route('/v1/responses', upstream, methods=['POST'])])
    launcher = Path(__file__).resolve().parents[2] / 'scripts/codex-spy'
    with live_server(app) as upstream_url:
        proxy = create_app(db_path=str(tmp_path / 'cli.db'), upstream=upstream_url)
        with live_server(proxy) as proxy_url:
            proc = subprocess.run([
                str(launcher), '--spy-url', proxy_url, '--spy-auth', 'api', '--spy-tag', 'cli-smoke', '--',
                'exec', '--ignore-user-config', '--ephemeral', '--skip-git-repo-check', '-C', str(tmp_path),
                '-m', 'gpt-5.4', 'Reply CODEX_PROXY_OK without using tools.'
            ], env={**os.environ, 'OPENAI_API_KEY': 'fake-local-test-key'}, text=True, capture_output=True, timeout=30)
            assert proc.returncode == 0, proc.stderr
            assert 'CODEX_PROXY_OK' in proc.stdout
            with httpx.Client(base_url=proxy_url) as client:
                for _ in range(100):
                    sessions = client.get('/api/sessions').json()
                    if sessions:
                        break
                    time.sleep(.01)
                assert len(sessions) == 1
                assert sessions[0]['tag'] == 'cli-smoke'
                sid = sessions[0]['id']
                stats = wait_stats(client, sid, 1)
                event = client.get(f"/api/events/{stats[0]['event_id']}").json()
                assert event['payload']['request']['body'] == received[0]
                assert event['payload']['request']['headers']['authorization'] == '<redacted>'
                meta = json.loads(event['payload']['request']['headers']['x-codex-turn-metadata'])
                assert sid == meta['thread_id']
                assert stats[0]['turn_index'] == 1
                print('CLI request metadata keys:', sorted((received[0].get('client_metadata') or {}).keys()))


@pytest.mark.parametrize('media_type', ['text/event-stream', None])
def test_http_disconnect_after_terminal_still_persists(tmp_path, codex_env, media_type):
    async def upstream(request):
        async def stream():
            yield ('data: ' + json.dumps(wire_events()[-1]) + '\n\n').encode()
            # Keep the upstream stream open; downstream cancellation must save it.
            await asyncio.sleep(30)
        return StreamingResponse(stream(), media_type=media_type)
    upstream_app = Starlette(routes=[Route('/v1/responses', upstream, methods=['POST'])])
    with live_server(upstream_app) as upstream_url:
        proxy = create_app(db_path=str(tmp_path / 'disconnect.db'), upstream=upstream_url)
        with live_server(proxy) as proxy_url:
            with httpx.Client(base_url=proxy_url) as client:
                with client.stream('POST', '/v1/responses', headers={'thread-id': 'disconnect'},
                                   json={'model': 'gpt-test', 'input': 'hi', 'stream': True}) as response:
                    assert next(response.iter_lines()).startswith('data: ')
                stats = wait_stats(client, 'disconnect', 1)
                event = client.get(f"/api/events/{stats[0]['event_id']}").json()
                assert event['stop_reason'] == 'end_turn'
                assert event['output_tokens'] == 20


def test_hook_bridge_delivers_and_returns_empty_json(tmp_path, codex_env):
    import os
    import subprocess
    script = Path(__file__).resolve().parents[2] / 'hooks/codex/agentspy_hook.py'
    proxy = create_app(db_path=str(tmp_path / 'hooks.db'))
    with live_server(proxy) as url:
        result = subprocess.run([__import__('sys').executable, str(script)],
            input=json.dumps({'hook_event_name': 'UserPromptSubmit', 'session_id': 'hook-thread',
                              'turn_id': 'turn-1', 'prompt': 'hello'}), text=True, capture_output=True,
            env={**os.environ, 'AGENTSPY_URL': url, 'AGENTSPY_TAG': 'hook-smoke'}, timeout=3)
        assert result.returncode == 0
        assert result.stdout.strip() == '{}'
        with httpx.Client(base_url=url) as client:
            sessions = client.get('/api/sessions').json()
            assert sessions[0]['id'] == 'hook-thread'
            assert sessions[0]['tag'] == 'hook-smoke'
    result = subprocess.run([__import__('sys').executable, str(script)], input='invalid json',
                            text=True, capture_output=True, timeout=3)
    assert result.returncode == 0
    assert result.stdout.strip() == '{}'


def test_websocket_queued_and_interleaved_lanes_keep_request_identity(tmp_path, codex_env):
    async def upstream(ws):
        # Two queued requests on A, with B interleaved. A is FIFO.
        frames = [json.loads(await ws.recv()) for _ in range(3)]
        for index in (0, 2, 1):
            frame = frames[index]
            for event in wire_events('resp-' + frame['input'], frame['input']):
                await ws.send(json.dumps({**event, 'stream_id': frame['stream_id']}))
        await ws.wait_closed()
    with websocket_upstream(upstream) as url:
        with TestClient(create_app(db_path=str(tmp_path / 'lanes.db'), upstream=url)) as client:
            with client.websocket_connect('/v1/responses', headers={'thread-id': 'stale'}) as ws:
                for lane, text, turn in [('A', 'first', 't1'), ('A', 'second', 't2'), ('B', 'third', 't1')]:
                    ws.send_json({'type': 'response.create', 'model': 'gpt-test', 'input': text,
                                  'stream_id': lane, 'client_metadata': {'thread_id': lane, 'turn_id': turn}})
                for _ in range(3 * len(wire_events())):
                    ws.receive_text()
                for sid, expected in [('A', ['first', 'second']), ('B', ['third'])]:
                    stats = wait_stats(client, sid, len(expected))
                    for stat, text in zip(stats, expected):
                        event = client.get(f"/api/events/{stat['event_id']}").json()
                        assert event['payload']['request']['body']['input'] == text
                        assert event['payload']['response']['message']['content'][0]['text'] == text
                assert {s['id'] for s in client.get('/api/sessions').json()} == {'A', 'B'}
