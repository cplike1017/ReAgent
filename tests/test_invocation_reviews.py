"""A reviewer may settle a known outcome, never silently retry the operation."""
import sqlite3

import fakeredis.aioredis
import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.tools.invocations import SQLiteToolInvocationRepository, invocation_fingerprint
from app.tools.schemas import ToolResult
from app.tracing.span import trace_span

URL = "/api/web/invocations"


def client_for(settings):
    cfg = settings.model_copy(update={"memory_enabled": False, "skills_enabled": False,
                                     "trace_enabled": True, "orchestrator_enabled": False})
    return TestClient(create_app(cfg, redis=fakeredis.aioredis.FakeRedis(decode_responses=True)))


def decision(item, outcome="succeeded"):
    return {"target_hash": item["target_hash"], "outcome": outcome, "actor": "operator",
            "evidence": "receipt:TX-72", "execution_stopped": True}


@pytest.mark.parametrize("outcome", ["succeeded", "failed"])
async def test_review_unknown_and_replay_without_running_tool(settings, outcome):
    with client_for(settings) as ui:
        gateway = ui.app.state.runtime.tool_gateway
        # A real, keyed call failing at result persistence leaves an uncertain record.
        def fail(*_):
            raise OSError("private storage detail")
        gateway.invocation_repo.complete = fail
        original = await gateway.execute("calculator", {"expression": "182634*52"},
                                         invocation_key="private-key", context={"session_id": "session_7"})
        assert original.error.code == "INVOCATION_PERSISTENCE_FAILED"
        listing = ui.get(URL)
        assert listing.status_code == 200
        assert all(value not in listing.text for value in ["182634", "private-key", "private storage"])
        item, = listing.json()["items"]
        assert item["tool_name"] == "calculator" and item["status"] == "UNKNOWN"
        assert item["session_id"] == "session_7" and item["reviewable"]
        path = URL + "/" + item["review_id"] + "/resolve"
        body = decision(item, outcome)
        assert ui.post(path, json={**body, "execution_stopped": False}).status_code == 422
        assert ui.post(path, json={**body, "evidence": "  "}).status_code == 422
        assert ui.post(path, json={**body, "target_hash": "0" * 64}).status_code == 409
        saved = ui.post(path, json=body)
        assert saved.status_code == 200 and saved.json()["outcome"] == outcome
        assert ui.get(URL).json()["items"] == []
    with client_for(settings) as ui:
        assert ui.post(path, json=body).json() == saved.json()
        assert ui.post(path, json={**body, "evidence": "changed"}).status_code == 409
        history, = ui.get(URL + "?resolved=true").json()["items"]
        assert history["evidence"] == body["evidence"] and history["actor"] == "operator"
        assert history["resolved_at"] and not history["reviewable"]
        runtime = ui.app.state.runtime
        async with trace_span("review", "agent", recorder=ui.app.state.recorder) as root:
            replay = await runtime.tool_gateway.execute(
                "calculator", {"expression": "182634*52"}, invocation_key="private-key")
        assert replay.success == (outcome == "succeeded")
        assert replay.metadata["manually_resolved"] and replay.metadata["idempotency_replayed"]
        spans = ui.app.state.recorder.load_trace(root.trace_id)
        assert not any(s.name == "tool.execute" for s in spans)
        assert next(s for s in spans if s.name == "tool_gateway").output["idempotency_replayed"]


def test_cannot_override_active_or_completed_invocation(settings):
    with client_for(settings) as ui:
        repo = ui.app.state.runtime.tool_gateway.invocation_repo
        repo.claim("live", invocation_fingerprint("limit", {}, None))
        listing = ui.get(URL)
        assert listing.status_code == 200
        item, = listing.json()["items"]
        assert not item["reviewable"]
        path = URL + "/" + item["review_id"] + "/resolve"
        assert ui.post(path, json=decision(item)).status_code == 409
        repo.complete("live", ToolResult.ok("limit", "automatic"))
        assert ui.post(path, json=decision(item)).status_code == 404  # Pending review retired.
        assert ui.get(URL).json()["items"] == []
        assert ui.get(URL + "?resolved=true").json()["items"] == []
        assert ui.post(URL + "/missing/resolve", json=decision(item)).status_code == 404


def test_legacy_abandoned_invocation_survives_migration(settings):
    with sqlite3.connect(settings.database_url.removeprefix("sqlite:///")) as conn:
        conn.execute("""CREATE TABLE tool_invocations (
            invocation_key TEXT PRIMARY KEY, fingerprint TEXT, status TEXT, result TEXT,
            created_at TEXT, updated_at TEXT)""")
        past = "2020-01-01T00:00:00+00:00"
        conn.execute("INSERT INTO tool_invocations VALUES (?, ?, 'RUNNING', NULL, ?, ?)",
                     ("sensitive-key", "legacy", past, past))
    conn.close()
    with client_for(settings) as ui:
        listing = ui.get(URL)
        assert listing.status_code == 200 and "sensitive-key" not in listing.text
        item, = listing.json()["items"]
        assert item["reviewable"] and item["status"] == "RUNNING"
        path = URL + "/" + item["review_id"] + "/resolve"
        assert ui.post(path, json=decision(item, "failed")).status_code == 200
    repo = SQLiteToolInvocationRepository(settings.database_url)
    try:
        assert repo.claim("sensitive-key", "legacy").result.error.code == "MANUALLY_CONFIRMED_FAILURE"
    finally:
        repo.close()


def test_settings_exposes_human_review_without_automatic_execution(settings):
    with client_for(settings) as ui:
        assert 'id="invocation-review"' in ui.get("/").text
        js = ui.get("/invocation-review.js").text
        assert "/api/web/invocations" in js and "execution_stopped" in js
        assert "innerHTML" not in js
