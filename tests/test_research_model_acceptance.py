"""Offline scoring contracts for the real-provider non-PPO literature task."""
from types import SimpleNamespace

import pytest

from app.config import Settings
from app.tools.builtin import build_default_registry
from app.tools.registry import ToolDefinition, ToolRegistry
from evals.research_model_acceptance import (
    REQUIRED_TOOLS, _last_trace_id, _usage, build_task_prompt, ensure_real_provider,
    score_acceptance,
)


def test_real_model_gate_refuses_stub_configuration():
    with pytest.raises(ValueError, match="real provider"):
        ensure_real_provider(Settings(llm_provider="stub"))


def test_task_prompt_is_project_scoped_non_ppo_and_forbids_training():
    prompt = build_task_prompt("project_fixture", "version_fixture")
    assert "project_fixture" in prompt and "version_fixture" in prompt
    assert "non-PPO" in prompt and "不得执行训练" in prompt
    assert "page 1" in prompt and "逐字摘录" in prompt


@pytest.fixture
def acceptance_task():
    return {
        "tool_names": ["research_read_page", "research_create_evidence", "research_create_claim", "research_export_report"],
        "paper": SimpleNamespace(read_pages=[1], paper_version_id="version", artifact_id="pdf"),
        "evidence": [SimpleNamespace(evidence_id="evidence_1", page=1, locator_verified=True,
                                     paper_version_id="version", artifact_id="pdf", char_end=200)],
        "claims": [SimpleNamespace(
            claim_id="claim_1", kind="fact", verification_status="unverified",
            evidence_links=[SimpleNamespace(evidence_id="evidence_1", relation="supports")],
        )],
        "answer": "evidence_1 支持 claim_1，仍为 unverified，仅阅读了返回的第 1 页片段。",
    }


def test_score_requires_tool_calls_and_persisted_linked_unverified_records(acceptance_task):
    score = score_acceptance(**acceptance_task)
    assert score["passed"] is True
    assert score["missing_tools"] == [] and score["failures"] == []

    failed = score_acceptance(
        ["research_read_page"], SimpleNamespace(read_pages=[]), [], [], answer="",
    )
    assert failed["passed"] is False
    assert set(failed["missing_tools"]) == REQUIRED_TOOLS - {"research_read_page"}
    assert {"page_1_not_read", "no_evidence", "no_claim", "empty_answer"} <= set(failed["failures"])


@pytest.mark.parametrize("target,field,value", [
    ("evidence", "paper_version_id", "another_version"),
    ("evidence", "artifact_id", "abstract"),
    ("evidence", "char_end", 6001),
    ("claims", "kind", "hypothesis"),
    ("claims", "verification_status", "verified"),
])
def test_unsupported_or_wrong_source_cannot_pass(acceptance_task, target, field, value):
    setattr(acceptance_task[target][0], field, value)
    assert not score_acceptance(**acceptance_task)["passed"]


def test_unrelated_page_one_locator_cannot_validate_link_to_other_page(acceptance_task):
    item = acceptance_task["evidence"][0]
    acceptance_task["evidence"].append(SimpleNamespace(**{**vars(item), "evidence_id": "evidence_2"}))
    item.page = 2
    assert not score_acceptance(**acceptance_task)["passed"]


def test_research_actions_require_order_but_can_retry(acceptance_task):
    acceptance_task["tool_names"].insert(2, "research_create_evidence")
    assert score_acceptance(**acceptance_task)["passed"]
    acceptance_task["tool_names"].reverse()
    assert not score_acceptance(**acceptance_task)["passed"]


@pytest.mark.parametrize("answer", [
    "done", "evidence_10 claim_1 unverified 片段", "evidence_1 claim_12 unverified 片段",
    "evidence_1 claim_1 片段", "evidence_1 claim_1 unverified",
])
def test_answer_requires_exact_pair_and_scope(acceptance_task, answer):
    acceptance_task["answer"] = answer
    assert not score_acceptance(**acceptance_task)["passed"]


def test_real_task_counts_successful_actions_only_for_the_requested_page(acceptance_task):
    from app.tools.schemas import ToolResult
    from evals import research_model_acceptance as acceptance

    paper = acceptance_task["paper"]
    data = {"artifact_id": "pdf", "paper_version_id": "version", "page": 1, "offset": 0}
    def message(tool):
        return {"role": "tool", "content": tool.to_json()}

    events = [
        message(ToolResult.ok("research_read_page", {**data, "page": 2}, {"args": {"limit": 6000}})),
        message(ToolResult.ok("research_read_page", data, {"args": {"limit": 6000}})),
        message(ToolResult.ok("research_create_evidence", {})),
        message(ToolResult.fail("research_create_claim", ValueError("rejected"))),
    ]
    assert acceptance._successful_tools(events, paper) == ["research_read_page", "research_create_evidence"]


def test_failed_llm_attempt_remains_counted_and_traceable(tmp_path):
    spans = [
        SimpleNamespace(name="llm_call", attributes={}),
        SimpleNamespace(name="agent.run", attributes={}),
    ]
    assert _usage(spans) == {
        "model_calls": 1, "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0,
    }
    trace = tmp_path / "trace.jsonl"
    trace.write_text(
        '{"trace_id":"trace_failed","name":"llm_call"}\n'
        '{"trace_id":"trace_failed","name":"agent.run"}\n',
        encoding="utf-8",
    )
    assert _last_trace_id(trace) == "trace_failed"


def test_acceptance_tool_allowlist_contains_only_required_schemas():
    registry = build_default_registry()
    for name in REQUIRED_TOOLS:
        registry.register(ToolDefinition(
            name=name, description=name, input_model=registry.all()[0].input_model,
            handler=lambda **_: None,
        ))
    selected = registry.subset(REQUIRED_TOOLS)
    assert isinstance(selected, ToolRegistry)
    assert {item.name for item in selected.all()} == REQUIRED_TOOLS
    assert len(selected.schemas()) == 4
