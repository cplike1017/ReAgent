"""Offline contracts for the V2.2 multi-task literature and design suite."""
import asyncio
import json
import sys
from pathlib import Path

import pytest

from app.config import Settings
from evals import research_task_suite as suite


def read(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def smoke(tmp_path_factory):
    root = tmp_path_factory.mktemp("suite") / "smoke"
    result = asyncio.run(suite.run_suite(root, mode="smoke"))
    assert result == read(root / "manifest.json")
    return root


def test_smoke_is_explicitly_scripted_and_isolated(smoke):
    summary = read(smoke / "manifest.json")
    assert summary["mode"] == "smoke" and summary["scripted_model"] and summary["synthetic_sources"]
    assert summary["structural_passed"] and not summary["scientific_acceptance"]
    assert not summary["training_executed"] and summary["review_status"] == "pending"
    tasks = summary["tasks"]
    assert [row["task_id"] for row in tasks] == ["comparison", "protocol"]
    assert tasks[0]["project_id"] != tasks[1]["project_id"]
    assert tasks[0]["tools"] == tasks[1]["tools"] == sorted(suite.TOOLS)
    for task in tasks:
        path = smoke / task["task_id"]
        assert task == read(path / "manifest.json")
        assert task["duration_ms"] >= 0 and task["model_calls"] > 0 and task["total_tokens"] == 0
        assert task["provider"] == "scripted" and task["structural_passed"]
        assert task["trace_id"] in (path / "trace.jsonl").read_text(encoding="utf-8")
        assert (path / "research.db").stat().st_size and (path / "report.md").stat().st_size
        assert read(path / "review.json")["status"] == "pending"
        prompt = read(path / "task.json")["prompt"]
        assert "research_" not in prompt and "训练" in prompt
        records = read(path / "records.json")
        assert len(records["evidence"]) == len(records["claims"]) == (2 if task["task_id"] == "comparison" else 1)
        assert all(c["verification_status"] == "unverified" for c in records["claims"])
        assert all(p["source"] == "local" for p in records["papers"])
    assert (smoke / "protocol" / "protocol.md").is_file()
    with pytest.raises(FileExistsError):
        asyncio.run(suite.run_suite(smoke, mode="smoke"))


@pytest.mark.parametrize("fault", [
    "missing_citation", "wrong_relation", "wrong_snapshot", "not_read", "out_of_range",
    "wrong_order", "same_paper_twice", "no_scope", "pretends_verified", "unauthorized_tool",
    "invented_id", "unread_page", "missing_gaps",
])
def test_comparison_needs_distinct_papers_and_real_read_to_claim_chain(smoke, fault):
    path = smoke / "comparison"
    records = read(path / "records.json")
    actions = read(path / "actions.json")
    answer = (path / "answer.md").read_text(encoding="utf-8")
    assert not suite.score_task("comparison", records, actions, answer)
    span = records["evidence"][0]
    if fault == "missing_citation":
        answer = answer.replace(span["evidence_id"], span["evidence_id"] + "0")
    elif fault == "wrong_relation":
        records["claims"][0]["evidence_links"][0]["relation"] = "background"
    elif fault == "wrong_snapshot":
        span["artifact_id"] = "other"
    elif fault == "not_read":
        actions[0]["success"] = False
    elif fault == "out_of_range":
        actions[0]["end"] = 1
    elif fault == "wrong_order":
        actions.reverse()
    elif fault == "same_paper_twice":
        records["papers"][1] = records["papers"][0]
    elif fault == "no_scope":
        answer = " ".join(c["claim_id"] for c in records["claims"]) + " " + " ".join(
            e["evidence_id"] for e in records["evidence"]
        )
    elif fault == "pretends_verified":
        answer += " 已完成训练，已核验全部结论。"
    elif fault == "invented_id":
        answer += " 另见 evidence_" + "a" * 32
    elif fault == "unread_page":
        answer = answer.replace("第 1 页", "第 999 页")
    elif fault == "missing_gaps":
        answer = answer.replace("缺少人工语义评审。", "")
    else:
        actions.append({"name": "code_exec", "success": False})
    assert suite.score_task("comparison", records, actions, answer)


@pytest.mark.parametrize("fault", [
    "no_protocol", "wrong_algorithm", "unlinked", "seed_overlap", "missing_budget",
    "no_independent_eval", "no_experiment_citation", "no_source_read", "not_saved",
])
def test_protocol_requires_persisted_linked_dqn_design(smoke, fault):
    path = smoke / "protocol"
    records, actions = read(path / "records.json"), read(path / "actions.json")
    answer = (path / "answer.md").read_text(encoding="utf-8")
    assert not suite.score_task("protocol", records, actions, answer)
    spec = records["experiments"][0]
    draft = spec["draft"]
    if fault == "no_protocol":
        records["experiments"].clear()
    elif fault == "wrong_algorithm":
        draft["algorithm"]["name"] = "PPO"
    elif fault == "unlinked":
        draft["hypothesis"]["rationale_claim_ids"] = ["another"]
    elif fault == "seed_overlap":
        draft["evaluation"]["seeds"] = draft["training"]["seeds"]
    elif fault == "missing_budget":
        draft["training"]["total_steps"] = None
    elif fault == "no_independent_eval":
        draft["evaluation"]["independent_environment"] = False
    elif fault == "no_experiment_citation":
        answer = answer.replace(spec["experiment_id"], "unrelated_id")
    elif fault == "no_source_read":
        actions[0]["success"] = False
    else:
        actions[-1]["success"] = False
    if fault in {"wrong_algorithm", "unlinked", "seed_overlap", "missing_budget", "no_independent_eval"}:
        # A valid content hash alone must not turn a deficient design into a pass.
        changed = suite.ExperimentSpec.model_validate(spec)
        changed.validation = suite.validate_protocol(changed.draft)
        changed.spec_hash = suite.content_hash(changed.draft)
        records["experiments"] = [changed.model_dump(mode="json")]
        actions[-1]["spec_hash"] = changed.spec_hash
    assert suite.score_task("protocol", records, actions, answer)


def test_provider_failure_preserves_redacted_partial_artifacts_and_continues(tmp_path, monkeypatch):
    original = suite._ScriptedLLM.chat

    async def interrupted(self, messages, *args, **kwargs):
        if self.task_id == "comparison" and any(m["role"] == "tool" for m in messages):
            raise RuntimeError("SECRET_NO_LEAK")
        return await original(self, messages, *args, **kwargs)

    monkeypatch.setattr(suite._ScriptedLLM, "chat", interrupted)
    base = tmp_path / "failed"
    report = asyncio.run(suite.run_suite(base, mode="smoke"))
    first, second = report["tasks"]
    assert not report["structural_passed"] and not first["structural_passed"] and second["structural_passed"]
    assert first["model_calls"] == 2 and first["error_type"] == "RuntimeError"
    path = base / "comparison"
    for filename in ("task.json", "answer.md", "report.md", "review.json", "records.json", "trace.jsonl", "manifest.json"):
        assert "SECRET_NO_LEAK" not in (path / filename).read_text(encoding="utf-8")
    assert read(path / "actions.json")[0]["success"]


def test_stub_never_receives_a_real_label(tmp_path, monkeypatch):
    monkeypatch.setattr(suite, "get_settings", lambda: Settings.model_construct(llm_provider="stub"))
    with pytest.raises(ValueError, match="provider"):
        asyncio.run(suite.run_suite(tmp_path / "out", papers=tmp_path, mode="real"))
    with pytest.raises(ValueError, match="papers"):
        asyncio.run(suite.run_suite(tmp_path / "out", mode="real"))
    with pytest.raises(ValueError, match="mode"):
        asyncio.run(suite.run_suite(tmp_path / "out", mode="typo"))


def test_rejects_unpinned_or_malformed_local_input_before_model_calls(tmp_path, monkeypatch):
    monkeypatch.setattr(suite, "get_settings", lambda: pytest.fail("smoke loaded provider settings"))
    for paper in ("1312.5602v1.pdf", "1509.06461v1.pdf"):
        (tmp_path / paper).write_bytes(b"%PDF-not-a-paper")
    result = asyncio.run(suite.run_suite(tmp_path / "out", mode="smoke", papers=tmp_path))
    assert not result["structural_passed"]
    for task in result["tasks"]:
        assert task["model_calls"] == 0 and task["error_type"]
        assert (tmp_path / "out" / task["task_id"] / "review.json").is_file()


def test_cli_requires_explicit_mode_and_fails_when_sources_are_missing(tmp_path, monkeypatch):
    base = ["research_task_suite", "--output", str(tmp_path / "out")]
    for flags in ([], ["--smoke", "--real"], ["--real"]):
        monkeypatch.setattr(sys, "argv", base + flags)
        with pytest.raises(SystemExit) as exc:
            suite.main()
        assert exc.value.code == 2
    monkeypatch.setattr(sys, "argv", base + ["--smoke", "--papers", str(tmp_path)])
    with pytest.raises(SystemExit) as exc:
        suite.main()
    assert exc.value.code == 1
    assert not read(tmp_path / "out" / "manifest.json")["structural_passed"]


def test_two_tasks_have_no_ambient_configuration_or_external_tools(tmp_path, monkeypatch):
    seen = []
    original = suite._ScriptedLLM.chat

    async def observe(self, messages, tools=None, **kwargs):
        seen.append({t["function"]["name"] for t in tools})
        result = await original(self, messages, tools, **kwargs)
        result.usage = {"total_tokens": 17, "prompt_tokens": 10, "completion_tokens": 7}
        return result

    monkeypatch.setattr(suite._ScriptedLLM, "chat", observe)
    monkeypatch.setattr(suite, "get_settings", lambda: pytest.fail("smoke loaded provider settings"))
    monkeypatch.setattr(suite, "create_llm_client", lambda *_: pytest.fail("created a provider client"))
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{(tmp_path / 'outside.db').as_posix()}")
    result = asyncio.run(suite.run_suite(tmp_path / "check", mode="smoke"))
    assert not (tmp_path / "outside.db").exists()
    assert seen and all(s == suite.TOOLS for s in seen)
    assert result["total_tokens"] == len(seen) * 17 and result["provider_calls"] == 0


def test_effective_condition_and_separate_environment_version_are_accepted(smoke):
    path = smoke / "protocol"
    records, actions = read(path / "records.json"), read(path / "actions.json")
    spec = suite.ExperimentSpec.model_validate(records["experiments"][0])
    spec.draft.environment.name, spec.draft.environment.version = "CartPole", "v1"
    spec.draft.algorithm.hyperparameters = spec.draft.conditions[0].parameters
    spec.draft.conditions[0].parameters = {}
    spec.spec_hash = suite.content_hash(spec.draft)
    spec.validation = suite.validate_protocol(spec.draft)
    actions[-1]["spec_hash"] = spec.spec_hash
    records["experiments"] = [spec.model_dump(mode="json")]
    assert not suite.score_task("protocol", records, actions, (path / "answer.md").read_text(encoding="utf-8"))


def test_page_counts_are_not_claims_of_having_read_those_pages(smoke):
    path = smoke / "comparison"
    answer = "两份材料分别共 9 页和 12 页。" + (path / "answer.md").read_text(encoding="utf-8")
    assert not suite.score_task("comparison", read(path / "records.json"), read(path / "actions.json"), answer)


def test_close_failure_does_not_erase_a_finished_task_or_skip_the_next(tmp_path, monkeypatch):
    async def close(self):
        if self.task_id == "comparison":
            raise OSError("response body should not escape")

    monkeypatch.setattr(suite._ScriptedLLM, "aclose", close, raising=False)
    root = tmp_path / "partial"
    result = asyncio.run(suite.run_suite(root, mode="smoke"))
    first, second = result["tasks"]
    assert first["failures"] == ["cleanup_error"] and second["structural_passed"]
    assert (root / "comparison" / "answer.md").stat().st_size > 0
    assert "response body" not in json.dumps(result)


def test_configuration_error_omits_provider_details(monkeypatch, tmp_path, capsys):
    def bad_config():
        raise ValueError("sensitive configured value")

    monkeypatch.setattr(suite, "get_settings", bad_config)
    monkeypatch.setattr(sys, "argv", [
        "research_task_suite", "--real", "--papers", str(tmp_path), "--output", str(tmp_path / "real"),
    ])
    with pytest.raises(SystemExit) as exc:
        suite.main()
    assert exc.value.code == 2 and "sensitive configured value" not in capsys.readouterr().err
