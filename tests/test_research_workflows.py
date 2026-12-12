"""Exact-protocol handoffs preserve evidence and do not imply verified training."""
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from app.research.repository import SQLiteResearchRepository
from tests.test_research_foundation import (
    create_project, evidence, import_artifact, import_paper, research_client, research_settings,
)
from tests.test_research_protocols import protocol, save
from tests.test_research_tools import call


def setup_workflow(client, draft=None):
    pid = create_project(client)
    spec = save(client, pid, draft)
    base = f"/api/research/projects/{pid}/experiments/{spec['experiment_id']}/revisions/1"
    return pid, spec, base


def append(client, base, step, sequence, **updates):
    body = {"step_id": step, "expected_sequence": sequence, "reported_outcome": "passed",
            "summary": "Synthetic externally supplied observation, not verified."}
    body.update(updates)
    result = client.post(base + "/steps", json=body)
    assert result.status_code == 201, result.text
    return result.json()


def test_empty_checklist_keeps_protocol_gaps_and_stage_boundaries(research_client):
    pid, spec, base = setup_workflow(research_client, {"title": "Incomplete"})
    result = research_client.get(base + "/checklist")
    assert result.status_code == 200, result.text
    check = result.json()
    assert check["spec_hash"] == spec["spec_hash"] and check["revision"] == 1
    assert check["latest_sequence"] == 0
    assert check["training_authorized"] is False and check["verification_status"] == "unverified"
    assert [s["step_id"] for s in check["stages"]] == ["protocol", "installation", "smoke", "training", "comparison", "conclusion"]
    assert all(s["status"] == "not_recorded" for s in check["stages"])
    assert any(issue["path"] == "evaluation.seeds" for issue in check["protocol_validation"]["issues"])


def test_step_record_binds_protocol_and_artifact_hash_with_unknown_usage(research_client):
    c = research_client
    pid, spec, base = setup_workflow(c)
    artifact = import_artifact(c, pid)
    first = append(c, base, "protocol", 0)
    second = append(c, base, "installation", 1, artifact_ids=[artifact["artifact_id"]])
    assert first["status"] == second["status"] == "needs_review"
    assert second["schema_version"] == 1 and second["spec_hash"] == spec["spec_hash"]
    assert second["dependency_sequences"] == {"protocol": 1}
    assert second["cost_usage"] is None
    assert second["verification_status"] == "unverified"
    assert second["artifact_snapshots"][0]["sha256"] == artifact["sha256"]
    assert c.get(base + "/steps?limit=1&offset=1").json()["items"] == [second]
    assert c.get(base + "/steps").json()["items"] == [first, second]


def test_failed_and_missing_dependencies_cannot_be_reported_as_ready(research_client):
    c = research_client
    pid, spec, base = setup_workflow(c)
    artifact = import_artifact(c, pid)
    failed = append(c, base, "protocol", 0, reported_outcome="failed", blocking_issues=["Protocol rejected"])
    blocked = append(c, base, "installation", 1, artifact_ids=[artifact["artifact_id"]])
    assert failed["status"] == "failed" and blocked["status"] == "blocked"
    assert any("protocol" in item for item in blocked["blocking_issues"])
    conclusion = append(c, base, "conclusion", 2, artifact_ids=[artifact["artifact_id"]])
    assert conclusion["status"] == "blocked"
    check = c.get(base + "/checklist").json()
    assert check["stages"][-1]["status"] == "blocked"
    report = c.get(base + "/checklist/export")
    assert report.status_code == 200
    assert "Protocol rejected" in report.text and '"cost_usage": null' in report.text
    assert report.text == c.get(base + "/checklist/export").text


def test_upstream_retry_invalidates_downstream_until_explicit_resubmission(research_client):
    c = research_client
    pid, spec, base = setup_workflow(c)
    artifact = import_artifact(c, pid)
    append(c, base, "protocol", 0)
    installed = append(c, base, "installation", 1, artifact_ids=[artifact["artifact_id"]])
    smoke = append(c, base, "smoke", 2, artifact_ids=[artifact["artifact_id"]])
    append(c, base, "protocol", 3)
    check = c.get(base + "/checklist").json()
    assert [s["status"] for s in check["stages"][:3]] == ["needs_review", "stale", "stale"]
    assert c.get(base + "/steps").json()["items"][1:3] == [installed, smoke]
    blocked = append(c, base, "training", 4, artifact_ids=[artifact["artifact_id"]])
    assert blocked["status"] == "blocked"
    retry = append(c, base, "installation", 5, artifact_ids=[artifact["artifact_id"]])
    assert retry["dependency_sequences"] == {"protocol": 4}
    assert c.get(base + "/checklist").json()["stages"][2]["status"] == "stale"


def test_evidence_free_claim_of_training_or_incomplete_protocol_is_blocked(research_client):
    c = research_client
    _, _, base = setup_workflow(c, {"title": "Missing facts"})
    result = append(c, base, "protocol", 0)
    assert result["status"] == "blocked" and result["blocking_issues"]
    result = append(c, base, "training", 1)
    assert result["status"] == "blocked"
    assert any("artifact" in issue for issue in result["blocking_issues"])


