"""Offline PDF indexing, source isolation and bounded hybrid retrieval."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
from pathlib import Path
import sqlite3

import pymupdf
import pytest

from app.research import migrations
from app.research.errors import ResearchNotFound
from app.research.models import PaperImport, ProjectCreate
from app.research.repository import SQLiteResearchRepository
from tests.test_research_foundation import (
    create_project, import_artifact, import_paper, research_client, research_settings,
)
from tests.test_research_hybrid_search import FailingEmbedding, SemanticEmbedding


def _upload(client, pid, texts, name="fixture"):
    file = Path(client.app.state.settings.sandbox_dir) / (name + ".pdf")
    if isinstance(texts, bytes):
        file.write_bytes(texts)
    else:
        with pymupdf.open() as pdf:
            for text in texts:
                page = pdf.new_page()
                if text:
                    assert page.insert_textbox((40, 30, 550, 810), text, fontsize=9) >= 0
            pdf.save(file)
    artifact = import_artifact(client, pid, file.name)
    paper = import_paper(client, pid, artifact["artifact_id"], content_scope="full_text", source_id=name)
    return paper["paper_version_id"]


def _search(client, pid, query, semantic=False, resources=None):
    response = client.post(f"/api/research/projects/{pid}/search", json={
        "query": query, "semantic": semantic, "resources": resources or ["chunks"],
    })
    assert response.status_code == 200, response.text
    return response.json()


def test_index_idempotent_rebuild_restart_and_source_locator(research_client, research_settings):
    c = research_client
    pid = create_project(c)
    vid = _upload(c, pid, ["Source heading", "", "prefix " * 200 + "ThirdPageMarker   value."])
    base = f"/api/research/projects/{pid}"
    url = f"{base}/papers/{vid}/index"
    response = c.post(url)
    assert response.status_code == 200, response.text
    index = response.json()
    assert index["page_count"] == 3 and index["indexed_pages"] == 2
    assert index["chunk_count"] >= 3 and index["paper_version_id"] == vid
    assert c.post(url).json() == index
    assert c.get(base + "/indexes").json() == {"items": [index], "total": 1}
    assert c.get(base + "/indexes?offset=1").json() == {"items": [], "total": 1}
    search = _search(c, pid, "ThirdPageMarker", resources=["papers", "evidence", "claims", "chunks"])
    assert len(search["items"]) == 1
    hit = search["items"][0]
    assert hit["resource"] == "chunks" and hit["page"] == 3 and hit["char_start"] > 0
    assert "ThirdPageMarker value." in hit["snippet"]
    assert hit["artifact_sha256"] == index["artifact_sha256"]
    assert hit["artifact_id"] == index["artifact_id"]
    assert c.post(url + "?rebuild=true").status_code == 200
    assert _search(c, pid, "ThirdPageMarker")["items"] == search["items"]
    with closing(SQLiteResearchRepository(research_settings.database_url)) as repo:
        assert repo.get(pid, "papers", vid).read_pages == []
        chunk = repo.get_chunk(pid, hit["record_id"])
        assert chunk.text == hit["snippet"] and chunk.page == 3
        v1_identity = "|".join((
            "page-window-v1", chunk.extraction_method, pid, vid, chunk.artifact_id, chunk.artifact_sha256,
            str(chunk.page), str(chunk.char_start), str(chunk.char_end), chunk.text,
        ))
        assert chunk.chunk_id == "chunk_" + hashlib.sha256(v1_identity.encode()).hexdigest()
        assert repo._conn.execute("SELECT COUNT(*) FROM research_pdf_chunks").fetchone()[0] == index["chunk_count"]
        assert repo._conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert repo.list_queries(pid)[0].result_refs == ["chunks:" + chunk.chunk_id]
    original = c.get(f"{base}/papers/{vid}/text?page=3").json()
    assert original["text"][hit["char_start"]:hit["char_end"]] == hit["snippet"]
    assert original["extraction_method"] == chunk.extraction_method


def test_isolation_and_concurrent_index_requests(research_client):
    c = research_client
    pid = create_project(c)
    other = create_project(c)
    vid = _upload(c, pid, ["OnlyThisProject"])
    url = f"/api/research/projects/{pid}/papers/{vid}/index"
    assert c.post(url.replace(pid, other)).status_code == 404
    with ThreadPoolExecutor(max_workers=3) as pool:
        responses = list(pool.map(lambda _: c.post(url), range(3)))
    assert all(r.status_code == 200 and r.json() == responses[0].json() for r in responses)
    assert c.get(f"/api/research/projects/{other}/indexes").json() == {"items": [], "total": 0}
    assert _search(c, other, "OnlyThisProject")["items"] == []
    hit = _search(c, pid, "OnlyThisProject")["items"][0]
    with pytest.raises(ResearchNotFound):
        c.app.state.research_service.repository.get_chunk(other, hit["record_id"])


@pytest.mark.parametrize("content", [["", ""], b"%PDF-unreadable", None, "notes"])
def test_no_fake_index_for_scans_damaged_pdf_or_insufficient_source(research_client, content):
    c = research_client
    pid = create_project(c)
    if content is None or content == "notes":
        aid = import_artifact(c, pid)["artifact_id"] if content else None
        vid = import_paper(c, pid, aid)["paper_version_id"]
    else:
        vid = _upload(c, pid, content)
    base = f"/api/research/projects/{pid}"
    response = c.post(f"{base}/papers/{vid}/index")
    assert response.status_code == 422 and response.json()["detail"]["code"].startswith("index_")
    assert c.get(base + "/indexes").json() == {"items": [], "total": 0}
    assert c.get(f"{base}/papers/{vid}").json()["read_pages"] == []


def test_hash_damage_prevents_reuse_and_search_until_restored(research_client):
    c = research_client
    pid = create_project(c)
    vid = _upload(c, pid, ["DoNotLeakText"])
    url = f"/api/research/projects/{pid}/papers/{vid}/index"
    index = c.post(url).json()
    service = c.app.state.research_service
    path = service.artifacts.verified_path(service.repository.get(pid, "artifacts", index["artifact_id"]))
    data = path.read_bytes()
    path.write_bytes(b"X" * len(data))
    for suffix in ("", "?rebuild=true"):
        denied = c.post(url + suffix)
        assert denied.status_code == 409 and denied.json()["detail"]["code"] == "artifact_integrity"
    missing = _search(c, pid, "DoNotLeakText", semantic=True)
    assert missing["items"] == [] and missing["warnings"]
    assert missing["coverage"]["skipped_papers"] == 1
    path.write_bytes(data)
    assert c.post(url).json() == index
    assert _search(c, pid, "DoNotLeakText")["items"]


def test_changed_chunk_cannot_be_served_and_rebuild_restores_original_id(research_client):
    c = research_client
    pid = create_project(c)
    vid = _upload(c, pid, ["CorrectText", "IndependentPage"])
    base = f"/api/research/projects/{pid}"
    url = f"{base}/papers/{vid}/index"
    assert c.post(url).status_code == 200
    original = _search(c, pid, "CorrectText")["items"][0]["record_id"]
    repo = c.app.state.research_service.repository
    with repo._write():
        repo._conn.execute("UPDATE research_pdf_chunks SET text='AlteredText' WHERE chunk_id=?", (original,))
    result = _search(c, pid, "AlteredText")
    assert not result["items"] and result["warnings"]
    assert c.get(f"{base}/sources/chunks/{original}").status_code == 409
    assert c.post(url + "?rebuild=true").status_code == 200
    assert _search(c, pid, "CorrectText")["items"][0]["record_id"] == original


def test_failed_rebuild_preserves_complete_prior_index(research_client, monkeypatch):
    from app.research import indexing

    pid = create_project(research_client)
    vid = _upload(research_client, pid, ["FirstPage", "LastPage"])
    base = f"/api/research/projects/{pid}"
    url = f"{base}/papers/{vid}/index"
    previous = research_client.post(url).json()
    monkeypatch.setattr(indexing, "_MAX_CHARS", len("FirstPage"))
    failed = research_client.post(url + "?rebuild=true")
    assert failed.status_code == 413 and failed.json()["detail"]["code"] == "index_too_large"
    assert research_client.get(base + "/indexes").json()["items"] == [previous]
    assert _search(research_client, pid, "LastPage")["items"][0]["page"] == 2


def test_window_overlap_and_late_page_search_preserve_page_offsets(research_client):
    pid = create_project(research_client)
    page = "prefix " * 127 + "FindAcrossWindowBoundary repeated " + "tail " * 50
    vid = _upload(research_client, pid, ["filler"] * 129 + [page])
    url = f"/api/research/projects/{pid}/papers/{vid}"
    assert research_client.post(url + "/index").json()["indexed_pages"] == 130
    result = _search(research_client, pid, "FindAcrossWindowBoundary")
    assert len(result["items"]) == 1
    hit = result["items"][0]
    assert hit["page"] == 130 and hit["char_start"] > 0
    text = research_client.get(url + "/text?page=130").json()["text"]
    assert text[hit["char_start"]:hit["char_end"]] == hit["snippet"]


async def test_chunk_embedding_cache_fallback_and_agent_tool(research_client):
    c = research_client
    pid = create_project(c)
    vid = _upload(c, pid, ["Value learning", "Policy gradient"])
    assert c.post(f"/api/research/projects/{pid}/papers/{vid}/index").status_code == 200
    embedding = SemanticEmbedding()
    c.app.state.research_service.embedding = embedding
    hybrid = _search(c, pid, "temporal difference", semantic=True)
    assert hybrid["mode"] == "hybrid" and hybrid["items"][0]["page"] == 1
    assert hybrid["items"][0]["lexical_score"] == 0
    _search(c, pid, "temporal difference", semantic=True)
    assert [len(batch) for batch in embedding.calls] == [2, 1, 1]
    c.app.state.research_service.embedding = FailingEmbedding()
    result = await c.app.state.runtime.tool_gateway.execute("research_search_project", {
        "project_id": pid, "query": "gradient", "resources": ["chunks"], "semantic": True,
    })
    assert result.success and result.data["mode"] == "lexical_fallback"
    assert result.data["items"][0]["page"] == 2
    history = c.get(f"/api/research/projects/{pid}/queries").json()["items"]
    assert history[0]["warnings"] == result.data["warnings"] and history[0]["warnings"]
    assert history[0]["coverage"] == result.data["coverage"]


def test_bad_embedding_dimensions_do_not_poison_future_search(research_client):
    class BadCandidate(SemanticEmbedding):
        async def embed(self, texts):
            return [[0.25]] if texts == ["Value learning"] else await super().embed(texts)

    c = research_client
    pid = create_project(c)
    vid = _upload(c, pid, ["Value learning"])
    assert c.post(f"/api/research/projects/{pid}/papers/{vid}/index").status_code == 200
    c.app.state.research_service.embedding = BadCandidate()
    assert _search(c, pid, "learning", semantic=True)["mode"] == "lexical_fallback"
    c.app.state.research_service.embedding = SemanticEmbedding()
    assert _search(c, pid, "learning", semantic=True)["mode"] == "hybrid"


def test_lexical_scan_beyond_1000_and_bounded_semantic_reranking(research_client):
    c = research_client
    pid = create_project(c)
    service = c.app.state.research_service
    repo = service.repository
    for i in range(1001):
        last = repo.import_paper(pid, PaperImport(
            source="local", source_id=f"test_{i}", version="v1",
            title="LateDocument" if i == 1000 else "Common",
        ))
    service.embedding = SemanticEmbedding()
    result = _search(c, pid, "LateDocument", semantic=True, resources=["papers"])
    assert result["items"][0]["record_id"] == last.paper_version_id
    info = result["coverage"]
    assert info["scanned"] == 1001 and info["semantic_truncated"]
    assert info["semantic_candidates"] == info["semantic_limit"] == 64 and result["warnings"]
    assert sum(map(len, service.embedding.calls)) == info["semantic_limit"] + 1
    assert max(map(len, service.embedding.calls)) <= 16


def test_v6_embedding_cache_migrates_without_losing_old_rows(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path.as_posix()}/old.db"
    with monkeypatch.context() as patch:
        patch.setattr(migrations, "MIGRATIONS", migrations.MIGRATIONS[:6])
        with closing(SQLiteResearchRepository(url)) as repo:
            pid = repo.create_project(ProjectCreate(title="Fixture", question="Search")).project_id
            entry = dict(project_id=pid, resource="papers", record_id="old", model="fixture",
                         text_sha256="a" * 64, vector=[0.1, 0.2], updated_at="fixture")
            repo.save_search_embeddings([entry])
    with closing(SQLiteResearchRepository(url)) as repo:
        assert repo.get_search_embedding(pid, "papers", "old", "fixture", "a" * 64) == [0.1, 0.2]
        repo.save_search_embeddings([entry | {"resource": "chunks"}])
        with pytest.raises(sqlite3.IntegrityError):
            repo.save_search_embeddings([entry | {"resource": "invalid"}])
        assert repo._conn.execute("PRAGMA foreign_key_check").fetchall() == []
