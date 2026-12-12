"use strict";

function researchErrorMessage(data, status) {
  if (typeof data?.detail === "string") return data.detail;
  if (typeof data?.detail?.message === "string") return data.detail.message;
  return "HTTP " + String(status);
}

function renderResearchSidebar() {
  const list = $("#research-project-list");
  const count = $("#research-project-count");
  if (!list || !count) return;
  const research = state.research;
  count.textContent = String(research.projects.length);
  list.replaceChildren();
  research.projects.forEach((project) => {
    const item = document.createElement("li");
    const button = document.createElement("button");
    button.type = "button";
    button.className = "research-project-button";
    button.classList.toggle("active", project.project_id === research.selectedProjectId);
    button.setAttribute("aria-pressed", String(project.project_id === research.selectedProjectId));
    const title = document.createElement("strong");
    title.textContent = project.title;
    const question = document.createElement("span");
    question.textContent = project.question;
    button.append(title, question);
    button.addEventListener("click", () => void loadResearchProject(project.project_id));
    item.appendChild(button);
    list.appendChild(item);
  });
  if (!research.projects.length) {
    const empty = document.createElement("li");
    empty.className = "resource-empty";
    empty.textContent = "尚无项目，请在工作区新建。";
    list.appendChild(empty);
  }
}

function createResearchImportForm() {
  const form = document.createElement("form");
  form.className = "research-import-form";
  form.innerHTML = `
    <div><p class="eyebrow">Versioned import</p><strong>导入精确 arXiv 版本</strong><span>填写含版本号的 ID，导入摘要或完整 PDF。</span></div>
    <label><span>arXiv ID</span><input id="research-arxiv-id" name="arxiv_id" type="text" placeholder="1707.06347v2" autocomplete="off" required></label>
    <label><span>资料范围</span><select id="research-import-scope" name="scope"><option value="abstract">摘要快照</option><option value="full_text">完整 PDF</option></select></label>
    <button class="resource-primary-action" type="submit">导入</button>
  `;
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    void importResearchArxiv();
  });
  return form;
}

async function importResearchArxiv() {
  const input = $("#research-arxiv-id");
  const scope = $("#research-import-scope");
  const projectId = state.research.selectedProjectId;
  if (!input || input.disabled || !scope || !projectId || state.research.switching) return false;
  const version = state.research.projectLoadVersion;
  const current = () => version === state.research.projectLoadVersion
    && projectId === state.research.selectedProjectId;
  const arxivId = input.value.trim();
  if (!arxivId) {
    setResourceFeedback("error", "请输入带 vN 的精确 arXiv ID。");
    return false;
  }
  input.disabled = scope.disabled = true;
  try {
    const suffix = scope.value === "full_text" ? "/full-text" : "";
    const response = await fetch(
      `/api/research/projects/${encodeURIComponent(projectId)}/papers/import/arxiv${suffix}`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ arxiv_id: arxivId }),
      },
    );
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(researchErrorMessage(data, response.status));
    if (!current()) return false;
    input.value = "";
    const refreshed = await loadResearchProject(projectId);
    if (version + 1 !== state.research.projectLoadVersion ||
        projectId !== state.research.selectedProjectId) return false;
    setResourceFeedback(refreshed ? "success" : "error", refreshed
      ? `已导入 ${arxivId}，项目资料已刷新。`
      : `已导入 ${arxivId}，但项目资料刷新失败。`);
    return refreshed;
  } catch (error) {
    if (current()) setResourceFeedback("error", "导入失败；ID 已保留，可直接重试：" + error.message);
    return false;
  } finally {
    input.disabled = scope.disabled = false;
  }
}

function createResearchState() {
  return {
    projects: [], selectedProjectId: null, papers: [], evidence: [], claims: [], indexes: [],
    indexing: new Set(), indexRows: new Map(),
    projectListVersion: 0, projectLoadVersion: 0, view: "library", root: null,
    query: "", result: null, history: [], reader: null, loading: true, switching: false, semantic: false, disabled: false,
  };
}

