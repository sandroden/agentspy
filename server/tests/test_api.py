from starlette.testclient import TestClient

from agentspy_server.app import create_app


def test_api_sessions_events_and_stats(tmp_path):
    db_path = str(tmp_path / "api.db")
    app = create_app(db_path=db_path, upstream="http://unused.invalid")

    with TestClient(app) as client:
        store = app.state.store
        store.upsert_session("s1", tag="t1", started_at=1.0, ended_at=2.0, live=True)
        event_id = store.insert_event(
            session_id="s1",
            kind="round_trip",
            turn_index=0,
            ts_start=1.0,
            ts_end=1.5,
            ttfb_s=0.1,
            model="claude-x",
            status=200,
            input_tokens=5,
            output_tokens=3,
            cache_read_tokens=0,
            cache_write_tokens=0,
            payload={
                "request": {"body": {}, "analysis": {"system_chars": 10}},
                "response": {"message": {"content": [{"type": "text", "text": "ok"}]}},
            },
        )

        r = client.get("/api/sessions")
        assert r.status_code == 200
        sessions = r.json()
        assert any(s["id"] == "s1" and s["tag"] == "t1" for s in sessions)

        r = client.get("/api/sessions/s1/events")
        assert r.status_code == 200
        events = r.json()
        assert len(events) == 1
        assert events[0]["id"] == event_id
        assert events[0]["snippet"] == "ok"
        assert "payload" not in events[0]
        assert events[0]["advisor"] is None  # no server-side advisor call in this round trip

        r = client.get(f"/api/events/{event_id}")
        assert r.status_code == 200
        full = r.json()
        assert full["payload"]["response"]["message"]["content"][0]["text"] == "ok"

        r = client.get("/api/events/999999")
        assert r.status_code == 404

        r = client.get("/api/sessions/s1/stats")
        assert r.status_code == 200
        stats = r.json()
        assert len(stats) == 1
        assert stats[0]["system_chars"] == 10
        assert stats[0]["advisor"] is None


def test_foreign_host_header_is_rejected(tmp_path):
    """TrustedHostMiddleware mitigates DNS rebinding: a foreign Host -> 400,
    while the legitimate host passes."""
    app = create_app(db_path=str(tmp_path / "host.db"), upstream="http://unused.invalid")

    with TestClient(app) as client:
        r = client.get("/api/sessions", headers={"host": "evil.example.com"})
        assert r.status_code == 400
        r = client.get("/api/sessions", headers={"host": "127.0.0.1:8082"})
        assert r.status_code == 200


def test_api_delete_session_single(tmp_path):
    db_path = str(tmp_path / "del_api.db")
    app = create_app(db_path=db_path, upstream="http://unused.invalid")

    with TestClient(app) as client:
        store = app.state.store
        store.upsert_session("p", started_at=0.0, live=True)
        store.upsert_session("c", parent_session_id="p", started_at=1.0, live=True)
        store.insert_event(session_id="p", kind="round_trip", ts_start=0.0)
        store.insert_event(session_id="c", kind="round_trip", ts_start=1.0)

        r = client.delete("/api/sessions/p")
        assert r.status_code == 200
        assert set(r.json()["deleted"]) == {"p", "c"}

        assert client.get("/api/sessions").json() == []
        # events of deleted sessions are no longer retrievable
        assert client.get("/api/sessions/p/events").json() == []
        assert client.get("/api/sessions/c/events").json() == []


def test_api_delete_sessions_bulk(tmp_path):
    db_path = str(tmp_path / "del_bulk.db")
    app = create_app(db_path=db_path, upstream="http://unused.invalid")

    with TestClient(app) as client:
        store = app.state.store
        store.upsert_session("a", started_at=0.0, live=True)
        store.upsert_session("b", started_at=0.0, live=True)
        store.upsert_session("keep", started_at=0.0, live=True)
        store.insert_event(session_id="a", kind="round_trip", ts_start=0.0)
        store.insert_event(session_id="b", kind="round_trip", ts_start=0.0)

        r = client.post("/api/sessions/delete", json={"ids": ["a", "b", "nope"]})
        assert r.status_code == 200
        assert sorted(r.json()["deleted"]) == ["a", "b"]

        ids = {s["id"] for s in client.get("/api/sessions").json()}
        assert ids == {"keep"}

        # body without 'ids' -> 400
        assert client.post("/api/sessions/delete", json={}).status_code == 400


def test_ingest_hook_creates_session_and_event(tmp_path):
    db_path = str(tmp_path / "api2.db")
    app = create_app(db_path=db_path, upstream="http://unused.invalid")

    with TestClient(app) as client:
        r = client.post(
            "/ingest/hook",
            json={
                "tag": "night-1",
                "payload": {
                    "session_id": "real-1",
                    "hook_event_name": "UserPromptSubmit",
                    "prompt": "do a thing",
                },
            },
        )
        assert r.status_code == 200
        body = r.json()
        assert body["session_id"] == "real-1"

        sessions = client.get("/api/sessions").json()
        assert any(s["id"] == "real-1" and s["tag"] == "night-1" for s in sessions)

        events = client.get("/api/sessions/real-1/events").json()
        assert len(events) == 1
        assert events[0]["kind"] == "hook"
        assert events[0]["subkind"] == "UserPromptSubmit"


