"""Pinned static checks and immutable, project-scoped protocol inputs."""
import copy
import hashlib
import json

import pytest

from app.research.protocols.checker import content_hash
from app.research.protocols.models import ExperimentDraft
from app.research.repository import SQLiteResearchRepository
from tests.test_research_foundation import create_project, import_artifact, research_client, research_settings
from tests.test_research_protocols import protocol, save
from tests.test_research_tools import call
from tests.test_research_workflows import append


def backend_draft(algorithm="PPO"):
    draft = protocol()
    draft["backend"] = {"name": "stable_baselines3", "version": "2.7.0", "n_envs": 1}
    draft["algorithm"]["name"] = algorithm
    draft["algorithm"]["hyperparameters"] = {}
    return draft


def check(client, pid, draft):
    response = client.post(f"/api/research/projects/{pid}/protocols/validate", json=draft)
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize("algorithm", ["PPO", "DQN"])
async def test_supported_subset_is_explicit_and_api_tool_agree(research_client, algorithm):
    c = research_client
    pid = create_project(c)
    draft = backend_draft(algorithm)
    result = check(c, pid, draft)
    assert result["backend_check"] == "checked_subset"
    assert result["checker_version"] == "m2-v3"
    assert result["status"] == "checks_passed"
    assert result["training_authorized"] is False
    assert await call(c, "research_validate_protocol", project_id=pid, draft=draft) == result


@pytest.mark.parametrize("change,code", [
    (lambda d: d["backend"].update(version="2.8.0"), "unsupported_backend"),
    (lambda d: d["backend"].update(name="other"), "unsupported_backend"),
    (lambda d: d["algorithm"].update(name="SAC"), "unsupported_backend"),
    (lambda d: d["backend"].pop("n_envs"), "backend_missing_n_envs"),
    (lambda d: d["training"].update(step_unit="vector_step"), "backend_step_unit"),
    (lambda d: d["algorithm"]["hyperparameters"].update(batch_size=True), "backend_parameter"),
    (lambda d: d["conditions"][1]["parameters"].update(batch_size=1), "ppo_normalization"),
    (lambda d: d["algorithm"]["hyperparameters"].update(n_steps=1), "ppo_normalization"),
    (lambda d: d["algorithm"]["hyperparameters"].update(policy_kwargs="{}"), "backend_parameter_unsupported"),
])
def test_backend_errors_include_condition_overrides(research_client, change, code):
    c = research_client
    pid = create_project(c)
    draft = backend_draft()
    change(draft)
    result = check(c, pid, draft)
    assert code in {i["code"] for i in result["issues"] if i["severity"] == "error"}


def test_normalization_disabled_and_truncated_minibatch_are_not_errors(research_client):
    c = research_client
    pid = create_project(c)
    draft = backend_draft()
    draft["algorithm"]["hyperparameters"] = {"n_steps": 1, "normalize_advantage": False}
    result = check(c, pid, draft)
    assert result["status"] == "checks_passed"
    assert any(i["code"] == "ppo_truncated_minibatch" and i["severity"] == "warning" for i in result["issues"])


def test_dqn_registry_overrides_claimed_action_capabilities(research_client):
    c = research_client
    pid = create_project(c)
    draft = backend_draft("DQN")
    draft["environment"]["action_space"] = "continuous"
    draft["algorithm"]["supported_action_spaces"] = ["continuous"]
    assert "backend_action_space" in {i["code"] for i in check(c, pid, draft)["issues"]}


def bound(client, pid, role="environment"):
    artifact = import_artifact(client, pid)
    draft = protocol()
    draft["artifact_bindings"] = [{"role": role, "artifact_id": artifact["artifact_id"]}]
    if role == "dependency_lock":
        draft["code"]["dependency_lock_sha256"] = artifact["sha256"]
    return draft, artifact


def test_bound_fingerprint_revision_and_project_isolation(research_client):
    c = research_client
    pid = create_project(c)
    draft, artifact = bound(c, pid)
    saved = save(c, pid, draft)
    assert saved["hash_version"] == 2
    assert saved["artifact_snapshots"] == [{"role": "environment", "artifact_id": artifact["artifact_id"],
                                            "sha256": artifact["sha256"], "size_bytes": artifact["size_bytes"]}]
    assert saved["spec_hash"] != save(c, pid, protocol())["spec_hash"]
    updated = copy.deepcopy(draft)
    updated["artifact_bindings"][0]["role"] = "data"
    result = c.post(f"/api/research/projects/{pid}/experiments/{saved['experiment_id']}/revisions",
                    json={"expected_revision": 1, "draft": updated})
    assert result.status_code == 201, result.text
    assert result.json()["spec_hash"] != saved["spec_hash"]
    other = create_project(c)
    for path in ["protocols/validate", "experiments"]:
        assert c.post(f"/api/research/projects/{other}/{path}", json=draft).status_code == 404
    assert c.get(f"/api/research/projects/{other}/experiments").json()["items"] == []
    forged = copy.deepcopy(draft)
    forged["artifact_bindings"][0]["sha256"] = "a" * 64
    assert c.post(f"/api/research/projects/{pid}/experiments", json=forged).status_code == 422