function leaveResearch() {
  const r = state.research;
  r.projectListVersion++;
  r.projectLoadVersion++;
  r.switching = false;
  r.reader?.close();
  r.root = null;
  r.indexRows.clear();
  setResourceFeedback("", "");
}

function researchNode(tag, text, className) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = text;
  return node;
}

function researchButton(label, fn, primary = false) {
  const button = researchNode("button", label, primary ? "resource-primary-action" : "rs-button");
  button.type = "button";
  button.addEventListener("click", fn);
  return button;
}

function researchBase(projectId) {
  return "/api/research/projects/" + encodeURIComponent(projectId);
}

async function researchFetch(url, body) {
  const options = body === undefined ? {cache: "no-store"} : {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body),
  };
  const response = await fetch(url, options);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(researchErrorMessage(data, response.status));
    error.code = data?.detail?.code;
    throw error;
  }
  return data;
}

// Read all pages before committing a new selection so cross-page links are complete.
async function researchPages(path, current) {
  const items = [];
  for (let offset = 0; current(); offset += 200) {
    const page = await researchFetch(path + "?limit=200&offset=" + offset);
    if (!Array.isArray(page.items)) throw new Error("科研列表格式无效");
    items.push(...page.items);
    if (page.items.length < 200 || items.length >= page.total) break;
  }
  return items;
}

function redrawResearch() {
  state.research.root = null;
  renderResourceWorkspace();
}

async function loadResearchProjects() {
  const r = state.research;
  const version = ++r.projectListVersion;
  const selection = r.projectLoadVersion;
  const current = () => version === r.projectListVersion && selection === r.projectLoadVersion;
  const refresh = $("#refresh-research-projects");
  if (refresh) refresh.disabled = true;
  try {
    const projects = await researchPages("/api/research/projects", current);
    if (!current()) return false;
    r.disabled = false;
    if (!projects.length) {
      Object.assign(r, {projects, selectedProjectId: null, papers: [], evidence: [], claims: [],
        indexes: [], query: "", result: null, history: [], loading: false, semantic: false});
      renderResearchSidebar();
      redrawResearch();
      setResourceFeedback("", "");
      return true;
    }
    const preferred = projects.find(p => p.project_id === r.selectedProjectId) || projects[0];
    const previous = r.projects;
    r.projects = projects;
    const loaded = await loadResearchProject(preferred.project_id);
    if (!loaded && selection + 1 === r.projectLoadVersion && version === r.projectListVersion) {
      r.projects = previous;
      renderResearchSidebar();
    }
    return loaded;
  } catch (error) {
    if (current()) {
      r.loading = false;
      if (error.code === "research_disabled") r.disabled = true;
      if (!r.selectedProjectId || r.disabled) redrawResearch();
      setResourceFeedback("error", "科研项目读取失败：" + error.message);
    }
    return false;
  } finally {
    if (refresh && version === r.projectListVersion) refresh.disabled = false;
  }
}

async function loadResearchProject(projectId) {
  const r = state.research;
  const version = ++r.projectLoadVersion;
  const current = () => version === r.projectLoadVersion;
  const base = researchBase(projectId);
  // Keep the sidebar available for a newer selection, but freeze the old project's forms.
  r.switching = true;
  if (r.root) r.root.inert = true;
  r.reader?.close();
  try {
    const [papers, evidence, claims, indexes, history] = await Promise.all([
      ...["papers", "evidence", "claims", "indexes"].map(key => researchPages(base + "/" + key, current)),
      researchFetch(base + "/queries?limit=20&offset=0"),
    ]);
    if (!current()) return false;
    if (r.selectedProjectId !== projectId) Object.assign(r, {view: "library", query: "", semantic: false});
    Object.assign(r, {selectedProjectId: projectId, papers, evidence, claims, indexes, indexing: new Set(),
      history: history.items || [], result: null, loading: false});
    renderResearchSidebar();
    redrawResearch();
    setResourceFeedback("", "");
    return true;
  } catch (error) {
    if (current()) {
      r.loading = false;
      if (!r.selectedProjectId) redrawResearch();
      setResourceFeedback("error", "项目资料读取失败，已保留当前项目：" + error.message);
    }
    return false;
  } finally {
    if (current()) {
      r.switching = false;
      if (r.root) r.root.inert = false;
    }
  }
}

