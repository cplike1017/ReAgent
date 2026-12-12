"""Deterministic consistency checks on declared facts, not algorithm verification."""
import hashlib
import json

from app.research.protocols.backends import check_backend, effective_parameters

from app.research.protocols.models import (
    BudgetEstimate, ExperimentDraft, MethodCardDraft, ProtocolIssue, ProtocolValidation,
)


def content_hash(draft, artifact_snapshots=(), *, version=None) -> str:
    payload = draft.model_dump(mode="json", exclude={"title"})
    if isinstance(draft, ExperimentDraft):
        extended = bool(draft.backend or draft.artifact_bindings)
        version = version if version is not None else (2 if extended else 1)
        if version == 1:
            if extended or artifact_snapshots:
                raise ValueError("扩展协议不能使用旧哈希契约")
            payload.pop("backend")
            payload.pop("artifact_bindings")
        elif version == 2:
            expected = {(item.role, item.artifact_id) for item in draft.artifact_bindings}
            actual = {(item.role, item.artifact_id) for item in artifact_snapshots}
            if expected != actual or len(artifact_snapshots) != len(expected):
                raise ValueError("指纹必须包含所有绑定资料的服务端快照")
            payload = {"hash_version": 2, "draft": payload,
                       "artifact_snapshots": [item.model_dump(mode="json") for item in
                                              sorted(artifact_snapshots, key=lambda item: (item.role, item.artifact_id))]}
        else:
            raise ValueError("不支持的协议哈希版本")
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def method_card_gaps(draft: MethodCardDraft) -> list[str]:
    return [name for name in MethodCardDraft.model_fields if name != "title" and not getattr(draft, name)]


