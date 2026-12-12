"""Append evidence handoffs and derive dependency-aware reproduction checklists."""
import json
from uuid import uuid4

from app.research.errors import ResearchError
from app.research.workflows.models import (
    ArtifactSnapshot, PREDECESSORS, ResearchStepCreate, ResearchStepResult, STAGES,
)
from app.session.repository import utc_now


class ResearchWorkflowService:
    def __init__(self, repository, artifacts):
        self.repository = repository
        self.artifacts = artifacts

    def _snapshots(self, project_id, request):
        artifact_ids = set(request.artifact_ids)
        evidence_ids = set(request.evidence_ids)
        linked_claims = []
        for claim_id in request.claim_ids:
            claim = self.repository.get(project_id, "claims", claim_id)
            linked_claims.append(claim)
            evidence_ids.update(link.evidence_id for link in claim.evidence_links)
        for evidence_id in sorted(evidence_ids):
            span = self.repository.get(project_id, "evidence", evidence_id)
            artifact_ids.add(span.artifact_id)
        if len(artifact_ids) > 50:
            raise ResearchError("交接引用最多关联 50 份 Artifact；请缩小本次交接范围")
        snapshots = []
        for artifact_id in sorted(artifact_ids):
            artifact = self.repository.get(project_id, "artifacts", artifact_id)
            self.artifacts.verified_path(artifact)
            snapshots.append(ArtifactSnapshot(artifact_id=artifact_id, sha256=artifact.sha256,
                                              size_bytes=artifact.size_bytes))
        return snapshots, linked_claims

    def _integrity_issues(self, record):
        issues = []
        for snapshot in record.artifact_snapshots:
            try:
                artifact = self.repository.get(record.project_id, "artifacts", snapshot.artifact_id)
                if artifact.sha256 != snapshot.sha256 or artifact.size_bytes != snapshot.size_bytes:
                    raise ResearchError("Artifact 元数据与交接快照不同", code="artifact_integrity", status=409)
                self.artifacts.verified_path(artifact)
            except ResearchError as exc:
                issues.append(f"{exc.code}: {snapshot.artifact_id}: {exc}")
        return issues

    def _stages(self, records, protocol_issues=()):
        latest = {record.step_id: record for record in records}
        stages = {}
        for step_id, label in STAGES:
            record = latest.get(step_id)
            if record is None:
                stages[step_id] = {"step_id": step_id, "label": label, "status": "not_recorded",
                                   "result_id": None, "sequence": None, "reported_outcome": "unknown",
                                   "blocking_issues": [], "next_actions": [], "result": None}
                continue
            status = record.status
            issues = list(record.blocking_issues)
            integrity = self._integrity_issues(record)
            if step_id == "protocol":
                integrity.extend(protocol_issues)
            if integrity:
                issues.extend(integrity)
                status = "blocked"
            parent_id = PREDECESSORS.get(step_id)
            if parent_id:
                parent = stages[parent_id]
                if record.dependency_sequences.get(parent_id) != parent["sequence"] or parent["status"] == "stale":
                    status = "stale"
                    issues.append(f"stale_dependency: {parent_id} 已变更；请重新核对后追加交接")
                elif parent["status"] != "needs_review" or parent["reported_outcome"] != "passed":
                    if status != "failed":
                        status = "blocked"
                    issues.append(f"blocked_dependency: {parent_id} 缺失、失败、阻断或结果未知")
            stages[step_id] = {
                "step_id": step_id, "label": label, "status": status,
                "result_id": record.result_id, "sequence": record.sequence,
                "reported_outcome": record.reported_outcome,
                "blocking_issues": list(dict.fromkeys(issues)), "next_actions": record.next_actions,
                "result": record.model_dump(mode="json"),
            }
        return stages

    def record_step(self, project_id: str, experiment_id: str, revision: int, request: ResearchStepCreate):
        def build(spec, records):
            snapshots, claims = self._snapshots(project_id, request)
            protocol_issues = self._integrity_issues(spec)
            stages = self._stages(records, protocol_issues)
            issues = list(request.blocking_issues) + protocol_issues
            dependencies = {}
            parent_id = PREDECESSORS.get(request.step_id)
            if parent_id:
                parent = stages[parent_id]
                if parent["sequence"] is not None:
                    dependencies[parent_id] = parent["sequence"]
                if parent["status"] != "needs_review" or parent["reported_outcome"] != "passed":
                    issues.append(f"blocked_dependency: {parent_id} 缺失、失败、阻断、过期或结果未知")
            if request.step_id == "protocol":
                issues.extend(f"protocol_issue: {item.path}: {item.message}"
                              for item in spec.validation.issues if item.severity == "error")
            elif request.reported_outcome == "passed":
                input_hashes = {snapshot.sha256 for snapshot in spec.artifact_snapshots}
                if not any(snapshot.sha256 not in input_hashes for snapshot in snapshots):
                    issues.append("missing_artifact: 阶段结果需要协议输入以外的可校验产物，不能只依据总结或重用输入")
                if request.step_id in {"comparison", "conclusion"} and not any(c.evidence_links for c in claims):
                    issues.append("missing_claim_evidence: 比较与结论需关联有证据的 Claim，仍待人工核验")
            status = "failed" if request.reported_outcome == "failed" else "blocked" if issues else "needs_review"
            return ResearchStepResult(
                **request.model_dump(exclude={"expected_sequence", "blocking_issues"}),
                blocking_issues=issues, project_id=project_id, experiment_id=experiment_id,
                revision=revision, spec_hash=spec.spec_hash, result_id=f"result_{uuid4().hex}",
                sequence=len(records) + 1, status=status, dependency_sequences=dependencies,
                artifact_snapshots=snapshots, created_at=utc_now(),
            )
        return self.repository.append_research_step(project_id, experiment_id, revision,
                                                   request.expected_sequence, build)

    def get_checklist(self, project_id: str, experiment_id: str, revision: int):
        spec, records = self.repository.research_step_snapshot(project_id, experiment_id, revision)
        protocol_issues = self._integrity_issues(spec)
        return {
            "schema_version": 1, "project_id": project_id, "experiment_id": experiment_id,
            "revision": revision, "spec_hash": spec.spec_hash, "latest_sequence": len(records),
            "protocol_validation": spec.validation.model_dump(mode="json"),
            "protocol_integrity_issues": protocol_issues,
            "stages": list(self._stages(records, protocol_issues).values()),
            "verification_status": "unverified", "training_authorized": False,
        }

    def export_checklist(self, project_id: str, experiment_id: str, revision: int):
        check = self.get_checklist(project_id, experiment_id, revision)
        payload = json.dumps(check, ensure_ascii=False, indent=2, allow_nan=False)
        return (
            "# Reproduction evidence checklist\n\n"
            "这是外部记录的待核验交接清单，不是训练执行或论文结论已复现的证明。\n"
            "reported_outcome 由调用方声明；needs_review 不表示已通过人工核验。\n"
            "缺失、失败、阻断或过期依赖不得用于宣称后续结论有效；cost_usage=null 表示尚未采集。\n\n"
            + "\n".join("    " + line for line in payload.splitlines()) + "\n"
        )
