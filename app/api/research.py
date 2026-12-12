"""Local-user research foundation API. Project scoping is not authentication."""
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response

from app.research.errors import ResearchError
from app.research.indexing import index_pdf
from app.research.models import (
    ArxivImport, ArtifactImport, ClaimCreate, EvidenceCreate, PaperImport, ProjectCreate,
    ResearchSearchRequest,
)
from app.research.service import ResearchService
from app.research.protocols.models import ExperimentDraft, ExperimentRevisionCreate, MethodCardDraft
from app.research.workflows.models import ResearchStepCreate

router = APIRouter(prefix="/api/research", tags=["research"])
Limit = Annotated[int, Query(ge=1, le=200)]
Offset = Annotated[int, Query(ge=0, le=2**63 - 1)]
Resource = Literal["artifacts", "papers", "evidence", "claims", "method_cards"]
Revision = Annotated[int, Query(ge=1, le=2**53 - 1)]
RevisionPath = Annotated[int, Path(ge=1, le=2**53 - 1)]


def get_service(request: Request) -> ResearchService:
    service = getattr(request.app.state, "research_service", None)
    if service is None:
        raise HTTPException(503, detail={
            "code": "research_disabled", "message": "请配置 RESEARCH_ENABLED=true 并重启服务",
        })
    return service


Service = Annotated[ResearchService, Depends(get_service)]


async def research_error_handler(request: Request, error: ResearchError):
    return JSONResponse(status_code=error.status, content={
        "detail": {"code": error.code, "message": str(error)},
    })


@router.post("/projects", status_code=201)
def create_project(body: ProjectCreate, service: Service):
    return service.repository.create_project(body)


@router.get("/projects")
def list_projects(service: Service, limit: Limit = 50, offset: Offset = 0):
    return {"items": service.repository.list_projects(limit, offset)}


@router.get("/projects/{project_id}")
def get_project(project_id: str, service: Service):
    return service.repository.get_project(project_id)


@router.post("/projects/{project_id}/artifacts/import")
def import_artifact(project_id: str, body: ArtifactImport, service: Service):
    return service.import_artifact(project_id, body.path)


@router.get("/projects/{project_id}/artifacts/{artifact_id}/content")
def artifact_content(project_id: str, artifact_id: str, service: Service):
    artifact = service.repository.get(project_id, "artifacts", artifact_id)
    path = service.artifacts.verified_path(artifact)
    return FileResponse(path, media_type=artifact.media_type, filename=artifact.name,
                        headers={"X-Content-Type-Options": "nosniff"})


@router.post("/projects/{project_id}/papers/import")
def import_paper(project_id: str, body: PaperImport, service: Service):
    return service.repository.import_paper(project_id, body)


@router.get("/literature/arxiv/search")
def search_arxiv(service: Service, query: Annotated[str, Query(min_length=1, max_length=500)],
                 max_results: Annotated[int, Query(ge=1, le=10)] = 5,
                 sort_by: Literal["relevance", "submittedDate"] = "relevance"):
    return service.search_arxiv(query, max_results, sort_by)


@router.post("/projects/{project_id}/papers/import/arxiv")
def import_arxiv(project_id: str, body: ArxivImport, service: Service):
    return service.import_arxiv(project_id, body.arxiv_id)


@router.post("/projects/{project_id}/papers/import/arxiv/full-text")
def import_arxiv_full_text(project_id: str, body: ArxivImport, service: Service):
    return service.import_arxiv_full_text(project_id, body.arxiv_id)


@router.get("/projects/{project_id}/papers/{paper_version_id}/text")
def read_page(project_id: str, paper_version_id: str, service: Service,
              page: Annotated[int, Query(ge=1)] = 1,
              offset: Offset = 0, limit: Annotated[int, Query(ge=1, le=20000)] = 20000):
    return service.read_page(project_id, paper_version_id, page, offset, limit)


@router.get("/projects/{project_id}/sources/{kind}/{record_id}")
def read_source(project_id: str, kind: Literal["evidence", "chunks"], record_id: str, service: Service):
    return service.source(project_id, kind, record_id)


@router.get("/projects/{project_id}/sources/{kind}/{record_id}/preview.png")
def source_preview(project_id: str, kind: Literal["evidence", "chunks"], record_id: str, service: Service):
    return Response(service.source(project_id, kind, record_id, preview=True),
                    media_type="image/png", headers={"Cache-Control": "no-store"})


@router.post("/projects/{project_id}/papers/{paper_version_id}/index")
def index_paper(project_id: str, paper_version_id: str, service: Service, rebuild: bool = False):
    return index_pdf(service.repository, service.artifacts, project_id, paper_version_id, rebuild=rebuild)


@router.get("/projects/{project_id}/indexes")
def list_indexes(project_id: str, service: Service, limit: Limit = 50, offset: Offset = 0):
    return service.repository.list_pdf_indexes(project_id, limit, offset)


@router.post("/projects/{project_id}/evidence", status_code=201)
def create_evidence(project_id: str, body: EvidenceCreate, service: Service,
                    expected_artifact_id: Annotated[str | None, Query(max_length=100)] = None,
                    require_unique: bool = False):
    return service.create_evidence(project_id, body, expected_artifact_id=expected_artifact_id,
                                   require_unique=require_unique)