def validate_protocol(draft: ExperimentDraft, artifact_snapshots=()) -> ProtocolValidation:
    issues = []

    def issue(code, path, message, severity="error"):
        issues.append(ProtocolIssue(code=code, path=path, message=message, severity=severity))

    required = {
        "hypothesis": ("statement", "expected_effect", "falsification_rule"),
        "code": ("repository", "commit", "dependency_lock_sha256"),
        "environment": ("name", "version", "action_space"),
        "algorithm": ("name", "supported_action_spaces"),
        "training": ("seeds", "total_steps", "step_unit"),
        "evaluation": ("seeds", "episodes_per_checkpoint", "policy_mode", "checkpoint_selection",
                       "independent_environment", "reward_metric"),
        "analysis": ("primary_metric", "aggregation_unit", "comparison_budget", "step_unit"),
        "resources": ("max_concurrent_runs", "walltime_minutes_per_run", "max_total_walltime_minutes"),
    }
    for section, fields in required.items():
        for field in fields:
            value = getattr(getattr(draft, section), field)
            if value is None or value == "" or value == []:
                path = f"{section}.{field}"
                issue("missing_field", path, f"请补充 {path}；未知信息可保留草稿，不能视为已确认。")
    if not draft.method_card_id or not draft.hypothesis.rationale_claim_ids:
        issue("missing_provenance", "hypothesis.rationale_claim_ids",
              "方法卡或假设依据尚未关联；请补充项目资料，所有科学结论仍待人工核验。", "warning")
    else:
        issue("unverified_provenance", "hypothesis.rationale_claim_ids",
              "已关联的主张仍为 unverified；本检查不证明其支持实验假设。", "warning")

    train, evaluate, analysis = draft.training, draft.evaluation, draft.analysis
    for name, seeds in [("training", train.seeds), ("evaluation", evaluate.seeds)]:
        if len(seeds) != len(set(seeds)):
            issue("duplicate_seed", f"{name}.seeds", "seed 重复；不能把重复条目计为独立重复。")
    if set(train.seeds) & set(evaluate.seeds):
        issue("overlapping_seeds", "evaluation.seeds", "训练与评估 seed 重叠；请声明独立的评估 seed 集。")
    if len(set(train.seeds)) == 1:
        issue("single_training_seed", "training.seeds", "仅一个训练 seed，不能据此估计跨训练重复的不确定性。", "warning")
    if evaluate.independent_environment is False:
        issue("shared_evaluation_environment", "evaluation.independent_environment", "请使用独立评估环境。")
    if (draft.environment.action_space and draft.algorithm.supported_action_spaces
            and draft.environment.action_space not in draft.algorithm.supported_action_spaces):
        issue("action_space_mismatch", "environment.action_space", "环境动作空间不在调用方声明的算法支持范围中。")
    if train.step_unit and analysis.step_unit and train.step_unit != analysis.step_unit:
        issue("step_unit_mismatch", "analysis.step_unit", "训练与比较预算使用不同的 step 单位，不能直接比较。")
    if (train.total_steps and analysis.comparison_budget and train.step_unit == analysis.step_unit
            and analysis.comparison_budget > train.total_steps):
        issue("comparison_budget_exceeded", "analysis.comparison_budget", "比较预算超过每次训练的总步数。")
    if analysis.aggregation_unit == "evaluation_episode":
        issue("pseudoreplication", "analysis.aggregation_unit", "评估 episode 不是独立训练重复；应按独立 training run 聚合。")

    ids = [item.condition_id for item in draft.conditions]
    if not ids:
        issue("missing_field", "conditions", "请声明至少一个实验条件；比较实验应包含基线与处理组。")
    if len(ids) != len(set(ids)):
        issue("duplicate_condition", "conditions", "实验条件 ID 必须唯一。")
    if draft.conditions:
        baseline = effective_parameters(draft, draft.conditions[0].parameters)
        for index, condition in enumerate(draft.conditions[1:], 1):
            effective = effective_parameters(draft, condition.parameters)
            keys = baseline.keys() | effective.keys()
            changed = [key for key in sorted(keys)
                       if (key in baseline) != (key in effective)
                       or type(baseline.get(key)) is not type(effective.get(key))
                       or baseline.get(key) != effective.get(key)]
            if not changed:
                issue("identical_parameters", f"conditions.{index}.parameters",
                      "该条件的有效参数与基线相同，请核对预期的实验变量。", "warning")
            for key in changed:
                if key not in draft.declared_factors:
                    issue("undeclared_factor", f"conditions.{index}.parameters.{key}",
                          f"相对首个基线条件改动了未声明因素 {key}；请列入 declared_factors 或恢复配置。")

    runs = len(set(train.seeds)) * len(set(ids)) if train.seeds and ids else None
    minutes = runs * draft.resources.walltime_minutes_per_run if runs and draft.resources.walltime_minutes_per_run else None
    if minutes and draft.resources.max_total_walltime_minutes and minutes > draft.resources.max_total_walltime_minutes:
        issue("budget_exceeded", "resources.max_total_walltime_minutes", "各条件 × 独立 seed 的累计 walltime 预算超过上限。")
    backend_check = check_backend(draft, issue)
    roles = {item.role for item in artifact_snapshots}
    for role in ("environment", "data", "dependency_lock"):
        if role not in roles:
            issue("unbound_artifact", "artifact_bindings", f"尚未绑定 {role} 资料；声明文本不等于文件完整性证据。", "warning")
    for snapshot in artifact_snapshots:
        if snapshot.role == "dependency_lock" and snapshot.sha256 != draft.code.dependency_lock_sha256:
            issue("dependency_lock_mismatch", "code.dependency_lock_sha256", "声明的依赖锁哈希与绑定文件不同。")
    return ProtocolValidation(
        checker_version="m2-v3", backend_check=backend_check,
        status="issues_found" if any(item.severity == "error" for item in issues) else "checks_passed",
        issues=issues,
        budget=BudgetEstimate(planned_runs=runs, total_steps=runs * train.total_steps if runs and train.total_steps else None,
                              step_unit=train.step_unit, total_walltime_minutes=minutes),
    )


def draft_diff(before: dict, after: dict, path="") -> list[dict]:
    """JSON-pointer paths; lists are compared as ordered values, never as sets."""
    changes = []
    for key in sorted(before.keys() | after.keys()):
        child = path + "/" + key.replace("~", "~0").replace("/", "~1")
        left, right = before.get(key), after.get(key)
        if key in before and key in after and isinstance(left, dict) and isinstance(right, dict):
            changes.extend(draft_diff(left, right, child))
        elif ((key in before) != (key in after)
              or json.dumps(left, sort_keys=True, allow_nan=False) != json.dumps(right, sort_keys=True, allow_nan=False)):
            changes.append({"path": child, "before": left, "after": right})
    return changes