function createProjectForm(open) {
  const details = researchNode("details", null, "rs-create");
  details.open = open;
  details.append(researchNode("summary", "＋ 新建项目"));
  const form = researchNode("form");
  const title = researchNode("input");
  const question = researchNode("textarea");
  for (const [field, label, limit] of [[title, "项目名称", 500], [question, "研究问题", 4000]]) {
    field.placeholder = label;
    field.setAttribute("aria-label", label);
    field.maxLength = limit;
    field.required = true;
    form.append(field);
  }
  const submit = researchNode("button", "创建项目", "resource-primary-action");
  form.append(submit);
  form.onsubmit = async event => {
    event.preventDefault();
    if (submit.disabled) return;
    submit.disabled = true;
    const r = state.research, version = r.projectLoadVersion;
    if (!title.value.trim() || !question.value.trim()) {
      setResourceFeedback("error", "请填写项目名称和研究问题。");
      submit.disabled = false;
      return;
    }
    try {
      const project = await researchFetch("/api/research/projects", {
        title: title.value.trim(), question: question.value.trim(),
      });
      if (!details.isConnected || version !== r.projectLoadVersion) return;
      r.projects.push(project);
      renderResearchSidebar();
      await loadResearchProject(project.project_id);
    } catch (error) {
      if (details.isConnected) setResourceFeedback("error", error.message);
    } finally {
      submit.disabled = false;
    }
  };
  details.append(form);
  return details;
}

function updateResearchSummary(summary = $("#resource-summary")) {
  const r = state.research;
  summary.textContent = [r.papers.length + " 个论文版本", r.evidence.length + " 条证据",
    r.claims.length + " 条待核验主张", r.indexes.length + " 份已索引"].join("  ·  ");
}

function renderResearchWorkspace(summary, content) {
  const r = state.research;
  r.indexRows.clear();
  const projectId = r.selectedProjectId;
  const project = r.projects.find(item => item.project_id === projectId);
  const root = researchNode("div", null, "rs-root");
  root.inert = r.switching;
  const heading = $("#resource-workspace-title");
  const description = $("#resource-workspace-description");
  r.root = root;
  content.append(root);
  heading.textContent = project?.title || "科研工作台";
  description.textContent = project?.question || "创建项目，整理文献、证据和实验协议。";
  if (r.disabled) {
    heading.textContent = "科研工作台";
    description.textContent = "在 .env 中设置 RESEARCH_ENABLED=true 并重启 API。";
    summary.textContent = "科研功能尚未启用";
    root.append(researchButton("重新连接", () => void loadResearchProjects()));
    return;
  }
  if (!project) {
    summary.textContent = r.loading ? "正在读取项目…" : "请选择或创建项目";
    if (!r.loading) root.append(createProjectForm(true));
    return;
  }
  updateResearchSummary(summary);
  const base = researchBase(projectId);
  const tools = researchNode("div", null, "rs-tools");
  const select = researchNode("select");
  select.setAttribute("aria-label", "切换研究项目");
  for (const item of r.projects) select.append(new Option(item.title, item.project_id));
  select.value = projectId;
  select.onchange = async () => {
    if (!await loadResearchProject(select.value)) select.value = state.research.selectedProjectId;
  };
  tools.append(select, createProjectForm(false));
  const exports = researchNode("div", null, "rs-exports");
  for (const [label, path, file] of [["比较 CSV", "/exports/comparison.csv", "comparison.csv"],
    ["BibTeX", "/exports/references.bib", "references.bib"], ["证据报告", "/report", "evidence.md"]]) {
    const a = researchNode("a", label);
    a.href = base + path;
    a.download = file;
    exports.append(a);
  }
  tools.append(exports);
  const nav = researchNode("nav", null, "rs-tabs");
  nav.setAttribute("aria-label", "科研工作区");
  for (const [view, text] of [["library","文献库"], ["search","检索"], ["evidence","主张与证据"],
    ["compare","论文对比"], ["protocols","实验协议"]]) {
    const tab = researchButton(text, () => {
      if (r.view === view) return;
      r.view = view;
      setResourceFeedback("", "");
      redrawResearch();
      $("#resource-content .rs-tabs [aria-current=page]")?.focus({preventScroll:true});
    });
    if (view === r.view) tab.setAttribute("aria-current", "page");
    nav.append(tab);
  }
  const panel = researchNode("div", null, "rs-panel");
  root.append(tools, nav, panel);
  const isCurrent = () => r.root === root && root.isConnected && r.selectedProjectId === projectId;
  const ctx = {projectId, base, isCurrent, papers:r.papers, evidence:r.evidence, claims:r.claims,
    openEvidence: id => ResearchReader.open(ctx, {kind:"evidence", id})};
  if (r.view === "protocols") {
    void Promise.resolve(ResearchProtocols.mount(panel, ctx)).catch(error => {
      if (isCurrent()) setResourceFeedback("error", error.message);
    });
  } else if (r.view === "compare") ResearchComparison.mount(panel, ctx);
  else if (r.view === "search") renderResearchSearch(panel, ctx);
  else if (r.view === "evidence") renderResearchEvidence(panel, ctx);
  else renderResearchLibrary(panel, ctx);
}