def test_ingest_mcp_creates_event(tmp_path):
    db_path = str(tmp_path / "api3.db")
    app = create_app(db_path=db_path, upstream="http://unused.invalid")

    with TestClient(app) as client:
        r = client.post(
            "/ingest/mcp",
            json={
                "session_id": "real-1",
                "server_name": "fs",
                "method": "tools/call",
                "id": 1,
                "params": {"name": "read_file"},
                "result": {"ok": True},
                "ts_request": 10.0,
                "ts_response": 10.2,
            },
        )
        assert r.status_code == 200

        events = client.get("/api/sessions/real-1/events").json()
        assert len(events) == 1
        assert events[0]["kind"] == "mcp"
        assert events[0]["subkind"] == "fs:tools/call"


def test_api_artifact_content(tmp_path):
    """The content of a single artifact is read on demand from the payload."""
    db_path = str(tmp_path / "artifact.db")
    app = create_app(db_path=db_path, upstream="http://unused.invalid")

    with TestClient(app) as client:
        store = app.state.store
        store.upsert_session("s1", tag="t1", started_at=1.0, live=True)
        event_id = store.insert_event(
            session_id="s1",
            kind="round_trip",
            turn_index=0,
            ts_start=1.0,
            payload={
                "request": {
                    "body": {
                        "system": [{"type": "text", "text": "# You are Claude Code."}],
                        "messages": [],
                    }
                }
            },
        )

        r = client.get(f"/api/events/{event_id}/artifact?key=system|System prompt")
        assert r.status_code == 200
        item = r.json()
        assert item["content"] == "# You are Claude Code."
        assert item["format"] == "markdown"

        # missing key → 400, artifact absent from this body → 404
        assert client.get(f"/api/events/{event_id}/artifact").status_code == 400
        r = client.get(f"/api/events/{event_id}/artifact?key=claude-md|/nope/CLAUDE.md")
        assert r.status_code == 404


def test_rehydration_snapshot_is_released_after_startup(tmp_path, monkeypatch):
    """The snapshot carries the deserialized payloads of the recent sessions:
    it must not outlive the startup. As a local of the `lifespan` generator
    (suspended on its yield while the server runs) it would stay alive."""
    import gc
    import weakref

    from agentspy_server.store import Store

    class Snapshot(dict):  # a plain dict cannot be weakly referenced
        pass

    refs = []
    original = Store.rehydration_snapshot

    def tracked(self, since_ts):
        snap = Snapshot(original(self, since_ts))
        refs.append(weakref.ref(snap))
        return snap

    monkeypatch.setattr(Store, "rehydration_snapshot", tracked)
    app = create_app(db_path=str(tmp_path / "snap.db"), upstream="http://unused.invalid")
    with TestClient(app):
        gc.collect()
        assert len(refs) == 1
        assert refs[0]() is None


def test_compaction_round_trip_is_stored_on_the_session_it_compacts(tmp_path):
    """End to end through the proxy callback: the compaction call of a hooked
    session is one of ITS round trips, flagged in `subkind`, and no synthetic
    service session is created for it."""
    import asyncio

    from agentspy_server.app import _handle_round_trip

    app = create_app(db_path=str(tmp_path / "api-compact.db"), upstream="http://unused.invalid")
    instruction = (
        "CRITICAL: Respond with TEXT ONLY. Do NOT call any tools.\n\n"
        "Your task is to create a detailed summary of the conversation so far, …"
    )
    record = {
        "path": "/v1/messages",
        "status": 200,
        "timing": {"ts_start": 10.0, "total_s": 5.0},
        "request": {
            "headers": {"x-claude-code-session-id": "real-1"},
            "analysis": {"model": "claude-x"},
            "body": {
                "system": "sys-without-advisor",
                "messages": [
                    {"role": "user", "content": "first prompt"},
                    {"role": "assistant", "content": "…"},
                    {
                        "role": "user",
                        "content": [
                            {"type": "tool_result", "tool_use_id": "toolu_1", "content": "ok"},
                            {"type": "text", "text": instruction},
                        ],
                    },
                ],
            },
        },
        "response": {"message": {"content": [{"type": "text", "text": "<summary>…"}]}, "usage": {}},
    }

    with TestClient(app) as client:
        for ts, hook in ((1.0, "UserPromptSubmit"), (2.0, "PreCompact")):
            r = client.post(
                "/ingest/hook",
                json={
                    "ts": ts,
                    "payload": {"session_id": "real-1", "hook_event_name": hook, "prompt": "go"},
                },
            )
            assert r.status_code == 200
        asyncio.run(_handle_round_trip(app, record))

        assert [s["id"] for s in client.get("/api/sessions").json()] == ["real-1"]
        events = client.get("/api/sessions/real-1/events").json()
        assert [(e["kind"], e["subkind"], e["turn_index"]) for e in events] == [
            ("hook", "UserPromptSubmit", 1),
            ("hook", "PreCompact", 1),
            ("round_trip", "compaction", 1),
        ]
        stats = client.get("/api/sessions/real-1/stats").json()
        assert [s["subkind"] for s in stats] == ["compaction"]
