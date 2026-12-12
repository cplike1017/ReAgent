"""Build a source-bound local PDF index without marking any page as read."""
import hashlib
import threading

import pymupdf

from app.research.artifacts import ArtifactStore
from app.research.errors import ResearchError
from app.research.models import Artifact, ResearchChunk, ResearchPdfIndex
from app.research.repository import SQLiteResearchRepository
from app.research.service import normalized_text
from app.session.repository import utc_now

INDEX_VERSION = "page-window-v1"
EXTRACTION_METHOD = f"pymupdf-{pymupdf.VersionBind}/whitespace-v1"
_WINDOW = 900
_OVERLAP = 120
_MAX_PAGES = 2000
_MAX_CHARS = 4_000_000
_EXTRACT_LOCK = threading.Lock()


def _page_chunks(artifact: Artifact, paper_version_id: str, page: int, text: str):
    """Use Python character offsets into exactly the same page text as read_page."""
    for offset in range(0, len(text), _WINDOW - _OVERLAP):
        start = offset + (text[offset] == " ")
        end = min(len(text), offset + _WINDOW)
        stop = end - (text[end - 1] == " ")
        excerpt = text[start:stop]
        identity = "|".join((
            INDEX_VERSION, EXTRACTION_METHOD, artifact.project_id, paper_version_id,
            artifact.artifact_id, artifact.sha256, str(page), str(start), str(stop), excerpt,
        ))
        yield ResearchChunk(
            chunk_id="chunk_" + hashlib.sha256(identity.encode()).hexdigest(),
            project_id=artifact.project_id, paper_version_id=paper_version_id, artifact_id=artifact.artifact_id,
            artifact_sha256=artifact.sha256, extraction_method=EXTRACTION_METHOD,
            page=page, char_start=start, char_end=stop, text=excerpt,
        )
        if end == len(text):
            break


def _extract(content: bytes, artifact: Artifact, paper_version_id: str):
    chunks = []
    indexed_pages = characters = 0
    try:
        with _EXTRACT_LOCK, pymupdf.open(stream=content, filetype="pdf") as document:
            if document.needs_pass or not document.is_pdf or not document.page_count:
                raise ResearchError("PDF 加密或没有可用页面", code="index_invalid_pdf")
            page_count = document.page_count
            if page_count > _MAX_PAGES:
                raise ResearchError("PDF 超出索引页数限制", code="index_too_large", status=413)
            for page, item in enumerate(document, 1):
                text = normalized_text(item.get_text())
                if not text:
                    continue
                characters += len(text)
                if characters > _MAX_CHARS:
                    raise ResearchError("PDF 超出索引字符数限制", code="index_too_large", status=413)
                indexed_pages += 1
                chunks.extend(_page_chunks(artifact, paper_version_id, page, text))
    except (RuntimeError, ValueError) as exc:
        raise ResearchError("PDF 无法解析", code="index_invalid_pdf") from exc
    if not chunks:
        raise ResearchError("未提取到文本，请检查扫描件或文字层", code="index_no_text")
    summary = ResearchPdfIndex(
        project_id=artifact.project_id, paper_version_id=paper_version_id, artifact_id=artifact.artifact_id,
        artifact_sha256=artifact.sha256, extraction_method=EXTRACTION_METHOD, index_version=INDEX_VERSION,
        page_count=page_count, indexed_pages=indexed_pages, chunk_count=len(chunks), created_at=utc_now(),
    )
    return summary, chunks


def index_pdf(repo: SQLiteResearchRepository, store: ArtifactStore, project_id: str, paper_version_id: str,
              *, rebuild: bool = False) -> ResearchPdfIndex:
    paper = repo.get(project_id, "papers", paper_version_id)
    if not paper.artifact_id or paper.content_scope != "full_text":
        raise ResearchError("请先绑定完整 PDF 资料", code="index_requires_pdf")
    artifact = repo.get(project_id, "artifacts", paper.artifact_id)
    if artifact.media_type != "application/pdf":
        raise ResearchError("仅支持有文字层的 PDF", code="index_requires_pdf")
    path = store.verified_path(artifact)
    previous = repo.get_pdf_index(project_id, paper_version_id)
    if (previous and not rebuild and previous.artifact_id == artifact.artifact_id
            and previous.artifact_sha256 == artifact.sha256 and previous.index_version == INDEX_VERSION
            and previous.extraction_method == EXTRACTION_METHOD):
        return previous
    if artifact.size_bytes > store.max_bytes:
        raise ResearchError("PDF 超出资料大小限制", code="index_too_large", status=413)
    # Hash the exact bytes handed to the parser, including when a file is
    # changed after the initial integrity check but before extraction.
    try:
        with path.open("rb") as source:
            content = source.read(artifact.size_bytes + 1)
    except OSError as exc:
        raise ResearchError("无法读取 PDF 资料", code="artifact_integrity", status=409) from exc
    if hashlib.sha256(content).hexdigest() != artifact.sha256:
        raise ResearchError("PDF 资料校验失败", code="artifact_integrity", status=409)
    index, chunks = _extract(content, artifact, paper_version_id)
    return repo.save_pdf_index(index, chunks, rebuild=rebuild)