function renderResearchLibrary(panel, ctx) {
  const r = state.research;
  const details = researchNode("details", null, "rs-import");
  details.open = !r.papers.length;
  details.append(researchNode("summary", "＋ 导入文献"), createResearchImportForm());
  panel.append(details);
  const counts = new Map();
  for (const span of r.evidence) counts.set(span.paper_version_id, (counts.get(span.paper_version_id) || 0) + 1);
  const indexes = new Map(r.indexes.map(i => [i.paper_version_id, i]));
  const list = researchNode("div", null, "rs-list");
  panel.append(list);
  if (!r.papers.length) list.append(researchNode("p", "还没有文献。可以导入上方的版本，或从「检索」查找 arXiv 论文。", "resource-empty"));
  for (const paper of r.papers) {
    const id = paper.paper_version_id;
    let index = indexes.get(id);
    const card = researchNode("article", null, "rs-row");
    const meta = researchNode("div", null, "rs-meta");
    const scope = {full_text:"全文", abstract:"摘要", notes:"笔记"}[paper.content_scope] || "元数据";
    meta.append(researchNode("span", scope, "rs-badge"), researchNode("span", paper.source + " · " + paper.source_id + " " + paper.version),
      researchNode("span", (counts.get(id) || 0) + " 条证据"));
    card.append(meta, researchNode("h3", paper.title), researchNode("span", paper.authors.join("、") || "未登记作者", "rs-muted"));
    const bar = researchNode("div", null, "rs-actions");
    const coverage = paper.read_pages.length ? "已读 " + paper.read_pages.length + " 页" : "未读";
    const info = researchNode("span", coverage, "rs-muted");
    bar.append(info);
    if (paper.content_scope === "full_text") {
      const build = researchButton("", async () => {
        const pending = r.indexing;
        if (r.switching || !ctx.isCurrent() || pending.has(id)) return;
        pending.add(id);
        refresh(index);
        const active = () => pending === r.indexing && ctx.projectId === r.selectedProjectId && r.root?.isConnected;
        try {
          const report = await researchFetch(ctx.base + "/papers/" + encodeURIComponent(id) + "/index" + (index ? "?rebuild=true" : ""), {});
          if (!active()) return;
          r.indexes = r.indexes.filter(item => item.paper_version_id !== id).concat(report);
          r.result = null;
          updateResearchSummary();
          if (r.view === "library") setResourceFeedback("success", "已索引 " + report.indexed_pages + "/" + report.page_count + " 页，共 " + report.chunk_count + " 个片段。");
        } catch (error) {
          if (active()) setResourceFeedback("error", error.message);
        } finally {
          pending.delete(id);
          if (active()) r.indexRows.get(id)?.(r.indexes.find(item => item.paper_version_id === id));
        }
      });
      // Update only this version, including when the library was reopened mid-request.
      function refresh(report) {
        index = report;
        info.textContent = coverage + (index ? "  ·  已索引 " + index.indexed_pages + "/" + index.page_count + " 页" : "");
        build.disabled = r.indexing.has(id);
        build.textContent = build.disabled ? "索引中…" : index ? "重建索引" : "索引全文";
      }
      r.indexRows.set(id, refresh);
      refresh(index);
      bar.append(build);
    }
    if (paper.artifact_id) bar.append(researchButton("阅读原文", () => ResearchReader.open(ctx, {paper})));
    if (paper.source === "arxiv" && paper.content_scope === "abstract") {
      bar.append(researchButton("导入 PDF", () => prepareResearchImport(paper.source_id + paper.version, "full_text")));
    }
    card.append(bar);
    list.append(card);
  }
}

