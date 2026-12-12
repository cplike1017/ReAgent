"""V2.1 regression cases for research, queue ownership, evaluation and navigation."""
import json
from pathlib import Path

import fakeredis.aioredis
import pymupdf
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.agent.models import AgentTurnResult
from app.api.routes import router
from app.config import Settings
from app.llm.client import ToolCallRequest
from app.queue.models import Job, JobStatus
from app.queue.producer import RedisJobQueue
from app.research.artifacts import ArtifactStore
from app.research.models import EvidenceCreate, PaperImport, ProjectCreate
from app.research.protocols.checker import validate_protocol
from app.research.protocols.models import ExperimentDraft
from app.research.repository import SQLiteResearchRepository
from app.research.service import ResearchService
from app.tools.builtin import build_default_registry
from app.tools.gateway import ToolGateway
from app.tracing.recorder import TraceRecorder
from app.tracing.span import trace_span
from evals.evaluators import evaluate_case
from tests.test_frontend_requests import run_js


@pytest.fixture
def promoted(tmp_path):
    repo = SQLiteResearchRepository("sqlite:///:memory:")
    try:
        store = ArtifactStore(str(tmp_path / "files"), str(tmp_path), 1024 * 1024)
        service = ResearchService(repo, store)
        project = repo.create_project(ProjectCreate(title="Synthetic", question="Where is the source?"))
        pid = project.project_id
        text = "The same sentence."
        abstract = repo.save_artifact(store.import_bytes(pid, "abstract.txt", text.encode(), "text/plain"))
        paper = repo.import_paper(pid, PaperImport(
            source="arxiv", source_id="2401.00001", version="v1", title="Synthetic",
            artifact_id=abstract.artifact_id, content_scope="abstract",
        ))
        vid = paper.paper_version_id
        req = EvidenceCreate(paper_version_id=vid, page=1, quote=text)
        first = service.create_evidence(pid, req)
        assert first.page_kind == "text_document"
        with pymupdf.open() as doc:
            doc.new_page().insert_text((72, 72), "PDF preamble. " + text)
            pdf = repo.save_artifact(store.import_bytes(pid, "full.pdf", doc.tobytes(), "application/pdf"))
        repo.promote_full_text(pid, vid, pdf.artifact_id)
        current = repo.get(pid, "papers", vid)
        assert current.artifact_id == pdf.artifact_id
        yield service, current, req, first
    finally:
        repo.close()


def test_pdf_has_no_read_pages_immediately_after_promotion(promoted):
    _, current, _, _ = promoted
    assert current.read_pages == []


def test_identical_sentence_keeps_two_independent_sources(promoted):
    service, current, request, first = promoted
    page = service.read_page(current.project_id, current.paper_version_id, 1)
    second = service.create_evidence(current.project_id, request)
    assert page["page_kind"] == "pdf_page"
    assert second.page_kind == "pdf_page"
    assert second.artifact_id == current.artifact_id
    assert second.evidence_id != first.evidence_id
    assert second.artifact_sha256 == page["artifact_sha256"]
    assert service.repository.get(current.project_id, "evidence", first.evidence_id) == first
    assert service.create_evidence(current.project_id, request).evidence_id == second.evidence_id


@pytest.fixture
def config(tmp_path):
    return Settings(_env_file=None, environment="test", llm_provider="stub", embedding_provider="stub",
                    database_url=f"sqlite:///{tmp_path.as_posix()}/test.db", trace_enabled=False)


@pytest.fixture
async def queue(config):
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    try:
        yield RedisJobQueue(redis, config)
    finally:
        await redis.aclose()


@pytest.mark.asyncio
async def test_stale_worker_cannot_finish_after_takeover(queue):
    await queue.enqueue(Job(job_id="j", request_id="req", input={"message": "fixture"}))
    old = await queue.pop(consumer_name="a", timeout=0.1)
    assert (await queue.start(old))[1]
    new, = await queue.claim_stale(consumer_name="b", min_idle_ms=0)
    assert (await queue.start(new))[1]
    await queue.finish(old, status=JobStatus.SUCCEEDED, result={"answer": "stale"})
    assert await queue.pending_count() == 1
    assert (await queue.get_job("j")).status == JobStatus.RUNNING
    await queue.finish(new, status=JobStatus.SUCCEEDED, result={"answer": "fresh"})
    assert (await queue.get_job("j")).result == {"answer": "fresh"}


