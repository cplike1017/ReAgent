/* Compare only the loaded, project-scoped versions and their recorded links. */
(() => {
  "use strict";

  const relations = new Map([["supports", "支持"], ["refutes", "反驳"], ["background", "背景"]]);
  const scopes = new Map([["full_text", "全文 PDF"], ["abstract", "摘要"], ["notes", "笔记"]]);
  const maxVersions = 4;
  const selections = new Map();

  function node(tag, cls, text) {
    const item = document.createElement(tag);
    if (cls) item.className = cls;
    if (text != null) item.textContent = text;
    return item;
  }

  function button(cls, text, action) {
    const item = node("button", cls, text);
    item.type = "button";
    item.addEventListener("click", action);
    return item;
  }

  function indexRecords({ projectId, papers, evidence, claims }) {
    const versions = new Map();
    const byEvidence = new Map();
    for (const paper of papers) {
      if (paper.project_id !== projectId) continue;
      versions.set(paper.paper_version_id, {
        paper, excerpts: [], claims: new Map(), counts: { supports: 0, refutes: 0, background: 0 },
      });
    }
    for (const span of evidence) {
      const row = versions.get(span.paper_version_id);
      if (!row || span.project_id !== projectId) continue;
      const entry = { row, span, links: [] };
      byEvidence.set(span.evidence_id, entry);
      row.excerpts.push(entry);
    }
    for (const claim of claims) {
      if (claim.project_id !== projectId) continue;
      for (const { evidence_id, relation } of claim.evidence_links) {
        const entry = byEvidence.get(evidence_id);
        if (!entry || !relations.has(relation)) continue;
        const { row, span } = entry;
        entry.links.push({ claim, relation });
        if (!row.claims.has(claim.claim_id)) row.claims.set(claim.claim_id, { claim, links: [] });
        row.claims.get(claim.claim_id).links.push({ span, relation });
        row.counts[relation] += 1;
      }
    }
    return versions;
  }

  function coverage(paper) {
    const scope = scopes.get(paper.content_scope);
    const pages = paper.read_pages || [];
    const read = paper.content_scope === "full_text" ? "已读第 " + pages.join("、") + " 页" : "已有阅读记录";
    return scope ? scope + " · " + (pages.length ? read : "暂无阅读记录") : "仅元数据";
  }

  function gaps({ paper, excerpts, claims }) {
    const missing = [];
    if (paper.content_scope !== "full_text") missing.push("未收录全文");
    if (paper.unattributed_read_pages?.length) {
      missing.push("旧阅读记录来源待确认（页 " + paper.unattributed_read_pages.join("、") + "）");
    }
    if (!excerpts.length) missing.push("暂无证据");
    else if (!claims.size) missing.push("未关联主张");
    else if (!excerpts.some(entry => entry.span.artifact_id === paper.artifact_id)) {
      missing.push("当前资料暂无摘录");
    }
    return missing.join(" · ");
  }

  function locator(paper, span) {
    if (span.page_kind === "pdf_page") return "PDF 第 " + span.page + " 页";
    if (span.artifact_id === paper.abstract_artifact_id) return "摘要";
    return "文本第 " + span.page + " 页";
  }

  function csvCell(value) {
    const text = String(value ?? "").replaceAll("\0", "");
    // Quoting keeps separators intact. A separate prefix prevents spreadsheet evaluation.
    const guard = /^[\t\r\n]|^[\s\u0000-\u001f\u200b]*[=+@\-＝＋＠－]/u.test(text) ? "'" : "";
    return '"' + guard + text.replaceAll('"', '""') + '"';
  }

  function downloadRows(rows) {
    const parts = ["\uFEFF"];
    const write = fields => parts.push(fields.map(csvCell).join(",") + "\r\n");
    write([
      "paper_version_id", "title", "authors", "source", "source_id", "version", "published_at",
      "content_scope", "read_scope", "read_pages", "unattributed_read_pages", "gaps",
      "claim_count", "evidence_count", "claim_id", "claim", "verification_status", "relation",
      "evidence_id", "artifact_id", "artifact_sha256", "page_kind", "page", "char_start", "char_end", "quote",
    ]);
    for (const row of rows) {
      const { paper, excerpts, claims } = row;
      const common = [
        paper.paper_version_id, paper.title, paper.authors.join(" · "), paper.source, paper.source_id,
        paper.version, paper.published_at, paper.content_scope || "metadata", paper.read_scope,
        paper.read_pages.join(";"), paper.unattributed_read_pages?.join(";"), gaps(row), claims.size, excerpts.length,
      ];
      // Keep unlinked excerpts and versions with no evidence visible in the export.
      for (const { span, links } of excerpts.length ? excerpts : [{ span: {}, links: [] }]) {
        for (const { claim, relation } of links.length ? links : [{ claim: {} }]) {
          write([...common, claim.claim_id, claim.text, claim.verification_status, relation,
            span.evidence_id, span.artifact_id, span.artifact_sha256, span.page_kind, span.page,
            span.char_start, span.char_end, span.quote]);
        }
      }
    }
    const url = URL.createObjectURL(new Blob(parts, { type: "text/csv;charset=utf-8" }));
    const link = node("a");
    link.href = url;
    link.download = "research-comparison-" + rows.length + ".csv";
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  function matrix(rows, open) {
    const scroll = node("div", "rc-scroll");
    scroll.tabIndex = 0;
    scroll.setAttribute("role", "region");
    scroll.setAttribute("aria-label", "论文对比，可横向滚动");
    const table = node("table", "rc-matrix");
    const head = node("thead");
    const titles = node("tr");
    titles.append(node("th", "", "对比项"));
    rows.forEach(({ paper }) => {
      const title = node("th", "", paper.title);
      title.scope = "col";
      title.append(node("small", "", paper.version));
      titles.append(title);
    });
    head.append(titles);
    const body = node("tbody");
    function line(label, render) {
      const tr = node("tr");
      const name = node("th", "", label);
      name.scope = "row";
      tr.append(name);
      for (const row of rows) {
        const cell = node("td");
        const text = render(row, cell);
        if (typeof text === "string") cell.textContent = text || "—";
        tr.append(cell);
      }
      body.append(tr);
    }
    function source(paper, span, relation) {
      const label = (relations.get(relation) || "未关联") + " · " + locator(paper, span);
      const action = button("rc-open rc-" + (relation || "excerpt"), label, () => open(span.evidence_id));
      action.title = span.quote;
      action.setAttribute("aria-label", label + "，核对原文 " + span.quote.slice(0, 64));
      return action;
    }
    line("来源", ({ paper }) => [paper.source, paper.source_id, paper.published_at?.slice(0, 10)].filter(Boolean).join(" · "));
    line("作者", ({ paper }) => paper.authors.join("、") || "未登记");
    line("阅读范围", ({ paper }) => coverage(paper));
    line("证据关联", ({ claims, excerpts, counts }, cell) => {
      cell.append(node("b", "", claims.size + " 条主张 · " + excerpts.length + " 条证据"));
      cell.append(node("small", "", [...relations].map(([key, label]) => label + " " + counts[key]).join(" · ")));
    });
    line("待核验主张", ({ paper, claims }, cell) => {
      if (!claims.size) return "暂无关联主张";
      for (const { claim, links } of claims.values()) {
        const item = node("div", "rc-claim");
        item.append(node("div", "", claim.text));
        links.forEach(({ span, relation }) => item.append(source(paper, span, relation)));
        cell.append(item);
      }
    });
    if (rows.some(row => row.excerpts.some(entry => !entry.links.length))) {
      line("未关联摘录", ({ paper, excerpts }, cell) => {
        const loose = excerpts.filter(entry => !entry.links.length);
        if (!loose.length) return "—";
        loose.forEach(({ span }) => cell.append(source(paper, span)));
      });
    }
    line("资料缺口", row => gaps(row));
    table.append(head, body);
    scroll.append(table);
    return scroll;
  }

  function mount(container, options) {
    const root = node("section", "research-comparison");
    root.setAttribute("aria-label", "论文对比");
    const versions = indexRecords(options);
    const saved = selections.get(options.projectId);
    const selected = new Set((saved?.ids || []).filter(id => versions.has(id)));
    const active = () => root.parentNode === container && options.isCurrent();
    const remember = () => {
      if (active()) selections.set(options.projectId, { ids: [...selected], query: search.value });
    };
    const heading = node("div", "rc-heading");
    const count = node("span", "rc-count");
    count.setAttribute("role", "status");
    const clear = button("rc-clear", "清空选择", () => {
      selected.clear();
      update();
    });
    const download = button("rc-download resource-primary-action", "导出所选 CSV", () => {
      if (active() && selected.size >= 2) downloadRows([...selected].map(id => versions.get(id)));
    });
    heading.append(node("h3", "", "论文对比"), count, clear, download);
    root.append(heading);
    const search = node("input", "rc-search");
    search.type = "search";
    search.value = saved?.query || "";
    search.placeholder = "筛选标题、作者、来源或版本";
    search.setAttribute("aria-label", search.placeholder);
    const choices = node("div", "rc-choices");
    const empty = node("div", "rc-hint", "没有匹配的论文版本");
    const result = node("div", "rc-result");
    const items = [];
    for (const [id, { paper }] of versions) {
      const label = node("label");
      const box = node("input");
      box.type = "checkbox";
      box.value = id;
      const description = node("span", "", paper.title);
      const identity = [paper.source, paper.source_id, paper.version].join(" · ");
      description.append(node("small", "", identity));
      label.append(box, description);
      choices.append(label);
      items.push({ label, box, id, key: [paper.title, ...paper.authors, identity, id].join(" ").toLowerCase() });
      box.addEventListener("change", () => {
        if (box.checked && selected.size < maxVersions) selected.add(id);
        if (!box.checked) selected.delete(id);
        update();
      });
    }
    function filter() {
      const query = search.value.trim().toLowerCase();
      items.forEach(item => { item.label.hidden = !item.key.includes(query); });
      empty.hidden = items.some(item => !item.label.hidden);
      choices.scrollTop = 0;
    }
    search.addEventListener("input", () => { filter(); remember(); });
    filter();
    choices.append(empty);
    if (items.length) root.append(search, choices);
    root.append(result);
    container.replaceChildren(root);

    function update() {
      remember();
      count.textContent = "已选 " + selected.size + " / " + maxVersions;
      clear.disabled = !selected.size;
      download.disabled = selected.size < 2;
      items.forEach(({ box, id }) => {
        box.checked = selected.has(id);
        box.disabled = !box.checked && selected.size >= maxVersions;
      });
      if (selected.size < 2) {
        const hint = items.length < 2 ? "导入至少两个论文版本后即可对比。" :
          selected.size ? "再选一个版本即可对比，筛选会保留当前选择。" : "勾选 2–4 个论文版本，对照阅读范围、主张与证据。";
        result.replaceChildren(node("div", "rc-hint", hint));
        return;
      }
      const rows = [...selected].map(id => versions.get(id));
      result.replaceChildren(
        node("div", "rc-hint", "支持、反驳和背景按关联次数统计。点击来源核对原文。"),
        matrix(rows, id => { if (active()) options.openEvidence(id); }),
      );
    }
    update();
  }

  window.ResearchComparison = { mount };
})();