def test_lockfile_mismatch_is_recorded_as_error(research_client):
    c = research_client
    pid = create_project(c)
    draft, _ = bound(c, pid, "dependency_lock")
    draft["code"]["dependency_lock_sha256"] = "a" * 64
    result = check(c, pid, draft)
    assert "dependency_lock_mismatch" in {i["code"] for i in result["issues"]}


def test_corrupt_protocol_input_blocks_current_checklist_preserves_history(research_client):
    c = research_client
    pid = create_project(c)
    draft, artifact = bound(c, pid)
    saved = save(c, pid, draft)
    base = f"/api/research/projects/{pid}/experiments/{saved['experiment_id']}/revisions/1"
    first = append(c, base, "protocol", 0)
    assert first["status"] == "needs_review"
    # Input artifacts do not count as installation output evidence.
    assert append(c, base, "installation", 1)["status"] == "blocked"
    service = c.app.state.research_service
    path = service.artifacts.verified_path(service.repository.get(pid, "artifacts", artifact["artifact_id"]))
    original = path.read_bytes()
    path.write_bytes(b"X" * len(original))
    result = c.get(base + "/checklist").json()
    assert result["protocol_integrity_issues"]
    assert result["stages"][0]["status"] == "blocked"
    assert c.get(base).json() == saved
    assert c.get(base + "/steps").json()["items"][0] == first
    assert c.post(f"/api/research/projects/{pid}/experiments", json=draft).status_code == 409
    path.write_bytes(original)
    assert c.get(base + "/checklist").json()["protocol_integrity_issues"] == []


async def test_bound_tools_revisions_and_repository_fail_closed(research_client):
    from app.research.errors import ResearchError
    c = research_client
    pid = create_project(c)
    draft, artifact = bound(c, pid, "dependency_lock")
    saved = await call(c, "research_create_experiment", project_id=pid, draft=draft)
    revised = await call(c, "research_revise_experiment", project_id=pid,
                         experiment_id=saved["experiment_id"], expected_revision=1, draft=draft)
    assert revised["revision"] == 2 and revised["spec_hash"] == saved["spec_hash"]
    assert revised["artifact_snapshots"][0]["sha256"] == artifact["sha256"]
    repo = c.app.state.research_service.repository
    before = len(repo.list_experiments(pid))
    with pytest.raises(ResearchError):
        repo.create_experiment(pid, ExperimentDraft(**draft))
    assert len(repo.list_experiments(pid)) == before
    assert repo._conn.execute("SELECT COUNT(*) FROM research_spec_artifacts").fetchone()[0] == 2


def test_fingerprint_requires_complete_server_snapshots_and_tracks_bytes(research_client):
    from app.research.protocols.models import ProtocolArtifactSnapshot
    c = research_client
    pid = create_project(c)
    draft, artifact = bound(c, pid)
    parsed = ExperimentDraft(**draft)
    with pytest.raises(ValueError):
        content_hash(parsed)
    snapshot = ProtocolArtifactSnapshot(role="environment", artifact_id=artifact["artifact_id"],
                                        sha256=artifact["sha256"], size_bytes=artifact["size_bytes"])
    digest = content_hash(parsed, [snapshot])
    assert digest != content_hash(parsed, [snapshot.model_copy(update={"sha256": "f" * 64})])
    parsed.title = "Display title changed"
    assert digest == content_hash(parsed, [snapshot])
    with pytest.raises(ValueError):
        content_hash(parsed, [snapshot], version=1)


@pytest.mark.parametrize("value", [True, 1.5, 0, -1, "2"])
def test_backend_environment_count_is_strict(research_client, value):
    c = research_client
    pid = create_project(c)
    draft = backend_draft()
    draft["backend"]["n_envs"] = value
    assert c.post(f"/api/research/projects/{pid}/protocols/validate", json=draft).status_code == 422


