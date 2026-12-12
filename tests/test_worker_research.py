"""Worker research tools use the same storage and governance as the HTTP process."""
import asyncio
from contextlib import closing
import json
import multiprocessing
import os
from pathlib import Path
import sqlite3
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
from redis import Redis

from app.llm.client import LLMResponse, ToolCallRequest
from app.main import create_app
from app.memory.embedding import StubEmbeddingClient
from app.research.repository import SQLiteResearchRepository
from app.worker import worker
from tests.test_research_foundation import research_client, research_settings


REDIS_TEST_URL = os.environ.get("REAGENT_TEST_REDIS_URL")
PROJECT = {"title": "Synthetic literature survey", "question": "Which materials are available?"}


@pytest.fixture
def worker_settings(research_settings):
    return research_settings.model_copy(update={
        "orchestrator_enabled": False, "memory_enabled": False, "skills_enabled": False,
        "policy_require_confirmation_risks": "", "tool_approval_timeout_seconds": 2,
        "llm_provider": "stub", "embedding_provider": "stub", "max_attempts": 1,
    })


def test_disabled_worker_does_not_initialize_research(worker_settings):
    settings = worker_settings.model_copy(update={
        "research_enabled": False, "embedding_provider": "openai", "embedding_base_url": "",
    })
    with closing(worker.build_runtime_factory(settings)) as factory:
        runtime = factory()
        assert not any(tool.name.startswith("research_") for tool in runtime.registry.all())
        with closing(sqlite3.connect(settings.database_url.removeprefix("sqlite:///"))) as conn:
            assert not conn.execute("SELECT name FROM sqlite_master WHERE name LIKE 'research_%'").fetchall()


def test_worker_matches_web_tools_and_respects_profile_allowlists(worker_settings, research_client):
    def research_tools(registry):
        return {t.name: (t.input_model, t.risk_level, t.required_permission)
                for t in registry.all() if t.name.startswith("research_")}

    settings = worker_settings.model_copy(update={"orchestrator_enabled": True})
    with closing(worker.build_runtime_factory(settings)) as factory:
        runtime = factory()
        tools = research_tools(runtime.registry)
        assert tools and tools == research_tools(research_client.app.state.runtime.registry)
        runner = runtime.orchestrator
        for name in ("researcher", "writer", "analyst"):
            filtered = runner.executor._filtered_registry(runner.profile_registry.get(name))
            assert research_tools(filtered) == (tools if name == "researcher" else {})


async def test_worker_reuses_project_store_and_rejects_foreign_records(worker_settings):
    with closing(worker.build_runtime_factory(worker_settings)) as factory:
        first, second = factory(), factory()
        project = await first.tool_gateway.execute("research_create_project", PROJECT, invocation_key="create")
        assert project.success, project.to_json()
        first.tool_gateway.close()
        gateway = second.tool_gateway
        replay = await gateway.execute("research_create_project", PROJECT, invocation_key="create")
        assert replay.metadata["idempotency_replayed"] and replay.data == project.data
        pid = project.data["project_id"]
        artifact = await gateway.execute("research_import_artifact", {"project_id": pid, "path": "paper.txt"})
        assert artifact.success, artifact.to_json()
        path = Path(worker_settings.research_artifact_dir) / pid / artifact.data["sha256"]
        assert path.read_bytes() == (Path(worker_settings.sandbox_dir) / "paper.txt").read_bytes()
        other = await gateway.execute("research_create_project", {**PROJECT, "title": "Another survey"})
        denied = await gateway.execute("research_get_record", {
            "project_id": other.data["project_id"], "resource": "artifacts", "record_id": artifact.data["artifact_id"],
        })
        assert not denied.success and denied.error.code == "research_not_found"
        escape = await gateway.execute("research_import_artifact", {"project_id": pid, "path": "../outside.txt"})
        assert not escape.success and escape.error.code == "research_invalid"


async def test_worker_research_writes_still_require_configured_approval(worker_settings):
    settings = worker_settings.model_copy(update={"policy_require_confirmation_risks": "medium"})
    with closing(worker.build_runtime_factory(settings)) as factory:
        gateway = factory().tool_gateway
        decisions = []

        async def reject(request):
            if request["status"] == "pending":
                decisions.append(gateway.approval_service.decide(
                    request["approval_id"], "rejected", target_hash=request["target_hash"],
                ))

        denied = await gateway.execute("research_create_project", PROJECT, invocation_key="reject", on_approval=reject)
        assert decisions and decisions[0].tool_name == "research_create_project"
        assert not denied.success and denied.error.code == "ToolPolicyError"
        remaining = await gateway.execute("research_list_projects", {})
        assert remaining.success and remaining.data["items"] == []


