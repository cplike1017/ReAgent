"""Bounded project retrieval with lexical fallback and cached candidate embeddings."""
from __future__ import annotations

import asyncio
import hashlib
import heapq
import math
import re
from dataclasses import dataclass

from app.research.artifacts import ArtifactStore
from app.research.errors import ResearchConflict, ResearchError
from app.research.models import (
    EvidenceSpan, ResearchChunk, ResearchQueryRecord, ResearchSearchHit, ResearchSearchRequest,
    ResearchSearchResult, SearchCoverage,
)
from app.research.repository import SQLiteResearchRepository, new_id
from app.session.repository import utc_now

_PAGE_SIZE = 128
_EMBEDDING_BATCH = 16
_EMBEDDING_CHARS = 2000
_MAX_SEARCH_TEXT = 50_000


@dataclass
class _Candidate:
    resource: str
    record_id: str
    paper_version_id: str | None
    title: str
    text: str
    source: EvidenceSpan | ResearchChunk | None = None

    @property
    def text_sha256(self):
        return hashlib.sha256(self.text[:_EMBEDDING_CHARS].encode("utf-8")).hexdigest()


def _tokens(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]", text.lower()))


def _lexical_score(query: str, text: str) -> float:
    query_tokens = _tokens(query)
    if not query_tokens:
        return 0.0
    overlap = len(query_tokens & _tokens(text)) / len(query_tokens)
    phrase = 1.0 if " ".join(query.lower().split()) in " ".join(text.lower().split()) else 0.0
    return min(1.0, 0.75 * overlap + 0.25 * phrase)


def _cosine(left: list[float], right: list[float]) -> float:
    if not left or len(left) != len(right):
        raise ValueError("embedding dimension mismatch")
    denominator = math.sqrt(sum(x * x for x in left)) * math.sqrt(sum(x * x for x in right))
    if denominator == 0:
        return 0.0
    return max(-1.0, min(1.0, sum(x * y for x, y in zip(left, right)) / denominator))