def test_protocol_damage_propagates_without_step_artifact_reference(research_client, research_settings):
    from pathlib import Path
    c = research_client
    pid = create_project(c)
    draft, artifact = bound(c, pid)
    saved = save(c, pid, draft)
    base = f"/api/research/projects/{pid}/experiments/{saved['experiment_id']}/revisions/1"
    (Path(research_settings.sandbox_dir) / "install.txt").write_text("Synthetic install output", encoding="utf-8")
    output = import_artifact(c, pid, "install.txt")
    append(c, base, "protocol", 0)
    install = append(c, base, "installation", 1, artifact_ids=[output["artifact_id"]])
    assert install["status"] == "needs_review"
    service = c.app.state.research_service
    service.artifacts.verified_path(service.repository.get(pid, "artifacts", artifact["artifact_id"])).unlink()
    check_result = c.get(base + "/checklist").json()
    assert all(s["status"] == "blocked" for s in check_result["stages"][:2])
    retry = append(c, base, "smoke", 2, artifact_ids=[output["artifact_id"]])
    assert retry["status"] == "blocked" and any("artifact_integrity" in i for i in retry["blocking_issues"])
    assert c.get(base + "/steps").json()["items"][1] == install


def test_binding_duplicate_and_multiple_lockfiles_rejected(research_client):
    c = research_client
    pid = create_project(c)
    draft, _ = bound(c, pid, "dependency_lock")
    draft["artifact_bindings"] *= 2
    assert c.post(f"/api/research/projects/{pid}/experiments", json=draft).status_code == 422
    draft["artifact_bindings"][1] = {"role": "dependency_lock", "artifact_id": "another"}
    assert c.post(f"/api/research/projects/{pid}/experiments", json=draft).status_code == 422


@pytest.mark.parametrize("via_claim", [False, True])
def test_explicit_or_indirect_protocol_input_is_not_stage_output(research_client, via_claim):
    from tests.test_research_foundation import evidence, import_paper
    c = research_client
    pid = create_project(c)
    draft, artifact = bound(c, pid)
    saved = save(c, pid, draft)
    base = f"/api/research/projects/{pid}/experiments/{saved['experiment_id']}/revisions/1"
    append(c, base, "protocol", 0)
    refs = {"artifact_ids": [artifact["artifact_id"]]}
    if via_claim:
        paper = import_paper(c, pid, artifact["artifact_id"])
        span = evidence(c, pid, paper["paper_version_id"]).json()
        response = c.post(f"/api/research/projects/{pid}/claims", json={"text": "Synthetic observation",
                          "kind": "fact", "evidence_links": [{"evidence_id": span["evidence_id"], "relation": "supports"}]})
        assert response.status_code == 201, response.text
        refs = {"claim_ids": [response.json()["claim_id"]]}
    result = append(c, base, "installation", 1, **refs)
    assert result["status"] == "blocked"
    assert any("missing_artifact" in issue for issue in result["blocking_issues"])


def test_unchanged_effective_condition_is_not_an_undeclared_factor(research_client):
    c = research_client
    pid = create_project(c)
    draft = backend_draft()
    draft["algorithm"]["hyperparameters"] = {"batch_size": 32}
    draft["conditions"] = [{"condition_id": "base", "parameters": {}},
                           {"condition_id": "same", "parameters": {"batch_size": 32}}]
    draft["declared_factors"] = []
    assert check(c, pid, draft)["status"] == "checks_passed"


def test_legacy_hash_and_saved_validation_survive_upgrade(research_settings, monkeypatch):
    from app.research import migrations
    full = migrations.MIGRATIONS
    monkeypatch.setattr(migrations, "MIGRATIONS", full[:4])
    repo = SQLiteResearchRepository(research_settings.database_url)
    from app.research.models import ProjectCreate
    pid = repo.create_project(ProjectCreate(title="Legacy", question="Compatibility")).project_id
    draft = ExperimentDraft(**protocol())
    legacy = draft.model_dump(mode="json", exclude={"backend", "artifact_bindings"})
    payload = {k: v for k, v in legacy.items() if k != "title"}
    digest = hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    record = {"project_id": pid, "experiment_id": "legacy", "revision": 1, "spec_hash": digest,
              "draft": legacy, "validation": {"checker_version": "r04-v1", "status": "checks_passed",
              "issues": [], "budget": {}, "training_authorized": False}, "status": "draft", "created_at": "legacy"}
    encoded = json.dumps(record)
    repo._conn.execute("INSERT INTO research_experiments VALUES (?, ?)", ("legacy", pid))
    repo._conn.execute("INSERT INTO research_spec_revisions VALUES (?, ?, 1, NULL, ?, ?)", (pid, "legacy", digest, encoded))
    repo._conn.commit()
    repo.close()
    monkeypatch.setattr(migrations, "MIGRATIONS", full)
    repo = SQLiteResearchRepository(research_settings.database_url)
    saved = repo.get_experiment(pid, "legacy", 1)
    assert saved.hash_version == 1 and saved.spec_hash == digest
    assert saved.validation.checker_version == "r04-v1"
    assert content_hash(saved.draft) == digest
    assert repo._conn.execute("SELECT data_json FROM research_spec_revisions").fetchone()[0] == encoded
    assert repo._conn.execute("PRAGMA foreign_key_check").fetchall() == []
    repo.close()
