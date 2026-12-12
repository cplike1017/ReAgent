/* The server verifies source identity, page and offsets before returning the highlighted excerpt. */
const ResearchReader = (() => {
  "use strict";
  const node = (...args) => researchNode(...args);

  function open(ctx, target) {
    if (!ctx.isCurrent()) return;
    const r = state.research;
    r.reader?.close();
    const dialog = node("dialog", null, "rs-reader");
    r.reader = dialog;
    const opener = document.activeElement;
    const header = node("header");
    const title = node("h2", "原文核对");
    title.id = "rs-reader-title";
    dialog.setAttribute("aria-labelledby", title.id);
    const close = researchButton("返回", () => dialog.close());
    header.append(title, close);
    const body = node("section");
    const feedback = node("p", "", "rs-reader-feedback");
    feedback.setAttribute("role", "status");
    dialog.append(header, body, feedback);
    document.body.append(dialog);
    let seq = 0, dirty = false;
    dialog.oncancel = event => { if (close.disabled) event.preventDefault(); };
    dialog.onclose = () => {
      dialog.remove();
      if (r.reader !== dialog) return;
      r.reader = null;
      if (!ctx.isCurrent()) return;
      if (dirty && (r.view === "search" || r.view === "protocols")) {
        updateResearchSummary();
        opener?.focus({preventScroll:true});
      } else if (dirty) {
        const workspace = document.querySelector("#resource-workspace");
        const scroll = workspace?.scrollTop;
        const buttons = () => [...r.root.querySelectorAll("button")];
        const index = buttons().indexOf(opener);
        redrawResearch();
        if (workspace) workspace.scrollTop = scroll;
        const next = buttons()[index];
        if (next && next.textContent === opener?.textContent) next.focus({preventScroll:true});
      } else opener?.focus({preventScroll:true});
    };
    dialog.showModal();
    async function read(page = 1, offset = 0, paper = target.paper) {
      const version = ++seq;
      const current = () => dialog.open && ctx.isCurrent() && version === seq;
      const linked = !paper;
      const path = linked ? ctx.base + "/sources/" + target.kind + "/" + encodeURIComponent(target.id)
        : ctx.base + "/papers/" + encodeURIComponent(paper.paper_version_id) + "/text?page=" + page + "&offset=" + offset;
      body.replaceChildren();
      feedback.textContent = "正在核对资料…";
      function addPageJump(bar, initial, max) {
        const jump = node("input");
        jump.type = "number";
        jump.min = 1;
        if (max) jump.max = max;
        jump.value = initial;
        jump.setAttribute("aria-label", "跳转页码");
        bar.append(jump, researchButton("跳转", () => {
          if (jump.value && jump.reportValidity()) void read(Number(jump.value), 0, paper);
        }));
      }
      try {
        const source = await researchFetch(path);
        if (!current()) return;
        if (linked) paper = r.papers.find(item => item.paper_version_id === source.paper_version_id);
        if (!paper || (!linked && paper.artifact_id !== source.artifact_id)) throw new Error("资料已变更，请刷新项目。");
        const active = source.artifact_id === paper.artifact_id;
        if (active && !paper.read_pages.includes(source.page)) {
          paper.read_pages.push(source.page);
          paper.read_scope = "selected_pages";
          dirty = true;
        }
        feedback.textContent = "";
        title.textContent = paper.title;
        const pdf = source.page_kind === "pdf_page";
        const label = (pdf ? "PDF 第 " + source.page + " / " + source.total_pages + " 页" :
          (source.content_scope === "abstract" ? "摘要快照" : "文本资料"));
        const meta = node("div", null, "rs-meta");
        const original = node("a", "下载原始资料");
        original.href = ctx.base + "/artifacts/" + encodeURIComponent(source.artifact_id) + "/content";
        original.download = "";
        meta.append(node("span", label, "rs-badge"), node("span", paper.source_id + " · " + paper.version), original);
        const trace = node("details");
        trace.append(node("summary", "查看定位和校验信息"), node("p", source.artifact_id),
          node("code", "SHA-256 " + source.artifact_sha256),
          node("p", source.extraction_method + (linked ? " · 字符 " + source.char_start + "–" + source.char_end : "")));
        const text = node("div", null, "rs-text");
        if (linked) {
          text.append(node("span", source.before), node("mark", source.highlight), node("span", source.after));
        } else text.textContent = source.text;
        body.append(meta, trace, text);
        if (source.truncated) body.append(node("span", "当前展示部分文本，完整内容见原始资料。", "rs-muted"));
        const bar = node("div", null, "rs-actions");
        if (linked && pdf) {
          const preview = node("details", null, "rs-facsimile");
          preview.append(node("summary", "查看 PDF 原页"));
          preview.ontoggle = () => {
            if (!preview.open || preview.querySelector("img")) return;
            const image = node("img");
            image.alt = "PDF 第 " + source.page + " 页";
            image.onerror = () => { image.replaceWith(node("p", "无法加载原页，请刷新并检查资料完整性。")); };
            image.src = path + "/preview.png";
            preview.append(image);
          };
          body.append(preview);
        }
        if (active) {
          if (!linked && source.offset > 0) bar.append(researchButton("上一段", () => read(source.page, Math.max(0, offset - 20000), paper)));
          if (!linked && source.next_offset != null) bar.append(researchButton("下一段", () => read(source.page, source.next_offset, paper)));
          if (source.page > 1) bar.append(researchButton("上一页", () => read(source.page - 1, 0, paper)));
          if (linked) bar.append(researchButton("从页首阅读", () => read(source.page, 0, paper)));
          if (source.page < source.total_pages) bar.append(researchButton("下一页", () => read(source.page + 1, 0, paper)));
          if (source.total_pages > 1) addPageJump(bar, source.page, source.total_pages);
        }
        body.append(bar);
        const existing = linked && target.kind === "evidence" ? target.id : null;
        if (active || existing) body.append(editor(ctx, source, text, existing, feedback, current,
          () => { dirty = true; }, busy => { close.disabled = bar.inert = busy; }));
        body.scrollTop = 0;
        if (linked) text.querySelector("mark").scrollIntoView({block:"center"});
      } catch (error) {
        if (current()) {
          feedback.textContent = "原文读取失败，" + error.message;
          if (!linked && paper?.content_scope === "full_text") {
            const bar = node("div", null, "rs-actions");
            bar.append(node("span", "第 " + page + " 页不可读，可尝试其他页。", "rs-muted"));
            addPageJump(bar, page);
            body.append(bar);
          }
        }
      }
    }
    void read();
  }

  function editor(ctx, source, text, existing, feedback, current, changed, setBusy) {
    const form = node("form", null, "rs-editor");
    const quote = node("textarea");
    quote.maxLength = 6000;
    quote.placeholder = "粘贴本页原文，或在上方选中文字后点击「引用选区」";
    quote.setAttribute("aria-label", "原文摘录");
    quote.value = source.highlight || "";
    let selection = "", use;
    function remember() {
      const range = window.getSelection();
      if (range && text.contains(range.anchorNode) && text.contains(range.focusNode) && !range.isCollapsed) {
        selection = range.toString().trim();
      }
    }
    if (!existing) {
      text.onpointerup = text.onkeyup = remember;
      use = researchButton("引用选区", () => {
        remember();
        if (selection) quote.value = selection;
        else feedback.textContent = "请在原文中选择要引用的文字。";
      });
      form.append(use, quote);
      quote.required = true;
    }
    const claim = node("textarea");
    claim.placeholder = existing ? "写下与这条证据相关的主张" : "可选，写下与摘录相关的主张";
    claim.setAttribute("aria-label", "待核验主张");
    claim.maxLength = 6000;
    claim.required = !!existing;
    const relation = node("select");
    relation.setAttribute("aria-label", "证据与主张关系");
    relation.append(new Option("支持", "supports"), new Option("反驳", "refutes"), new Option("背景", "background"));
    const kind = node("select");
    kind.setAttribute("aria-label", "主张类型");
    kind.append(new Option("事实", "fact"), new Option("推断", "inference"), new Option("假设", "hypothesis"));
    const controls = node("div", null, "rs-actions");
    const submit = node("button", existing ? "关联主张" : "保存证据", "resource-primary-action");
    controls.append(kind, relation, submit);
    form.append(claim, controls);
    let saved = existing;
    form.onsubmit = async event => {
      event.preventDefault();
      if (submit.disabled || !current()) return;
      const statement = claim.value.trim();
      const claimKind = kind.value, linkRelation = relation.value;
      if (existing && !statement) {
        feedback.textContent = "请填写主张。";
        return;
      }
      setBusy(true);
      submit.disabled = quote.disabled = claim.disabled = kind.disabled = relation.disabled = true;
      if (use) use.disabled = true;
      feedback.textContent = "正在保存…";
      const version = state.research.projectLoadVersion;
      const sameProject = () => state.research.selectedProjectId === ctx.projectId && version === state.research.projectLoadVersion;
      try {
        if (!saved) {
          const excerpt = quote.value.trim();
          if (!excerpt || !text.textContent.includes(excerpt)) throw new Error("请选择当前显示的连续原文。");
          const span = await researchFetch(ctx.base + "/evidence?expected_artifact_id=" + encodeURIComponent(source.artifact_id) + "&require_unique=true",
            {paper_version_id:source.paper_version_id, page:source.page, quote:excerpt});
          if (!sameProject()) return;
          saved = span.evidence_id;
          if (!ctx.evidence.some(item => item.evidence_id === saved)) ctx.evidence.push(span);
          changed();
          quote.value = span.quote;
          quote.readOnly = true;
          if (!current()) return;
        }
        if (statement) {
          const record = await researchFetch(ctx.base + "/claims", {text:statement, kind:claimKind,
            evidence_links:[{evidence_id:saved, relation:linkRelation}]});
          if (!sameProject()) return;
          ctx.claims.push(record);
          changed();
        }
        if (!current()) return;
        form.replaceChildren(node("strong", statement ? "已保存证据及关联主张，等待核验。" : "证据已保存。"));
        feedback.textContent = "";
      } catch (error) {
        if (current()) feedback.textContent = (saved && !existing ? "证据已保存，主张提交未完成。" : "") + error.message;
      } finally {
        setBusy(false);
        submit.disabled = quote.disabled = claim.disabled = kind.disabled = relation.disabled = false;
        if (use) use.disabled = !!saved;
      }
    };
    return form;
  }
  return {open};
})();
