/* Project-scoped protocol drafts and read-only views of saved revisions. */
(() => {
  "use strict";
  const mounts = new WeakMap();
  // Keep unsaved text in this page only. It must not leak into another project or a persisted preference.
  const projects = new Map();
  const NEW = "";
  const PAGE = 25;
  const tabs = ["编辑草稿", "版本与差异", "复现清单"];
  const statuses = {
    needs_review: "待核验", stale: "依赖已变化", blocked: "已阻塞",
    failed: "报告失败", not_recorded: "未记录",
  };
  const outcomes = {passed: "报告通过", failed: "报告失败", unknown: "结果未知"};
  const fields = [
    ["title", "协议名称", "必填，例如 DQN 评估协议", "wide"],
    ["hypothesis.statement", "研究假设", "希望检验什么变化？", "area"],
    ["algorithm.name", "算法", "例如 DQN"],
    ["environment.name", "环境", "环境名称或标识"],
    ["training.seeds", "训练种子", "例如 1, 2, 3", "seeds"],
    ["evaluation.seeds", "评估种子", "使用独立的评估种子", "seeds"],
    ["training.total_steps", "每次训练总步数", "正整数", "integer"],
    ["training.step_unit", "训练步数单位", "选择单位", {
      individual_env_transition: "单个环境转移", vector_step: "向量步骤",
      joint_env_step: "联合环境步骤", agent_transition: "智能体转移", gradient_update: "梯度更新",
    }],
    ["evaluation.episodes_per_checkpoint", "每个检查点的评估回合", "正整数", "integer"],
    ["analysis.primary_metric", "主要指标", "例如 evaluation_return"],
  ];
  function el(tag, cls = "", text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  }
  function row(...children) {
    const node = el("div", "rp-row");
    node.append(...children);
    return node;
  }
  function button(text, action, cls = "") {
    const node = el("button", cls, text);
    node.type = "button";
    node.addEventListener("click", action);
    return node;
  }
  function link(text, href) {
    const a = el("a", "", text);
    a.href = href;
    a.download = "";
    return a;
  }
  function note(text) { return el("div", "rp-note", text); }
  function details(title, open = false) {
    const box = el("details");
    box.open = open;
    box.append(el("summary", "", title));
    return box;
  }
  function format(value) { return JSON.stringify(value, null, 2); }
  function num(value, min, max, name) {
    const text = String(value).trim();
    const n = Number(text);
    if (!/^\d+$/.test(text) || !Number.isSafeInteger(n) || n < min || n > max) {
      throw new Error(name + "需要填写 " + min + " 到 " + max + " 之间的整数。");
    }
    return n;
  }
  function fieldValue(value, type, label) {
    if (type === "seeds") {
      return value.trim().split(/[\s,，、]+/).filter(Boolean).map(s => num(s, 0, 4294967295, label));
    }
    if (type === "integer") return value.trim() ? num(value, 1, Number.MAX_SAFE_INTEGER, label) : null;
    if (type === "area" || type === "wide") return value.trim();
    return value.trim() || null;
  }
  function readDraft(edit, requireTitle = true) {
    let draft;
    try {
      draft = JSON.parse(edit.raw, (_, v) => {
        if (typeof v === "number" && (!Number.isFinite(v) || (Number.isInteger(v) && !Number.isSafeInteger(v)))) {
          throw new Error("数值超出安全范围");
        }
        return v;
      });
    } catch (e) {
      throw new Error("请检查 JSON 格式。" + e.message);
    }
    if (!draft || typeof draft !== "object" || Array.isArray(draft)) throw new Error("协议必须是 JSON 对象。");
    // Only merge fields the user changed. Leave all other advanced properties intact.
    for (const [path, label, , type] of fields) {
      const [key, sub] = path.split(".");
      if (sub && key in draft && (!draft[key] || typeof draft[key] !== "object" || Array.isArray(draft[key]))) {
        throw new Error(key + " 必须是对象，请在完整 JSON 中修改。");
      }
      if (!Object.hasOwn(edit.values, path)) continue;
      const value = fieldValue(edit.values[path], type, label);
      if (sub) (draft[key] ??= {})[sub] = value;
      else draft[key] = value;
    }
    if (requireTitle && (typeof draft.title !== "string" || !draft.title.trim())) throw new Error("请先填写协议名称。");
    return draft;
  }
  async function request(path, body) {
    const response = await fetch(path, body === undefined ? {} : {
      method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body),
    });
    const data = await response.json().catch(() => null);
    if (!response.ok) {
      const detail = data?.detail;
      const message = Array.isArray(detail)
        ? detail.slice(0, 4).map(e => [e.loc?.slice(1).join("."), e.msg].filter(Boolean).join(" ")).join("。")
        : detail?.message || (typeof detail === "string" ? detail : "");
      const error = new Error(message || "请求失败（HTTP " + response.status + "）");
      error.conflict = response.status === 409 && (!detail?.code || detail.code === "research_conflict");
      throw error;
    }
    if (!data || typeof data !== "object") throw new Error("服务器未返回有效记录。");
    return data;
  }
  function validationBox(result) {
    const box = el("div", "rp-validation");
    if (!result) return box;
    const issues = result.issues || [];
    const errors = issues.filter(item => item.severity === "error").length;
    const warnings = issues.length - errors;
    const heading = errors ? errors + " 项待处理" : "静态检查通过";
    const list = details(heading + (warnings ? " · " + warnings + " 项提醒" : ""), issues.length <= 3);
    const budget = result.budget || {};
    const scope = {checked_subset: "后端部分规则已检查", unsupported: "后端未支持", not_requested: "未检查后端"};
    const facts = [scope[result.backend_check], result.checker_version];
    if (budget.planned_runs != null) facts.push("预计 " + budget.planned_runs + " 次运行");
    if (budget.total_steps != null) facts.push("共 " + budget.total_steps.toLocaleString() + " 步");
    if (budget.total_walltime_minutes != null) facts.push("预计 " + budget.total_walltime_minutes + " 分钟");
    if (facts.some(Boolean)) box.append(note(facts.filter(Boolean).join(" · ")));
    for (const item of issues) {
      const line = el("div", "rp-issue");
      line.dataset.severity = item.severity;
      line.append(el("code", "", item.path), el("span", "", item.message));
      list.append(line);
    }
    if (issues.length) box.append(list);
    else box.append(el("strong", "", heading));
    return box;
  }
  function stepDetail(item, openEvidence, historical = false) {
    const result = historical ? item : item.result;
    const status = statuses[item.status] || item.status;
    const title = (historical ? "#" + item.sequence + " · " : "") + item.label + " · " + status;
    const box = details(title, !historical && ["blocked", "stale", "failed"].includes(item.status));
    box.dataset.stage = item.status;
    if (!result) {
      box.append(note("本版本暂无这一阶段的记录。"));
      return box;
    }
    const info = [outcomes[item.reported_outcome], result.created_at && new Date(result.created_at).toLocaleString()];
    if (!historical && item.sequence) info.unshift("记录 #" + item.sequence);
    box.append(note(info.filter(Boolean).join(" · ")), el("div", "rp-summary", result.summary));
    for (const [label, values] of [
      ["阻塞原因", item.blocking_issues], ["下一步", item.next_actions], ["资料", result.artifact_ids],
      ["证据", result.evidence_ids], ["主张", result.claim_ids],
    ]) {
      if (values?.length) {
        const list = el("ul");
        for (const value of values) {
          const line = el("li");
          if (values === result.evidence_ids && openEvidence) {
            const source = button(value, () => openEvidence(value));
            source.setAttribute("aria-label", "查看证据原文 " + value);
            line.append(source);
          } else line.textContent = value;
          list.append(line);
        }
        box.append(el("strong", "", label), list);
      }
    }
    if (result.artifact_snapshots?.length) {
      const snapshots = details("资料指纹");
      result.artifact_snapshots.forEach(s => snapshots.append(el("code", "", s.artifact_id + " · " + s.sha256)));
      box.append(snapshots);
    }
    return box;
  }

  async function mount(container, {projectId, base, isCurrent, openEvidence}) {
    const panel = el("section", "rp-panel");
    panel.setAttribute("aria-label", "实验协议");
    mounts.set(container, panel);
    container.replaceChildren(panel);
    const current = () => mounts.get(container) === panel && isCurrent();
    const url = base + "/experiments";
    const project = projects.get(projectId) || {edits: new Map()};
    projects.set(projectId, project);
    let records = [], offset = 0, more = true, selected, revision, view = 0, generation = 0;
    const toolbar = el("div", "rp-toolbar");
    const nav = el("div", "rp-tabs");
    const body = el("div", "rp-body");
    const feedback = el("div", "rp-feedback");
    feedback.setAttribute("role", "status");
    panel.append(toolbar, nav, feedback, body);
    function message(text = "", error = false) {
      feedback.textContent = text;
      feedback.dataset.error = String(error);
      feedback.hidden = !text;
    }
    function guard() {
      const version = ++generation;
      return () => current() && version === generation;
    }
    const path = () => url + "/" + encodeURIComponent(selected.experiment_id);
    const revisionPath = () => path() + "/revisions/" + revision;
    function header() {
      const choose = el("select");
      choose.setAttribute("aria-label", "选择实验");
      choose.append(new Option(project.edits.has(NEW) ? "未保存的新协议" : "新建协议", NEW));
      for (const spec of records) {
        choose.append(new Option(spec.draft.title + " · v" + spec.revision, spec.experiment_id));
      }
      choose.value = selected?.experiment_id || NEW;
      choose.onchange = () => select(choose.value);
      const refresh = button("刷新", () => load(project.selected));
      toolbar.replaceChildren(choose, button("新建协议", () => select(NEW)), refresh);
      if (more) toolbar.append(button("加载更多", () => load(project.selected, true)));
      nav.replaceChildren();
      tabs.forEach((label, index) => {
        const tab = button(label, () => show(index));
        tab.setAttribute("aria-pressed", String(view === index));
        tab.disabled = index > 0 && !selected;
        nav.append(tab);
      });
    }
    function select(id) {
      project.selected = id;
      selected = records.find(item => item.experiment_id === id);
      revision = selected?.revision;
      show(0);
    }
    async function load(id, append = false) {
      const live = guard();
      message("正在读取协议…");
      try {
        if (project.pending) {
          await project.pending;
          id = project.selected;
        }
        if (!live()) return;
        let next = append ? offset : 0;
        const items = append ? records.slice() : [];
        let hasMore;
        do {
          const page = await request(url + "?limit=" + (PAGE + 1) + "&offset=" + next);
          if (!live()) return;
          if (!Array.isArray(page.items)) throw new Error("协议列表格式无效。");
          for (const spec of page.items.slice(0, PAGE)) {
            if (spec.project_id !== projectId) throw new Error("协议所属项目不匹配。");
            if (!items.some(r => r.experiment_id === spec.experiment_id)) items.push(spec);
          }
          next += PAGE;
          hasMore = page.items.length > PAGE;
        } while (hasMore && id && !items.some(item => item.experiment_id === id));
        records = items;
        offset = next;
        more = hasMore;
        select(id === NEW || records.some(item => item.experiment_id === id) ? id : records[0]?.experiment_id || NEW);
      } catch (error) {
        if (!live()) return;
        if (body.childElementCount) show(view);
        else toolbar.replaceChildren(button("重新读取", () => load(id)));
        message("协议读取失败。" + error.message, true);
      }
    }
    function show(index) {
      if (!current()) return;
      const live = guard();
      view = index;
      header();
      message();
      body.replaceChildren();
      if (!view) return editor(live);
      versionBar();
      if (view === 1) history(live);
      else checklist(live);
    }

    function editor(live) {
      const key = selected?.experiment_id || NEW;
      const edit = project.edits.get(key) || {
        base: selected?.revision || 0, raw: format(selected?.draft || {title:""}), values: {}, advanced: false,
      };
      const stamp = el("span", "rp-note");
      function stampText() {
        const origin = key ? "基于 v" + edit.base : "新建草稿";
        stamp.textContent = project.edits.has(key) ? origin + " · 未保存，离开页面前请保存" : origin;
      }
      stampText();
      const info = el("div", "rp-feedback");
      const form = el("fieldset", "rp-form");
      const actions = el("div", "rp-row");
      const validation = validationBox(project.edits.has(key) ? null : selected?.validation);
      const basic = button("常用字段", () => switchMode(false));
      const advanced = button("完整 JSON", () => switchMode(true));
      const selector = row(basic, advanced, stamp);
      basic.setAttribute("aria-pressed", String(!edit.advanced));
      advanced.setAttribute("aria-pressed", String(edit.advanced));
      if (selected && edit.base !== selected.revision) {
        info.dataset.error = "true";
        const peek = details("查看服务器上的 v" + selected.revision);
        peek.append(el("pre", "", format(selected.draft)));
        const accept = button("已核对，以本地内容修订 v" + selected.revision, () => {
          edit.base = selected.revision;
          show(0);
        });
        info.append("版本已更新。请核对最新版再提交，未保存的输入仍保留。", peek, accept);
        body.append(info);
      }
      function changed() {
        project.edits.set(key, edit);
        validation.replaceChildren();
        stampText();
        message();
      }
      function switchMode(advancedMode) {
        if (edit.advanced === advancedMode) return;
        try {
          edit.raw = format(readDraft(edit, false));
          edit.values = {};
          edit.advanced = advancedMode;
          project.edits.set(key, edit);
          show(0);
        } catch (error) { message(error.message, true); }
      }
      if (edit.advanced) {
        const raw = el("textarea", "rp-json");
        raw.name = "json";
        raw.setAttribute("aria-label", "完整协议 JSON");
        raw.spellcheck = false;
        raw.value = edit.raw;
        raw.oninput = () => { edit.raw = raw.value; changed(); };
        form.append(raw);
      } else {
        const source = JSON.parse(edit.raw);
        const grid = el("div", "rp-fields");
        for (const [path, label, hint, type] of fields) {
          const [key, sub] = path.split(".");
          const value = sub ? source[key]?.[sub] : source[key];
          const wrap = el("label", type === "area" || type === "wide" ? "rp-wide" : "");
          const control = el(type === "area" ? "textarea" : typeof type === "object" ? "select" : "input");
          control.name = path;
          if (typeof type === "object") {
            control.append(new Option(hint, ""));
            for (const [v, name] of Object.entries(type)) control.append(new Option(name, v));
          } else {
            control.placeholder = hint;
            if (type === "integer") control.inputMode = "numeric";
            if (path === "title") control.required = true;
          }
          control.value = edit.values[path] ?? (Array.isArray(value) ? value.join(", ") : value ?? "");
          control.oninput = () => { edit.values[path] = control.value; changed(); };
          wrap.append(el("span", "", label), control);
          grid.append(wrap);
        }
        form.append(grid);
      }

      async function submit(save) {
        if (!live() || project.pending || form.disabled) return;
        let draft;
        try { draft = readDraft(edit); }
        catch (error) { message(error.message, true); return; }
        const endpoint = !save ? base + "/protocols/validate" : key ? path() + "/revisions" : url;
        const payload = save && key ? {expected_revision: edit.base, draft} : draft;
        const locks = save ? panel.querySelectorAll("button:enabled,select:enabled") : [];
        locks.forEach(control => { control.disabled = true; });
        form.disabled = true;
        message(save ? "正在保存…" : "正在检查…");
        const operation = request(endpoint, payload);
        if (save) project.pending = operation.catch(() => {});
        try {
          const result = await operation;
          if (!save) {
            if (!live()) return;
            validation.replaceChildren(validationBox(result));
            message(result.status === "checks_passed" ? "静态检查通过，仍待人工核验。" : "检查结果已列在下方，仍可保存为草稿。");
            return;
          }
          if (result.project_id !== projectId || !result.draft || (key && result.experiment_id !== key)) {
            throw new Error("无法确认保存结果，请刷新后核对。");
          }
          if (project.edits.get(key) === edit) project.edits.delete(key);
          project.selected = result.experiment_id;
          if (!live()) return;
          records = [result, ...records.filter(r => r.experiment_id !== result.experiment_id)];
          select(result.experiment_id);
          message("已保存协议草稿 v" + result.revision + "，历史版本保持不变。");
        } catch (error) {
          if (!live()) return;
          if (error.conflict && key && save) {
            project.edits.set(key, edit);
            await load(key);
          } else message("操作失败，输入已保留。" + error.message, true);
        } finally {
          if (save) project.pending = null;
          form.disabled = false;
          locks.forEach(control => { control.disabled = false; });
        }
      }
      const save = button(key ? "保存新版本" : "创建协议", () => submit(true), "rp-primary");
      save.disabled = Boolean(selected && edit.base !== selected.revision);
      actions.append(button("静态检查", () => submit(false)), save);
      if (selected) actions.append(link("导出 v" + selected.revision, path() + "/revisions/" + selected.revision + "/export"));
      const discard = button("重置", () => {
        if (project.edits.has(key) && !window.confirm("放弃本地修改并恢复已保存的内容？")) return;
        project.edits.delete(key);
        show(0);
      });
      actions.append(discard);
      form.append(actions);
      body.append(selector, form, validation, note("允许保存不完整草稿。静态检查不执行训练，科学结论待核验。"));
    }
    function versionBar() {
      const move = n => {
        if (n < 1 || n > selected.revision) return;
        revision = n;
        show(view);
      };
      const prev = button("上一版", () => move(revision - 1));
      const next = button("下一版", () => move(revision + 1));
      prev.disabled = revision === 1;
      next.disabled = revision === selected.revision;
      const jump = el("input", "rp-number");
      jump.type = "number";
      jump.min = "1";
      jump.max = String(selected.revision);
      jump.value = revision;
      jump.setAttribute("aria-label", "查看版本号");
      jump.onchange = () => {
        try { move(num(jump.value, 1, selected.revision, "版本号")); }
        catch (error) { jump.value = revision; message(error.message, true); }
      };
      body.append(row(prev, jump, note("共 " + selected.revision + " 版"), next,
        button("刷新本版", () => show(view))));
    }
    async function history(live) {
      message("正在读取版本…");
      try {
        const entry = revision === selected.revision ? selected : await request(revisionPath());
        if (!live()) return;
        if (entry.revision !== revision || entry.experiment_id !== selected.experiment_id || entry.project_id !== projectId) {
          throw new Error("版本信息不匹配。");
        }
        message();
        const meta = el("div", "rp-meta");
        meta.append(row(el("strong", "", entry.draft.title + " · v" + revision), link("导出协议", revisionPath() + "/export")),
          note(new Date(entry.created_at).toLocaleString() + " · 只读草稿"), el("code", "", entry.spec_hash));
        body.append(meta);
        if (selected.revision > 1) {
          const from = el("input", "rp-number");
          from.type = "number";
          from.min = "1";
          from.max = String(selected.revision);
          from.value = revision > 1 ? revision - 1 : 2;
          from.setAttribute("aria-label", "对比基准版本号");
          const result = el("div", "rp-changes");
          let pending = 0;
          from.oninput = () => { ++pending; result.replaceChildren(); message(); };
          const compare = button("比较差异", async () => {
            const seq = ++pending;
            try {
              const before = num(from.value, 1, selected.revision, "基准版本");
              if (before === revision) throw new Error("请选两个不同的版本。");
              result.replaceChildren();
              message("正在比较…");
              const data = await request(path() + "/diff?from_revision=" + before + "&to_revision=" + revision);
              if (!live() || seq !== pending) return;
              message("v" + before + " → v" + revision + "，共 " + data.changes.length + " 项差异。");
              for (const change of data.changes) {
                const item = el("div", "rp-change");
                const display = v => typeof v === "string" ? "“" + v + "”" : format(v);
                item.append(el("code", "", change.path),
                  el("pre", "rp-before", "原值  " + display(change.before)),
                  el("pre", "rp-after", "新值  " + display(change.after)));
                result.append(item);
              }
            } catch (error) { if (live() && seq === pending) message(error.message, true); }
          }, "rp-primary");
          body.append(row(note("基准版本"), from, note("→ 当前 v" + revision), compare), result);
        } else body.append(note("保存第二个版本后即可对比差异。"));
        const raw = details("查看本版完整协议");
        raw.append(el("pre", "", format(entry.draft)));
        body.append(raw, validationBox(entry.validation));
      } catch (error) { if (live()) message(error.message, true); }
    }
    async function checklist(live) {
      const endpoint = revisionPath();
      message("正在读取清单…");
      try {
        const data = await request(endpoint + "/checklist");
        if (!live()) return;
        if (data.revision !== revision || data.project_id !== projectId || data.experiment_id !== selected.experiment_id) {
          throw new Error("清单与所选协议版本不匹配。");
        }
        message();
        const recorded = data.stages.filter(stage => stage.result).length;
        const intro = el("div", "rp-meta");
        intro.append(row(el("strong", "", "已登记 " + recorded + " / " + data.stages.length + " 个阶段"),
          link("导出清单", endpoint + "/checklist/export")),
          note("v" + revision + " · 所有记录待核验。登记数量仅表示材料覆盖范围。"));
        const progress = el("progress");
        progress.max = data.stages.length;
        progress.value = recorded;
        progress.setAttribute("aria-label", "已登记阶段");
        intro.append(progress);
        for (const issue of data.protocol_integrity_issues) intro.append(el("div", "rp-warning", issue));
        body.append(intro);
        const labels = {};
        const read = openEvidence && (id => { if (live()) openEvidence(id); });
        for (const item of data.stages) {
          labels[item.step_id] = item.label;
          body.append(stepDetail(item, read));
        }
        if (!data.latest_sequence) return;
        const log = details("查看交接历史（" + data.latest_sequence + "）");
        const list = el("div", "rp-log");
        const fetchMore = button("加载更早记录", readLog);
        let end = data.latest_sequence;
        async function readLog() {
          if (!live() || fetchMore.disabled || !end) return;
          fetchMore.disabled = true;
          try {
            const start = Math.max(0, end - PAGE);
            const page = await request(endpoint + "/steps?offset=" + start + "&limit=" + (end - start));
            if (!live()) return;
            if (page.items.length !== end - start) throw new Error("历史记录不完整，请刷新本版。");
            for (const item of page.items.reverse()) list.append(stepDetail({...item, label: labels[item.step_id]}, read, true));
            end = start;
            fetchMore.hidden = !end;
            message();
          } catch (error) {
            if (live()) {
              message("交接记录读取失败。" + error.message, true);
              fetchMore.textContent = "重新读取";
            }
          } finally { fetchMore.disabled = false; }
        }
        log.ontoggle = () => { if (log.open && !list.childElementCount) readLog(); };
        log.append(list, fetchMore);
        body.append(log);
      } catch (error) { if (live()) message(error.message, true); }
    }
    await load(project.selected);
  }

  window.ResearchProtocols = {mount};
})();