@pytest.mark.parametrize("field", ["artifact_ids", "evidence_ids", "claim_ids"])
def test_invalid_or_cross_project_references_do_not_append_results(research_client, field):
    c = research_client
    pid, _, base = setup_workflow(c)
    other = create_project(c)
    foreign = import_artifact(c, other)
    paper = import_paper(c, other, foreign["artifact_id"])
    span = evidence(c, other, paper["paper_version_id"]).json()
    claim = c.post(f"/api/research/projects/{other}/claims", json={
        "text": "Foreign project source", "evidence_links": [{"evidence_id": span["evidence_id"]}],
    }).json()
    value = {"artifact_ids": foreign["artifact_id"], "evidence_ids": span["evidence_id"],
             "claim_ids": claim["claim_id"]}[field]
    result = c.post(base + "/steps", json={"step_id": "protocol", "expected_sequence": 0,
                    "summary": "Bad reference", field: [value]})
    assert result.status_code == 404
    assert c.get(base + "/steps").json()["items"] == []
    for suffix in ["/steps", "/checklist", "/checklist/export"]:
        assert c.get(base.replace(pid, other) + suffix).status_code == 404


@pytest.mark.parametrize("extra", [{"status": "completed"}, {"verification_status": "verified"},
                                  {"cost_usage": {"total_tokens": 1}}, {"dependency_sequences": {"protocol": 9}}])
def test_caller_cannot_forge_server_fields(research_client, extra):
    _, _, base = setup_workflow(research_client)
    result = research_client.post(base + "/steps", json={
        "step_id": "protocol", "expected_sequence": 0, "summary": "Attempt", **extra,
    })
    assert result.status_code == 422


def test_source_corruption_blocks_checklist_and_further_handoffs(research_client):
    c = research_client
    pid, _, base = setup_workflow(c)
    artifact = import_artifact(c, pid)
    append(c, base, "protocol", 0)
    append(c, base, "installation", 1, artifact_ids=[artifact["artifact_id"]])
    service = c.app.state.research_service
    record = service.repository.get(pid, "artifacts", artifact["artifact_id"])
    service.artifacts.verified_path(record).write_text("corrupted", encoding="utf-8")
    check = c.get(base + "/checklist").json()
    assert check["stages"][1]["status"] == "blocked"
    assert any("artifact_integrity" in issue for issue in check["stages"][1]["blocking_issues"])
    response = c.post(base + "/steps", json={"step_id": "smoke", "expected_sequence": 2,
                     "summary": "Bad blob", "artifact_ids": [artifact["artifact_id"]]})
    assert response.status_code == 409
    assert len(c.get(base + "/steps").json()["items"]) == 2


def test_protocol_revision_change_does_not_reuse_previous_stage_records(research_client):
    c = research_client
    pid, spec, base = setup_workflow(c)
    first = append(c, base, "protocol", 0)
    endpoint = f"/api/research/projects/{pid}/experiments/{spec['experiment_id']}/revisions"
    assert c.post(endpoint, json={"expected_revision": 1, "draft": protocol()}).status_code == 201
    check = c.get(base.removesuffix("1") + "2/checklist").json()
    assert check["latest_sequence"] == 0
    assert c.get(base + "/steps").json()["items"] == [first]


def test_concurrent_handoffs_have_one_winner_and_survive_restart(research_client, research_settings):
    from app.research.artifacts import ArtifactStore
    from app.research.errors import ResearchConflict
    from app.research.workflows.models import ResearchStepCreate
    from app.research.workflows.service import ResearchWorkflowService
    c = research_client
    pid, spec, base = setup_workflow(c)
    def submit(_):
        repository = SQLiteResearchRepository(research_settings.database_url)
        try:
            service = ResearchWorkflowService(repository, ArtifactStore(
                research_settings.research_artifact_dir, research_settings.sandbox_dir,
                research_settings.research_max_artifact_bytes,
            ))
            return service.record_step(pid, spec["experiment_id"], 1, ResearchStepCreate(
                step_id="protocol", expected_sequence=0, summary="Concurrent handoff", reported_outcome="passed",
            )).model_dump(mode="json")
        except ResearchConflict:
            return "conflict"
        finally:
            repository.close()
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(submit, range(2)))
    assert responses.count("conflict") == 1
    saved = next(r for r in responses if isinstance(r, dict))
    repo = SQLiteResearchRepository(research_settings.database_url)
    try:
        assert repo.list_research_steps(pid, spec["experiment_id"], 1)[0].model_dump(mode="json") == saved
    finally:
        repo.close()
    with sqlite3.connect(research_settings.database_url.removeprefix("sqlite:///")) as conn:
        for sql in ["UPDATE research_step_results SET data_json='{}'", "DELETE FROM research_step_results"]:
            with pytest.raises(sqlite3.IntegrityError, match="immutable"):
                conn.execute(sql)