function prepareResearchImport(id, scope) {
  const r = state.research;
  if (r.view !== "library") {
    r.view = "library";
    redrawResearch();
  }
  $(".rs-import").open = true;
  $("#research-arxiv-id").value = id;
  $("#research-import-scope").value = scope;
  $("#research-arxiv-id").focus();
}

function renderResearchEvidence(panel, ctx) {
  const r = state.research;
  const byId = new Map(r.evidence.map(span => [span.evidence_id, span]));
  const linked = new Set();
  const add = (card, span, relation) => {
    if (!span) {
      card.append(researchNode("span", "关联证据暂不可用", "rs-muted"));
      return;
    }
    const paper = r.papers.find(p => p.paper_version_id === span.paper_version_id);
    const kind = span.page_kind === "pdf_page" ? "PDF 第 " + span.page + " 页" : "文本快照";
    const label = {supports:"支持",refutes:"反驳",background:"背景"}[relation] || "独立证据";
    card.append(researchNode("blockquote", span.quote, "research-evidence-quote"),
      researchNode("span", [label, paper?.title, paper?.version, kind].filter(Boolean).join(" · "), "rs-muted"),
      researchButton("定位原文", () => ctx.openEvidence(span.evidence_id)));
  };
  for (const claim of r.claims) {
    const card = researchNode("article", null, "rs-row");
    card.append(researchNode("span", "待核验 · " + ({fact:"事实",inference:"推断",hypothesis:"假设"}[claim.kind] || claim.kind), "rs-badge"),
      researchNode("h3", claim.text));
    if (!claim.evidence_links.length) card.append(researchNode("span", "尚未关联证据", "rs-muted"));
    for (const link of claim.evidence_links) {
      linked.add(link.evidence_id);
      add(card, byId.get(link.evidence_id), link.relation);
    }
    panel.append(card);
  }
  for (const span of r.evidence) {
    if (linked.has(span.evidence_id)) continue;
    const card = researchNode("article", null, "rs-row");
    add(card, span);
    panel.append(card);
  }
  if (!panel.childElementCount) panel.append(researchNode("p", "从文献库打开原文，选取段落即可保存证据和主张。", "resource-empty"));
}