@router.post("/projects/{project_id}/claims", status_code=201)
def create_claim(project_id: str, body: ClaimCreate, service: Service):
    return service.repository.create_claim(project_id, body)


@router.get("/projects/{project_id}/report")
def export_report(project_id: str, service: Service):
    return Response(service.export_report(project_id), media_type="text/markdown",
                    headers={"Content-Disposition": 'attachment; filename="research-report.md"'})


@router.get("/projects/{project_id}/exports/comparison.csv")
def export_comparison(project_id: str, service: Service):
    return Response(service.export_comparison(project_id), media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="comparison.csv"'})


@router.get("/projects/{project_id}/exports/references.bib")
def export_bibtex(project_id: str, service: Service):
    return Response(service.export_bibtex(project_id), media_type="application/x-bibtex",
                    headers={"Content-Disposition": 'attachment; filename="references.bib"'})


@router.post("/projects/{project_id}/search")
async def search_project(project_id: str, body: ResearchSearchRequest, service: Service):
    return await service.search_project(project_id, body)


@router.get("/projects/{project_id}/queries")
def list_queries(project_id: str, service: Service, limit: Limit = 50, offset: Offset = 0):
    return {"items": service.repository.list_queries(project_id, limit, offset)}


@router.post("/projects/{project_id}/method-cards", status_code=201)
def create_method_card(project_id: str, body: MethodCardDraft, service: Service):
    return service.repository.create_method_card(project_id, body)


@router.post("/projects/{project_id}/protocols/validate")
def validate_protocol(project_id: str, body: ExperimentDraft, service: Service):
    return service.validate_protocol(project_id, body)


@router.post("/projects/{project_id}/experiments", status_code=201)
def create_experiment(project_id: str, body: ExperimentDraft, service: Service):
    return service.create_experiment(project_id, body)


@router.get("/projects/{project_id}/experiments")
def list_experiments(project_id: str, service: Service, limit: Limit = 50, offset: Offset = 0):
    return {"items": service.repository.list_experiments(project_id, limit, offset)}


@router.post("/projects/{project_id}/experiments/{experiment_id}/revisions", status_code=201)
def revise_experiment(project_id: str, experiment_id: str, body: ExperimentRevisionCreate, service: Service):
    return service.revise_experiment(project_id, experiment_id, body)


@router.get("/projects/{project_id}/experiments/{experiment_id}/revisions/{revision}")
def get_experiment(project_id: str, experiment_id: str, revision: RevisionPath, service: Service):
    return service.repository.get_experiment(project_id, experiment_id, revision)


@router.get("/projects/{project_id}/experiments/{experiment_id}/diff")
def diff_experiment(project_id: str, experiment_id: str, from_revision: Revision, to_revision: Revision, service: Service):
    return service.diff_experiment(project_id, experiment_id, from_revision, to_revision)


@router.get("/projects/{project_id}/experiments/{experiment_id}/revisions/{revision}/export")
def export_protocol(project_id: str, experiment_id: str, revision: RevisionPath, service: Service):
    return Response(service.export_protocol(project_id, experiment_id, revision), media_type="text/markdown",
                    headers={"Content-Disposition": 'attachment; filename="experiment-protocol.md"'})


@router.post("/projects/{project_id}/experiments/{experiment_id}/revisions/{revision}/steps", status_code=201)
def record_research_step(project_id: str, experiment_id: str, revision: RevisionPath,
                         body: ResearchStepCreate, service: Service):
    return service.workflows.record_step(project_id, experiment_id, revision, body)


@router.get("/projects/{project_id}/experiments/{experiment_id}/revisions/{revision}/steps")
def list_research_steps(project_id: str, experiment_id: str, revision: RevisionPath,
                        service: Service, limit: Limit = 50, offset: Offset = 0):
    return {"items": service.repository.list_research_steps(project_id, experiment_id, revision, limit, offset)}


@router.get("/projects/{project_id}/experiments/{experiment_id}/revisions/{revision}/checklist")
def get_research_checklist(project_id: str, experiment_id: str, revision: RevisionPath, service: Service):
    return service.workflows.get_checklist(project_id, experiment_id, revision)


@router.get("/projects/{project_id}/experiments/{experiment_id}/revisions/{revision}/checklist/export")
def export_research_checklist(project_id: str, experiment_id: str, revision: RevisionPath, service: Service):
    return Response(service.workflows.export_checklist(project_id, experiment_id, revision), media_type="text/markdown",
                    headers={"Content-Disposition": 'attachment; filename="reproduction-checklist.md"'})


@router.get("/projects/{project_id}/{resource}")
def list_records(project_id: str, resource: Resource, service: Service,
                 limit: Limit = 50, offset: Offset = 0):
    return {"items": service.repository.list_records(project_id, resource, limit, offset)}


@router.get("/projects/{project_id}/{resource}/{record_id}")
def get_record(project_id: str, resource: Resource, record_id: str, service: Service):
    return service.repository.get(project_id, resource, record_id)
