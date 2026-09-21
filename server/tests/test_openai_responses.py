import copy
import json

import pytest

from agentspy_server.providers.openai_responses import OpenAIResponsesAdapter, ResponsesCollector, normalize_request
from agentspy_server.correlate import Correlator
from agentspy_server.runtimes.codex import CodexRuntime
from agentspy_server.store import Store, build_summary


def record(sid='thread-a', turn='turn-1', text='same prompt', response_id='resp-1'):
    body = {'model': 'gpt-test', 'instructions': 'Be useful.', 'input': [{'role': 'user', 'content': text}]}
    response = {'id': response_id, 'status': 'completed', 'output': [
        {'type': 'function_call', 'id': 'fc-1', 'call_id': 'call-1', 'name': 'exec_command', 'arguments': '{"cmd":"pwd"}'}],
        'usage': {'input_tokens': 100, 'input_tokens_details': {'cached_tokens': 60}, 'output_tokens': 20,
                  'output_tokens_details': {'reasoning_tokens': 10}}}
    adapter = OpenAIResponsesAdapter()
    return {'provider': adapter.name, 'path': '/v1/responses', 'status': 200,
            'timing': {'ts_start': 1, 'total_s': 1},
            'request': {'body': body, 'analysis': adapter.analyze_request(body),
                        'headers': {'thread-id': sid, 'x-codex-turn-metadata': json.dumps({'thread_id': sid, 'turn_id': turn, 'request_kind': 'turn'})}},
            'response': adapter.json_response_summary(response)}


def prepared(**kwargs):
    r = record(**kwargs)
    OpenAIResponsesAdapter().prepare_record(r, lambda _: None)
    return r


def test_usage_cache_and_reasoning_are_not_counted_twice():
    r = record()
    usage = OpenAIResponsesAdapter().normalize_usage(r['response']['usage'])
    assert usage['input_tokens'] == 40
    assert usage['cache_read_tokens'] == 60
    assert usage['output_tokens'] == 20
    assert usage['cache_write_tokens'] == 0
    assert usage['cache_write_1h_tokens'] is None
    assert OpenAIResponsesAdapter().normalize_usage({})['input_tokens'] is None


def test_request_normalization_keeps_custom_tools_images_and_unknown_items():
    body = {'instructions': 'rules', 'input': [
        {'type': 'custom_tool_call', 'call_id': 'c', 'name': 'apply_patch', 'input': '*** patch'},
        {'type': 'custom_tool_call_output', 'call_id': 'c', 'output': 'done'},
        {'role': 'user', 'content': [{'type': 'input_image', 'image_url': 'data:image/png;base64,AA=='}]},
        {'type': 'future_item', 'opaque': 'preserved'},
        {'type': 'reasoning', 'encrypted_content': 'opaque'}]}
    original = copy.deepcopy(body)
    view = normalize_request(body)
    assert view['messages'][0]['content'][0]['input'] == '*** patch'
    assert view['messages'][1]['content'][0]['tool_use_id'] == 'c'
    assert view['messages'][2]['content'][0]['source']['data'] == 'AA=='
    assert view['messages'][3]['content'][0]['raw']['opaque'] == 'preserved'
    assert view['messages'][4]['content'][0]['type'] == 'unknown'
    assert body == original


def test_sse_arbitrary_byte_boundaries_and_terminal_authority():
    c = ResponsesCollector()
    response = record()['response']['body']
    response['output'] = [{'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': 'Caffè ☕'}]}]
    data = ('event: response.completed\r\ndata: ' + json.dumps({'type': 'response.completed', 'response': response}, ensure_ascii=False) + '\r\n\r\n').encode()
    for byte in data:
        c.feed(bytes([byte]))
    result = c.finalize()
    assert result['message']['content'][0]['text'] == 'Caffè ☕'
    assert result['usage']['output_tokens'] == 20
    assert result['stop_reason'] == 'end_turn'


def test_interrupted_stream_preserves_partial_text():
    c = ResponsesCollector()
    c.feed_event({'type': 'response.output_text.delta', 'delta': 'partial'})
    result = c.finalize()
    assert result['message']['content'][0]['text'] == 'partial'
    assert result['stop_reason'] == 'interrupted'


@pytest.mark.parametrize('status', ['failed', 'incomplete', 'cancelled'])
def test_terminal_failures(status):
    c = ResponsesCollector()
    c.feed_event({'type': 'response.' + status, 'response': {'status': status, 'output': []}})
    assert c.finalize()['stop_reason'] == ('error' if status == 'failed' else status)