class ResearchRetriever:
    def __init__(self, repository: SQLiteResearchRepository, artifacts: ArtifactStore,
                 embedding=None) -> None:
        self.repository = repository
        self.artifacts = artifacts
        self.embedding = embedding

    def _paper_text(self, project_id, paper) -> str:
        parts = [paper.title, " ".join(paper.authors), " ".join(paper.categories),
                 paper.source_id, paper.version]
        artifact_id = paper.abstract_artifact_id
        if artifact_id is None and paper.content_scope in {"abstract", "notes"}:
            artifact_id = paper.artifact_id
        if artifact_id is not None:
            artifact = self.repository.get(project_id, "artifacts", artifact_id)
            if artifact.media_type.startswith("text/"):
                with self.artifacts.verified_path(artifact).open("rb") as source:
                    content = source.read(_MAX_SEARCH_TEXT)
                parts.append(content.decode("utf-8-sig", errors="replace"))
        return " ".join(part for part in parts if part).strip()[:_MAX_SEARCH_TEXT]

    def _records(self, project_id: str, resource: str):
        offset = 0
        while True:
            batch = self.repository.list_records(project_id, resource, limit=_PAGE_SIZE, offset=offset)
            yield from batch
            if len(batch) < _PAGE_SIZE:
                break
            offset += len(batch)

    def _indexed_chunks(self, project_id: str, coverage: SearchCoverage):
        offset = 0
        while True:
            batch = self.repository.list_pdf_indexes(project_id, limit=_PAGE_SIZE, offset=offset)
            for index in batch["items"]:
                paper = self.repository.get(project_id, "papers", index.paper_version_id)
                artifact = self.repository.get(project_id, "artifacts", index.artifact_id)
                if paper.artifact_id != index.artifact_id or artifact.sha256 != index.artifact_sha256:
                    coverage.skipped_papers += 1
                    continue
                try:
                    self.artifacts.verified_path(artifact)
                except (ResearchError, OSError):
                    coverage.skipped_papers += 1
                    continue
                try:
                    for chunk in self.repository.iter_pdf_chunks(index):
                        yield _Candidate("chunks", chunk.chunk_id, chunk.paper_version_id, paper.title, chunk.text, chunk)
                    coverage.indexed_papers += 1
                except ResearchConflict:
                    coverage.incomplete_indexes += 1
            offset += len(batch["items"])
            if not batch["items"] or offset >= batch["total"]:
                break

    def _candidates(self, project_id: str, resources: list[str], coverage: SearchCoverage):
        if "papers" in resources:
            for paper in self._records(project_id, "papers"):
                yield _Candidate("papers", paper.paper_version_id, paper.paper_version_id,
                                 paper.title, self._paper_text(project_id, paper))
        if "evidence" in resources:
            for evidence in self._records(project_id, "evidence"):
                yield _Candidate("evidence", evidence.evidence_id, evidence.paper_version_id,
                                 "Evidence", evidence.quote, evidence)
        if "claims" in resources:
            for claim in self._records(project_id, "claims"):
                yield _Candidate("claims", claim.claim_id, None, "Claim", claim.text)
        if "chunks" in resources:
            yield from self._indexed_chunks(project_id, coverage)

    def _shortlist(self, project_id: str, request: ResearchSearchRequest, coverage: SearchCoverage):
        # Score every page of the local collection. Only the top candidates
        # survive in memory, and only this bounded set can reach the provider.
        def scored():
            for item in self._candidates(project_id, request.resources, coverage):
                coverage.scanned += 1
                yield item, _lexical_score(request.query, item.text)

        return heapq.nsmallest(
            coverage.semantic_limit if request.semantic else request.limit, scored(),
            key=lambda pair: (-pair[1], pair[0].resource, pair[0].record_id),
        )

    def _embedding_model(self) -> str:
        explicit = getattr(self.embedding, "model", None)
        if explicit:
            return str(explicit)
        return f"{type(self.embedding).__name__}:{getattr(self.embedding, 'dim', 'unknown')}"

    async def _semantic_scores(self, project_id: str, query: str,
                               candidates: list[_Candidate]) -> list[float]:
        if self.embedding is None:
            raise RuntimeError("embedding is not configured")
        model = self._embedding_model()
        vectors: list[list[float] | None] = []
        missing: list[tuple[int, _Candidate]] = []
        for index, candidate in enumerate(candidates):
            vector = self.repository.get_search_embedding(
                project_id, candidate.resource, candidate.record_id, model, candidate.text_sha256,
            )
            vectors.append(vector)
            if vector is None:
                missing.append((index, candidate))
        entries = []
        for offset in range(0, len(missing), _EMBEDDING_BATCH):
            batch = missing[offset:offset + _EMBEDDING_BATCH]
            generated = await self.embedding.embed([candidate.text[:_EMBEDDING_CHARS] for _, candidate in batch])
            if len(generated) != len(batch):
                raise ValueError("embedding response count mismatch")
            now = utc_now()
            for (index, candidate), vector in zip(batch, generated):
                normalized = [float(item) for item in vector]
                if not normalized or not all(math.isfinite(item) for item in normalized):
                    raise ValueError("invalid embedding")
                vectors[index] = normalized
                entries.append({
                    "project_id": project_id, "resource": candidate.resource,
                    "record_id": candidate.record_id, "model": model,
                    "text_sha256": candidate.text_sha256, "vector": normalized,
                    "updated_at": now,
                })
        query_vectors = await self.embedding.embed([query])
        if len(query_vectors) != 1:
            raise ValueError("embedding query response mismatch")
        query_vector = [float(item) for item in query_vectors[0]]
        if not all(math.isfinite(item) for item in query_vector):
            raise ValueError("invalid query embedding")
        scores = [(_cosine(query_vector, vector or []) + 1.0) / 2.0 for vector in vectors]
        # Only publish complete batches after validating their dimensions
        # against the query, so a faulty response cannot poison future runs.
        self.repository.save_search_embeddings(entries)
        return scores

    async def search(self, project_id: str, request: ResearchSearchRequest) -> ResearchSearchResult:
        self.repository.get_project(project_id)
        coverage = SearchCoverage()
        warnings = []
        selected = await asyncio.to_thread(self._shortlist, project_id, request, coverage)
        candidates = [item for item, _ in selected]
        if coverage.skipped_papers:
            warnings.append(f"已跳过 {coverage.skipped_papers} 份缺失、损坏或绑定不一致的 PDF 资料。")
        if coverage.incomplete_indexes:
            warnings.append(f"{coverage.incomplete_indexes} 份索引不完整或已变更，仅显示已校验的页段，请重试或重建索引。")
        elif "chunks" in request.resources and not coverage.indexed_papers:
            warnings.append("本次检索没有可用的 PDF 页段，请先为全文建立索引。")
        semantic_scores: list[float | None] = [None] * len(candidates)
        mode = "lexical"
        semantic_available = False
        if request.semantic and candidates:
            coverage.semantic_candidates = len(candidates)
            coverage.semantic_truncated = coverage.scanned > len(candidates)
            if coverage.semantic_truncated:
                warnings.append(f"词法检索覆盖 {coverage.scanned} 条记录，仅取前 {len(candidates)} 条进行语义排序。")
            try:
                semantic_scores = await self._semantic_scores(project_id, request.query, candidates)
                mode = "hybrid"
                semantic_available = True
            except Exception:
                mode = "lexical_fallback"
                warnings.append("语义服务不可用，已按词法相关度返回结果。")

        hits: list[ResearchSearchHit] = []
        for (candidate, lexical_score), semantic_score in zip(selected, semantic_scores):
            if semantic_score is None:
                score = lexical_score
                include = lexical_score > 0
            else:
                score = 0.55 * lexical_score + 0.45 * semantic_score
                include = lexical_score > 0 or semantic_score >= 0.55
            if not include:
                continue
            source = candidate.source
            hits.append(ResearchSearchHit(
                project_id=project_id, resource=candidate.resource,
                record_id=candidate.record_id, paper_version_id=candidate.paper_version_id,
                title=candidate.title, snippet=candidate.text[:1000],
                artifact_id=source.artifact_id if source else None,
                artifact_sha256=source.artifact_sha256 if source else None,
                page=source.page if source else None,
                char_start=source.char_start if source else None,
                char_end=source.char_end if source else None,
                score=round(score, 6), lexical_score=round(lexical_score, 6),
                semantic_score=(round(semantic_score, 6) if semantic_score is not None else None),
            ))
        hits.sort(key=lambda item: (-item.score, item.resource, item.record_id))
        hits = hits[:request.limit]
        record = ResearchQueryRecord(
            **request.model_dump(), query_id=new_id("query"), project_id=project_id,
            mode=mode, semantic_available=semantic_available,
            result_refs=[f"{item.resource}:{item.record_id}" for item in hits],
            created_at=utc_now(), coverage=coverage, warnings=warnings,
        )
        self.repository.save_query(record)
        return ResearchSearchResult(
            query_id=record.query_id, mode=mode,
            semantic_available=semantic_available, items=hits, coverage=coverage, warnings=warnings,
        )
