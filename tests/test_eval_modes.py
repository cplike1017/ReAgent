"""Offline mode comparison, replay, trace completeness and recovery contracts."""
import json

import pytest

from app.agent.models import AgentTurnResult, PlanStep
from app.llm.client import ToolCallRequest
from app.tracing.models import Span, SpanStatus
from evals import runner
from evals.evaluators import evaluate_case, compute_metrics
from evals.report import compare_runs


def tool_trace(name="calculator", *, success=True, replay=False, error=None, attempts=(True,), key="g"):
    trace = [
        Span(trace_id="t", span_id=f"{key}_e{i}", parent_span_id=key, name="tool.execute",
             status=SpanStatus.OK if ok else SpanStatus.ERROR,
             attributes={"tool_name": name, "success": ok})
        for i, ok in enumerate(attempts)
    ]
    trace.append(Span(trace_id="t", span_id=key, name="tool_gateway",
                      attributes={"tool_name": name},
                      output={"success": success, "error_type": error, "idempotency_replayed": replay}))
    return trace


@pytest.mark.parametrize("task,expected", [
    ("计算表达式 2 * 3", ["2 * 3"]),
    ("计算 2 + 3 和 10 / 2", ["2 + 3", "10 / 2"]),
])
async def test_stub_calculation_phrasing_and_batches(stub_llm, task, expected):
    response = await stub_llm.chat([{"role": "user", "content": task}])
    assert [t.arguments["expression"] for t in response.tool_calls] == expected
    assert len({t.id for t in response.tool_calls}) == len(expected)


def test_planner_strips_weather_possessive():
    from app.agent.planner import _parse_weather_cities
    assert _parse_weather_cities("查询北京的天气") == ["北京"]


def assess(trace, **expected):
    case = {"case_id": "calculator", "expected": {"tool": "calculator", **expected}}
    result = AgentTurnResult(
        answer="done", steps=1, tool_calls=[ToolCallRequest(id="a", name="calculator")]
    )
    return evaluate_case(case, result, trace)


@pytest.mark.parametrize("trace", [
    [], tool_trace(attempts=()), tool_trace("get_weather"),
    tool_trace(success=False, error="ToolExecutionError"),
    tool_trace(success=False, error="ToolIdempotencyError", replay=True, attempts=()),
])
def test_missing_or_wrong_execution_cannot_count_as_success(trace):
    assert not assess(trace).task_success


def test_replayed_success_has_no_new_execution():
    result = assess(tool_trace(attempts=(), replay=True))
    assert result.task_success and result.tool_call_count == 0
    assert result.tool_replay_count == 1


async def test_real_gateway_replay_counts_without_reexecuting(settings, tmp_path):
    from app.tools.builtin import build_default_registry
    from app.tools.gateway import ToolGateway
    from app.tracing.recorder import TraceRecorder
    from app.tracing.span import trace_span

    recorder = TraceRecorder(str(tmp_path / "gateway.jsonl"))
    gateway = ToolGateway(build_default_registry(), settings=settings, recorder=recorder)
    try:
        for replay in (False, True):
            async with trace_span("agent.run", "agent", recorder=recorder) as span:
                result = await gateway.execute("calculator", {"expression": "3+4"}, invocation_key="stable")
            assert result.success
            scored = assess(recorder.load_trace(span.trace_id))
            assert scored.task_success
            assert scored.tool_replay_count == int(replay)
            assert scored.tool_call_count == int(not replay)
    finally:
        gateway.close()


def test_recovered_transient_error_does_not_pass_expected_failure():
    trace = tool_trace(attempts=(False, True))
    result = assess(trace)
    assert result.task_success and result.tool_call_count == 2 and result.tool_error_occurred
    assert not assess(trace, tool_error=True).task_success


def test_expected_failure_requires_execution_and_policy_rejection_does_not():
    trace = tool_trace(attempts=(), success=False, error="ToolValidationError")
    assert not assess(trace, tool_error=True).task_success
    assert not assess(trace, policy_reject=True).task_success
    trace = tool_trace(attempts=(), success=False, error="ToolPermissionError")
    assert assess(trace, policy_reject=True).task_success
    assert not assess(trace).task_success


