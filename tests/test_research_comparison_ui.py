"""Exercise selection, provenance and CSV download without a network or a DOM dependency."""
import csv
import io
import json
from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]
HARNESS = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
let blob, download, current = true;
const opened = [];
class Element {
  constructor(tag) {
    this.tag = tag; this.children = []; this.events = {}; this.value = '';
    this.text = ''; this.dataset = {};
  }
  append(...nodes) { nodes.forEach(n => { n.parentNode = this; this.children.push(n); }); }
  replaceChildren(...nodes) {
    this.children.forEach(n => n.parentNode = null); this.children = []; this.append(...nodes);
  }
  set textContent(t) { this.text = String(t); this.replaceChildren(); }
  get textContent() { return this.text + this.children.map(n => n.textContent).join(' '); }
  set innerHTML(v) { throw Error('Unsafe HTML'); }
  setAttribute(k, v) { this[k] = v; }
  addEventListener(k, fn) { this.events[k] = fn; }
  click() { if (this.tag === 'a') download = this.download; else this.events.click?.(); }
}
const sandbox = {
  window: {}, document: {createElement: tag => new Element(tag)},
  Blob: class { constructor(parts) { this.content = parts.join(''); } },
  URL: {createObjectURL: b => {blob = b; return 'blob:local';}, revokeObjectURL: () => {}},
  setTimeout: fn => fn()
};
vm.runInNewContext(fs.readFileSync('app/static/research-comparison.js', 'utf8'), sandbox);
const container = new Element('div');
const tree = e => [e, ...e.children.flatMap(tree)];
const find = fn => tree(container).find(fn);
const all = tag => tree(container).filter(n => n.tag === tag);
const checkboxes = () => all('input').filter(n => n.type === 'checkbox');
const choose = (i, checked = true) => {
  const el = checkboxes()[i];
  assert.ok(el && !el.disabled);
  el.checked = checked; el.events.change();
};
const csvButton = () => find(n => n.tag === 'button' && n.textContent.includes('CSV'));
const paper = (id, title) => ({
  paper_version_id: id, source_id: '2401.00000', source: 'arxiv', version: id, title,
  project_id: 'p', authors: ['Lin'], read_pages: [], read_scope: 'metadata',
});
const data = {
  projectId: 'p', base: '/api/research/projects/p',
  papers: [
    {...paper('v1', '=SUM(1,2)'), authors:['+author'], content_scope: 'full_text',
     artifact_id: 'pdf', abstract_artifact_id: 'abs', read_scope:'selected_pages',
     read_pages:[2, 4], unattributed_read_pages:[1]},
    paper('v2', '<img src=x onerror=alert(1)>'), paper('v3', 'Hidden choice'),
    paper('v4', 'Fourth'), paper('v5', 'Last choice'),
    {...paper('v6', 'Foreign paper'), project_id:'other'},
  ],
  evidence: [
    {project_id:'p', evidence_id:'a', paper_version_id:'v1', artifact_id:'abs',
     page_kind:'text_document', page:1, quote:'-old abstract', artifact_sha256:'old-hash'},
    {project_id:'p', evidence_id:'b', paper_version_id:'v1', artifact_id:'pdf',
     page_kind:'pdf_page', page:2, quote:'quoted, "words"\nnext', artifact_sha256:'pdf-hash'},
    {project_id:'p', evidence_id:'c', paper_version_id:'v1', artifact_id:'pdf',
     page_kind:'pdf_page', page:4, quote:'unlinked', artifact_sha256:'pdf-hash'},
    {project_id:'other', evidence_id:'d', paper_version_id:'v1', quote:'foreign excerpt'},
  ],
  claims: [
    {project_id:'p', claim_id:'x', text:'  @formula', verification_status:'unverified',
     evidence_links:[{evidence_id:'a',relation:'supports'},{evidence_id:'b',relation:'refutes'}]},
    {project_id:'p', claim_id:'y', text:'Context', verification_status:'unverified',
     evidence_links:[{evidence_id:'b',relation:'background'}]},
    {project_id:'other', claim_id:'z', text:'foreign claim', evidence_links:[{evidence_id:'a',relation:'supports'}]},
  ],
  isCurrent: () => current, openEvidence: id => opened.push(id),
};
const mount = () => sandbox.window.ResearchComparison.mount(container, data);
mount();
"""


def run(body):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js unavailable")
    result = subprocess.run([node, "-"], input=HARNESS + body, cwd=ROOT,
                            text=True, encoding="utf-8", capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr
    return result.stdout


def test_comparison_filters_and_limits_checked_versions_without_losing_selection():
    run("""
    assert.equal(checkboxes().length, 5);
    choose(0);
    assert.ok(csvButton().disabled);
    const search = find(n => n.type === 'search');
    search.value = 'LAST'; search.events.input();
    assert.ok(checkboxes()[0].parentNode.hidden && !checkboxes()[4].parentNode.hidden);
    choose(4);
    assert.equal(all('table').length, 1);
    assert.match(all('table')[0].textContent, /Last choice/);
    assert.match(all('table')[0].textContent, /=SUM/);
    search.value = ''; search.events.input();
    choose(1); choose(2);
    assert.ok(checkboxes()[3].disabled);
    choose(2, false);
    assert.ok(!checkboxes()[3].disabled);
    """)


def test_comparison_preserves_abstract_and_pdf_links_and_disables_stale_actions():
    run("""
    choose(0); choose(1);
    const table = all('table')[0];
    for (const word of ['待核验','支持','反驳','背景','摘要','PDF','待确认','未关联','仅元数据','<img']) {
      assert.ok(table.textContent.includes(word), word + ' missing');
    }
    assert.ok(!container.textContent.includes('foreign'));
    const actions = tree(table).filter(n => n.tag === 'button');
    actions.forEach(b => b.click());
    assert.deepEqual([...new Set(opened)].sort(), ['a','b','c']);
    current = false;
    const before = opened.length;
    actions[0].click(); csvButton().click();
    assert.equal(opened.length, before);
    assert.equal(blob, undefined);
    """)


def test_project_change_drops_selections_and_old_event_handlers():
    run("""
    choose(0); choose(1);
    const oldDownload = csvButton();
    const oldSource = tree(all('table')[0]).find(n => n.tag === 'button');
    data.projectId = 'other'; mount();
    assert.equal(checkboxes().length, 1);
    assert.equal(all('table').length, 0);
    assert.ok(csvButton().disabled && !checkboxes()[0].checked);
    oldSource.click(); oldDownload.click();
    assert.equal(opened.length, 0);
    assert.equal(blob, undefined);
    data.projectId = 'empty'; mount();
    assert.equal(checkboxes().length, 0);
    assert.match(container.textContent, /至少两个/);
    """)


def test_reopening_same_project_keeps_only_selections_still_available():
    run("""
    choose(0); choose(1);
    const search = find(n => n.type === 'search');
    search.value = 'Last'; search.events.input();
    mount();
    assert.equal(find(n => n.type === 'search').value, 'Last');
    assert.ok(checkboxes()[0].checked && checkboxes()[0].parentNode.hidden);
    assert.equal(all('table').length, 1);
    data.papers.shift(); mount();
    assert.equal(all('table').length, 0);
    assert.ok(checkboxes()[0].checked && csvButton().disabled);
    """)


def test_selected_export_has_independent_relation_rows_and_safe_csv_cells():
    raw = run("""
    choose(0); choose(1); csvButton().click();
    assert.ok(download.endsWith('.csv'));
    console.log(JSON.stringify(blob.content));
    """)
    rows = list(csv.DictReader(io.StringIO(json.loads(raw).lstrip("\ufeff"))))
    assert {r["paper_version_id"] for r in rows} == {"v1", "v2"}
    assert {(r["evidence_id"], r["relation"]) for r in rows} == {
        ("a", "supports"), ("b", "refutes"), ("b", "background"), ("c", ""), ("", ""),
    }
    assert all(r["title"] == "'=SUM(1,2)" and r["authors"] == "'+author"
               for r in rows if r["paper_version_id"] == "v1")
    assert all(r["claim"] == "'  @formula" for r in rows if r["claim_id"] == "x")
    assert next(r for r in rows if r["evidence_id"] == "a")["quote"] == "'-old abstract"
    assert next(r for r in rows if r["evidence_id"] == "b")["quote"] == 'quoted, "words"\nnext'
    assert "foreign" not in raw and "Hidden choice" not in raw
