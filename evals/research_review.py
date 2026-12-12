"""Prepare and audit an offline, source-pinned 10-paper / 30-claim human review."""
from __future__ import annotations

import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory
import time
import unicodedata
from typing import Literal

import pymupdf
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, field_validator

from app.config import Settings
from app.research.artifacts import ArtifactStore
from app.research.errors import ResearchError
from app.research.literature import ArxivClient
from app.research.models import ClaimCreate, Digest, EvidenceCreate, EvidenceLink, PaperImport, ProjectCreate
from app.research.repository import SQLiteResearchRepository
from app.research.service import ResearchService
from evals.research_review_page import render_review_page

DATASET = Path(__file__).parent / "datasets" / "rl_pdf_review_v1.json"
DATASET_ID = "rl-pdf-review-v1"
MAX_BYTES = 20 * 1024 * 1024


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class Locator(_Record):
    claim: str = Field(min_length=1, max_length=6000)
    page: int = Field(ge=1)
    char_start: int = Field(ge=0)
    char_end: int = Field(gt=0)
    quote_sha256: Digest


class Paper(_Record):
    arxiv_id: str = Field(pattern=r"^[0-9]{4}\.[0-9]{4,5}v[1-9][0-9]*$")
    title: str = Field(min_length=1, max_length=500)
    sha256: Digest
    items: list[Locator] = Field(min_length=3, max_length=3)


class Decision(_Record):
    id: str
    checked: bool
    verdict: Literal["supports", "refutes", "insufficient"] | None
    note: str = Field(max_length=2000)


class Review(_Record):
    reviewer: str = Field(min_length=1, max_length=200)
    dataset_id: str
    dataset_sha256: Digest
    packet_sha256: Digest
    items: list[Decision] = Field(min_length=30, max_length=30)

    @field_validator("reviewer", mode="before")
    @classmethod
    def visible_name(cls, value):
        if isinstance(value, str) and any(unicodedata.category(c) in {"Cc", "Cf"} for c in value):
            raise ValueError("标注者姓名含控制或格式字符")
        return value


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write(path: Path, obj) -> None:
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(obj, stream, indent=2, ensure_ascii=False)
        stream.write("\n")


