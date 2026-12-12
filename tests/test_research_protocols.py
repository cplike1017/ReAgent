"""R04 contracts: drafts, provenance, deterministic checks and immutable revisions."""
import copy
import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.research.repository import SQLiteResearchRepository
from tests.test_research_foundation import (
    create_project, evidence, import_artifact, import_paper, research_client, research_settings,
)
from tests.test_research_tools import call


def protocol():
    """Synthetic non-PPO configuration; no claim of scientific validity."""
    return {
        "title": "Synthetic value-learning ablation",
        "hypothesis": {
            "statement": "Changing the learning rate changes evaluation return",
            "expected_effect": "Higher return", "falsification_rule": "No improvement at equal budget",
        },
        "code": {"repository": "fixture/repository", "commit": "a" * 40,
                 "dependency_lock_sha256": "b" * 64},
        "environment": {"name": "SyntheticDiscrete-v0", "version": "0.1", "action_space": "discrete"},
        "algorithm": {"name": "SyntheticDQN", "supported_action_spaces": ["discrete"]},
        "training": {"seeds": [1, 2], "total_steps": 1000, "step_unit": "individual_env_transition"},
        "evaluation": {
            "seeds": [101, 102], "episodes_per_checkpoint": 10,
            "policy_mode": "deterministic", "checkpoint_selection": "final_at_fixed_budget",
            "independent_environment": True, "reward_metric": "raw_environment_reward",
        },
        "analysis": {"primary_metric": "evaluation_return", "aggregation_unit": "independent_training_run",
                     "comparison_budget": 1000, "step_unit": "individual_env_transition"},
        "conditions": [
            {"condition_id": "baseline", "parameters": {"learning_rate": 0.001, "batch_size": 32}},
            {"condition_id": "treatment", "parameters": {"learning_rate": 0.002, "batch_size": 32}},
        ],
        "declared_factors": ["learning_rate"],
        "resources": {"max_concurrent_runs": 2, "walltime_minutes_per_run": 5,
                      "max_total_walltime_minutes": 30},
    }


def save(client, pid, draft=None):
    response = client.post(f"/api/research/projects/{pid}/experiments", json=draft or protocol())
    assert response.status_code == 201, response.text
    return response.json()


def test_incomplete_draft_is_persisted_with_actionable_missing_fields(research_client):
    c = research_client
    pid = create_project(c)
    record = save(c, pid, {"title": "Unknown evaluation protocol"})
    assert record["revision"] == 1
    assert record["status"] == "draft"
    assert record["validation"]["status"] == "issues_found"
    fields = {issue["path"] for issue in record["validation"]["issues"]}
    assert {"evaluation.seeds", "evaluation.checkpoint_selection", "training.step_unit", "code.commit"} <= fields
    assert all(issue["message"] for issue in record["validation"]["issues"])
    base = f"/api/research/projects/{pid}/experiments/{record['experiment_id']}"
    assert c.get(base + "/revisions/1").json() == record
    assert c.get(f"/api/research/projects/{pid}/experiments").json()["items"] == [record]


def test_protocol_checks_and_budget_are_explicit_and_do_not_authorize_training(research_client):
    c = research_client
    pid = create_project(c)
    result = c.post(f"/api/research/projects/{pid}/protocols/validate", json=protocol())
    assert result.status_code == 200, result.text
    check = result.json()
    assert check["status"] == "checks_passed"
    assert check["training_authorized"] is False
    assert check["budget"] == {"planned_runs": 4, "total_steps": 4000, "step_unit": "individual_env_transition",
                               "total_walltime_minutes": 20}
    assert c.get(f"/api/research/projects/{pid}/experiments").json()["items"] == []


@pytest.mark.parametrize("change,code", [
    (lambda d: d["evaluation"].clear(), "missing_field"),
    (lambda d: d["training"].update(seeds=[1, 1]), "duplicate_seed"),
    (lambda d: d["evaluation"].update(seeds=[1, 102]), "overlapping_seeds"),
    (lambda d: d["environment"].update(action_space="continuous"), "action_space_mismatch"),
    (lambda d: d["analysis"].update(step_unit="agent_transition"), "step_unit_mismatch"),
    (lambda d: d["analysis"].update(aggregation_unit="evaluation_episode"), "pseudoreplication"),
    (lambda d: d["conditions"][1]["parameters"].update(batch_size=64), "undeclared_factor"),
    (lambda d: d["resources"].update(max_total_walltime_minutes=10), "budget_exceeded"),
    (lambda d: d["evaluation"].update(independent_environment=False), "shared_evaluation_environment"),
])
def test_conflicting_protocols_remain_drafts_and_report_precise_issues(research_client, change, code):
    pid = create_project(research_client)
    draft = protocol()
    change(draft)
    record = save(research_client, pid, draft)
    assert record["validation"]["status"] == "issues_found"
    assert code in {item["code"] for item in record["validation"]["issues"]}


