"""Reader retry and source navigation with offline HTTP fixtures."""
import os
from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]


def test_saved_quote_stays_bound_when_claim_fails_and_is_retried():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js unavailable")
    script = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
class Element {
  constructor(tag) {
    this.tag = tag; this.children = []; this.value = ""; this.disabled = false;
  }
  append(...nodes) { this.children.push(...nodes); }
  replaceChildren(...nodes) { this.children = nodes; }
  setAttribute(k, v) { this[k] = v; }
  addEventListener(k, fn) { this["on" + k] = fn; }
  showModal() { this.open = true; }
  contains(node) { return node === this; }
  click() { if (!this.disabled) this.onclick(); }
}
const document = {body: new Element("body"), createElement: tag => new Element(tag)};
const tree = el => [el, ...el.children.flatMap(tree)];
const find = predicate => tree(document.body).find(predicate);
const field = name => find(n => n["aria-label"] === name);
const requests = [], evidence = [], claims = [];
const paper = {paper_version_id:"v", artifact_id:"a", title:"Paper", read_pages:[]};
const state = {research:{selectedProjectId:"p", projectLoadVersion:1, papers:[paper]}};
const ctx = {projectId:"p", base:"/api/research/projects/p", isCurrent:()=>true, evidence, claims};
let selection = "quote A";
const window = {getSelection() {
  const text = find(n => n.className === "rs-text");
  return {anchorNode:text, focusNode:text, isCollapsed:false, toString:()=>selection};
}};
const response = (data, ok=true) => ({ok, json:async()=>data});
let finishEvidence;
const sandbox = {
  document, window, state, ctx, paper,
  Option: class extends Element { constructor(text, value) { super("option"); this.value = value; } },
  fetch: async (url, options) => {
    if (!options.body) return response({...paper, page:1, total_pages:1, text:"quote A. quote B."});
    requests.push({url, body:JSON.parse(options.body)});
    if (url.includes("/evidence?")) {
      return new Promise(done => {
        finishEvidence = () => done(response({evidence_id:"stored_A", quote:"quote A"}));
      });
    }
    assert.equal(url, ctx.base + "/claims");
    return requests.length === 2
      ? response({detail:"temporary error"}, false)
      : response({claim_id:"claim1", ...requests.at(-1).body});
  },
};
vm.createContext(sandbox);
for (const file of ["research.js", "research-reader.js"]) {
  vm.runInContext(fs.readFileSync("app/static/" + file, "utf8"), sandbox);
}
vm.runInContext("ResearchReader.open(ctx, {paper})", sandbox);
(async () => {
  await new Promise(setImmediate);
  const form = find(n => n.tag === "form");
  const use = find(n => n.textContent === "引用选区");
  const quote = field("原文摘录"), claim = field("待核验主张");
  const kind = field("主张类型"), relation = field("证据与主张关系");
  use.click();
  assert.equal(quote.value, "quote A");
  quote.value = "  quote A  ";
  claim.value = "First statement"; kind.value = "fact"; relation.value = "supports";
  const submit = () => form.onsubmit({preventDefault() {}});
  const pending = submit();
  const locked = [use, quote, claim, kind, relation].every(n => n.disabled || n.readOnly);
  assert.equal(requests[0].body.quote, "quote A");
  finishEvidence();
  await pending;
  assert.equal(evidence.length, 1);
  assert.equal(claims.length, 0);
  selection = "quote B";
  use.click();
  assert.equal(quote.value, "quote A", "a failed claim must retain the stored evidence excerpt");
  assert.ok(use.disabled && (quote.readOnly || quote.disabled));
  assert.ok(locked, "all editor controls must be locked while the source is being saved");
  assert.ok(!claim.disabled && !kind.disabled && !relation.disabled);
  claim.value = "Corrected statement"; relation.value = "refutes";
  await submit();
  assert.equal(requests.length, 3);
  assert.equal(requests.filter(x => x.url.includes("/evidence?")).length, 1);
  assert.equal(claims.length, 1);
  assert.equal(claims[0].text, "Corrected statement");
  assert.deepEqual(claims[0].evidence_links, [{evidence_id:"stored_A", relation:"refutes"}]);
  console.log("reader-retry-verified");
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
    result = subprocess.run([node, "-"], input=script, cwd=ROOT, encoding="utf-8",
                            capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert "reader-retry-verified" in result.stdout, "reader did not finish the retry"


def test_mobile_claim_reader_rejects_unverified_and_late_sources(tmp_path):
    browser = next((found for name in (
        "google-chrome", "chromium", "chromium-browser",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    ) if (found := shutil.which(name))), None)
    if not browser:
        pytest.skip("Chromium browser unavailable")
    static = ROOT / "app" / "static"
    reader = tmp_path / "reader.html"
    reader.write_text(f"""<!doctype html><meta charset="utf-8">
    <link rel="stylesheet" href="{(static / 'style.css').as_uri()}">
    <link rel="stylesheet" href="{(static / 'research.css').as_uri()}">
    <body data-primary-view="research"><main id="resource-workspace">
      <h2 id="resource-workspace-title"></h2><p id="resource-workspace-description"></p>
      <span id="resource-summary"></span><div id="resource-content"></div>
    </main>
    <script src="{(static / 'research.js').as_uri()}"></script>
    <script src="{(static / 'research-reader.js').as_uri()}"></script>
    """ + r"""<script>
    const $ = selector => document.querySelector(selector);
    const state = {research:createResearchState()};
    const check = (ok, message) => { if (!ok) throw Error(message); };
    const tick = () => new Promise(done => setTimeout(done, 10));
    function setResourceFeedback() {}
    function renderResourceWorkspace() {
      $("#resource-content").replaceChildren();
      renderResearchWorkspace($("#resource-summary"), $("#resource-content"));
    }
    const records = (p, ids) => ({
      papers:[{paper_version_id:"v_"+p, title:"摘要论文 " + p, source:"arxiv", source_id:"2401.00001",
        version:"v2", authors:[], artifact_id:"abstract_"+p, content_scope:"abstract", read_pages:[]}],
      claims:ids.map(id => ({kind:"fact", text:"主张 " + id,
        evidence_links:[{evidence_id:id, relation:"supports"}]})),
      evidence:ids.map(id => ({paper_version_id:"v_"+p, evidence_id:id, quote:"未经核对的列表摘录"})),
      indexes:[], queries:[],
    });
    const datasets = {A:records("A", ["a","corrupt","b"]), B:records("B", ["b"])};
    datasets.A.evidence.unshift(...Array.from({length:200}, (_, i) => ({
      paper_version_id:"v_A", evidence_id:"previous-"+i, quote:"较早的摘录"
    })));
    datasets.A.papers.push(...["p1","p2"].map(id => ({
      ...datasets.A.papers[0], source:"local", paper_version_id:id, artifact_id:id,
      title:"PDF "+id, content_scope:"full_text"
    })));
    const source = p => ({paper_version_id:"v_"+p, artifact_id:"abstract_"+p, artifact_sha256:"a".repeat(64),
      page:1, total_pages:1, page_kind:"text_document", content_scope:"abstract", extraction_method:"text",
      before:"前文", highlight:"原文"+p, after:"后文", char_start:2, char_end:5});
    const response = (body, status=200) => ({ok:status<400, status, json:async()=>body});
    const requests = [], indexes = [];
    let delay = false, release;
    window.fetch = async url => {
      requests.push(url);
      const [p, key] = url.split("?")[0].split("/").slice(4);
      if (key === "papers" && url.endsWith("/index")) {
        return new Promise(resolve => indexes.push(() => resolve(response({
          paper_version_id:url.split("/").at(-2), indexed_pages:1, page_count:2, chunk_count:1
        }))));
      }
      const params = new URL(url, location.href).searchParams;
      if (url.includes("/p1/text?")) {
        if (params.get("page") === "1") return response({detail:"该页没有文字层"},422);
        return response({artifact_id:"p1", paper_version_id:"p1", page:2, total_pages:2,
          page_kind:"pdf_page", text:"第二页正文", offset:0});
      }
      if (key !== "sources") {
        const offset = Number(params.get("offset"));
        return response({items:datasets[p][key].slice(offset,offset+Number(params.get("limit")))});
      }
      if (url.endsWith("/corrupt")) return response({detail:{message:"哈希不匹配"}, highlight:"伪造文本"}, 409);
      if (p === "A" && url.endsWith("/b")) return response({detail:"找不到该证据", highlight:"伪造文本"}, 404);
      if (delay && p === "A") return new Promise(resolve => {release = resolve;});
      return response(source(p));
    };
    async function selectProject(p) {
      check(await loadResearchProject(p), "cannot load " + p);
      [...document.querySelectorAll(".rs-tabs button")].find(b => b.textContent === "主张与证据").click();
    }
    async function openClaim(id) {
      const heading = [...document.querySelectorAll(".rs-panel h3")].find(h => h.textContent === "主张 " + id);
      const button = heading.closest("article").querySelector("button");
      check(button.textContent === "定位原文", "missing source action");
      button.click();
      await tick();
      check(requests.at(-1) === "/api/research/projects/"+state.research.selectedProjectId+"/sources/evidence/"+id,
        "wrong project or evidence URL: " + requests.at(-1));
      return $("dialog.rs-reader[open]");
    }
    (async () => {
      state.research.projects = ["A","B"].map(project_id => ({project_id, title:project_id}));
      await selectProject("A");
      check(requests.some(url=>url.endsWith("/evidence?limit=200&offset=200")), "missing second page");
      check(state.research.evidence[200].evidence_id === "a", "201st evidence not available");
      const dialog = await openClaim("a");
      check(dialog.querySelector("mark").textContent === "原文A" &&
        dialog.querySelector(".rs-text").textContent === "前文原文A后文", "source context and highlight");
      check(dialog.querySelector(".rs-badge").textContent === "摘要快照" &&
        !dialog.querySelector(".rs-facsimile,img") && !dialog.textContent.includes("PDF"), "abstract shown as PDF");
      check(dialog.querySelector("a").getAttribute("href") === "/api/research/projects/A/artifacts/abstract_A/content",
        "wrong original artifact");
      dialog.querySelector("details").open = true;
      const bounds = dialog.getBoundingClientRect();
      check(innerWidth === 390 && bounds.width > 0 && bounds.left >= 0 && bounds.right <= 390, "dialog bounds");
      for (const el of [dialog, dialog.querySelector("section"), dialog.querySelector(".rs-text")]) {
        check(el.scrollWidth <= el.clientWidth+1, el.tagName+" overflows at 390px: "+el.scrollWidth+"/"+el.clientWidth);
      }
      dialog.close();
      await tick();
      const clickTab = title => [...document.querySelectorAll(".rs-tabs button")].find(b => b.textContent === title).click();
      clickTab("文献库");
      const libraryButtons = title => [...document.querySelectorAll(".rs-list button")].filter(b => b.textContent === title);
      libraryButtons("阅读原文")[1].click();
      await tick();
      const blank = $("dialog[open]");
      blank.querySelector("input").value = "2";
      blank.querySelector(".rs-actions button").click();
      await tick();
      check(blank.querySelector(".rs-text").textContent === "第二页正文", "blank cover blocked PDF navigation");
      blank.close();
      await tick();
      const importId = $("#research-arxiv-id");
      importId.value = "2401.00001v2";
      libraryButtons("索引全文").forEach(b => b.click());
      check(indexes.length === 2, "missing parallel request");
      indexes[1](); await tick();
      indexes[0](); await tick();
      check(libraryButtons("重建索引").length === 2 && state.research.indexes.length === 2, "lost parallel index result");
      check($("#research-arxiv-id").value === importId.value, "index completion cleared the import form");
      clickTab("主张与证据");
      for (const [id, message] of [["corrupt","哈希不匹配"],["b","找不到该证据"]]) {
        const rejected = await openClaim(id);
        check(rejected.querySelector('[role="status"]').textContent.includes(message), "missing error: "+id);
        check(!rejected.querySelector(".rs-text, mark, img, a, form") &&
          !/伪造文本|未经核对的列表摘录|原文A/.test(rejected.textContent), "unverified source leaked: "+id);
        rejected.close();
      }
      delay = true;
      const old = await openClaim("a");
      check(release && !old.querySelector("mark"), "old source must still be pending");
      await selectProject("B");
      const current = await openClaim("b");
      release(response({...source("A"), highlight:"迟到响应"}));
      await tick();
      check(!old.open && !old.querySelector("mark") && state.research.reader === current && current.open &&
        current.querySelector("mark").textContent === "原文B" && state.research.selectedProjectId === "B",
        "stale source changed the active reader");
      parent.postMessage("READER_PASSED", "*");
    })().catch(error => parent.postMessage("READER_FAILED " + error.stack, "*"));
    </script>""", encoding="utf-8")
    # Chrome can enforce a minimum top-level window width. Give the app an exact CSS viewport.
    page = tmp_path / "mobile.html"
    page.write_text("""<!doctype html><body><script>
      addEventListener("message", event => { document.body.textContent = event.data; });
      </script><iframe src="reader.html" width="390" height="844"></iframe>""", encoding="utf-8")
    args = [browser, "--headless", "--disable-gpu", "--no-first-run", "--disable-background-networking",
            f"--user-data-dir={tmp_path / 'profile'}", "--virtual-time-budget=3000", "--dump-dom", page.as_uri()]
    if hasattr(os, "getuid") and os.getuid() == 0:
        args.insert(1, "--no-sandbox")
    result = subprocess.run(args, capture_output=True, encoding="utf-8", errors="replace", timeout=30,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert result.returncode == 0, result.stderr
    assert "<body>READER_PASSED</body>" in result.stdout, result.stdout[-1400:]