def _read(path: Path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def load_dataset() -> list[Paper]:
    papers = TypeAdapter(list[Paper]).validate_python(_read(DATASET))
    _require(len(papers) == len({p.arxiv_id.split("v")[0] for p in papers}) ==
             len({p.sha256 for p in papers}) == 10, "需要十篇不同的固定版本论文")
    for paper in papers:
        _require(len({(i.page, i.char_start, i.char_end) for i in paper.items}) == 3 and
                 len({i.claim for i in paper.items}) == 3 and
                 all(0 < i.char_end - i.char_start <= 6000 for i in paper.items),
                 f"{paper.arxiv_id} 的三条主张和原文范围必须各自独立")
    return papers


def _batch(papers):
    # Canonical JSON keeps the same review identity across LF/CRLF checkouts.
    data = json.dumps([p.model_dump() for p in papers], sort_keys=True, separators=(",", ":"))
    return {"dataset_id": DATASET_ID, "dataset_sha256": _digest(data.encode())}


def _source(folder: Path, paper: Paper) -> bytes:
    path = folder / (paper.arxiv_id + ".pdf")
    _require(path.resolve().parent == folder.resolve() and path.is_file(), f"缺少固定版本 PDF {path.name}")
    _require(path.stat().st_size <= MAX_BYTES, f"PDF 超出大小限制 {path.name}")
    data = path.read_bytes()
    _require(_digest(data) == paper.sha256, f"PDF SHA-256 不符 {path.name}")
    return data


def fetch(papers_dir: Path) -> None:
    """The only network entry point. Never replace a mismatched local snapshot."""
    papers_dir.mkdir(parents=True, exist_ok=True)
    client = ArxivClient(Settings(_env_file=None, http_tool_timeout_seconds=90))
    last = None
    for paper in load_dataset():
        path = papers_dir / (paper.arxiv_id + ".pdf")
        if path.exists():
            _source(papers_dir, paper)
            continue
        if last is not None:
            time.sleep(max(0, 3.1 - (time.monotonic() - last)))
        last = time.monotonic()
        data = client.download_pdf(paper.arxiv_id)
        _require(_digest(data) == paper.sha256, f"下载的 PDF 与固定快照不符 {path.name}")
        with path.open("xb") as target:
            target.write(data)
        print(f"已核对 {paper.arxiv_id}", flush=True)


def _repository(root: Path):
    return SQLiteResearchRepository(f"sqlite:///{(root / 'research.db').as_posix()}")


def _service(repo, root):
    return ResearchService(repo, ArtifactStore(str(root / "artifacts"), str(root / "papers"), MAX_BYTES))


def _entries(papers):
    for n, paper in enumerate(papers, 1):
        for suffix, loc in zip("abc", paper.items):
            yield f"p{n:02d}-{suffix}", paper, loc


def _populate(root, papers):
    with closing(_repository(root)) as repo:
        service = _service(repo, root)
        pid = repo.create_project(ProjectCreate(
            title="公开强化学习论文复核", question="指定原文是否支持主张？", scope="待人工复核，禁止自动判定结论。",
        )).project_id
        versions, links = {}, {}
        for paper in papers:
            name = paper.arxiv_id + ".pdf"
            artifact = service.import_artifact(pid, name)
            _require(artifact.sha256 == paper.sha256 and service.import_artifact(pid, name) == artifact,
                     f"重复导入未复用同一资料 {name}")
            source, version = paper.arxiv_id.split("v")
            metadata = PaperImport(source="arxiv", source_id=source, version="v" + version, title=paper.title,
                                   content_scope="full_text", artifact_id=artifact.artifact_id)
            record = repo.import_paper(pid, metadata)
            _require(repo.import_paper(pid, metadata).paper_version_id == record.paper_version_id,
                     f"重复导入未复用同一版本 {name}")
            versions[paper.arxiv_id] = record.paper_version_id
        for key, paper, loc in _entries(papers):
            vid = versions[paper.arxiv_id]
            page = service.read_page(pid, vid, loc.page, offset=loc.char_start, limit=loc.char_end - loc.char_start)
            _require(_digest(page["text"].encode()) == loc.quote_sha256, f"{key} 原文偏移或解析方式有变化")
            span = service.create_evidence(pid, EvidenceCreate(
                paper_version_id=vid, page=loc.page, quote=page["text"],
            ), expected_artifact_id=page["artifact_id"], require_unique=True)
            # A candidate pairing carries no assertion about support or contradiction.
            claim = repo.create_claim(pid, ClaimCreate(
                text=loc.claim, kind="hypothesis",
                evidence_links=[EvidenceLink(evidence_id=span.evidence_id, relation="background")],
            ))
            links[key] = {"claim_id": claim.claim_id, "evidence_id": span.evidence_id}
        return {"project_id": pid, "links": links}


def _snapshot(root, destination, manifest):
    # The production repository runs migrations on open and records reads on source().
    # Never run either operation against an archived review database.
    source = root / "research.db"
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as original:
        with closing(sqlite3.connect(destination / "research.db")) as copy:
            original.backup(copy)
            expected = {(manifest["project_id"], ref["claim_id"], ref["evidence_id"], "background")
                        for ref in manifest["links"].values()}
            stored = set(copy.execute(
                "SELECT project_id, claim_id, evidence_id, relation FROM research_claim_evidence"
            ))
            _require(len(expected) == 30 and stored == expected, "数据库中的证据关联与复核清单不一致")


def _reopen(root, papers, manifest):
    """Read the saved graph on a new connection and bind every item to the published snapshot."""
    batch = _batch(papers)
    _require(all(manifest.get(k) == v for k, v in batch.items()), "复核批次与当前数据集不一致")
    pid, links = manifest["project_id"], manifest["links"]
    _require((root / "research.db").is_file() and len(links) == 30, "复核包缺失数据库或引用")
    for paper in papers:
        _source(root / "papers", paper)
    with TemporaryDirectory(prefix="review-") as tmp:
        snapshot = Path(tmp)
        _snapshot(root, snapshot, manifest)
        items = _read_items(root, snapshot, papers, pid, links)
    display = json.dumps(items, ensure_ascii=False, separators=(",", ":")).encode()
    return {**batch, "packet_sha256": _digest(display), "items": items}


def _read_items(root, snapshot, papers, pid, links):
    items = []
    with closing(_repository(snapshot)) as repo:
        service = _service(repo, root)
        versions = {p.paper_version_id: p for p in repo.list_records(pid, "papers")}
        _require(len(versions) == len(repo.list_records(pid, "artifacts")) == 10 and
                 len(repo.list_records(pid, "claims")) == len(repo.list_records(pid, "evidence")) == 30,
                 "复核项目的记录数量有变化")
        for key, paper, loc in _entries(papers):
            ids = links[key]
            claim = repo.get(pid, "claims", ids["claim_id"])
            span = repo.get(pid, "evidence", ids["evidence_id"])
            source = service.source(pid, "evidence", ids["evidence_id"])
            version = versions[source["paper_version_id"]]
            _require(claim.project_id == span.project_id == version.project_id == pid and
                     claim.claim_id == ids["claim_id"] and span.evidence_id == ids["evidence_id"] and
                     loc.page in version.read_pages, f"{key} 记录身份或阅读范围不一致")
            _require(claim.text == loc.claim and claim.kind == "hypothesis" and
                     claim.verification_status == "unverified" and
                     claim.evidence_links == [EvidenceLink(evidence_id=ids["evidence_id"], relation="background")],
                     f"{key} 主张或关联已改变")
            _require(version.source == "arxiv" and version.source_id + version.version == paper.arxiv_id and
                     version.title == paper.title and source["active"] and source["artifact_sha256"] == paper.sha256 and
                     source["page"] == loc.page and source["page_kind"] == "pdf_page" and
                     (source["char_start"], source["char_end"]) == (loc.char_start, loc.char_end) and
                     _digest(source["highlight"].encode()) == loc.quote_sha256, f"{key} 原文核对失败")
            items.append({
                "id": key, "arxiv_id": paper.arxiv_id, "title": paper.title, "claim": claim.text,
                "page": loc.page, "char_start": loc.char_start, "char_end": loc.char_end,
                "quote": source["highlight"], "before": source["before"][-450:], "after": source["after"][:450],
                "pdf": f"papers/{paper.arxiv_id}.pdf", "artifact_sha256": paper.sha256,
            })
    return items


def prepare(papers_dir: Path, output: Path) -> dict:
    papers = load_dataset()
    root = output.resolve()
    root.mkdir(parents=True, exist_ok=False)
    (root / "papers").mkdir()
    for paper in papers:
        data = _source(papers_dir, paper)
        with pymupdf.open(stream=data, filetype="pdf") as doc:
            header = re.sub(r"\s+", "", doc[0].get_text())
            _require(re.search(r"arXiv:" + re.escape(paper.arxiv_id) + r"(?![0-9])", header),
                     f"论文首页版本不一致 {paper.arxiv_id}")
        (root / "papers" / (paper.arxiv_id + ".pdf")).write_bytes(data)
    manifest = {**_batch(papers), **_populate(root, papers), "parser": f"pymupdf-{pymupdf.VersionBind}",
                "synthetic_fixture": False, "model_calls": 0, "review_status": "pending"}
    packet = _reopen(root, papers, manifest)
    manifest["locators_reopened"] = len(packet["items"])
    _write(root / "packet.json", packet)
    _write(root / "review-template.json", {
        **_batch(papers), "packet_sha256": packet["packet_sha256"], "reviewer": "",
        "items": [{"id": row["id"], "checked": False, "verdict": None, "note": ""}
                  for row in packet["items"]],
    })
    _write(root / "manifest.json", manifest)
    (root / "review.html").write_text(render_review_page(packet), encoding="utf-8", newline="\n")
    return manifest


def audit(root: Path, reviews=()) -> dict:
    root = root.resolve()
    papers = load_dataset()
    packet = _reopen(root, papers, _read(root / "manifest.json"))
    _require(packet == _read(root / "packet.json"), "本地复核内容与资料不符")
    _require((root / "review.html").read_text(encoding="utf-8") == render_review_page(packet),
             "复核页面与当前生成器或资料不符，请核对批次与代码版本")
    votes = {row["id"]: [] for row in packet["items"]}
    reviewers = set()
    for submitted in reviews:
        form = Review.model_validate(submitted)
        name = form.reviewer.casefold()
        _require(name not in reviewers, "同一标注者有多份提交，请选择一份")
        reviewers.add(name)
        _require(form.dataset_id == DATASET_ID and form.dataset_sha256 == packet["dataset_sha256"] and
                 form.packet_sha256 == packet["packet_sha256"],
                 "标注来自其他复核批次")
        _require({item.id for item in form.items} == set(votes), "标注条目不完整或重复")
        for item in form.items:
            if item.checked and item.verdict:
                votes[item.id].append({"reviewer": form.reviewer, "verdict": item.verdict, "note": item.note})
    conflicts = [key for key, rows in votes.items() if len({r["verdict"] for r in rows}) > 1]
    incomplete = [key for key, rows in votes.items() if not rows or len(rows) < len(reviewers)]
    return {
        **_batch(papers), "packet_sha256": packet["packet_sha256"],
        "locators_reopened": len(votes), "all_claims_unverified": True,
        "reviewers": len(reviewers), "unreviewed": sum(not rows for rows in votes.values()),
        "incomplete": incomplete, "disagreements": conflicts,
        "reviews_complete": not incomplete and not conflicts, "decisions": votes,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("fetch").add_argument("--papers", type=Path, required=True)
    build = commands.add_parser("prepare")
    build.add_argument("--papers", type=Path, required=True)
    build.add_argument("--output", type=Path, required=True)
    check = commands.add_parser("audit")
    check.add_argument("--run", type=Path, required=True)
    check.add_argument("--reviews", nargs="+", type=Path)
    check.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "fetch":
            fetch(args.papers)
        elif args.command == "prepare":
            result = prepare(args.papers, args.output)
            print(f"已重开 {result['locators_reopened']} 条原文，等待人工判断。{args.output / 'review.html'}")
        else:
            result = audit(args.run, [_read(path) for path in args.reviews or []])
            if args.output:
                _write(args.output, result)
            print(json.dumps({k: v for k, v in result.items() if k != "decisions"}, ensure_ascii=False, indent=2))
            if args.reviews and not result["reviews_complete"]:
                raise SystemExit(1)
    except (ValueError, KeyError, OSError, sqlite3.Error, ResearchError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