def test_method_card_preserves_provenance_and_rejects_cross_project_references(research_client):
    c = research_client
    pid, other = create_project(c), create_project(c, "Other")
    artifact = import_artifact(c, pid)
    paper = import_paper(c, pid, artifact["artifact_id"])
    span = evidence(c, pid, paper["paper_version_id"]).json()
    claim = c.post(f"/api/research/projects/{pid}/claims", json={
        "text": "Synthetic source", "evidence_links": [{"evidence_id": span["evidence_id"]}],
    }).json()
    body = {"title": "Value learning method", "paper_version_ids": [paper["paper_version_id"]],
            "claim_ids": [claim["claim_id"]], "objective": "Synthetic objective",
            "code_mappings": [{"paper_component": "update rule", "repository": "fixture/repo",
                               "commit": "a" * 40, "path": "train.py", "symbol": "update"}]}
    response = c.post(f"/api/research/projects/{pid}/method-cards", json=body)
    assert response.status_code == 201, response.text
    card = response.json()
    assert card["verification_status"] == "unverified"
    assert "pseudocode" in card["missing_fields"]
    assert card["claim_ids"] == [claim["claim_id"]]
    assert c.get(f"/api/research/projects/{pid}/method_cards/{card['method_card_id']}").json() == card
    assert c.post(f"/api/research/projects/{other}/method-cards", json=body).status_code == 404
    draft = protocol()
    draft.update(method_card_id=card["method_card_id"])
    draft["hypothesis"]["rationale_claim_ids"] = [claim["claim_id"]]
    saved = save(c, pid, draft)
    assert saved["draft"]["method_card_id"] == card["method_card_id"]
    assert c.post(f"/api/research/projects/{other}/experiments", json=draft).status_code == 404
    assert c.get(f"/api/research/projects/{other}/experiments").json()["items"] == []


def test_revisions_are_immutable_hashed_diffable_and_project_scoped(research_client):
    c = research_client
    pid, other = create_project(c), create_project(c, "Other")
    first = save(c, pid)
    base = f"/api/research/projects/{pid}/experiments/{first['experiment_id']}"
    draft = protocol()
    draft["training"]["total_steps"] = 2000
    result = c.post(base + "/revisions", json={"expected_revision": 1, "draft": draft})
    assert result.status_code == 201, result.text
    second = result.json()
    assert second["revision"] == 2 and second["spec_hash"] != first["spec_hash"]
    assert c.get(base + "/revisions/1").json() == first
    assert c.put(base + "/revisions/1", json=draft).status_code == 405
    assert c.post(base + "/revisions", json={"expected_revision": 1, "draft": draft}).status_code == 409
    changes = c.get(base + "/diff?from_revision=1&to_revision=2").json()["changes"]
    assert {"path": "/training/total_steps", "before": 1000, "after": 2000} in changes
    exported = c.get(base + "/revisions/2/export")
    assert exported.status_code == 200
    assert second["spec_hash"] in exported.text and "training_authorized" in exported.text
    assert exported.text == c.get(base + "/revisions/2/export").text
    wrong = base.replace(pid, other)
    for suffix in ["/revisions/1", "/diff?from_revision=1&to_revision=2", "/revisions/2/export"]:
        assert c.get(wrong + suffix).status_code == 404


def test_hash_ignores_display_title_and_dictionary_order_but_includes_protocol(research_client):
    c = research_client
    pid = create_project(c)
    first = save(c, pid)
    draft = dict(reversed(list(protocol().items())))
    draft["title"] = "Renamed"
    assert save(c, pid, draft)["spec_hash"] == first["spec_hash"]
    draft["evaluation"]["policy_mode"] = "stochastic"
    assert save(c, pid, draft)["spec_hash"] != first["spec_hash"]


def test_two_writers_cannot_append_from_the_same_expected_revision(research_client, research_settings):
    c = research_client
    pid = create_project(c)
    first = save(c, pid)
    from app.research.protocols.models import ExperimentRevisionCreate
    from app.research.errors import ResearchConflict

    def append(_):
        repository = SQLiteResearchRepository(research_settings.database_url)
        try:
            return repository.revise_experiment(pid, first["experiment_id"], ExperimentRevisionCreate(
                expected_revision=1, draft=protocol(),
            )).revision
        except ResearchConflict:
            return "conflict"
        finally:
            repository.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(append, range(2)))
    assert sorted(results, key=str) == [2, "conflict"]