@pytest.mark.asyncio
async def test_changed_chat_request_with_same_key_is_rejected(queue):
    api = FastAPI()
    api.include_router(router)
    api.state.queue, api.state.recorder = queue, None
    async with AsyncClient(transport=ASGITransport(app=api), base_url="http://local.test") as client:
        body = {"idempotency_key": "demo", "session_id": "s1", "message": "original"}
        first = await client.post("/api/chat", json=body)
        repeated = await client.post("/api/chat", json=body)
        assert first.status_code == 202 and first.json()["job_id"] == repeated.json()["job_id"]
        changed = await client.post("/api/chat", json={**body, "message": "different", "session_id": "s2"})
        assert changed.status_code == 409, changed.json()
        assert await queue.queue_length() == 1


@pytest.mark.asyncio
async def test_gateway_validation_failure_cannot_score_as_success(config, tmp_path):
    rec = TraceRecorder(str(tmp_path / "trace.jsonl"), enabled=True)
    gateway = ToolGateway(build_default_registry(), settings=config, recorder=rec)
    try:
        async with trace_span("agent.run", "agent", recorder=rec) as root:
            rejected = await gateway.execute("calculator", {})
        assert not rejected.success and rejected.error.type == "ToolValidationError"
        result = AgentTurnResult(answer="Could not complete.", steps=1,
                                 tool_calls=[ToolCallRequest(id="call", name="calculator", arguments={})])
        case = {"case_id": "no_args_contract", "category": "single_tool", "expected": {"tool": "calculator"}}
        score = evaluate_case(case, result, rec.load_trace(root.trace_id))
        assert not score.task_success, (score.task_success, score.tool_call_count, rejected.error.type)
    finally:
        gateway.close()


def test_explicit_ppo_default_does_not_count_as_changed_factor():
    draft = json.loads(Path("docs/examples/value-learning-protocol.json").read_text(encoding="utf-8"))
    draft["backend"] = dict(name="stable_baselines3", version="2.7.0", n_envs=1)
    draft["algorithm"]["name"] = "PPO"
    draft["conditions"][0]["parameters"].pop("batch_size")
    def flags_batch_size(value):
        draft["conditions"][1]["parameters"]["batch_size"] = value
        report = validate_protocol(ExperimentDraft.model_validate(draft))
        assert report.backend_check == "checked_subset"
        return any(i.code == "undeclared_factor" and i.path.endswith(".batch_size") for i in report.issues)
    assert flags_batch_size(32)
    assert not flags_batch_size(64)


def test_import_finishing_late_does_not_switch_back_to_old_project():
    run_js("""
const input = {value: "2401.00001v1", disabled: false};
const scope = {value: "abstract", disabled: false};
const query = sandbox.document.querySelector;
sandbox.document.querySelector = s => ({"#research-arxiv-id": input, "#research-import-scope": scope}[s] || query(s));
vm.runInContext("renderResearchSidebar = () => {}; renderResourceWorkspace = () => {}; setResourceFeedback = () => {};", sandbox);
state.research.selectedProjectId = "A";
let finish;
sandbox.fetch = async (url, options) => options?.method === "POST"
  ? new Promise(resolve => {finish = resolve;}) : response(200, {items: []});
const importing = vm.runInContext("importResearchArxiv()", sandbox);
await vm.runInContext('loadResearchProject("B")', sandbox);
assert.strictEqual(state.research.selectedProjectId, "B");
finish(response(200, {}));
await importing;
assert.strictEqual(state.research.selectedProjectId, "B");
""")


def test_literature_task_requires_supporting_evidence():
    from types import SimpleNamespace as Record
    from evals.research_model_acceptance import score_acceptance

    tools = ["research_read_page", "research_create_evidence",
             "research_create_claim", "research_export_report"]
    paper = Record(paper_version_id="v1", artifact_id="artifact_1", read_pages=[1])
    evidence = Record(evidence_id="ev_1", paper_version_id="v1", artifact_id="artifact_1",
                      page=1, locator_verified=True)
    link = Record(evidence_id="ev_1", relation="supports")
    claim = Record(claim_id="cl_1", verification_status="unverified", evidence_links=[link])
    answer = "ev_1 cl_1 unverified. Only the returned page 1 excerpt was read."
    assert score_acceptance(tools, paper, [evidence], [claim], answer)["passed"]
    link.relation = "refutes"
    assert not score_acceptance(tools, paper, [evidence], [claim], answer)["passed"]
