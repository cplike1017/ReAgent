"""Bounded protocol drafts. Missing domain facts are reported by the checker."""
from typing import Annotated, Literal

from pydantic import Field, StrictBool, StrictInt, model_validator

from app.research.models import Digest, Identifier, ResearchModel, ShortText

Text = Annotated[str, Field(max_length=6000)]
PositiveInt = Annotated[int, Field(strict=True, gt=0, le=2**53 - 1)]
Seed = Annotated[int, Field(strict=True, ge=0, le=2**32 - 1)]
Commit = Annotated[str, Field(pattern=r"^[0-9a-f]{40}(?:[0-9a-f]{24})?$")]
Scalar = StrictBool | StrictInt | Annotated[float, Field(strict=True, allow_inf_nan=False)] | Text | None
Parameters = Annotated[dict[ShortText, Scalar], Field(max_length=100)]
ActionSpace = Literal["discrete", "continuous", "multi_discrete", "multi_binary"]
StepUnit = Literal["individual_env_transition", "vector_step", "joint_env_step", "agent_transition", "gradient_update"]


class CodeReference(ResearchModel):
    repository: ShortText | None = None
    commit: Commit | None = None
    patch_sha256: Digest | None = None
    dependency_lock_sha256: Digest | None = None


class CodeMapping(ResearchModel):
    paper_component: ShortText
    repository: ShortText
    commit: Commit
    path: ShortText
    symbol: ShortText | None = None


class MethodCardDraft(ResearchModel):
    title: ShortText
    paper_version_ids: list[Identifier] = Field(default_factory=list, max_length=100)
    claim_ids: list[Identifier] = Field(default_factory=list, max_length=100)
    research_question: Text = ""
    objective: Text = ""
    pseudocode: Text = ""
    observation_assumptions: Text = ""
    training_inference_difference: Text = ""
    hyperparameters: Parameters = Field(default_factory=dict)
    complexity: Text = ""
    failure_modes: list[ShortText] = Field(default_factory=list, max_length=100)
    reproduction_entry: Text = ""
    code_mappings: list[CodeMapping] = Field(default_factory=list, max_length=100)


class MethodCard(MethodCardDraft):
    method_card_id: Identifier
    project_id: Identifier
    content_hash: Digest
    missing_fields: list[str]
    verification_status: Literal["unverified"] = "unverified"
    created_at: str


class HypothesisDraft(ResearchModel):
    statement: Text = ""
    rationale_claim_ids: list[Identifier] = Field(default_factory=list, max_length=100)
    expected_effect: Text = ""
    falsification_rule: Text = ""


class EnvironmentDraft(ResearchModel):
    name: ShortText | None = None
    version: ShortText | None = None
    action_space: ActionSpace | None = None
    wrappers: list[ShortText] = Field(default_factory=list, max_length=50)


class AlgorithmDraft(ResearchModel):
    name: ShortText | None = None
    # Capabilities are declared inputs, not a guessed algorithm/backend registry.
    supported_action_spaces: list[ActionSpace] = Field(default_factory=list, max_length=4)
    hyperparameters: Parameters = Field(default_factory=dict)


class TrainingDraft(ResearchModel):
    seeds: list[Seed] = Field(default_factory=list, max_length=100)
    total_steps: PositiveInt | None = None
    step_unit: StepUnit | None = None


class EvaluationDraft(ResearchModel):
    seeds: list[Seed] = Field(default_factory=list, max_length=100)
    episodes_per_checkpoint: PositiveInt | None = None
    policy_mode: Literal["deterministic", "stochastic"] | None = None
    checkpoint_selection: ShortText | None = None
    independent_environment: StrictBool | None = None
    reward_metric: ShortText | None = None


class AnalysisDraft(ResearchModel):
    primary_metric: ShortText | None = None
    aggregation_unit: Literal["independent_training_run", "evaluation_episode"] | None = None
    comparison_budget: PositiveInt | None = None
    step_unit: StepUnit | None = None


class Condition(ResearchModel):
    condition_id: Identifier
    parameters: Parameters = Field(default_factory=dict)


class ResourceBudget(ResearchModel):
    max_concurrent_runs: PositiveInt | None = None
    walltime_minutes_per_run: PositiveInt | None = None
    max_total_walltime_minutes: PositiveInt | None = None


class BackendDraft(ResearchModel):
    name: ShortText
    version: ShortText
    n_envs: PositiveInt | None = None


class ProtocolArtifactBinding(ResearchModel):
    role: Literal["environment", "data", "dependency_lock"]
    artifact_id: Identifier


class ProtocolArtifactSnapshot(ProtocolArtifactBinding):
    sha256: Digest
    size_bytes: int = Field(ge=0)


class ExperimentDraft(ResearchModel):
    title: ShortText
    method_card_id: Identifier | None = None
    hypothesis: HypothesisDraft = Field(default_factory=HypothesisDraft)
    code: CodeReference = Field(default_factory=CodeReference)
    environment: EnvironmentDraft = Field(default_factory=EnvironmentDraft)
    algorithm: AlgorithmDraft = Field(default_factory=AlgorithmDraft)
    training: TrainingDraft = Field(default_factory=TrainingDraft)
    evaluation: EvaluationDraft = Field(default_factory=EvaluationDraft)
    analysis: AnalysisDraft = Field(default_factory=AnalysisDraft)
    conditions: list[Condition] = Field(default_factory=list, max_length=100)
    declared_factors: list[ShortText] = Field(default_factory=list, max_length=100)
    resources: ResourceBudget = Field(default_factory=ResourceBudget)
    backend: BackendDraft | None = None
    artifact_bindings: list[ProtocolArtifactBinding] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def unique_bindings(self):
        keys = [(item.role, item.artifact_id) for item in self.artifact_bindings]
        if len(keys) != len(set(keys)):
            raise ValueError("协议资料绑定不能重复")
        if sum(item.role == "dependency_lock" for item in self.artifact_bindings) > 1:
            raise ValueError("每个协议只允许绑定一个依赖锁文件")
        return self


class ProtocolIssue(ResearchModel):
    code: str
    path: str
    severity: Literal["error", "warning"] = "error"
    message: str


class BudgetEstimate(ResearchModel):
    planned_runs: int | None = None
    total_steps: int | None = None
    step_unit: StepUnit | None = None
    total_walltime_minutes: int | None = None


class ProtocolValidation(ResearchModel):
    checker_version: Literal["r04-v1", "m2-v2", "m2-v3"] = "r04-v1"
    backend_check: Literal["not_requested", "unsupported", "checked_subset"] = "not_requested"
    status: Literal["issues_found", "checks_passed"]
    issues: list[ProtocolIssue]
    budget: BudgetEstimate
    training_authorized: Literal[False] = False


class ExperimentSpec(ResearchModel):
    project_id: Identifier
    experiment_id: Identifier
    revision: PositiveInt
    spec_hash: Digest
    hash_version: Literal[1, 2] = 1
    artifact_snapshots: list[ProtocolArtifactSnapshot] = Field(default_factory=list, max_length=20)
    draft: ExperimentDraft
    validation: ProtocolValidation
    status: Literal["draft"] = "draft"
    created_at: str


class ExperimentRevisionCreate(ResearchModel):
    expected_revision: PositiveInt
    draft: ExperimentDraft
