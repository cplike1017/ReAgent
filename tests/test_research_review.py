"""The real-source review gate must stay independent of synthetic/model pass rates."""
import hashlib
import json
import sqlite3
import sys

import pymupdf
import pytest

from evals import research_review as review


def digest(value):
    return hashlib.sha256(value if isinstance(value, bytes) else value.encode()).hexdigest()


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture
def corpus(tmp_path, monkeypatch):
    files = tmp_path / "pdf"
    files.mkdir()
    papers = []
    for n in range(10):
        identifier = f"2401.{n:05d}v2"
        quotes = ["First sample.", "Second sample.", "Last sample."]
        text = f"arXiv:{identifier} " + " ".join(quotes)
        with pymupdf.open() as pdf:
            pdf.new_page().insert_text((40, 40), text)
            data = pdf.tobytes()
        (files / f"{identifier}.pdf").write_bytes(data)
        papers.append({
            "arxiv_id": identifier, "title": f"Fixture {n}", "sha256": digest(data),
            "items": [{"page": 1, "char_start": text.index(q), "char_end": text.index(q) + len(q),
                       "quote_sha256": digest(q), "claim": f"Question {n} {i}"} for i, q in enumerate(quotes)],
        })
    dataset = tmp_path / "fixture.json"
    dataset.write_text(json.dumps(papers), encoding="utf-8")
    monkeypatch.setattr(review, "DATASET", dataset)
    return files


@pytest.fixture
def run(corpus, tmp_path):
    dest = tmp_path / "run"
    result = review.prepare(corpus, dest)
    assert result == read(dest / "manifest.json")
    return dest


def ballot(run, name, missing=0):
    data = read(run / "review-template.json")
    assert data["reviewer"] == "" and all(not row["checked"] and row["verdict"] is None for row in data["items"])
    data["reviewer"] = name
    for row in data["items"][:30 - missing]:
        row.update(checked=True, verdict="insufficient", note="fixture reviewed")
    return data


def test_gate_reopens_30_verified_spans_without_implying_review(run, corpus):
    assert (run / "review.html").stat().st_size > 1000
    assert len(list((run / "papers").glob("*.pdf"))) == 10
    packet = read(run / "packet.json")
    assert len({row["id"] for row in packet["items"]}) == 30
    assert packet["items"][0]["quote"] == "First sample."
    assert packet["items"][0]["before"].startswith("arXiv:")
    assert all(row["pdf"] == "papers/" + row["arxiv_id"] + ".pdf" for row in packet["items"])
    result = review.audit(run)
    assert result["locators_reopened"] == 30 and result["reviews_complete"] is False
    assert result["unreviewed"] == 30 and result["all_claims_unverified"]
    with pytest.raises(FileExistsError):
        review.prepare(corpus, run)


def test_drafts_and_disagreement_do_not_pass(run):
    incomplete = ballot(run, "first", missing=1)
    first, second = ballot(run, "first"), ballot(run, "second")
    assert review.audit(run, [incomplete])["unreviewed"] == 1
    assert not review.audit(run, [incomplete, second])["reviews_complete"]
    assert review.audit(run, [first, second])["reviews_complete"]
    second["items"][0]["verdict"] = "refutes"
    result = review.audit(run, [first, second])
    assert not result["reviews_complete"] and result["disagreements"] == ["p01-a"]
    assert result["all_claims_unverified"]


@pytest.mark.parametrize("fault", ["foreign", "foreign_page", "duplicate", "swapped", "blank", "badlabel",
                                   "unchecked", "duplicate_user", "invisible", "control", "long"])
def test_bad_submissions_cannot_count_as_complete(run, fault):
    data = ballot(run, "reviewer")
    if fault == "foreign":
        data["dataset_sha256"] = "a" * 64
    elif fault == "foreign_page":
        data["packet_sha256"] = "e" * 64
    elif fault == "invisible":
        data["reviewer"] = "reviewer\u200b"
    elif fault == "control":
        data["reviewer"] = "\treviewer"
    elif fault == "long":
        data["reviewer"] = "a" * 201
    elif fault == "duplicate":
        data["items"][1]["id"] = data["items"][0]["id"]
    elif fault == "swapped":
        data["items"][1]["id"] = "p99-a"
    elif fault == "blank":
        data["reviewer"] = " "
    elif fault == "badlabel":
        data["items"][0]["verdict"] = "verified"
    elif fault == "unchecked":
        data["items"][0]["checked"] = False
        assert not review.audit(run, [data])["reviews_complete"]
        return
    with pytest.raises(ValueError):
        review.audit(run, [data, ballot(run, "  Reviewer ")] if fault == "duplicate_user" else [data])