async def test_worker_shares_embedding_until_shutdown_and_closes_once(worker_settings):
    embedding = StubEmbeddingClient(worker_settings)
    embedding.embed = AsyncMock(wraps=embedding.embed)
    embedding.aclose = AsyncMock()
    repo = SQLiteResearchRepository(worker_settings.database_url)
    with patch.object(worker, "create_embedding_client", return_value=embedding) as new_embedding, \
         patch.object(worker, "SQLiteResearchRepository", return_value=repo) as new_repo:
        factory = worker.build_runtime_factory(worker_settings)
        try:
            gateway = factory().tool_gateway
            pid = (await gateway.execute("research_create_project", PROJECT)).data["project_id"]
            paper = await gateway.execute("research_import_paper", {
                "project_id": pid, "source": "local", "source_id": "fixture", "version": "v1", "title": "Survey",
            })
            assert paper.success
            gateway.close()
            embedding.aclose.assert_not_awaited()
            search = await factory().tool_gateway.execute("research_search_project", {
                "project_id": pid, "query": "Survey", "resources": ["papers"], "semantic": True,
            })
            assert search.success and search.data["mode"] == "hybrid"
            embedding.embed.assert_awaited_with(["Survey"])
            new_embedding.assert_called_once_with(worker_settings)
            new_repo.assert_called_once_with(worker_settings.database_url)
        finally:
            await factory.aclose()
        await factory.aclose()
        embedding.aclose.assert_awaited_once()
        with pytest.raises(sqlite3.ProgrammingError):
            repo.list_projects()


async def test_worker_startup_failure_releases_redis_and_research_db(worker_settings):
    repo = SQLiteResearchRepository(worker_settings.database_url)
    redis = AsyncMock()
    with patch.object(worker, "create_embedding_client", side_effect=RuntimeError("bad embedding config")), \
         patch.object(worker, "SQLiteResearchRepository", return_value=repo), \
         patch.object(worker.aioredis, "from_url", return_value=redis):
        with pytest.raises(RuntimeError, match="bad embedding config"):
            await worker.run_worker(worker_settings)
    redis.aclose.assert_awaited_once()
    with pytest.raises(sqlite3.ProgrammingError):
        repo.list_projects()


def _run_one_job(settings):
    """A spawned process with its own Redis and SQLite connections. No model network access."""
    stop = asyncio.Event()

    class ScriptedModel:
        async def chat(self, messages, tools=None, **kwargs):
            names = {item["function"]["name"] for item in tools}
            assert {"research_create_project", "research_import_artifact"} <= names
            results = [json.loads(m["content"]) for m in messages if m["role"] == "tool"]
            assert all(item["success"] for item in results), results
            if not results:
                request = ToolCallRequest(id="create", name="research_create_project", arguments=PROJECT)
            elif len(results) == 1:
                request = ToolCallRequest(id="import", name="research_import_artifact", arguments={
                    "project_id": results[0]["data"]["project_id"], "path": "paper.txt",
                })
            else:
                return LLMResponse(content=results[-1]["data"]["artifact_id"])
            return LLMResponse(content=None, tool_calls=[request], finish_reason="tool_calls")

        async def aclose(self):
            stop.set()

    with patch.object(worker, "create_llm_client", return_value=ScriptedModel()):
        asyncio.run(asyncio.wait_for(worker.run_worker(settings, shutdown_event=stop, worker_id="research-test"), 10))


@pytest.mark.skipif(not REDIS_TEST_URL, reason="set REAGENT_TEST_REDIS_URL to an isolated test Redis")
def test_real_redis_chat_worker_persists_research_across_processes(worker_settings):
    prefix = f"reagent-worker-test:{uuid4().hex}:"
    settings = worker_settings.model_copy(update={
        "redis_url": REDIS_TEST_URL, "queue_stream_name": prefix + "stream",
        "job_key_prefix": prefix + "jobs:", "request_key_prefix": prefix + "requests:",
    })
    with Redis.from_url(REDIS_TEST_URL, decode_responses=True) as redis:
        try:
            with TestClient(create_app(settings)) as client:
                queued = client.post("/api/chat", json={"message": "Create a survey and import paper.txt"})
                assert queued.status_code == 202
                child = multiprocessing.get_context("spawn").Process(target=_run_one_job, args=(settings,))
                child.start()
                try:
                    child.join(25)
                    assert child.exitcode == 0
                finally:
                    if child.is_alive():
                        child.terminate()
                        child.join(5)
                    child.close()
                result = client.get("/api/jobs/" + queued.json()["job_id"]).json()
                assert result["status"] == "SUCCEEDED" and result["attempt"] == 0, result
                assert redis.xpending(settings.queue_stream_name, settings.queue_consumer_group)["pending"] == 0
                project, = client.get("/api/research/projects").json()["items"]
                assert project["title"] == PROJECT["title"]
                base = "/api/research/projects/" + project["project_id"]
                artifact, = client.get(base + "/artifacts").json()["items"]
                assert result["result"]["answer"] == artifact["artifact_id"]
                original = client.get(base + "/artifacts/" + artifact["artifact_id"] + "/content")
                assert original.content == (Path(settings.sandbox_dir) / "paper.txt").read_bytes()
        finally:
            keys = list(redis.scan_iter(match=prefix + "*"))
            if keys:
                redis.delete(*keys)