def test_v2_upgrade_and_restart_preserve_old_records_and_new_protocols(monkeypatch, research_settings):
    from app.research import migrations
    from app.research.models import ProjectCreate
    complete = migrations.MIGRATIONS
    monkeypatch.setattr(migrations, "MIGRATIONS", complete[:2])
    repository = SQLiteResearchRepository(research_settings.database_url)
    project = repository.create_project(ProjectCreate(title="Legacy", question="Keep"))
    repository.close()
    monkeypatch.setattr(migrations, "MIGRATIONS", complete)
    repository = SQLiteResearchRepository(research_settings.database_url)
    assert callable(getattr(repository, "create_experiment", None)), "R04 persistence is missing"
    from app.research.protocols.models import ExperimentDraft
    record = repository.create_experiment(project.project_id, ExperimentDraft(**protocol()))
    repository.close()
    repository = SQLiteResearchRepository(research_settings.database_url)
    try:
        assert repository.get_project(project.project_id) == project
        assert repository.get_experiment(project.project_id, record.experiment_id, 1) == record
        with sqlite3.connect(research_settings.database_url.removeprefix("sqlite:///")) as conn:
            assert conn.execute("SELECT version FROM research_schema_migrations ORDER BY version").fetchall() == [
                (version,) for version, _ in complete
            ]
    finally:
        repository.close()


@pytest.mark.parametrize("extra", [{"status": "approved"}, {"spec_hash": "a" * 64}, {"revision": 8}])
def test_client_cannot_forge_protocol_lifecycle_fields(research_client, extra):
    pid = create_project(research_client)
    draft = protocol() | extra
    assert research_client.post(f"/api/research/projects/{pid}/experiments", json=draft).status_code == 422


async def test_web_agent_protocol_tools_share_api_storage_and_validation(research_client):
    c = research_client
    pid = create_project(c)
    first = await call(c, "research_create_experiment", project_id=pid, draft=protocol())
    base = f"/api/research/projects/{pid}/experiments/{first['experiment_id']}"
    assert c.get(base + "/revisions/1").json() == first
    result = await call(c, "research_validate_protocol", project_id=pid, draft=protocol())
    assert result == first["validation"]
    draft = copy.deepcopy(protocol())
    draft["evaluation"]["seeds"] = [201, 202]
    second = await call(c, "research_revise_experiment", project_id=pid,
                        experiment_id=first["experiment_id"], expected_revision=1, draft=draft)
    assert second["revision"] == 2
    assert await call(c, "research_get_experiment", project_id=pid,
                      experiment_id=first["experiment_id"], revision=1) == first
    assert (await call(c, "research_list_experiments", project_id=pid))["items"] == [second]
    exported = await call(c, "research_export_protocol", project_id=pid,
                          experiment_id=first["experiment_id"], revision=2)
    assert exported["markdown"] == c.get(base + "/revisions/2/export").text
    diff = await call(c, "research_diff_experiment", project_id=pid,
                      experiment_id=first["experiment_id"], from_revision=1, to_revision=2)
    assert diff == c.get(base + "/diff?from_revision=1&to_revision=2").json()
    card = await call(c, "research_create_method_card", project_id=pid, draft={"title": "Unknown method"})
    assert card["verification_status"] == "unverified"


@pytest.mark.parametrize("revision", [0, -1, 2**63])
def test_revision_path_rejects_invalid_database_integers(research_client, revision):
    pid = create_project(research_client)
    first = save(research_client, pid)
    base = f"/api/research/projects/{pid}/experiments/{first['experiment_id']}/revisions/{revision}"
    assert research_client.get(base).status_code == 422
    assert research_client.get(base + "/export").status_code == 422


def test_diff_preserves_nested_boolean_versus_number_changes(research_client):
    c = research_client
    pid = create_project(c)
    draft = protocol()
    draft["conditions"][0]["parameters"]["normalize"] = False
    first = save(c, pid, draft)
    draft["conditions"][0]["parameters"]["normalize"] = 0
    base = f"/api/research/projects/{pid}/experiments/{first['experiment_id']}"
    second = c.post(base + "/revisions", json={"expected_revision": 1, "draft": draft}).json()
    assert second["spec_hash"] != first["spec_hash"]
    changes = c.get(base + "/diff?from_revision=1&to_revision=2").json()["changes"]
    assert any(change["path"] == "/conditions" for change in changes)


def test_database_refuses_revision_update_and_delete(research_client, research_settings):
    pid = create_project(research_client)
    first = save(research_client, pid)
    with sqlite3.connect(research_settings.database_url.removeprefix("sqlite:///")) as conn:
        for statement in ["UPDATE research_spec_revisions SET spec_hash='changed' WHERE experiment_id=?",
                          "DELETE FROM research_spec_revisions WHERE experiment_id=?"]:
            with pytest.raises(sqlite3.IntegrityError, match="immutable"):
                conn.execute(statement, (first["experiment_id"],))


def test_invalid_claim_reference_rolls_back_experiment_creation(research_client):
    c = research_client
    pid, other = create_project(c), create_project(c, "Other")
    claim = c.post(f"/api/research/projects/{other}/claims", json={"text": "Other project"}).json()
    draft = protocol()
    draft["hypothesis"]["rationale_claim_ids"] = [claim["claim_id"]]
    assert c.post(f"/api/research/projects/{pid}/experiments", json=draft).status_code == 404
    assert c.post(f"/api/research/projects/{pid}/protocols/validate", json=draft).status_code == 404
    assert c.get(f"/api/research/projects/{pid}/experiments").json()["items"] == []
