"""Versioned material reads, v5 upgrade and static condition equivalence."""
from contextlib import closing
import hashlib
import sqlite3

import pytest

from app.research import migrations
from app.research.artifacts import ArtifactStore
from app.research.errors import ResearchConflict
from app.research.models import ClaimCreate, EvidenceCreate, EvidenceSpan, PaperImport, ProjectCreate
from app.research.protocols.checker import validate_protocol
from app.research.protocols.models import ExperimentDraft
from app.research.repository import SQLiteResearchRepository
from app.research.service import ResearchService
from app.research.workflows.models import ResearchStepCreate
from tests.test_research_backend_fingerprints import backend_draft
from tests.test_research_full_text import pdf_bytes


def _paper(repo, store):
    pid = repo.create_project(ProjectCreate(title="Test", question="Where?")).project_id
    abstract = repo.save_artifact(store.import_bytes(pid, "abstract.txt", b"Excerpt.", "text/plain"))
    pdf = repo.save_artifact(store.import_bytes(pid, "full.pdf", pdf_bytes("Excerpt."), "application/pdf"))
    paper = repo.import_paper(pid, PaperImport(source="arxiv", source_id="2401.00001", version="v1",
                                             title="Test", artifact_id=abstract.artifact_id, content_scope="abstract"))
    return paper, abstract, pdf


@pytest.fixture
def legacy(tmp_path, monkeypatch):
    """Populate the v5 layout directly, independently of the current read/write API."""
    url = f"sqlite:///{tmp_path.as_posix()}/old.db"
    store = ArtifactStore(str(tmp_path / "files"), str(tmp_path), 1024 * 1024)
    with monkeypatch.context() as patch:
        patch.setattr(migrations, "MIGRATIONS", migrations.MIGRATIONS[:5])
        with closing(SQLiteResearchRepository(url)) as repo:
            paper, abstract, pdf = _paper(repo, store)
            pid, vid = paper.project_id, paper.paper_version_id
            span = EvidenceSpan(
                project_id=pid, paper_version_id=vid, evidence_id="ev", page=1, page_kind="text_document",
                artifact_id=abstract.artifact_id, artifact_sha256=abstract.sha256,
                quote="Excerpt.", quote_sha256=hashlib.sha256(b"Excerpt.").hexdigest(),
                char_start=0, char_end=8, extraction_method="utf8/whitespace-v1", created_at="legacy",
            )
            with repo._write():
                repo._conn.execute("INSERT INTO research_evidence VALUES (?, ?, ?, ?, ?, ?)",
                                   (span.evidence_id, pid, vid, 1, span.quote_sha256, span.model_dump_json()))
                repo._conn.execute("INSERT INTO research_paper_reads VALUES (?, ?, 1)", (pid, vid))
                paper.artifact_id = paper.full_text_artifact_id = pdf.artifact_id
                paper.content_scope = "full_text"
                repo._conn.execute("UPDATE research_paper_versions SET artifact_id=?, data_json=? WHERE paper_version_id=?",
                                   (pdf.artifact_id, paper.model_dump_json(), vid))
            claim = repo.create_claim(pid, ClaimCreate(text="Test", evidence_links=[{"evidence_id": "ev"}]))
            spec = repo.create_experiment(pid, ExperimentDraft(**backend_draft()))
            step = ResearchService(repo, store).workflows.record_step(pid, spec.experiment_id, 1, ResearchStepCreate(
                step_id="protocol", summary="Test", evidence_ids=["ev"], claim_ids=[claim.claim_id], expected_sequence=0,
            ))
    return url, store, paper, span, claim, spec, step


def test_v5_migration_preserves_evidence_claim_and_workflow_references(legacy):
    url, store, paper, span, claim, spec, step = legacy
    pid, vid = paper.project_id, paper.paper_version_id
    with closing(SQLiteResearchRepository(url)) as repo:
        assert repo.get(pid, "papers", vid).read_pages == []
        assert repo.get(pid, "evidence", "ev") == span
        assert repo.get(pid, "claims", claim.claim_id) == claim
        assert repo.get_experiment(pid, spec.experiment_id, 1) == spec
        assert repo.list_research_steps(pid, spec.experiment_id, 1) == [step]
        for table in ("research_claim_evidence", "research_step_evidence"):
            assert repo._conn.execute(f"SELECT evidence_id FROM {table}").fetchone()[0] == "ev"
        second = ResearchService(repo, store).create_evidence(pid, EvidenceCreate(paper_version_id=vid, quote=span.quote))
        assert second.evidence_id != span.evidence_id
    with closing(SQLiteResearchRepository(url)) as repo:
        assert repo.get(pid, "papers", vid).read_pages == [1]
        assert repo.list_records(pid, "evidence") == [span, second]
        assert repo._conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert {r[0] for r in repo._conn.execute("SELECT artifact_id FROM research_paper_reads")} == {
            span.artifact_id, paper.artifact_id,
        }