def test_v3_to_v4_migration_preserves_existing_protocol(monkeypatch, research_settings):
    from app.research import migrations
    from app.research.models import ProjectCreate
    from app.research.protocols.models import ExperimentDraft
    complete = migrations.MIGRATIONS
    monkeypatch.setattr(migrations, "MIGRATIONS", complete[:3])
    repo = SQLiteResearchRepository(research_settings.database_url)
    pid = repo.create_project(ProjectCreate(title="Existing", question="Preserve")).project_id
    spec = repo.create_experiment(pid, ExperimentDraft(**protocol()))
    repo.close()
    monkeypatch.setattr(migrations, "MIGRATIONS", complete)
    repo = SQLiteResearchRepository(research_settings.database_url)
    try:
        assert callable(getattr(repo, "list_research_steps", None)), "handoff persistence is missing"
        assert repo.get_experiment(pid, spec.experiment_id, 1) == spec
        assert repo.list_research_steps(pid, spec.experiment_id, 1) == []
    finally:
        repo.close()


async def test_workflow_tools_match_api_and_keep_unknown_usage(research_client):
    c = research_client
    pid, spec, base = setup_workflow(c)
    args = {"project_id": pid, "experiment_id": spec["experiment_id"], "revision": 1}
    result = await call(c, "research_record_step", **args,
                        result={"step_id": "protocol", "expected_sequence": 0,
                                "reported_outcome": "passed", "summary": "Prepare protocol"})
    assert result["cost_usage"] is None
    assert (await call(c, "research_list_steps", **args))["items"] == [result]
    assert await call(c, "research_get_checklist", **args) == c.get(base + "/checklist").json()
    exported = await call(c, "research_export_checklist", **args)
    assert exported["markdown"] == c.get(base + "/checklist/export").text


@pytest.mark.parametrize("query,name", [("强化学习复现审查", "rl_reproduction"),
                                       ("强化学习实验设计", "rl_experiment_design")])
async def test_shipped_workflow_skills_match_and_reach_runtime_context(research_client, query, name):
    from app.skills.manager import SkillManager
    from app.llm.client import LLMResponse
    runtime = research_client.app.state.runtime
    manager = SkillManager(skills_dir=Path(__file__).resolve().parents[1] / "skills", settings=runtime.settings)
    assert name in {skill.name for skill in manager.match(query)}
    runtime.skill_manager = manager
    captured = []
    class InspectLLM:
        async def chat(self, messages, tools=None, **kwargs):
            captured.extend(messages)
            return LLMResponse(content="No execution or scientific verification.")
    runtime.llm = InspectLLM()
    result = await runtime.run(query, session_id="workflow_skill")
    assert result.answer
    assert f"[技能:{name}]" in json.dumps(captured, ensure_ascii=False)


def test_all_six_stages_with_claim_evidence_remain_unverified(research_client):
    c = research_client
    pid, _, base = setup_workflow(c)
    artifact = import_artifact(c, pid)
    paper = import_paper(c, pid, artifact["artifact_id"])
    span = evidence(c, pid, paper["paper_version_id"]).json()
    claim = c.post(f"/api/research/projects/{pid}/claims", json={
        "text": "Synthetic observation, not an actual experiment.",
        "evidence_links": [{"evidence_id": span["evidence_id"]}],
    }).json()
    append(c, base, "protocol", 0)
    for seq, stage in enumerate(["installation", "smoke", "training"], 1):
        append(c, base, stage, seq, artifact_ids=[artifact["artifact_id"]])
    for seq, stage in enumerate(["comparison", "conclusion"], 4):
        result = append(c, base, stage, seq, claim_ids=[claim["claim_id"]])
        assert result["artifact_snapshots"][0]["sha256"] == artifact["sha256"]
    check = c.get(base + "/checklist").json()
    assert check["latest_sequence"] == 6
    assert {s["status"] for s in check["stages"]} == {"needs_review"}
    assert check["training_authorized"] is False
    assert all(s["result"]["verification_status"] == "unverified" for s in check["stages"])
    assert c.get(f"/api/research/projects/{pid}/claims/{claim['claim_id']}").json()["verification_status"] == "unverified"


def test_source_less_claim_cannot_establish_a_comparison(research_client):
    c = research_client
    pid, _, base = setup_workflow(c)
    artifact = import_artifact(c, pid)
    claim = c.post(f"/api/research/projects/{pid}/claims", json={"text": "Unsupported"}).json()
    append(c, base, "protocol", 0)
    for seq, stage in enumerate(["installation", "smoke", "training"], 1):
        append(c, base, stage, seq, artifact_ids=[artifact["artifact_id"]])
    result = append(c, base, "comparison", 4, artifact_ids=[artifact["artifact_id"]], claim_ids=[claim["claim_id"]])
    assert result["status"] == "blocked"
    assert any("missing_claim_evidence" in issue for issue in result["blocking_issues"])
