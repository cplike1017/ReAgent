"""Generate a self-contained, offline human review form for a fixed PDF packet."""
import base64
import hashlib
import json
import re


_DISPLAY_FIELDS = {
    "id", "arxiv_id", "title", "page", "claim", "before", "quote", "after",
    "pdf", "artifact_sha256", "char_start", "char_end",
}


def _public_data(packet: dict) -> str:
    """Whitelist display fields and keep arbitrary paper text inert in a JSON script."""
    rows = []
    seen = set()
    for item in packet["items"]:
        # The packet fingerprint covers the original field order, including the context.
        row = {key: value for key, value in item.items() if key in _DISPLAY_FIELDS}
        if row.keys() != _DISPLAY_FIELDS:
            raise ValueError("复核条目缺少展示字段")
        if not isinstance(row["id"], str) or not row["id"].strip() or row["id"] in seen:
            raise ValueError("每条主张必须有唯一标识")
        if not re.fullmatch(r"papers/[a-zA-Z0-9_-][a-zA-Z0-9._-]*\.pdf", row["pdf"]):
            raise ValueError("PDF 路径必须指向当前复核包的 papers 目录")
        if type(row["page"]) is not int or row["page"] < 1:
            raise ValueError("PDF 页码必须为正整数")
        seen.add(row["id"])
        rows.append(row)
    if not rows:
        raise ValueError("复核包没有主张")
    public = {
        "dataset_id": packet["dataset_id"], "dataset_sha256": packet["dataset_sha256"],
        "packet_sha256": packet["packet_sha256"], "items": rows,
    }
    data = json.dumps(public, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return data.replace("&", r"\u0026").replace("<", r"\u003c").replace(">", r"\u003e")


def _digest(source: str) -> str:
    return base64.b64encode(hashlib.sha256(source.encode()).digest()).decode("ascii")


def render_review_page(packet: dict) -> str:
    """Save this HTML beside the packet's papers/ directory, encoded in UTF-8."""
    policy = (
        "default-src 'none'; connect-src 'none'; base-uri 'none'; form-action 'none'; "
        f"style-src 'sha256-{_digest(_CSS)}'; "
        f"script-src 'sha256-{_digest(_MODEL)}' 'sha256-{_digest(_UI)}'"
    )
    return (
        '<!doctype html>\n<html lang="zh-CN"><head><meta charset="utf-8">\n'
        f'<meta http-equiv="Content-Security-Policy" content="{policy}">\n'
        '<meta name="viewport" content="width=device-width,initial-scale=1">\n'
        '<meta name="referrer" content="no-referrer"><title>论文证据复核 · ReAgent</title>\n'
        f'<style id="review-style">{_CSS}</style></head><body>{_BODY}'
        f'<script id="review-data" type="application/json">{_public_data(packet)}</script>\n'
        f'<script id="review-model">{_MODEL}</script>\n'
        f'<script id="review-ui">{_UI}</script>\n</body></html>\n'
    )


_BODY = """
<main>
  <header>
    <div class="brand"><span aria-hidden="true">“</span>ReAgent <small>本地复核</small></div>
    <div class="actions">
      <input type="file" id="file" accept=".json,application/json" hidden>
      <button id="load" disabled>导入草稿</button>
      <button class="primary" id="save" disabled>导出 JSON ↓</button>
    </div>
  </header>
  <noscript>请在支持 JavaScript 的浏览器中打开此本地文件。</noscript>
  <section class="intro">
    <div>
      <h1>论文证据复核</h1>
      <p>逐条核对高亮引文与 PDF 原页，判断原文是否支持主张。</p>
    </div>
    <label class="reviewer">标注者
      <input id="reviewer" type="text" autocomplete="off" placeholder="姓名或代号" required>
    </label>
  </section>
  <div class="progress">
    <strong id="count" aria-live="polite"></strong>
    <progress id="progress" value="0" max="1" aria-label="复核进度"></progress>
    <button class="quiet" id="pending">下一个未完成 →</button>
  </div>
  <nav aria-label="复核条目">
    <button id="prev" aria-label="上一条">← 上一条</button>
    <select id="jump" aria-label="选择复核条目"></select>
    <button id="next" aria-label="下一条">下一条 →</button>
  </nav>
  <div id="status" role="status">正在本地校验复核包指纹…</div>
  <div class="panels">
    <article>
      <div class="line">
        <span class="eyebrow" id="paper-id"></span>
        <a id="pdf" target="_blank" rel="noopener noreferrer"></a>
      </div>
      <h2 id="title" lang="en"></h2>
      <p class="source-label">原文与上下文</p>
      <blockquote lang="en" dir="auto"><span id="before"></span><mark id="quote"></mark><span id="after"></span></blockquote>
      <details>
        <summary>原文定位与资料指纹</summary>
        <p id="locator"></p><code id="hash"></code>
      </details>
    </article>
    <section class="decision" aria-labelledby="claim">
      <div class="line"><span class="eyebrow">待复核主张</span><code id="row-id"></code></div>
      <h2 id="claim" aria-live="polite"></h2>
      <label class="check"><input id="checked" type="checkbox" autocomplete="off">我已打开 PDF 并核对原页</label>
      <fieldset>
        <legend>原文与主张的关系</legend>
        <div class="options">
          <label><input type="radio" name="verdict" value="supports" autocomplete="off">支持</label>
          <label><input type="radio" name="verdict" value="refutes" autocomplete="off">反驳</label>
          <label><input type="radio" name="verdict" value="insufficient" autocomplete="off">证据不足</label>
        </div>
      </fieldset>
      <div class="line">
        <span id="state"></span><button class="quiet" id="clear">清除判断</button>
      </div>
      <label class="line" for="note">备注（可选）<small id="length"></small></label>
      <textarea id="note" rows="4" autocomplete="off" spellcheck="false" placeholder="记录判断依据、适用条件或仍需核对的细节"></textarea>
    </section>
  </div>
  <footer>
    <details><summary id="dataset"></summary><code id="dataset-hash"></code><br><code id="packet-hash"></code></details>
    <span>核对原页并选择判断后，该条计为完成。</span>
  </footer>
</main>
"""


_CSS = """
:root{color-scheme:light;--ink:#183731;--sub:#56726b;--green:#086654;--line:#ceded7;--wash:#e9f5ef}
*{box-sizing:border-box}
body{margin:0;color:var(--ink);background:#f5f8f5;font:15px/1.6 system-ui,"Microsoft YaHei",sans-serif}
main{max-width:1192px;margin:auto;padding:0 36px 40px}
header,.intro,.line,footer,.progress,.actions,.brand,nav,.check,.options label{display:flex;align-items:center;gap:12px}
header,.intro,.line,footer{justify-content:space-between}
header{padding:20px 0;border-bottom:1px solid var(--line)}
.brand{font-size:20px;font-weight:750;letter-spacing:-.4px}
.brand span{width:33px;height:33px;border-radius:9px;background:var(--green);color:white;font:bold 41px/1.2 Georgia;text-align:center}
.brand small{border-left:1px solid var(--line);padding-left:12px;font-weight:500}
small,footer,#status,details,#state,.source-label{font-size:13px;color:var(--sub)}
.intro{margin:30px 0 22px;align-items:flex-end}
h1,h2,p,blockquote{margin:0}
h1{font-size:clamp(26px,3vw,34px);line-height:1.3;letter-spacing:-1px;margin-bottom:7px}
p{color:var(--sub)}
button,input,select,textarea{font:inherit;color:inherit}
button,select,input[type=text],textarea,a{border-radius:9px;border:1px solid var(--line);background:white}
button,select,a{padding:8px 15px;cursor:pointer;font-size:14px;font-weight:600;white-space:nowrap}
button:not(:disabled):hover,a:hover{background:var(--wash);border-color:#88b3a5}
button.primary{color:white;background:var(--green);border-color:var(--green)}
button.primary:hover{background:#054d41}
button:disabled{opacity:.48;cursor:default}
:focus-visible{outline:3px solid #268973;outline-offset:3px}
.reviewer{display:grid;gap:5px;font-weight:600;font-size:14px}
input[type=text],textarea{width:100%;padding:9px 12px;font-weight:400}
input[type=text]{min-width:235px}
.progress{gap:18px;padding:13px 20px;background:#e3f2ea;border-radius:12px;white-space:nowrap;color:var(--green)}
progress{appearance:none;border:none;border-radius:8px;background:#c2dbce;overflow:hidden;flex:1;min-width:0;height:7px}
progress::-webkit-progress-bar{background:#c2dbce}
progress::-webkit-progress-value{background:var(--green);border-radius:8px}
progress::-moz-progress-bar{background:var(--green)}
button.quiet{border:none;color:var(--green);background:transparent;padding:4px;font-size:13px}
nav{margin:22px 0 6px}
select{flex:1;min-width:0;width:0;text-overflow:ellipsis}
#status{min-height:24px;margin:0 2px 12px}
#status.error{color:#9f3229;font-weight:650}
.panels{display:grid;grid-template-columns:minmax(0,1.19fr) minmax(0,1fr);gap:18px}
article,.decision{min-width:0;overflow-wrap:anywhere;background:white;border:1px solid var(--line);padding:26px;border-radius:16px;
  box-shadow:0 3px 10px #17372c05}
.line{flex-wrap:wrap;min-height:32px}
.eyebrow{font-weight:650;font-size:13px;color:var(--green);letter-spacing:.5px}
a{font-size:13px;color:var(--green);text-decoration:none;padding:5px 10px;background:#f4faf6}
h2{margin:13px 0 22px;font-size:21px;line-height:1.5}
article h2{font:600 23px/1.36 Georgia,"Times New Roman",serif}
.source-label{margin-bottom:9px}
blockquote{font:18px/1.8 Georgia,"Times New Roman",serif;white-space:pre-wrap;color:#46554f;border-left:3px solid #e5c768;padding-left:17px}
mark{background:#ffedac;color:#2e3427;box-decoration-break:clone;-webkit-box-decoration-break:clone;padding:2px 0}
details{margin-top:22px;overflow-wrap:anywhere}
summary{cursor:pointer;width:fit-content}
code{font:12px/1.6 ui-monospace,Consolas,monospace;color:var(--sub)}
.check,.options label{cursor:pointer;font-size:14px;gap:8px}
input[type=checkbox],input[type=radio]{width:17px;height:17px;accent-color:var(--green);margin:0;flex-shrink:0}
fieldset{min-width:0;padding:0;border:none;margin:24px 0 4px}
legend,label[for=note]{padding:0;font-weight:600;font-size:14px}
.options{margin-top:9px;display:grid;grid-template-columns:1fr 1fr 1.22fr;gap:7px}
.options label{justify-content:center;border:1px solid var(--line);border-radius:10px;padding:11px 0}
.options label:has(:checked){background:var(--wash);border-color:var(--green);color:var(--green);font-weight:650}
label[for=note]{margin:15px 0 3px}
textarea{display:block;resize:vertical;min-height:100px;background:#fbfcfb}
footer{align-items:flex-start;margin-top:19px;overflow-wrap:anywhere}
footer details{min-width:0;margin:0;max-width:55%}
@media(max-width:870px){
  main{padding:0 20px 30px}.panels{grid-template-columns:1fr}.intro{display:grid;gap:16px}
  input[type=text]{min-width:0}.reviewer{grid-template-columns:auto minmax(0,1fr);align-items:center;gap:12px}
}
@media(max-width:540px){
  main{padding:0 14px 24px}header{gap:8px;padding:13px 0;flex-wrap:wrap}.brand{font-size:17px;gap:7px}
  .brand small{display:none}.brand span{width:27px;height:27px;font-size:34px}.actions,nav{gap:6px}
  button,select{font-size:13px;padding:8px}.intro{margin:21px 0 16px}
  article,.decision{padding:17px}.panels{gap:12px}.progress{padding:10px;gap:8px;font-size:14px}
  .options label{gap:4px;font-size:13px}article h2{font-size:21px}h2{font-size:19px}
  footer{display:grid}footer details{max-width:none}blockquote{font-size:17px;padding-left:12px}
}
"""


_MODEL = r"""
"use strict";
async function verifyPacket(packet) {
  if (!globalThis.crypto?.subtle)
    throw new Error("此浏览器不支持 Web Crypto 校验，请使用新版浏览器打开本地复核页。");
  const bytes = new TextEncoder().encode(JSON.stringify(packet.items));
  const digest = await crypto.subtle.digest("SHA-256", bytes);
  const hex = Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, "0")).join("");
  if (hex !== packet.packet_sha256)
    throw new Error("复核条目与原始资料指纹不匹配，请重新获取完整复核包。");
}
function newDraft(packet) {
  return {dataset_id: packet.dataset_id, dataset_sha256: packet.dataset_sha256,
    packet_sha256: packet.packet_sha256, reviewer: "",
    items: packet.items.map(({id}) => ({id, checked: false, verdict: null, note: ""}))};
}
function isComplete(item) {
  return item.checked && item.verdict !== null;
}
function validateDraft(packet, draft) {
  if (!draft || draft.dataset_id !== packet.dataset_id || draft.dataset_sha256 !== packet.dataset_sha256 ||
      draft.packet_sha256 !== packet.packet_sha256)
    throw new Error("批次或资料指纹不匹配，请选择当前复核包的 JSON。");
  const reviewer = typeof draft.reviewer === "string" ? draft.reviewer.trim() : "";
  if (!reviewer || Array.from(reviewer).length > 200 || /[\p{Cc}\p{Cf}]/u.test(draft.reviewer))
    throw new Error("请填写 1–200 个字符的标注者姓名或代号，不能包含控制符或不可见格式字符。");
  if (!Array.isArray(draft.items) || draft.items.length !== packet.items.length)
    throw new Error("草稿条目数量不匹配。");
  const byId = new Map(draft.items.map(item => [item?.id, item]));
  const items = packet.items.map(({id}) => {
    const item = byId.get(id);
    if (!item || typeof item.checked !== "boolean" ||
        ![null, "supports", "refutes", "insufficient"].includes(item.verdict) ||
        typeof item.note !== "string" || Array.from(item.note).length > 2000)
      throw new Error("草稿含有缺失、重复或格式错误的条目。");
    return {id, checked: item.checked, verdict: item.verdict, note: item.note};
  });
  return {dataset_id: packet.dataset_id, dataset_sha256: packet.dataset_sha256,
    packet_sha256: packet.packet_sha256, reviewer, items};
}
"""


_UI = r"""
"use strict";
(async () => {
  const el = id => document.getElementById(id);
  const text = (id, value) => { el(id).textContent = value; };
  function message(value, error = false) {
    text("status", value);
    el("status").classList.toggle("error", error);
  }
  let packet;
  try {
    packet = JSON.parse(el("review-data").textContent);
    await verifyPacket(packet);
  } catch (err) {
    const reason = err instanceof SyntaxError ? "无法读取复核条目。" : err.message;
    message("校验失败，已停用导入与导出。" + reason, true);
    return;
  }
  const rows = packet.items, radios = document.querySelectorAll('input[name="verdict"]');
  let draft = newDraft(packet), index = 0, dirty = false;
  const current = () => draft.items[index];
  function progress() {
    const done = draft.items.filter(isComplete).length;
    text("count", "已完成 " + done + " / " + rows.length);
    el("progress").value = done;
    el("pending").disabled = done === rows.length;
    el("clear").disabled = current().verdict === null;
    text("state", isComplete(current()) ? "本条已完成" : current().checked ? "待选择判断" :
      current().verdict !== null ? "待核对原页" : "本条未完成");
    text("length", Array.from(current().note).length + " / 2000");
    rows.forEach((row, i) => {
      el("jump").options[i].textContent = (i + 1) + " / " + rows.length + "  " +
        (isComplete(draft.items[i]) ? "✓  " : "") + row.id + " · " + row.title;
    });
  }
  function show(i) {
    index = i;
    const row = rows[index];
    el("jump").selectedIndex = i;
    el("prev").disabled = i === 0;
    el("next").disabled = i === rows.length - 1;
    text("paper-id", "arXiv  " + row.arxiv_id);
    text("row-id", row.id);
    text("pdf", "打开 PDF 第 " + row.page + " 页 ↗");
    el("pdf").href = row.pdf + "#page=" + row.page;
    for (const id of ["title", "before", "quote", "after", "claim"]) text(id, row[id]);
    text("locator", "PDF 第 " + row.page + " 页 · 规范化字符区间 [" + row.char_start + ", " + row.char_end + ")");
    text("hash", "SHA-256  " + row.artifact_sha256);
    el("checked").checked = current().checked;
    radios.forEach(r => { r.checked = r.value === current().verdict; });
    el("note").value = current().note;
    progress();
  }
  function changed() {
    dirty = true;
    message("有未导出的更改。关闭或刷新页面前，请导出 JSON。");
    progress();
  }
  rows.forEach(() => el("jump").add(new Option()));
  text("dataset", "批次 " + packet.dataset_id);
  text("dataset-hash", "数据集 SHA-256  " + packet.dataset_sha256);
  text("packet-hash", "复核包 SHA-256  " + packet.packet_sha256);
  el("progress").max = rows.length;
  el("reviewer").value = "";
  el("reviewer").oninput = event => { draft.reviewer = event.target.value; changed(); };
  el("checked").onchange = event => { current().checked = event.target.checked; changed(); };
  radios.forEach(r => { r.onchange = () => { current().verdict = r.value; changed(); }; });
  el("clear").onclick = () => {
    current().verdict = null;
    radios.forEach(r => { r.checked = false; });
    changed();
  };
  el("note").oninput = event => {
    const chars = Array.from(event.target.value);
    if (chars.length > 2000) event.target.value = chars.slice(0, 2000).join("");
    current().note = event.target.value;
    changed();
    if (chars.length > 2000) message("备注最多 2000 个字符，已保留前 2000 个。", true);
  };
  el("jump").onchange = event => show(event.target.selectedIndex);
  el("prev").onclick = () => show(index - 1);
  el("next").onclick = () => show(index + 1);
  el("pending").onclick = () => {
    for (let step = 1; step <= rows.length; step++) {
      const i = (index + step) % rows.length;
      if (!isComplete(draft.items[i])) { show(i); break; }
    }
  };
  el("save").onclick = () => {
    let result;
    try { result = validateDraft(packet, draft); }
    catch (err) { message(err.message, true); el("reviewer").focus(); return; }
    const blob = new Blob([JSON.stringify(result, null, 2) + "\n"], {type:"application/json"});
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = "review-" + packet.dataset_sha256.slice(0, 12) + ".json";
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 30000);
    dirty = false;
    message((result.items.every(isComplete) ? "已请求导出全部复核结果。" : "已请求导出草稿。") + "请在下载目录确认文件。");
  };
  el("load").onclick = () => el("file").click();
  el("file").onchange = async event => {
    const file = event.target.files[0];
    event.target.value = "";
    if (!file) return;
    el("load").disabled = true;
    try {
      if (file.size > 4 * 1024 * 1024) throw new Error("草稿文件超过 4 MB。");
      const incoming = validateDraft(packet, JSON.parse((await file.text()).replace(/^\uFEFF/, "")));
      if (dirty && !confirm("导入后会替换本页尚未导出的更改，是否继续？")) return;
      draft = incoming;
      dirty = false;
      el("reviewer").value = draft.reviewer;
      const pending = draft.items.findIndex(item => !isComplete(item));
      show(Math.max(0, pending));
      message(pending < 0 ? "已导入完整复核结果。" : "已导入草稿，当前为首条未完成记录。");
    } catch (err) {
      message(err instanceof SyntaxError ? "无法读取 JSON，请检查草稿文件。" : err.message, true);
    } finally { el("load").disabled = false; }
  };
  window.addEventListener("beforeunload", event => {
    if (dirty) { event.preventDefault(); event.returnValue = ""; }
  });
  show(0);
  el("save").disabled = false;
  el("load").disabled = false;
  message("本页不自动保存。可以导出未完成的草稿，稍后再导入。");
})();
"""
