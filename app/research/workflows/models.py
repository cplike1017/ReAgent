"""Reported reproduction outcomes are never promoted to scientific verification."""
from typing import Literal

from pydantic import Field, model_validator

from app.research.models import Digest, Identifier, ResearchModel, ShortText
from app.research.protocols.models import PositiveInt

StepId = Literal["protocol", "installation", "smoke", "training", "comparison", "conclusion"]
STAGES = (
    ("protocol", "协议准备"), ("installation", "安装记录"), ("smoke", "冒烟记录"),
    ("training", "训练记录"), ("comparison", "指标可比性"), ("conclusion", "论文结论支持"),
)
PREDECESSORS = {name: STAGES[index - 1][0] for index, (name, _) in enumerate(STAGES) if index}
MAX_RESULTS = 1000


class ResearchStepInput(ResearchModel):
    step_id: StepId
    reported_outcome: Literal["passed", "failed", "unknown"] = "unknown"
    summary: str = Field(min_length=1, max_length=6000)
    artifact_ids: list[Identifier] = Field(default_factory=list, max_length=20)
    evidence_ids: list[Identifier] = Field(default_factory=list, max_length=20)
    claim_ids: list[Identifier] = Field(default_factory=list, max_length=20)
    blocking_issues: list[ShortText] = Field(default_factory=list, max_length=50)
    next_actions: list[ShortText] = Field(default_factory=list, max_length=50)

    @model_validator(mode="after")
    def unique_references(self):
        for field in ("artifact_ids", "evidence_ids", "claim_ids"):
            values = getattr(self, field)
            if len(values) != len(set(values)):
                raise ValueError(f"{field} 不能重复")
        return self


class ResearchStepCreate(ResearchStepInput):
    expected_sequence: int = Field(strict=True, ge=0, le=MAX_RESULTS)


class ArtifactSnapshot(ResearchModel):
    artifact_id: Identifier
    sha256: Digest
    size_bytes: int = Field(ge=0)


class ResearchStepResult(ResearchStepInput):
    schema_version: Literal[1] = 1
    project_id: Identifier
    experiment_id: Identifier
    revision: PositiveInt
    spec_hash: Digest
    result_id: Identifier
    sequence: int = Field(ge=1, le=MAX_RESULTS)
    status: Literal["needs_review", "blocked", "failed"]
    blocking_issues: list[str] = Field(default_factory=list)
    dependency_sequences: dict[StepId, int] = Field(default_factory=dict)
    artifact_snapshots: list[ArtifactSnapshot] = Field(default_factory=list, max_length=50)
    verification_status: Literal["unverified"] = "unverified"
    # No runtime attribution yet: unknown is not a zero-cost execution.
    cost_usage: None = None
    created_at: str