@pytest.mark.parametrize("fault", ["packet", "pdf", "claims", "evidence", "html", "links", "identity", "reads"])
def test_revalidate_stored_sources_and_links_before_counting_reviews(run, fault):
    if fault == "pdf":
        next((run / "papers").glob("*.pdf")).write_bytes(b"replaced")
    elif fault == "html":
        path = run / "review.html"
        path.write_text(path.read_text(encoding="utf-8").replace("Question 0 0", "Opposite"), encoding="utf-8")
    elif fault == "packet":
        data = read(run / "packet.json")
        data["items"][0]["claim"] = "Changed"
        (run / "packet.json").write_text(json.dumps(data), encoding="utf-8")
    else:
        with sqlite3.connect(run / "research.db") as db:
            if fault == "claims":
                db.execute("UPDATE research_claims SET data_json=json_set(data_json,'$.evidence_links',json('[]'))")
            elif fault == "links":
                db.execute("DELETE FROM research_claim_evidence")
            elif fault == "identity":
                db.execute("UPDATE research_claims SET data_json=json_set(data_json,'$.project_id','foreign')")
            elif fault == "reads":
                db.execute("DELETE FROM research_paper_reads")
            else:
                db.execute("UPDATE research_evidence SET data_json=json_set(data_json,'$.char_start',0)")
        db.close()
    original = (run / "research.db").read_bytes()
    with pytest.raises((ValueError, review.ResearchError)):
        review.audit(run, [ballot(run, "reviewer")])
    assert (run / "research.db").read_bytes() == original


def test_fetch_reuses_verified_files_and_never_replaces_changed_sources(corpus, monkeypatch):
    calls = []
    monkeypatch.setattr(review.ArxivClient, "download_pdf", lambda _, key: calls.append(key))
    review.fetch(corpus)
    changed = next(corpus.glob("*.pdf"))
    changed.write_bytes(b"oops")
    with pytest.raises(ValueError, match="SHA-256"):
        review.fetch(corpus)
    assert changed.read_bytes() == b"oops" and not calls


def test_fetch_writes_only_verified_snapshots(corpus, monkeypatch):
    missing = next(corpus.glob("*.pdf"))
    original = missing.read_bytes()
    missing.unlink()
    monkeypatch.setattr(review.ArxivClient, "download_pdf", lambda _, key: b"other version")
    with pytest.raises(ValueError, match="固定快照"):
        review.fetch(corpus)
    assert not missing.exists()
    monkeypatch.setattr(review.ArxivClient, "download_pdf", lambda _, key: original)
    review.fetch(corpus)
    assert missing.read_bytes() == original


def test_cli_audits_drafts_without_silently_accepting_or_overwriting_them(run, monkeypatch, tmp_path):
    form = tmp_path / "draft.json"
    output = tmp_path / "result.json"
    form.write_text(json.dumps(ballot(run, "reviewer", missing=1)), encoding="utf-8")
    command = ["research_review", "audit", "--run", str(run)]
    monkeypatch.setattr(sys, "argv", command)
    review.main()
    monkeypatch.setattr(sys, "argv", [*command, "--reviews", str(form), "--output", str(output)])
    with pytest.raises(SystemExit) as exit_info:
        review.main()
    assert exit_info.value.code == 1 and read(output)["incomplete"] == ["p10-c"]
    form.write_text(json.dumps(ballot(run, "reviewer")), encoding="utf-8")
    with pytest.raises(SystemExit) as exit_info:
        review.main()
    assert exit_info.value.code == 2 and read(output)["incomplete"] == ["p10-c"]


@pytest.mark.parametrize("fault", ["duplicate", "wrong_digest", "offset", "version", "missing"])
def test_dataset_is_pinned_and_bad_inputs_never_generate_a_review_form(corpus, tmp_path, fault):
    records = read(review.DATASET)
    if fault == "duplicate":
        records[1] = records[0]
    if fault == "wrong_digest":
        records[0]["sha256"] = "0" * 64
    if fault == "offset":
        records[0]["items"][0]["char_start"] += 1
    if fault == "version":
        records[0]["arxiv_id"] = "../../bad"
    if fault == "missing":
        records.pop()
    review.DATASET.write_text(json.dumps(records), encoding="utf-8")
    with pytest.raises(ValueError):
        review.prepare(corpus, tmp_path / "bad")
    assert not (tmp_path / "bad" / "review.html").exists()


def test_published_dataset_pins_ten_public_sources_and_distinct_page_ranges():
    papers = review.load_dataset()
    assert len(papers) == 10 and len({p.arxiv_id for p in papers}) == 10
    assert len({p.sha256 for p in papers}) == 10
    assert sum(len(p.items) for p in papers) == 30
    assert all(len({(i.page, i.char_start, i.char_end) for i in p.items}) == 3 for p in papers)
