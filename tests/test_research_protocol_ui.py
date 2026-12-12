"""Offline Chromium tests for the protocol panel using the production script and CSS."""
import os
from pathlib import Path
import shutil
import subprocess

import pytest


STATIC = Path(__file__).resolve().parents[1] / "app" / "static"


def run_panel(tmp_path, scenario):
    browser = next((found for name in (
        "google-chrome", "chromium", "chromium-browser",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    ) if (found := shutil.which(name))), None)
    if not browser:
        pytest.skip("Chromium browser unavailable")
    js = STATIC / "research-protocols.js"
    css = STATIC / "research-protocols.css"
    assert js.is_file() and css.is_file()
    source = f"""<!doctype html><meta charset="utf-8">
    <link rel="stylesheet" href="{(STATIC / 'style.css').as_uri()}">
    <link rel="stylesheet" href="{css.as_uri()}">
    <main id="panel" style="width:300px"></main>
    <script src="{js.as_uri()}"></script>
    """ + r"""<script>
    const panel = document.getElementById("panel");
    const $ = selector => panel.querySelector(selector);
    const field = name => $('[name="' + name + '"]');
    const click = label => {
      const el = [...panel.querySelectorAll('button')].find(b => b.textContent.trim() === label);
      if (!el || el.disabled) throw Error("missing or disabled " + label);
      el.click();
    };
    const type = (name,value) => {
      const input = field(name);
      input.value = value;
      input.dispatchEvent(new Event("input", {bubbles:true}));
    };
    const tick = () => new Promise(done => setTimeout(done, 10));
    const check = (test, message) => { if (!test) throw Error(message); };
    const validation = {status:"issues_found", budget:{planned_runs:2}, issues:[
      {path:"training.seeds", severity:"error", message:"请填写种子"},
    ]};
    const spec = (revision=1, title="示例实验") => ({
      project_id:"p", experiment_id:"exp_1", revision, created_at:"2026-10-23", spec_hash:"aa".repeat(32),
      draft:{title, algorithm:{name:"PPO",hyperparameters:{gamma:0.91}}, training:{seeds:[2,3]}}, validation
    });
    const requests = [];
    const response = (body,status=200) => ({ok:status < 400, status, json:async()=>body});
    let handle = () => response({items:[]});
    window.fetch = async (url,options={}) => {
      const body = options.body && JSON.parse(options.body);
      requests.push({url,body});
      return handle(url,body);
    };
    let opened = null;
    const mount = (projectId="p") => ResearchProtocols.mount(panel, {
      projectId, base:"/api/research/projects/" + projectId, isCurrent:()=>true, openEvidence:id=>{opened=id;},
    });
    (async()=>{
    """ + scenario + """
    check(panel.scrollWidth <= panel.clientWidth + 1, "overflow at 300px");
    document.body.textContent = "PANEL_PASSED";
    })().catch(error => { document.body.textContent = "PANEL_FAILED " + error.stack; });
    </script>"""
    page = tmp_path / "panel.html"
    page.write_text(source, encoding="utf-8")
    args = [browser, "--headless", "--disable-gpu", "--no-first-run", "--disable-background-networking",
            f"--user-data-dir={tmp_path / 'profile'}", "--virtual-time-budget=2000", "--dump-dom", page.as_uri()]
    if hasattr(os, "getuid") and os.getuid() == 0:
        args.insert(1, "--no-sandbox")
    result = subprocess.run(args, capture_output=True, encoding="utf-8", errors="replace", timeout=30,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert result.returncode == 0, result.stderr
    assert "<body>PANEL_PASSED</body>" in result.stdout, result.stdout[-1400:]


def test_draft_round_trip_validation_create_and_revision(tmp_path):
    run_panel(tmp_path, """
    handle = (url,body) => {
      if (url.endsWith("/protocols/validate")) return response(validation);
      if (url.endsWith("/experiments")) return response({...spec(),draft:body},201);
      if (url.endsWith("/revisions")) return response({...spec(2),draft:body.draft},201);
      return response({items:[]});
    };
    await mount();
    type("title","新实验"); type("training.seeds","1，2, 3");
    click("完整 JSON");
    const draft = JSON.parse(field("json").value);
    check(draft.training.seeds.join(",")==="1,2,3","typed seeds");
    type("json","{");
    click("静态检查"); await tick();
    check(field("json").value === "{" && requests.length === 1,"invalid JSON preserved");
    draft.algorithm = {name:"DQN",hyperparameters:{gamma:0.98}};
    type("json",JSON.stringify(draft)); click("常用字段");
    check(field("algorithm.name").value === "DQN","advanced to basic");
    click("静态检查"); await tick();
    check(panel.textContent.includes("请填写种子"), "issues shown");
    click("创建协议"); await tick();
    check(requests.at(-1).body.algorithm.hyperparameters.gamma===0.98,"advanced fields retained");
    type("title","新版本"); click("保存新版本"); await tick();
    const {url,body}=requests.at(-1);
    check(url.endsWith("/experiments/exp_1/revisions") && body.expected_revision===1,"CAS revision");
    check(body.draft.title==="新版本" && body.draft.algorithm.hyperparameters.gamma===0.98,"full revision");
    """)


def test_late_project_response_remount_and_conflict_preserve_edits(tmp_path):
    run_panel(tmp_path, """
    let release;
    let latest=1;
    handle = (url,body) => {
      if (url.includes("/old/")) return new Promise(resolve=>{release=resolve;});
      if (url.includes("/other/")) return response({items:[]});
      if (body) {latest=2;return response({detail:{code:"research_conflict",message:"版本已变化"}},409);}
      return response({items:[spec(latest)]});
    };
    const old=mount("old"); await mount();
    type("title","保留的输入");
    release(response({items:[]})); await old;
    check(field("title").value==="保留的输入","late list response");
    click("保存新版本"); await tick();
    check(panel.textContent.includes("版本已") && field("title").value==="保留的输入","conflict");
    await mount("other"); check(!field("title").value,"project isolation");
    await mount(); check(field("title").value==="保留的输入","remount");
    check(requests.filter(r=>r.body).length===1,"no automatic resubmit");
    click("已核对，以本地内容修订 v2");
    click("保存新版本"); await tick();
    check(requests.filter(r=>r.body).at(-1).body.expected_revision===2,"explicit rebase");
    """)


def test_advanced_editor_accepts_paste_into_empty_project_and_restores_invalid_text(tmp_path):
    run_panel(tmp_path, """
    await mount();
    click("完整 JSON");
    type("json", "{draft:");
    await mount("other");
    await mount();
    check(field("json").value==="{draft:", "invalid text retained");
    type("json", JSON.stringify({title:"导入",algorithm:{name:"DQN"}}));
    click("常用字段");
    check(field("title").value==="导入", "pasted draft");
    """)


def test_history_diff_checklist_and_untrusted_text(tmp_path):
    run_panel(tmp_path, """
    const untrusted = '<img src="invalid" onerror="window.injection=true">';
    handle = url => {
      if (url.includes("/diff?")) return response({changes:[{path:"/title",before:"旧",after:untrusted}]});
      if (url.endsWith("/checklist")) return response({project_id:"p",experiment_id:"exp_1",revision:1,latest_sequence:1,protocol_integrity_issues:[],stages:[
        {step_id:"protocol", label:"协议准备",status:"blocked",sequence:1,reported_outcome:"unknown",
         blocking_issues:["缺少依赖锁"],next_actions:["补齐文件"],result:{summary:untrusted,evidence_ids:["ev_1"]}},
      ]});
      if (url.includes("/steps?")) return response({items:[
        {sequence:1,step_id:"protocol",status:"blocked",summary:"既往记录",evidence_ids:["ev_2"]},
      ]});
      if (url.endsWith("/revisions/1")) return response(spec(1,"历史草稿"));
      return response({items:[spec(2)]});
    };
    await mount(); type("title","还没保存");
    click("版本与差异"); await tick();
    click("比较差异"); await tick();
    check(requests.some(r => r.url.includes("/diff?from_revision=1&to_revision=2")), "diff revisions");
    check(panel.textContent.includes(untrusted) && !$("img"), "unsafe diff");
    click("上一版"); await tick();
    check(panel.textContent.includes("历史草稿"), "revision loaded");
    click("复现清单"); await tick();
    check(requests.at(-1).url.endsWith("/revisions/1/checklist"), "checklist bound to selected version");
    check(panel.textContent.includes("缺少依赖锁") && panel.textContent.includes("补齐文件"),"blocked actions");
    check(!$("img") && !window.injection && panel.textContent.includes("待核验"),"untrusted stage details");
    click("ev_1"); check(opened==="ev_1","source reader");
    [...panel.querySelectorAll("summary")].find(s=>s.textContent.includes("交接历史")).click(); await tick();
    check(panel.textContent.includes("既往记录"),"historical handoff");
    click("ev_2"); check(opened==="ev_2","historical source");
    click("编辑草稿"); check(field("title").value==="还没保存","edit survives navigation");
    """)