def test_incremental_context_resolves_from_persisted_predecessor(tmp_path):
    db = tmp_path / 'test.db'
    prior = prepared()
    with_store = Store(db, runtime=CodexRuntime())
    with_store.insert_event(session_id='thread-a', kind='round_trip', payload=prior)
    with_store.close()
    store = Store(db, runtime=CodexRuntime())
    r = record(turn='turn-2')
    r['request']['body']['previous_response_id'] = 'resp-1'
    wire = copy.deepcopy(r['request']['body'])
    OpenAIResponsesAdapter().prepare_record(r, store.response_record)
    view = r['request']['normalized']
    assert view['context_status'] == 'reconstructed'
    assert len(view['messages']) == 3
    assert view['messages'][1]['content'][0]['id'] == 'call-1'
    assert r['request']['body'] == wire
    r['request']['body']['previous_response_id'] = 'missing'
    OpenAIResponsesAdapter().prepare_record(r, store.response_record)
    assert r['request']['normalized']['context_status'] == 'partial'
    assert len(r['request']['normalized']['messages']) == 1
    store.close()


def test_explicit_ids_separate_identical_prompts_and_survive_compaction():
    c = Correlator(runtime=CodexRuntime())
    assert c.correlate_round_trip(prepared())['session_id'] == 'thread-a'
    assert c.correlate_round_trip(prepared(sid='thread-b'))['session_id'] == 'thread-b'
    info = c.correlate_round_trip(prepared(turn='turn-2', text='compacted history'))
    assert info['session_id'] == 'thread-a'
    assert info['turn_index'] == 2
    assert c.correlate_round_trip(prepared(turn='turn-2'))['turn_index'] == 2
    assert c.session_for_tool_use('call-1') == 'thread-a'


def test_hooks_and_wire_turn_ids_do_not_double_count():
    c = Correlator(runtime=CodexRuntime())
    c.correlate_hook({'session_id': 'thread-a', 'hook_event_name': 'UserPromptSubmit', 'turn_id': 'turn-1', 'prompt': 'hello'})
    assert c.correlate_round_trip(prepared())['turn_index'] == 1
    c.correlate_hook({'session_id': 'thread-a', 'hook_event_name': 'UserPromptSubmit', 'turn_id': 'turn-1', 'prompt': 'hello'})
    assert c.correlate_round_trip(prepared())['turn_index'] == 1


def test_child_thread_identity_and_rehydration():
    c = Correlator(runtime=CodexRuntime())
    c.correlate_hook({'session_id': 'parent', 'agent_id': 'child', 'agent_type': 'worker', 'hook_event_name': 'SubagentStart'})
    r = prepared(sid='child')
    info = c.correlate_round_trip(r)
    assert info['session_id'] == 'child'
    assert info['parent_session_id'] == 'parent'
    c2 = Correlator(runtime=CodexRuntime())
    c2.rehydrate([{'id': 'child', 'agent_id': 'child', 'parent_session_id': 'parent'}],
                 [{'session_id': 'child', 'kind': 'round_trip', 'turn_index': 1, 'summary': build_summary('round_trip', None, r, CodexRuntime())}])
    assert c2.correlate_round_trip(r)['turn_index'] == 1
    assert c2.correlate_round_trip(prepared(sid='child', turn='turn-2'))['turn_index'] == 2


def test_summary_upgrade_and_restart_preserve_native_turns_without_payload_reads(tmp_path):
    db = tmp_path / 'restart.db'
    runtime = CodexRuntime()
    store = Store(db, runtime=runtime, provider=OpenAIResponsesAdapter())
    store.upsert_session('thread-a', started_at=1, ended_at=2)
    # Native identity must work even without a user message to fingerprint.
    r = record()
    r['request']['body']['input'] = []
    OpenAIResponsesAdapter().prepare_record(r, lambda _: None)
    event_id = store.insert_event(session_id='thread-a', kind='round_trip',
                                 turn_index=4, ts_start=1, payload=r)
    store.insert_event(session_id='thread-a', kind='hook', subkind='UserPromptSubmit',
                       turn_index=5, ts_start=2,
                       payload={'turn_id': 'turn-hook', 'prompt': 'next question'})
    # Simulate stale summaries (any version other than the current one).
    store._conn.execute("UPDATE event_summaries SET version=0, summary='{}'")
    store._conn.commit()
    store.close()

    store = Store(db, runtime=runtime, provider=OpenAIResponsesAdapter())
    assert store.backfill_summaries()['summarized'] == 2
    assert store.backfill_summaries()['summarized'] == 0
    queries = []
    store._conn.set_trace_callback(queries.append)
    snap = store.rehydration_snapshot(0)
    store.get_session_events('thread-a')
    store.get_session_stats('thread-a')
    assert not any('payload' in q.lower() for q in queries)
    store._conn.set_trace_callback(None)
    assert all('payload' not in e for e in snap['events'])
    restored = Correlator(runtime=runtime)
    restored.rehydrate(snap['sessions'], snap['events'])
    assert restored.correlate_round_trip(r)['turn_index'] == 4
    assert restored.correlate_round_trip(prepared(turn='turn-hook'))['turn_index'] == 5
    assert restored.correlate_round_trip(prepared(turn='turn-new'))['turn_index'] == 6
    assert restored.session_for_tool_use('call-1') == 'thread-a'
    assert store.response_record('resp-1') == r
    assert store.get_event_summary(event_id)['id'] == event_id
    store.close()


