/* Explicit reconciliation of uncertain tool outcomes in Settings. */
(() => {
  "use strict";
  const panel = document.querySelector("#invocation-review");
  if (!panel) return;
  const list = panel.querySelector("[data-review-list]");
  const history = panel.querySelector("input[name=resolved]");
  const feedback = panel.querySelector("[role=status]");
  const url = "/api/web/invocations";
  let generation = 0;
  const el = (tag, content) => {
    const node = document.createElement(tag);
    if (content != null) node.textContent = content;
    return node;
  };
  function render(item) {
    const card = el("article");
    const status = item.resolved_at ? (item.outcome === "succeeded" ? "已核实成功" : "已核实失败")
      : (item.status === "RUNNING" ? "执行中或中断" : "结果未知");
    card.append(el("strong", (item.tool_name || "历史调用") + " · " + status),
      el("p", [new Date(item.created_at).toLocaleString(), item.session_id, item.turn_id].filter(Boolean).join(" · ")),
      el("code", item.review_id));
    if (item.resolved_at) {
      card.append(el("p", [item.actor, new Date(item.resolved_at).toLocaleString(), item.evidence].join(" · ")));
    } else if (!item.reviewable) {
      card.append(el("p", "暂不可核对，请在 " + new Date(item.review_after).toLocaleString() + " 后刷新。"));
    } else {
      const form = el("form");
      const outcome = el("select");
      outcome.required = true;
      outcome.setAttribute("aria-label", "核对结果");
      outcome.append(new Option("选择已核实的结果", ""), new Option("确认成功", "succeeded"),
        new Option("确认失败", "failed"));
      const evidence = el("input");
      evidence.required = true;
      evidence.maxLength = 500;
      evidence.placeholder = "回执编号或核对依据，请勿填写密钥";
      evidence.setAttribute("aria-label", "核对依据");
      const stopped = el("input");
      stopped.type = "checkbox";
      stopped.required = true;
      const label = el("label");
      label.append(stopped, " 原执行已停止，且我已核对外部结果");
      const submit = el("button", "保存核对结果");
      submit.className = "resource-primary-action";
      form.append(outcome, evidence, label, submit);
      form.addEventListener("submit", async event => {
        event.preventDefault();
        if (submit.disabled || !evidence.value.trim()) return;
        const body = {target_hash: item.target_hash, outcome: outcome.value, evidence: evidence.value.trim(),
          actor: "local-user", execution_stopped: stopped.checked};
        const current = generation;
        submit.disabled = true;
        try {
          const result = await fetch(url + "/" + encodeURIComponent(item.review_id) + "/resolve", {
            method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body),
          });
          if (!result.ok) throw new Error("无法提交，请刷新并核对当前状态。");
          if (current === generation) await load(0, "核对结果已保存。");
        } catch (error) {
          if (current === generation) feedback.textContent = error.message;
        } finally {
          submit.disabled = false;
        }
      });
      card.append(form);
    }
    return card;
  }
  async function load(offset = 0, prefix = "") {
    const current = ++generation;
    feedback.textContent = "正在读取…";
    if (!offset) list.replaceChildren();
    try {
      const response = await fetch(url + "?limit=20&offset=" + offset + "&resolved=" + history.checked);
      if (!response.ok) throw new Error();
      const data = await response.json();
      if (current !== generation) return;
      list.querySelector("[data-next]")?.remove();
      list.append(...data.items.map(render));
      feedback.textContent = prefix + (list.childElementCount ? "" : "暂无记录。");
      if (data.has_more) {
        const more = el("button", "加载更多");
        more.type = "button";
        more.className = "mini-btn";
        more.dataset.next = "";
        more.onclick = () => load(offset + data.items.length);
        list.append(more);
      }
    } catch {
      if (current === generation) feedback.textContent = "读取失败，请刷新重试。";
    }
  }
  panel.addEventListener("toggle", () => { if (panel.open) void load(); });
  history.addEventListener("change", () => void load());
  panel.querySelector("[data-review-refresh]").onclick = () => load();
})();
