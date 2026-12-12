"""SQLite research records; transactions preserve project-scoped references."""
import json
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from app.research.errors import ResearchConflict, ResearchError, ResearchNotFound
from app.research.migrations import apply_migrations
from app.research.models import (
    Artifact, Claim, ClaimCreate, EvidenceSpan, PaperImport, PaperVersion,
    ProjectCreate, ResearchChunk, ResearchPdfIndex, ResearchProject, ResearchQueryRecord,
)
from app.session.repository import sqlite_path_from_url, utc_now
from app.research.protocols.checker import content_hash, method_card_gaps, validate_protocol
from app.research.protocols.models import (
    ExperimentDraft, ExperimentRevisionCreate, ExperimentSpec, MethodCard, MethodCardDraft,
    ProtocolArtifactSnapshot,
)
from app.research.workflows.models import MAX_RESULTS, ResearchStepResult

RESOURCES = {
    "artifacts": ("research_artifacts", "artifact_id", Artifact),
    "papers": ("research_paper_versions", "paper_version_id", PaperVersion),
    "evidence": ("research_evidence", "evidence_id", EvidenceSpan),
    "claims": ("research_claims", "claim_id", Claim),
    "method_cards": ("research_method_cards", "method_card_id", MethodCard),
}


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex}"


class SQLiteResearchRepository:
    def __init__(self, database_url: str):
        path = sqlite_path_from_url(database_url)
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        try:
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.execute("PRAGMA busy_timeout=5000")
            self._conn.execute("PRAGMA journal_mode=WAL")
            apply_migrations(self._conn)
        except BaseException:
            self._conn.close()
            raise

    @contextmanager
    def _write(self):
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield
                self._conn.commit()
            except BaseException:
                self._conn.rollback()
                raise

    def close(self):
        with self._lock:
            self._conn.close()

    def create_project(self, request: ProjectCreate) -> ResearchProject:
        project = ResearchProject(
            **request.model_dump(), project_id=new_id("project"), created_at=utc_now(),
        )
        with self._write():
            self._conn.execute("INSERT INTO research_projects VALUES (?, ?)",
                               (project.project_id, project.model_dump_json()))
        return project

    def get_project(self, project_id: str) -> ResearchProject:
        with self._lock:
            row = self._conn.execute(
                "SELECT data_json FROM research_projects WHERE project_id=?", (project_id,),
            ).fetchone()
            if row is None:
                raise ResearchNotFound()
            return ResearchProject.model_validate_json(row["data_json"])

    def list_projects(self, limit: int = 50, offset: int = 0) -> list[ResearchProject]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT data_json FROM research_projects ORDER BY rowid LIMIT ? OFFSET ?",
                (limit, offset),
            ).fetchall()
            return [ResearchProject.model_validate_json(row["data_json"]) for row in rows]

    def _decode(self, kind, row):
        record = RESOURCES[kind][2].model_validate_json(row["data_json"])
        if kind == "papers":
            record.read_pages = [item[0] for item in self._conn.execute(
                """SELECT page FROM research_paper_reads
                   WHERE project_id=? AND paper_version_id=? AND artifact_id=? ORDER BY page""",
                (record.project_id, record.paper_version_id, record.artifact_id),
            )]
            record.unattributed_read_pages = [item[0] for item in self._conn.execute(
                """SELECT page FROM research_unattributed_reads
                   WHERE project_id=? AND paper_version_id=? ORDER BY page""",
                (record.project_id, record.paper_version_id),
            )]
            record.read_scope = "selected_pages" if record.read_pages else "metadata"
        return record

    def get(self, project_id: str, kind: str, record_id: str):
        table, key, _ = RESOURCES[kind]
        with self._lock:
            row = self._conn.execute(
                f"SELECT data_json FROM {table} WHERE project_id=? AND {key}=?",
                (project_id, record_id),
            ).fetchone()
            if row is None:
                raise ResearchNotFound()
            return self._decode(kind, row)

    def list_records(self, project_id: str, kind: str, limit: int = 50, offset: int = 0):
        table, _, _ = RESOURCES[kind]
        with self._lock:
            self.get_project(project_id)
            rows = self._conn.execute(
                f"SELECT data_json FROM {table} WHERE project_id=? ORDER BY rowid LIMIT ? OFFSET ?",
                (project_id, limit, offset),
            ).fetchall()
            return [self._decode(kind, row) for row in rows]

    def save_artifact(self, artifact: Artifact) -> Artifact:
        with self._write():
            self.get_project(artifact.project_id)
            row = self._conn.execute(
                "SELECT data_json FROM research_artifacts WHERE project_id=? AND sha256=?",
                (artifact.project_id, artifact.sha256),
            ).fetchone()
            if row is not None:
                return self._decode("artifacts", row)
            self._conn.execute("INSERT INTO research_artifacts VALUES (?, ?, ?, ?)", (
                artifact.artifact_id, artifact.project_id, artifact.sha256, artifact.model_dump_json(),
            ))
        return artifact

    def report_snapshot(self, project_id: str):
        # A read transaction also protects against writers using other SQLite
        # connections. Per-method locking alone cannot keep references coherent.
        with self._lock, self._conn:
            self._conn.execute("BEGIN")
            project = self.get_project(project_id)
            records = {
                kind: self.list_records(project_id, kind, limit=1001)
                for kind in ("papers", "artifacts", "evidence", "claims")
            }
            return project, records

    def import_paper(self, project_id: str, request: PaperImport) -> PaperVersion:
        with self._write():
            self.get_project(project_id)
            if request.artifact_id is not None:
                self.get(project_id, "artifacts", request.artifact_id)
            paper = self._conn.execute(
                "SELECT paper_id FROM research_papers WHERE project_id=? AND source=? AND source_id=?",
                (project_id, request.source, request.source_id),
            ).fetchone()
            paper_id = paper["paper_id"] if paper else new_id("paper")
            if paper is None:
                self._conn.execute("INSERT INTO research_papers VALUES (?, ?, ?, ?)",
                                   (paper_id, project_id, request.source, request.source_id))
            row = self._conn.execute(
                "SELECT data_json FROM research_paper_versions WHERE paper_id=? AND version=?",
                (paper_id, request.version),
            ).fetchone()
            if row is not None:
                current = self._decode("papers", row)
                for field in PaperImport.model_fields:
                    if field not in {"artifact_id", "content_scope"} and getattr(current, field) != getattr(request, field):
                        raise ResearchConflict("相同论文版本的元数据不同，请核对来源版本")
                if request.artifact_id is not None:
                    if current.artifact_id is not None and (
                        current.artifact_id != request.artifact_id or current.content_scope != request.content_scope
                    ):
                        raise ResearchConflict("论文版本已经绑定资料，不允许覆盖")
                    current.artifact_id = request.artifact_id
                    current.content_scope = request.content_scope
                    if request.content_scope == "abstract":
                        current.abstract_artifact_id = request.artifact_id
                    elif request.content_scope == "full_text":
                        current.full_text_artifact_id = request.artifact_id
                    self._conn.execute(
                        "UPDATE research_paper_versions SET artifact_id=?, data_json=? WHERE paper_version_id=?",
                        (current.artifact_id, current.model_dump_json(), current.paper_version_id),
                    )
                return current
            record = PaperVersion(
                **request.model_dump(), project_id=project_id, paper_id=paper_id,
                paper_version_id=new_id("version"), created_at=utc_now(),
                abstract_artifact_id=(request.artifact_id if request.content_scope == "abstract" else None),
                full_text_artifact_id=(request.artifact_id if request.content_scope == "full_text" else None),
            )
            self._conn.execute("INSERT INTO research_paper_versions VALUES (?, ?, ?, ?, ?, ?)", (
                record.paper_version_id, project_id, paper_id, record.version,
                record.artifact_id, record.model_dump_json(),
            ))
        return record

    def promote_full_text(self, project_id: str, paper_version_id: str,
                          artifact_id: str) -> PaperVersion:
        """Make a validated PDF active while retaining any abstract material."""
        with self._write():
            current = self.get(project_id, "papers", paper_version_id)
            self.get(project_id, "artifacts", artifact_id)
            if current.content_scope == "full_text":
                if current.artifact_id != artifact_id:
                    raise ResearchConflict("论文版本已经绑定另一份全文资料")
                return current
            if current.content_scope not in {None, "abstract"}:
                raise ResearchConflict("论文版本已绑定其他资料，不允许替换")
            if current.content_scope == "abstract":
                current.abstract_artifact_id = current.artifact_id
            current.artifact_id = artifact_id
            current.full_text_artifact_id = artifact_id
            current.content_scope = "full_text"
            current.read_pages = []
            current.read_scope = "metadata"
            self._conn.execute(
                "UPDATE research_paper_versions SET artifact_id=?, data_json=? WHERE paper_version_id=?",
                (artifact_id, current.model_dump_json(), paper_version_id),
            )
            return current

    def _insert_read(self, project_id: str, paper_version_id: str, artifact_id: str, page: int):
        self._conn.execute(
            """INSERT INTO research_paper_reads (project_id, paper_version_id, artifact_id, page)
               VALUES (?, ?, ?, ?) ON CONFLICT(project_id, paper_version_id, artifact_id, page) DO NOTHING""",
            (project_id, paper_version_id, artifact_id, page),
        )

    def record_read(self, project_id: str, paper_version_id: str, artifact_id: str, page: int):
        with self._write():
            paper = self.get(project_id, "papers", paper_version_id)
            if paper.artifact_id != artifact_id:
                raise ResearchConflict("读取期间论文资料已变化，请重新读取当前资料")
            self._insert_read(project_id, paper_version_id, artifact_id, page)

    def save_evidence(self, record: EvidenceSpan) -> EvidenceSpan:
        with self._write():
            paper = self.get(record.project_id, "papers", record.paper_version_id)
            if paper.artifact_id != record.artifact_id:
                raise ResearchConflict("证据与论文绑定的资料不一致")
            row = self._conn.execute(
                """SELECT data_json FROM research_evidence
                   WHERE project_id=? AND paper_version_id=? AND artifact_id=? AND page=? AND quote_sha256=?""",
                (record.project_id, record.paper_version_id, record.artifact_id, record.page, record.quote_sha256),
            ).fetchone()
            if row is not None:
                return self._decode("evidence", row)
            self._conn.execute("INSERT INTO research_evidence VALUES (?, ?, ?, ?, ?, ?, ?)", (
                record.evidence_id, record.project_id, record.paper_version_id, record.artifact_id,
                record.page, record.quote_sha256, record.model_dump_json(),
            ))
            self._insert_read(record.project_id, record.paper_version_id, record.artifact_id, record.page)
        return record

    def create_claim(self, project_id: str, request: ClaimCreate) -> Claim:
        record = Claim(**request.model_dump(), project_id=project_id,
                       claim_id=new_id("claim"), created_at=utc_now())
        with self._write():
            self.get_project(project_id)
            for link in record.evidence_links:
                self.get(project_id, "evidence", link.evidence_id)
            self._conn.execute("INSERT INTO research_claims VALUES (?, ?, ?)",
                               (record.claim_id, project_id, record.model_dump_json()))
            for link in record.evidence_links:
                self._conn.execute("INSERT INTO research_claim_evidence VALUES (?, ?, ?, ?)",
                                   (project_id, record.claim_id, link.evidence_id, link.relation))
        return record

    def create_method_card(self, project_id: str, draft: MethodCardDraft) -> MethodCard:
        record = MethodCard(
            **draft.model_dump(), project_id=project_id, method_card_id=new_id("method"),
            content_hash=content_hash(draft), missing_fields=method_card_gaps(draft), created_at=utc_now(),
        )
        with self._write():
            self.get_project(project_id)
            for paper_id in draft.paper_version_ids:
                self.get(project_id, "papers", paper_id)
            for claim_id in draft.claim_ids:
                self.get(project_id, "claims", claim_id)
            self._conn.execute("INSERT INTO research_method_cards VALUES (?, ?, ?)",
                               (record.method_card_id, project_id, record.model_dump_json()))
            for paper_id in sorted(set(draft.paper_version_ids)):
                self._conn.execute("INSERT INTO research_method_card_papers VALUES (?, ?, ?)",
                                   (project_id, record.method_card_id, paper_id))
            for claim_id in sorted(set(draft.claim_ids)):
                self._conn.execute("INSERT INTO research_method_card_claims VALUES (?, ?, ?)",
                                   (project_id, record.method_card_id, claim_id))
        return record

    def _prepare_protocol(self, project_id: str, draft: ExperimentDraft, artifact_store):
        self.get_project(project_id)
        if draft.method_card_id:
            self.get(project_id, "method_cards", draft.method_card_id)
        for claim_id in draft.hypothesis.rationale_claim_ids:
            self.get(project_id, "claims", claim_id)
        snapshots = []
        for binding in sorted(draft.artifact_bindings, key=lambda item: (item.role, item.artifact_id)):
            artifact = self.get(project_id, "artifacts", binding.artifact_id)
            if artifact_store is None:
                raise ResearchError("绑定协议资料必须提供 ArtifactStore 以校验文件完整性")
            artifact_store.verified_path(artifact)
            snapshots.append(ProtocolArtifactSnapshot(**binding.model_dump(), sha256=artifact.sha256,
                                                      size_bytes=artifact.size_bytes))
        return validate_protocol(draft, snapshots), snapshots

    def validate_protocol(self, project_id: str, draft: ExperimentDraft, *, artifact_store=None):
        with self._lock:
            return self._prepare_protocol(project_id, draft, artifact_store)[0]

    def _insert_spec(self, project_id: str, experiment_id: str, revision: int,
                     draft: ExperimentDraft, artifact_store=None) -> ExperimentSpec:
        # Caller owns BEGIN IMMEDIATE: references, CAS and insert are one transaction.
        validation, snapshots = self._prepare_protocol(project_id, draft, artifact_store)
        hash_version = 2 if draft.backend or draft.artifact_bindings else 1
        record = ExperimentSpec(
            project_id=project_id, experiment_id=experiment_id, revision=revision,
            spec_hash=content_hash(draft, snapshots, version=hash_version), draft=draft,
            hash_version=hash_version, artifact_snapshots=snapshots,
            validation=validation, created_at=utc_now(),
        )
        self._conn.execute("INSERT INTO research_spec_revisions VALUES (?, ?, ?, ?, ?, ?)", (
            project_id, experiment_id, revision, draft.method_card_id, record.spec_hash, record.model_dump_json(),
        ))
        for claim_id in sorted(set(draft.hypothesis.rationale_claim_ids)):
            self._conn.execute("INSERT INTO research_spec_claims VALUES (?, ?, ?, ?)",
                               (project_id, experiment_id, revision, claim_id))
        for snapshot in snapshots:
            self._conn.execute("INSERT INTO research_spec_artifacts VALUES (?, ?, ?, ?, ?)",
                               (project_id, experiment_id, revision, snapshot.role, snapshot.artifact_id))
        return record

    def create_experiment(self, project_id: str, draft: ExperimentDraft, *, artifact_store=None) -> ExperimentSpec:
        with self._write():
            self.get_project(project_id)
            experiment_id = new_id("experiment")
            self._conn.execute("INSERT INTO research_experiments VALUES (?, ?)", (experiment_id, project_id))
            return self._insert_spec(project_id, experiment_id, 1, draft, artifact_store)

    def revise_experiment(self, project_id: str, experiment_id: str,
                          request: ExperimentRevisionCreate, *, artifact_store=None) -> ExperimentSpec:
        with self._write():
            row = self._conn.execute(
                "SELECT MAX(revision) FROM research_spec_revisions WHERE project_id=? AND experiment_id=?",
                (project_id, experiment_id),
            ).fetchone()
            if row[0] is None:
                raise ResearchNotFound()
            if row[0] != request.expected_revision:
                raise ResearchConflict("协议版本已变化；请重新读取最新 revision 后提交完整草稿")
            return self._insert_spec(project_id, experiment_id, row[0] + 1, request.draft, artifact_store)

    def get_experiment(self, project_id: str, experiment_id: str, revision: int) -> ExperimentSpec:
        with self._lock:
            row = self._conn.execute(
                "SELECT data_json FROM research_spec_revisions WHERE project_id=? AND experiment_id=? AND revision=?",
                (project_id, experiment_id, revision),
            ).fetchone()
            if row is None:
                raise ResearchNotFound()
            return ExperimentSpec.model_validate_json(row["data_json"])

    def list_experiments(self, project_id: str, limit: int = 50, offset: int = 0) -> list[ExperimentSpec]:
        with self._lock:
            self.get_project(project_id)
            rows = self._conn.execute(
                """SELECT r.data_json FROM research_spec_revisions r WHERE r.project_id=?
                   AND r.revision=(SELECT MAX(s.revision) FROM research_spec_revisions s
                       WHERE s.project_id=r.project_id AND s.experiment_id=r.experiment_id)
                   ORDER BY r.rowid LIMIT ? OFFSET ?""", (project_id, limit, offset),
            ).fetchall()
            return [ExperimentSpec.model_validate_json(row["data_json"]) for row in rows]

    def list_research_steps(self, project_id: str, experiment_id: str, revision: int,
                            limit: int = 50, offset: int = 0) -> list[ResearchStepResult]:
        with self._lock:
            self.get_experiment(project_id, experiment_id, revision)
            rows = self._conn.execute(
                """SELECT data_json FROM research_step_results
                   WHERE project_id=? AND experiment_id=? AND revision=?
                   ORDER BY sequence LIMIT ? OFFSET ?""",
                (project_id, experiment_id, revision, limit, offset),
            ).fetchall()
            return [ResearchStepResult.model_validate_json(row["data_json"]) for row in rows]

    def research_step_snapshot(self, project_id: str, experiment_id: str, revision: int):
        with self._lock:
            # Immutable protocol + one SELECT for the bounded ledger give a stable
            # logical snapshot, including when another connection appends afterwards.
            spec = self.get_experiment(project_id, experiment_id, revision)
            records = self.list_research_steps(project_id, experiment_id, revision, MAX_RESULTS)
            return spec, records

    def append_research_step(self, project_id: str, experiment_id: str, revision: int,
                             expected_sequence: int, build_result) -> ResearchStepResult:
        with self._write():
            spec, records = self.research_step_snapshot(project_id, experiment_id, revision)
            if expected_sequence != len(records):
                raise ResearchConflict("交接序列已变化；请读取最新清单后重新核对并提交")
            if len(records) >= MAX_RESULTS:
                raise ResearchError("该协议版本已达到 1000 条交接记录上限")
            # Build/check source bindings and dependency snapshots under the same
            # write transaction as CAS; only caller-owned WorkflowService supplies it.
            record = build_result(spec, records)
            self._conn.execute("INSERT INTO research_step_results VALUES (?, ?, ?, ?, ?, ?)", (
                record.result_id, project_id, experiment_id, revision,
                record.sequence, record.model_dump_json(),
            ))
            for snapshot in record.artifact_snapshots:
                self._conn.execute("INSERT INTO research_step_artifacts VALUES (?, ?, ?)",
                                   (project_id, record.result_id, snapshot.artifact_id))
            for evidence_id in record.evidence_ids:
                self._conn.execute("INSERT INTO research_step_evidence VALUES (?, ?, ?)",
                                   (project_id, record.result_id, evidence_id))
            for claim_id in record.claim_ids:
                self._conn.execute("INSERT INTO research_step_claims VALUES (?, ?, ?)",
                                   (project_id, record.result_id, claim_id))
            return record

    def get_pdf_index(self, project_id: str, paper_version_id: str) -> ResearchPdfIndex | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM research_pdf_indexes WHERE project_id=? AND paper_version_id=?",
                (project_id, paper_version_id),
            ).fetchone()
            return ResearchPdfIndex(**row) if row else None

    def list_pdf_indexes(self, project_id: str, limit: int = 50, offset: int = 0):
        with self._lock:
            self.get_project(project_id)
            total = self._conn.execute(
                "SELECT count(*) FROM research_pdf_indexes WHERE project_id=?", (project_id,),
            ).fetchone()[0]
            rows = self._conn.execute(
                """SELECT * FROM research_pdf_indexes WHERE project_id=?
                   ORDER BY paper_version_id LIMIT ? OFFSET ?""", (project_id, limit, offset),
            )
            return {"items": [ResearchPdfIndex(**row) for row in rows], "total": total}

    def save_pdf_index(self, index: ResearchPdfIndex, chunks: list[ResearchChunk], *, rebuild: bool):
        """Publish all pages atomically after successful extraction outside the write lock."""
        pid, vid = index.project_id, index.paper_version_id
        with self._write():
            paper = self.get(pid, "papers", vid)
            artifact = self.get(pid, "artifacts", index.artifact_id)
            if paper.artifact_id != index.artifact_id or artifact.sha256 != index.artifact_sha256:
                raise ResearchConflict("论文资料已变更，请重新建立索引")
            existing = self.get_pdf_index(pid, vid)
            if existing:
                if not rebuild and existing.model_dump(exclude={"created_at"}) == index.model_dump(exclude={"created_at"}):
                    return existing
                self._conn.execute(
                    """DELETE FROM research_search_embeddings WHERE project_id=? AND resource='chunks'
                       AND record_id IN (SELECT chunk_id FROM research_pdf_chunks
                                         WHERE project_id=? AND paper_version_id=?)""",
                    (pid, pid, vid),
                )
                self._conn.execute(
                    "DELETE FROM research_pdf_indexes WHERE project_id=? AND paper_version_id=?", (pid, vid),
                )
            self._conn.execute(
                """INSERT INTO research_pdf_indexes VALUES
                   (:project_id, :paper_version_id, :artifact_id, :artifact_sha256, :extraction_method,
                    :index_version, :page_count, :indexed_pages, :chunk_count, :created_at)""", index.model_dump(),
            )
            self._conn.executemany(
                """INSERT INTO research_pdf_chunks VALUES
                   (:project_id, :paper_version_id, :artifact_id, :chunk_id, :page, :char_start, :char_end, :text)""",
                (chunk.model_dump() for chunk in chunks),
            )
        return index

    @staticmethod
    def _decode_chunk(row: sqlite3.Row) -> ResearchChunk:
        fields = dict(row)
        stored = fields.pop("chunk_id")
        try:
            chunk = ResearchChunk.from_locator(**fields)
        except ValueError as exc:
            raise ResearchConflict("页段索引内容无效，请重建索引") from exc
        if stored != chunk.chunk_id:
            raise ResearchConflict("页段内容或定位已变化，请重建索引")
        return chunk

    def get_chunk(self, project_id: str, chunk_id: str) -> ResearchChunk:
        with self._lock:
            row = self._conn.execute(
                """SELECT c.*, i.artifact_sha256, i.extraction_method, i.index_version FROM research_pdf_chunks c
                   JOIN research_pdf_indexes i USING(project_id, paper_version_id, artifact_id)
                   WHERE c.project_id=? AND c.chunk_id=?""", (project_id, chunk_id),
            ).fetchone()
            if row is None:
                raise ResearchNotFound()
            return self._decode_chunk(row)

    def iter_pdf_chunks(self, index: ResearchPdfIndex):
        page, start, count = 0, 0, 0
        while True:
            with self._lock:
                rows = self._conn.execute(
                    """SELECT c.*, i.artifact_sha256, i.extraction_method, i.index_version FROM research_pdf_chunks c
                       JOIN research_pdf_indexes i USING(project_id, paper_version_id, artifact_id)
                       WHERE c.project_id=? AND c.paper_version_id=? AND c.artifact_id=?
                         AND i.created_at=? AND (c.page, c.char_start) > (?, ?)
                       ORDER BY c.page, c.char_start LIMIT 128""",
                    (index.project_id, index.paper_version_id, index.artifact_id, index.created_at, page, start),
                ).fetchall()
            if not rows:
                if count != index.chunk_count:
                    raise ResearchConflict("页段索引不完整或已更新，请重新检索或重建索引")
                return
            for row in rows:
                yield self._decode_chunk(row)
                count += 1
            page, start = rows[-1]["page"], rows[-1]["char_start"]

    def save_query(self, record: ResearchQueryRecord) -> ResearchQueryRecord:
        with self._write():
            self.get_project(record.project_id)
            self._conn.execute(
                "INSERT INTO research_queries VALUES (?, ?, ?, ?)",
                (record.query_id, record.project_id, record.created_at, record.model_dump_json()),
            )
        return record

    def list_queries(self, project_id: str, limit: int = 50, offset: int = 0) -> list[ResearchQueryRecord]:
        with self._lock:
            self.get_project(project_id)
            rows = self._conn.execute(
                """SELECT data_json FROM research_queries WHERE project_id=?
                   ORDER BY created_at DESC, query_id DESC LIMIT ? OFFSET ?""",
                (project_id, limit, offset),
            ).fetchall()
            return [ResearchQueryRecord.model_validate_json(row["data_json"]) for row in rows]

    def get_search_embedding(self, project_id: str, resource: str, record_id: str,
                             model: str, text_sha256: str) -> list[float] | None:
        with self._lock:
            row = self._conn.execute(
                """SELECT vector_json, text_sha256 FROM research_search_embeddings
                   WHERE project_id=? AND resource=? AND record_id=? AND model=?""",
                (project_id, resource, record_id, model),
            ).fetchone()
            if row is None or row["text_sha256"] != text_sha256:
                return None
            value = json.loads(row["vector_json"])
            return [float(item) for item in value]

    def save_search_embeddings(self, entries: list[dict]) -> None:
        if not entries:
            return
        with self._write():
            for entry in entries:
                self.get_project(entry["project_id"])
                self._conn.execute(
                    """INSERT INTO research_search_embeddings
                       (project_id, resource, record_id, model, text_sha256, vector_json, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(project_id, resource, record_id, model) DO UPDATE SET
                         text_sha256=excluded.text_sha256,
                         vector_json=excluded.vector_json,
                         updated_at=excluded.updated_at""",
                    (
                        entry["project_id"], entry["resource"], entry["record_id"],
                        entry["model"], entry["text_sha256"],
                        json.dumps(entry["vector"], separators=(",", ":")), entry["updated_at"],
                    ),
                )