def test_normalized_summary_and_indexed_predecessor_lookup(tmp_path):
    store = Store(tmp_path / 'lookup.db', runtime=CodexRuntime(), provider=OpenAIResponsesAdapter())
    store.upsert_session('thread-a', started_at=1)
    r = prepared(text='# AGENTS.md instructions for /repo\n\nBe careful.')
    event_id = store.insert_event(session_id='thread-a', kind='round_trip', payload=r)
    replacement = prepared(text='latest capture')
    latest_id = store.insert_event(session_id='thread-a', kind='round_trip', payload=replacement)
    # Same response ID from another provider must not shadow a Responses record.
    other = prepared(text='unrelated')
    other['provider'] = 'anthropic'
    store.insert_event(session_id='thread-a', kind='round_trip', payload=other)
    stats = store.get_session_stats('thread-a')
    assert any(a['label'] == 'AGENTS.md' for a in stats[0]['artifacts'])
    assert store.get_event_summary(event_id)['input_snippet'] == ''  # instructions, not a user prompt
    assert store.get_event_summary(latest_id)['input_snippet'] == 'latest capture'
    queries = []
    store._conn.set_trace_callback(queries.append)
    assert store.response_record('resp-1') == replacement
    assert store.response_record('missing') is None
    store._conn.set_trace_callback(None)
    lookups = [q for q in queries if 'SELECT e.payload' in q]
    assert len(lookups) == 2
    assert not any('json_extract(payload' in q or 'json_valid(payload' in q for q in queries)
    plan = store._conn.execute('EXPLAIN QUERY PLAN ' + lookups[0]).fetchall()
    assert any('idx_summaries_response' in row['detail'] for row in plan)
    store.delete_sessions(['thread-a'])
    assert store.response_record('resp-1') is None
    store.close()


def test_websocket_frame_identity_overrides_stale_handshake():
    r = prepared()
    r['request']['body']['client_metadata'] = {'thread_id': 'thread-b', 'turn_id': 'turn-2'}
    c = Correlator(runtime=CodexRuntime())
    assert c.correlate_round_trip(prepared())['session_id'] == 'thread-a'
    info = c.correlate_round_trip(r)
    assert info['session_id'] == 'thread-b'
    assert info['turn_index'] == 1
    r['request']['body']['client_metadata']['turn_id'] = 'turn-3'
    assert c.correlate_round_trip(r)['turn_index'] == 2


def test_child_prompt_hook_advances_child_only():
    c = Correlator(runtime=CodexRuntime())
    info = c.correlate_hook({'session_id': 'parent', 'agent_id': 'child',
                            'hook_event_name': 'UserPromptSubmit', 'turn_id': 'turn-1', 'prompt': 'work'})
    assert info['session_id'] == 'child'
    assert info['turn_index'] == 1
    assert c.correlate_round_trip(prepared(sid='child'))['turn_index'] == 1
    assert c.session_state['parent'].turn_index == 0


def test_chatgpt_error_envelope_is_not_a_successful_response():
    result = OpenAIResponsesAdapter().json_response_summary({'detail': 'Model unavailable'})
    assert result['stop_reason'] == 'error'
    assert result['error'] == 'Model unavailable'


def test_websocket_warmup_has_separate_service_identity():
    r = prepared()
    r['request']['body']['generate'] = False
    info = Correlator(runtime=CodexRuntime()).correlate_round_trip(r)
    assert info['session_id'] == 'codex-service:thread-a:warmup'
    assert info['parent_session_id'] == 'thread-a'
    assert info['service_kind'] == 'warmup'


