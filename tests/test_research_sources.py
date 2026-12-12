"""Source navigation must reopen exactly the evidence material, without guessing."""
import sqlite3
from pathlib import Path

from tests.test_research_foundation import (
    create_project, evidence, import_artifact, import_paper, research_client, research_settings,
)
from tests.test_research_full_text import arxiv_pdf_http, pdf_bytes
from tests.test_research_literature import arxiv_http, atom_entry


def test_reader_requires_an_unambiguous_excerpt(research_client, research_settings):
    client = research_client
    project = create_project(client)
    (Path(research_settings.sandbox_dir) / "repeated.txt").write_text(
        "First result. Other result.", encoding="utf-8",
    )
    art = import_artifact(client, project, "repeated.txt")
    vid = import_paper(client, project, art["artifact_id"])["paper_version_id"]
    url = f"/api/research/projects/{project}/evidence"
    params = {"expected_artifact_id": art["artifact_id"], "require_unique": True}
    body = {"paper_version_id": vid, "quote": "result."}
    assert client.post(url, params=params, json=body).status_code == 422
    assert client.get(url).json()["items"] == []
    body["quote"] = "Other result."
    assert client.post(url, params=params, json=body).json()["char_start"] == 14


def test_old_abstract_and_new_pdf_have_independent_navigation(research_client, arxiv_http, arxiv_pdf_http):
    client = research_client
    base = "/api/research/projects/" + create_project(client)
    p = base.rsplit("/", 1)[-1]
    quote = "Review this sentence."
    arxiv_http(atom_entry(abstract="Alpha 🏞 " + quote + " Then review."))
    arxiv_pdf_http(pdf_bytes("Page title. " + quote + " Next sentence."))
    url = base + "/papers/import/arxiv"
    body = {"arxiv_id": "2401.00001v2"}
    old = client.post(url, json=body).json()
    vid = old["paper"]["paper_version_id"]
    old_span = evidence(client, p, vid, quote=quote).json()
    new = client.post(url + "/full-text", json=body).json()
    path = "/sources/evidence/" + old_span["evidence_id"]
    result = client.get(base + path)
    assert result.status_code == 200, result.text
    source = result.json()
    assert source["artifact_id"] == old["artifact"]["artifact_id"]
    assert source["highlight"] == quote and source["before"].endswith("🏞 ")
    assert source["after"].startswith(" Then") and source["content_scope"] == "abstract"
    assert source["version"] == "v2" and source["page_kind"] == "text_document"
    assert client.get(base + "/papers/" + vid).json()["read_pages"] == []
    assert client.get("/api/research/projects/" + create_project(client) + path).status_code == 404
    assert client.get(base + path + "/preview.png").status_code == 422
    stale = client.post(base + "/evidence", params={"expected_artifact_id": source["artifact_id"]},
                        json={"paper_version_id": vid, "quote": quote})
    assert stale.status_code == 409
    pdf_span = evidence(client, p, vid, quote=quote).json()
    pdf_path = base + "/sources/evidence/" + pdf_span["evidence_id"]
    view = client.get(pdf_path).json()
    assert view["artifact_sha256"] == new["artifact"]["sha256"]
    assert view["page"] == 1 and view["before"] == "Page title. " and view["highlight"] == quote
    image = client.get(pdf_path + "/preview.png")
    assert image.headers["content-type"] == "image/png" and image.content.startswith(b"\x89PNG")


def test_source_refuses_altered_locator_and_artifact(research_client, research_settings):
    client = research_client
    p = create_project(client)
    art = import_artifact(client, p)
    vid = import_paper(client, p, art["artifact_id"])["paper_version_id"]
    span = evidence(client, p, vid).json()
    url = f"/api/research/projects/{p}/sources/evidence/{span['evidence_id']}"
    assert client.get(url).status_code == 200
    with sqlite3.connect(research_settings.database_url.removeprefix("sqlite:///")) as conn:
        conn.execute("UPDATE research_evidence SET data_json=json_set(data_json, '$.char_start', 0)")
    assert client.get(url).status_code == 409
    path = Path(research_settings.research_artifact_dir) / p / art["sha256"]
    path.write_text("replacement", encoding="utf-8")
    response = client.get(url)
    assert response.status_code == 409 and "replacement" not in response.text


def test_chunk_source_is_page_scoped_and_independently_verified(research_client, research_settings):
    client = research_client
    p = create_project(client)
    base = f"/api/research/projects/{p}"
    (Path(research_settings.sandbox_dir) / "sample.pdf").write_bytes(pdf_bytes("Unique fixture words."))
    art = import_artifact(client, p, "sample.pdf")
    vid = import_paper(client, p, art["artifact_id"], content_scope="full_text")["paper_version_id"]
    assert client.post(f"{base}/papers/{vid}/index").status_code == 200
    hit = client.post(base + "/search", json={"query": "fixture", "resources": ["chunks"],
                                             "semantic": False}).json()["items"][0]
    url = "/sources/chunks/" + hit["record_id"]
    source = client.get(base + url).json()
    assert source["highlight"] == "Unique fixture words."
    assert source["page"] == 1 and source["artifact_id"] == art["artifact_id"]
    assert client.get("/api/research/projects/" + create_project(client) + url).status_code == 404
    assert client.get(base + "/papers/" + vid).json()["read_pages"] == [1]
    (Path(research_settings.research_artifact_dir) / p / art["sha256"]).write_bytes(b"damaged")
    assert client.get(base + url + "/preview.png").status_code == 409