def test_plan_coverage_is_scoped_to_plan_mode_and_explicit_requirements():
    case = {"case_id": "m", "category": "multi_step", "expected": {"tools": [{"tool": "calculator"}]}}
    result = AgentTurnResult(answer="done", steps=1, tool_calls=[ToolCallRequest(id="t", name="calculator")])
    react = evaluate_case(case, result, tool_trace(), agent_mode="react")
    assert react.task_success and not react.has_plan_expectation
    assert compute_metrics([react])["plan_accuracy"] is None
    plan = evaluate_case(case, result, tool_trace(), agent_mode="plan")
    assert not plan.task_success and plan.has_plan_expectation
    assert plan.outcome_success and not plan.plan_accuracy
    result.plan = [PlanStep(step_id="a", description="calc", status="FAILED")]
    assert not evaluate_case(case, result, tool_trace(), agent_mode="plan").task_success
    result.plan = []
    case["expected"]["requires_plan"] = True
    assert not evaluate_case(case, result, tool_trace(), agent_mode="react").task_success


async def test_recovery_must_actually_interrupt_and_restore(settings, tmp_path, monkeypatch):
    dataset = tmp_path / "case.jsonl"
    dataset.write_text(json.dumps({
        "case_id": "test", "category": "checkpoint_recovery", "input": "计算 2 + 3",
        "expected": {"tool": "calculator"}, "recovery": True,
    }), encoding="utf-8")

    async def no_op(*args):
        pass

    monkeypatch.setattr(runner, "_crash", no_op)
    run = await runner.run_evals(settings, str(dataset))
    assert run["metrics"]["recovery_rate"] == 0
    assert not run["cases"][0]["task_success"]
    assert "interrupt" in run["cases"][0]["error"]


async def test_offline_pair_is_isolated_complete_and_has_comparable_metrics(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("WEATHER_USE_REAL_API", "true")
    monkeypatch.setenv("QWEATHER_API_KEY", "unused")
    monkeypatch.setenv("QWEATHER_HOST", "unused")
    monkeypatch.setattr("httpx.get", lambda *a, **k: pytest.fail("offline eval attempted network"))
    output = tmp_path / "pair"
    runs = await runner.run_offline_pair("evals/datasets/basic_agent.jsonl", output)
    for mode in ("react", "plan"):
        run = runs[mode]
        assert run["agent_mode"] == mode
        assert run["llm_provider"] == "stub" and run["weather_provider"] == "stub"
        assert run["llm_model"] == "stub"
        assert "calculator" in run["tools"] and "git_dirty" in run
        assert (output / mode / "agent.db").is_file()
        assert (output / mode / "trace.jsonl").is_file()
        assert len(run["cases"]) == 33
        assert run["metrics"]["recovery_rate"] == 1
        assert run["metrics"]["plan_accuracy"] == (None if mode == "react" else 1)
        assert all(c["task_success"] for c in run["cases"]), [c for c in run["cases"] if not c["task_success"]]
        recovery = [c for c in run["cases"] if c["recovery_success"] is not None]
        assert len(recovery) == 2 and all(c["tool_call_count"] == 1 for c in recovery)
        calc = next(c for c in run["cases"] if c["case_id"] == "multi_step_003")
        assert calc["tool_call_count"] == 2 and "408" in calc["answer"] and "63" in calc["answer"]
    assert (output / "comparison.md").is_file()
    report = compare_runs(runs["react"], runs["plan"])
    assert any("agent_mode" in item for item in report.warnings)
    metrics = {row.metric for row in report.metrics}
    assert "outcome_success_rate" in metrics and "recovery_rate" in metrics
    assert not {"task_success_rate", "plan_accuracy", "average_plan_steps"} & metrics
    with pytest.raises(FileExistsError):
        await runner.run_offline_pair("evals/datasets/basic_agent.jsonl", output)


async def test_paired_cli_fails_on_regression_and_retains_the_report(tmp_path, monkeypatch):
    dataset = tmp_path / "negative.jsonl"
    dataset.write_text(json.dumps({
        "case_id": "negative", "input": "你好", "expected": {"tool": "calculator"},
    }), encoding="utf-8")
    output = tmp_path / "negative"
    monkeypatch.setattr("sys.argv", [
        "runner", "--offline-both", "--dataset", str(dataset), "--output", str(output),
    ])
    with pytest.raises(SystemExit) as exit_info:
        await runner.main()
    assert exit_info.value.code == 1
    assert (output / "comparison.md").is_file()