function renderResearchSearch(panel, ctx) {
  const r = state.research;
  const form = researchNode("form", null, "rs-search");
  const scope = researchNode("select");
  scope.setAttribute("aria-label", "检索范围");
  scope.append(new Option("项目内", "project"), new Option("arXiv 在线", "arxiv"));
  const input = researchNode("input");
  input.type = "search";
  input.maxLength = 500;
  input.required = true;
  input.placeholder = "搜索已索引的全文、论文、证据或主张";
  input.setAttribute("aria-label", "检索内容");
  input.value = r.query;
  const submit = researchNode("button", "检索", "resource-primary-action");
  const semantic = researchNode("input");
  semantic.type = "checkbox";
  semantic.checked = r.semantic ?? false;
  const options = researchNode("label", null, "rs-muted");
  options.append(semantic, " 启用语义排序（使用配置的嵌入服务）");
  const history = researchNode("div", null, "rs-history");
  const results = researchNode("section", null, "rs-list");
  const feedback = researchNode("p", null, "rs-muted");
  feedback.setAttribute("role", "status");
  form.append(scope, input, submit, options);
  panel.append(form, history, feedback, results);
  let seq = 0;
  function display(data, online) {
    results.replaceChildren();
    const modes = {hybrid:"混合排序", lexical:"关键词", lexical_fallback:"嵌入服务不可用，已按关键词排序"};
    const facts = [online ? "arXiv" : modes[data.mode], "返回 " + data.items.length + " 条"];
    if (!online && data.coverage) {
      facts.push("全文索引覆盖 " + data.coverage.indexed_papers + " 份资料");
      if (data.coverage.semantic_truncated) facts.push("语义候选 " + data.coverage.semantic_candidates + " 条");
    }
    feedback.textContent = facts.concat(data.warnings || []).join(" · ");
    const labels = {papers:"论文", chunks:"全文", evidence:"证据", claims:"主张"};
    for (const hit of data.items) {
      const card = researchNode("article", null, "rs-row");
      const metadata = online ? hit.arxiv_id : [labels[hit.resource], hit.page && "第 " + hit.page + " 页",
        "相关度 " + Number(hit.score).toFixed(2)].filter(Boolean).join(" · ");
      card.append(researchNode("span", metadata, "rs-badge"),
        researchNode("h3", hit.title), researchNode("p", online ? hit.abstract : hit.snippet));
      if (online) {
        card.append(researchButton("选择此版本", () => prepareResearchImport(hit.arxiv_id, "abstract")));
      } else if (["chunks", "evidence"].includes(hit.resource)) {
        card.append(researchButton("定位原文", () => ResearchReader.open(ctx, {kind:hit.resource, id:hit.record_id})));
      } else if (hit.resource === "papers") {
        const paper = r.papers.find(p => p.paper_version_id === hit.record_id);
        if (paper?.artifact_id) card.append(researchButton("阅读原文", () => ResearchReader.open(ctx, {paper})));
      } else if (hit.resource === "claims") {
        const claim = r.claims.find(c => c.claim_id === hit.record_id);
        for (const [i, link] of (claim?.evidence_links || []).entries()) {
          card.append(researchButton("来源 " + (i + 1), () => ctx.openEvidence(link.evidence_id)));
        }
      }
      results.append(card);
    }
  }
  function showHistory() {
    history.replaceChildren();
    if (!r.history.length) return;
    history.append(researchNode("span", "最近查询", "rs-muted"));
    for (const item of r.history.slice(0, 6)) {
      const button = researchButton(item.query, () => {
        input.value = item.query;
        semantic.checked = item.semantic;
        input.focus();
      });
      button.title = "填入查询 · " + item.query;
      history.append(button);
    }
  }
  showHistory();
  if (r.result) display(r.result, false);
  else feedback.textContent = "先在文献库为 PDF 建立索引。未索引的正文不会参与检索。";
  scope.onchange = () => {
    seq++;
    const online = scope.value === "arxiv";
    history.hidden = options.hidden = online;
    input.placeholder = online ? "输入论文主题、标题或作者" : "搜索项目内的资料";
    results.replaceChildren();
    feedback.textContent = online ? "只将本次输入的检索词发送至 arXiv。" : "范围包括项目信息、已索引正文、证据和主张。";
    submit.disabled = false;
  };
  form.onsubmit = async event => {
    event.preventDefault();
    const query = input.value.trim(), online = scope.value === "arxiv", version = ++seq;
    if (!query) return;
    const active = () => ctx.isCurrent() && version === seq;
    submit.disabled = true;
    feedback.textContent = "正在检索…";
    results.replaceChildren();
    try {
      const data = online
        ? await researchFetch("/api/research/literature/arxiv/search?query=" + encodeURIComponent(query))
        : await researchFetch(ctx.base + "/search", {query, semantic:semantic.checked,
          resources:["papers","evidence","claims","chunks"], limit:30});
      if (!active()) return;
      if (!online) {
        r.query = query;
        r.result = data;
        r.semantic = semantic.checked;
        r.history = [{query, semantic:r.semantic}, ...r.history.filter(q => q.query !== query)].slice(0,20);
        showHistory();
      }
      display(data, online);
    } catch (error) {
      if (active()) feedback.textContent = "检索失败，" + error.message;
    } finally {
      if (active()) submit.disabled = false;
    }
  };
}