def chatgpt_login_body():
    """Shape observed with a ChatGPT login (CLI 0.155.1, gpt-6-astra): no `tools`
    nor `instructions` fields — tools in an `additional_tools` item grouped by
    namespace, instructions as leading `developer` messages, the user's words
    after a message of injected blocks."""
    text = lambda role, *parts: {'type': 'message', 'role': role,
                                 'content': [{'type': 'input_text', 'text': p} for p in parts]}
    return {'model': 'gpt-6-astra', 'stream': True, 'input': [
        {'type': 'additional_tools', 'role': 'developer', 'tools': [
            {'type': 'namespace', 'name': 'functions', 'tools': [
                {'type': 'custom', 'name': 'exec', 'description': 'Run JavaScript'},
                {'type': 'function', 'name': 'wait', 'parameters': {'type': 'object'}}]},
            {'type': 'namespace', 'name': 'clock', 'tools': [{'type': 'function', 'name': 'now'}]}]},
        text('developer', 'You are Codex.'),
        text('developer', '<skills_instructions>\nskills', '<permissions instructions>\nsandbox'),
        text('user', '<recommended_plugins>\nplugins', '<environment_context>\n<cwd>/repo</cwd>'),
        text('user', 'What is wrong with add()?'),
        {'type': 'custom_tool_call', 'call_id': 'call_1', 'name': 'exec', 'input': 'text(1)'},
        {'type': 'custom_tool_call_output', 'call_id': 'call_1', 'output': [
            {'type': 'input_text', 'text': 'Script completed\n'}, {'type': 'input_text', 'text': '{"exit_code":1}'}]},
        text('developer', 'mid-conversation note'),
    ]}


def test_chatgpt_login_shape_tools_instructions_and_prompt():
    view = normalize_request(chatgpt_login_body())
    assert [(t.get('namespace'), t['name']) for t in view['tools']] == [
        ('functions', 'exec'), ('functions', 'wait'), ('clock', 'now')]
    assert view['tools'][1]['input_schema'] == {'type': 'object'}
    assert [b['text'].split('\n')[0] for b in view['system']] == [
        'You are Codex.', '<skills_instructions>', '<permissions instructions>']
    # only the LEADING developer messages are instructions
    assert [m['role'] for m in view['messages']] == ['user', 'user', 'assistant', 'user', 'developer']
    # an all-text tool output is a string, as on the Anthropic wire
    assert view['messages'][3]['content'][0]['content'] == 'Script completed\n{"exit_code":1}'
    analysis = OpenAIResponsesAdapter().analyze_request(chatgpt_login_body())
    assert analysis['tools']['count'] == 3 and analysis['system_chars'] > 0

    runtime = CodexRuntime()
    assert runtime.last_user_message(view['messages'][:2])['content'][0]['text'] == 'What is wrong with add()?'
    artifacts = runtime.extract_artifacts(view)
    labels = [a['label'] for a in artifacts]
    assert labels == ['Instructions', 'skills instructions', 'permissions instructions',
                      'Developer instructions 5', 'Tool definitions']
    assert len({(a['kind'], a['path'] or a['label']) for a in artifacts}) == len(artifacts)

    r = {'provider': 'openai-responses', 'request': {'headers': {}, 'body': chatgpt_login_body()}}
    OpenAIResponsesAdapter().prepare_record(r, lambda _: None)
    assert build_summary('round_trip', None, r, runtime)['input_snippet'] == 'What is wrong with add()?'


def test_empty_instructions_are_not_a_system_block():
    assert normalize_request({'model': 'gpt-test', 'input': 'hi'})['system'] == []


def test_incremental_request_inherits_instructions_and_tools():
    first = {'provider': 'openai-responses', 'request': {'headers': {}, 'body': chatgpt_login_body()},
             'response': {'body': {'id': 'resp-1', 'output': []}}}
    adapter = OpenAIResponsesAdapter()
    adapter.prepare_record(first, lambda _: None)
    follow = {'provider': 'openai-responses', 'request': {'headers': {}, 'body': {
        'model': 'gpt-6-astra', 'previous_response_id': 'resp-1',
        'input': [{'type': 'message', 'role': 'developer', 'content': 'a developer turn'}]}}}
    adapter.prepare_record(follow, lambda rid: first if rid == 'resp-1' else None)
    view = follow['request']['normalized']
    assert view['context_status'] == 'reconstructed'
    assert view['system'] == first['request']['normalized']['system']
    assert len(view['tools']) == 3
    assert view['messages'][-1]['role'] == 'developer'
