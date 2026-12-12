"""Negative controls for the structured evaluator's success contract."""
import pytest

from app.agent.models import AgentTurnResult, PlanStep
from app.llm.client import ToolCallRequest
from app.tracing.models import Span, SpanStatus
from evals.evaluators import evaluate_case
from tests.test_eval_modes import tool_trace


def score(expected, calls, *, category="single_tool", plan=None, spans=None, recovery=False, answer="done"):
    result = AgentTurnResult(
        session_id="s", turn_id="t", answer=answer, steps=1,
        tool_calls=[ToolCallRequest(id=str(i), name=name, arguments=args)
                    for i, (name, args) in enumerate(calls)],
        plan=plan or [],
    )
    return evaluate_case(
        {"case_id": "contract", "expected": expected, "category": category, "recovery": recovery},
        result, spans if spans is not None else [
            span for i, (name, _) in enumerate(calls)
            for span in tool_trace(name, key=str(i))
        ],
    )


def test_empty_arguments_are_an_exact_expectation():
    cr = score({"tool": "lookup", "arguments": {}}, [("lookup", {"unexpected": 1})])
    assert cr.has_argument_expectation
    assert not cr.argument_correct
    assert not cr.task_success


def test_multi_tool_arguments_gate_success_outside_plan_category():
    cr = score({"tools": [{"tool": "lookup", "arguments": {"id": 1}}]},
               [("lookup", {"id": 2})], category="multi_tool")
    assert cr.tool_selection_correct
    assert not cr.task_success


@pytest.mark.parametrize("status", ["SUCCEEDED", "FAILED"])
def test_multistep_requires_correct_tools_and_successful_steps(status):
    cr = score({"tools": [{"tool": "lookup", "arguments": {}}]},
               [("wrong" if status == "SUCCEEDED" else "lookup", {})],
               category="multi_step", plan=[PlanStep(step_id="p", description="lookup", status=status)])
    assert not cr.task_success


def test_unexpected_tool_error_cannot_pass_normal_task():
    spans = [Span(trace_id="t", span_id="s", name="tool.execute", span_type="tool", status=SpanStatus.ERROR)]
    cr = score({"tool": "lookup"}, [("lookup", {})], spans=spans)
    assert not cr.task_success


def test_recovery_requires_original_tool_and_arguments():
    spans = [Span(trace_id="t", span_id="s", name="tool.execute", span_type="tool")]
    cr = score({"tool": "lookup", "arguments": {"id": 1}},
               [("wrong", {})], spans=spans, recovery=True)
    assert cr.recovery_success is False
    assert not cr.task_success


def test_error_scenario_requires_expected_tool():
    spans = [Span(trace_id="t", span_id="s", name="tool.execute", span_type="tool", status=SpanStatus.ERROR)]
    cr = score({"tool": "lookup", "tool_error": True}, [("wrong", {})], spans=spans)
    assert not cr.task_success


def test_whitespace_answer_is_not_completion():
    assert not score({"tool": None}, [], answer="   ").task_success


def test_omitted_arguments_remain_unconstrained():
    cr = score({"tool": "lookup"}, [("lookup", {"id": 1})])
    assert not cr.has_argument_expectation
    assert cr.task_success


def test_expected_tool_failure_with_fallback_still_passes():
    spans = tool_trace("lookup", success=False, error="ToolExecutionError", attempts=(False,))
    assert score({"tool": "lookup", "tool_error": True}, [("lookup", {})], spans=spans).task_success