def test_v5_unattributed_reads_remain_separate_from_current_pdf(legacy):
    url, _, paper, *_ = legacy
    pid, vid = paper.project_id, paper.paper_version_id
    with closing(sqlite3.connect(url.removeprefix("sqlite:///"))) as db:
        # Two prior read-only versions, one promoted and one with only a PDF.
        for version in ("promoted", "pdf_only"):
            paper.version = "v2" if version == "promoted" else "v3"
            paper.paper_version_id = version
            paper.source_url = None
            if version == "pdf_only":
                paper.abstract_artifact_id = None
            db.execute("INSERT INTO research_paper_versions VALUES (?, ?, ?, ?, ?, ?)",
                       (version, pid, paper.paper_id, paper.version, paper.artifact_id, paper.model_dump_json()))
            db.execute("INSERT INTO research_paper_reads VALUES (?, ?, 1)", (pid, version))
        db.commit()
    with closing(SQLiteResearchRepository(url)) as repo:
        ambiguous = repo.get(pid, "papers", "promoted")
        assert ambiguous.read_pages == []
        assert ambiguous.unattributed_read_pages == [1]
        assert repo.get(pid, "papers", "pdf_only").read_pages == [1]
        assert repo.get(pid, "papers", vid).unattributed_read_pages == []


@pytest.mark.parametrize("source", ["missing", "wrong_snapshot"])
def test_v5_invalid_evidence_fails_transaction_without_losing_links(legacy, source):
    url, _, paper, *_ = legacy
    path = url.removeprefix("sqlite:///")
    with closing(sqlite3.connect(path)) as db:
        db.execute("UPDATE research_evidence SET data_json=json_set(data_json, '$.artifact_id', ?)",
                   ("missing" if source == "missing" else paper.artifact_id,))
        db.commit()
    with pytest.raises(sqlite3.IntegrityError):
        with closing(SQLiteResearchRepository(url)):
            pass
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT MAX(version) FROM research_schema_migrations").fetchone()[0] == 5
        assert db.execute("SELECT evidence_id FROM research_claim_evidence").fetchall() == [("ev",)]
        assert db.execute("SELECT evidence_id FROM research_step_evidence").fetchall() == [("ev",)]
        assert db.execute("SELECT page FROM research_paper_reads").fetchall() == [(1,)]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


@pytest.mark.parametrize("operation", ["read_page", "create_evidence"])
def test_promotion_during_extraction_cannot_record_old_read_against_pdf(tmp_path, monkeypatch, operation):
    url = f"sqlite:///{tmp_path.as_posix()}/race.db"
    store = ArtifactStore(str(tmp_path / "files"), str(tmp_path), 1024 * 1024)
    with closing(SQLiteResearchRepository(url)) as reader, closing(SQLiteResearchRepository(url)) as writer:
        paper, _, pdf = _paper(reader, store)
        pid, vid = paper.project_id, paper.paper_version_id
        service = ResearchService(reader, store)
        extract = service._page

        def extract_then_promote(*args):
            result = extract(*args)
            active = writer.promote_full_text(pid, vid, pdf.artifact_id)
            assert active.read_pages == [] and active.read_scope == "metadata"
            return result

        service.read_page(pid, vid, 1)
        monkeypatch.setattr(service, "_page", extract_then_promote)
        with pytest.raises(ResearchConflict):
            if operation == "read_page":
                service.read_page(pid, vid, 1)
            else:
                service.create_evidence(pid, EvidenceCreate(paper_version_id=vid, quote="Excerpt."))
        assert reader.get(pid, "papers", vid).read_pages == []
        assert reader.list_records(pid, "evidence") == []


@pytest.mark.parametrize("name,value", [("n_steps", 2048), ("normalize_advantage", True)])
def test_pinned_ppo_defaults_only_apply_to_known_backend_and_preserve_draft(name, value):
    fields = backend_draft()
    fields["conditions"][0]["parameters"] = {name: value}
    fields["conditions"][1]["parameters"] = {}
    draft = ExperimentDraft(**fields)
    result = validate_protocol(draft)
    assert not any(i.code == "undeclared_factor" for i in result.issues)
    assert any(i.code == "identical_parameters" and i.severity == "warning" for i in result.issues)
    assert draft.conditions[1].parameters == {}
    draft.backend.version = "unknown"
    assert any(i.code == "undeclared_factor" for i in validate_protocol(draft).issues)


def test_prior_checker_version_can_still_be_loaded_after_default_resolution_change():
    from app.research.protocols.models import ProtocolValidation

    current = validate_protocol(ExperimentDraft(**backend_draft()))
    assert current.checker_version == "m2-v3"
    older = current.model_dump(mode="json") | {"checker_version": "m2-v2"}
    assert ProtocolValidation.model_validate(older).model_dump(mode="json") == older
