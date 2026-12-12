"""Research navigation and search must not replace another project's data."""
from pathlib import Path
from tests.test_frontend_requests import run_js


def test_research_modules_load_once_before_main_and_reader_avoids_html_interpolation():
    root = Path("app/static")
    page = (root / "index.html").read_text(encoding="utf-8")
    for name in ("research.js", "research-reader.js", "research-comparison.js", "research-protocols.js"):
        assert page.count(f"/{name}?v=") == 1
        assert page.index(f"/{name}?v=") < page.index("/app.js?v=")
    reader = (root / "research-reader.js").read_text(encoding="utf-8")
    assert "innerHTML" not in reader
    assert "mark" in reader and "showModal()" in reader
    assert "expected_artifact_id" in reader and "/sources/" in reader
    script = (root / "research.js").read_text(encoding="utf-8")
    assert "/search" in script and "/queries" in script and "/index" in script
    assert "ResearchProtocols.mount" in script and "ResearchComparison.mount" in script


def test_pagination_keeps_records_and_links_after_first_200():
    run_js("""
const pages = [];
sandbox.fetch = async url => {
  pages.push(url);
  const offset = Number(url.split("offset=")[1]);
  if (url.includes("/evidence?")) return response(200, {items: Array.from({length: offset ? 1 : 200},
    (_, i) => ({evidence_id: "ev_" + (i+offset)}))});
  if (url.includes("/claims?")) return response(200, {items: [{claim_id: "c", evidence_links:[{evidence_id:"ev_200"}]}]});
  return response(200, {items: []});
};
assert.ok(await vm.runInContext('loadResearchProject("p")',sandbox));
assert.strictEqual(state.research.evidence.length, 201);
assert.strictEqual(state.research.evidence[200].evidence_id, state.research.claims[0].evidence_links[0].evidence_id);
assert.ok(pages.some(url=>url.includes("/evidence?limit=200&offset=200")));
""")


def test_late_failed_import_cannot_show_error_in_next_project():
    run_js("""
const input = {value:"2401.00001v1"}, scope = {value:"abstract"};
sandbox.document.querySelector = s => ({"#research-arxiv-id":input,"#research-import-scope":scope}[s] || null);
vm.runInContext("setResourceFeedback = (kind,msg) => calls.push(kind);", sandbox);
state.research.selectedProjectId = "first";
let finish;
sandbox.fetch = async (url, options) => options?.method === "POST"
  ? new Promise(resolve => {finish=resolve;}) : response(200,{items:[]});
const pending = vm.runInContext('importResearchArxiv()', sandbox);
await vm.runInContext('loadResearchProject("second")',sandbox);
finish(response(409, {detail:"stale"}));
await pending;
assert.strictEqual(state.research.selectedProjectId, "second");
assert.ok(!sandbox.calls.includes("error"));
""")


def test_pending_list_refresh_does_not_undo_newer_user_selection():
    run_js("""
state.research.projects = [{project_id:"A"},{project_id:"B"}];
state.research.selectedProjectId = "A";
let release;
sandbox.fetch = async url => url.includes("projects?") ?
  new Promise(resolve => {release = resolve;}) : response(200,{items:[]});
const refresh = vm.runInContext("loadResearchProjects()",sandbox);
await vm.runInContext('loadResearchProject("B")',sandbox);
release(response(200,{items:[{project_id:"A"}]}));
await refresh;
assert.strictEqual(state.research.selectedProjectId,"B");
""")


def test_switch_blocks_writes_to_old_project_and_resets_embedding_opt_in():
    run_js("""
const input = {value:"2401.00001v1"}, scope = {value:"abstract"};
sandbox.document.querySelector = s => ({"#research-arxiv-id":input,"#research-import-scope":scope}[s] || null);
const root = {inert:false};
Object.assign(state.research,{root, selectedProjectId:"A", semantic:true});
const writes = [], release = [];
sandbox.fetch = async (url, options) => {
  if (options?.method === "POST") {
    writes.push(url);
    return response(409, {detail:"unexpected"});
  }
  return new Promise(resolve => release.push(resolve));
};
const switching = vm.runInContext('loadResearchProject("B")', sandbox);
await vm.runInContext("importResearchArxiv()",sandbox);
assert.deepStrictEqual(writes, []);
assert.ok(root.inert);
release.forEach(done => done(response(200,{items:[]})));
assert.ok(await switching);
assert.strictEqual(state.research.selectedProjectId,"B");
assert.strictEqual(state.research.semantic,false);
""")


def test_only_latest_switch_can_unlock_workspace_on_error():
    run_js("""
const root = {inert:false};
Object.assign(state.research,{root, selectedProjectId:"A"});
const pending = {B:[], C:[]};
sandbox.fetch = async url => new Promise(done => pending[url.includes("/B/") ? "B" : "C"].push(done));
const first = vm.runInContext('loadResearchProject("B")', sandbox);
const last = vm.runInContext('loadResearchProject("C")', sandbox);
pending.B.forEach(done => done(response(200,{items:[]})));
assert.strictEqual(await first,false);
assert.ok(root.inert);
pending.C.forEach(done => done(response(503,{})));
assert.strictEqual(await last,false);
assert.strictEqual(root.inert,false);
assert.strictEqual(state.research.selectedProjectId,"A");
""")


def test_background_refresh_cannot_remount_open_draft_or_reset_execution():
    run_js("""
let mounts = 0;
const content = {replaceChildren() {mounts++;}};
sandbox.document.querySelector = s => ({"#resource-content":content,"#resource-summary":{}}[s] || null);
vm.runInContext('uiState.primaryView = "research"; renderResearchWorkspace = () => {state.research.root={isConnected:true}}',sandbox);
state.executionId = "in-progress";
state.lastExecutionSeq = 8;
vm.runInContext("renderResourceWorkspace(); renderResourceWorkspace()", sandbox);
assert.strictEqual(mounts,1);
assert.strictEqual(state.executionId,"in-progress");
assert.strictEqual(state.lastExecutionSeq,8);
""")


def test_disabled_research_does_not_offer_a_writable_empty_project():
    run_js("""
sandbox.fetch = async () => response(503, {detail:{code:"research_disabled",message:"disabled"}});
await vm.runInContext("loadResearchProjects()", sandbox);
assert.strictEqual(state.research.disabled,true);
sandbox.fetch = async () => response(200, {items:[]});
await vm.runInContext("loadResearchProjects()", sandbox);
assert.strictEqual(state.research.disabled,false);
""")
