"""The offline annotator cannot execute packet text or silently alter review decisions."""
import base64
import hashlib
from html.parser import HTMLParser
import json
import shutil
import subprocess

import pytest


def _packet_sha256(items):
    return hashlib.sha256(json.dumps(items, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def _packet():
    row = {
        "id": "p01-a", "arxiv_id": "1312.5602v1", "title": "A public source",
        "claim": "这是一条待核对的主张。", "page": 3, "char_start": 15, "char_end": 31,
        "quote": "Source evidence.", "before": "Prior context. ", "after": " Following context.",
        "pdf": "papers/1312.5602v1.pdf", "artifact_sha256": "b" * 64,
    }
    items = [row, row | {"id": "p01-b", "claim": "第二条主张。"}]
    return {
        "dataset_id": "rl-pdf-review-v1", "dataset_sha256": "a" * 64,
        "packet_sha256": _packet_sha256(items), "items": items,
    }


class _Scripts(HTMLParser):
    def __init__(self, page):
        super().__init__()
        self.data = {}
        self.tags = []
        self.current = None
        self.feed(page)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        self.tags.append((tag, attrs))
        if tag in ("script", "style"):
            self.current = attrs["id"]
            self.data[self.current] = ""

    def handle_data(self, text):
        if self.current:
            self.data[self.current] += text

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.current = None


def test_packet_is_inert_and_page_has_no_external_dependencies():
    from evals.research_review_page import render_review_page
    packet = _packet()
    attack = '</script><img src="//example.invalid" onerror="alert(1)"> & <b>标题</b>\u2028'
    packet["items"][0].update(title=attack, before=attack, quote=attack, claim=attack)
    packet["packet_sha256"] = _packet_sha256(packet["items"])
    packet["items"][0]["verdict"] = "gold-label"
    page = render_review_page(packet)
    parsed = _Scripts(page)
    assert json.loads(parsed.data["review-data"])["items"][0]["title"] == attack
    assert "gold-label" not in page and attack not in page
    assert not any(t in {"img", "iframe", "object", "link"} or "src" in a for t, a in parsed.tags)
    assert not any("checked" in a for _, a in parsed.tags)
    assert {a["id"] for _, a in parsed.tags if "disabled" in a} >= {"save", "load"}
    csp = next(a["content"] for tag, a in parsed.tags if a.get("http-equiv") == "Content-Security-Policy")
    assert "default-src 'none'" in csp and "connect-src 'none'" in csp
    for key in ("review-model", "review-ui"):
        code = parsed.data[key]
        digest = base64.b64encode(hashlib.sha256(code.encode()).digest()).decode()
        assert f"'sha256-{digest}'" in csp
        assert all(word not in code for word in ("innerHTML", "localStorage", "sessionStorage", "fetch("))


@pytest.mark.parametrize("path", [
    "https://example.invalid/x.pdf", "javascript:alert(1)", "papers/../other.pdf",
    r"papers\..\external.pdf", "//example.invalid/x.pdf", "papers/%2e%2e%2Fx.pdf",
])
def test_only_local_packet_pdfs_can_be_linked(path):
    from evals.research_review_page import render_review_page
    packet = _packet()
    packet["items"][0]["pdf"] = path
    with pytest.raises(ValueError):
        render_review_page(packet)


def test_duplicate_item_ids_refused():
    from evals.research_review_page import render_review_page
    packet = _packet()
    packet["items"][1]["id"] = packet["items"][0]["id"]
    with pytest.raises(ValueError):
        render_review_page(packet)


def _run_model(packet, test):
    from evals.research_review_page import render_review_page
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js unavailable")
    scripts = _Scripts(render_review_page(packet)).data
    code = scripts["review-model"] + "\nconst packet = " + scripts["review-data"] + ";\n" + r"""
const assert = require("node:assert/strict");
""" + test
    completed = subprocess.run([node, "-"], input=code, capture_output=True, text=True, encoding="utf-8", timeout=10)
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout)


def test_web_crypto_checks_rendered_items_in_original_field_order():
    packet = _packet()
    packet["items"][0]["quote"] = "中文 📝 </script> & <b>引文</b>\u2028"
    packet["items"][1] = dict(reversed(list(packet["items"][1].items())))
    packet["packet_sha256"] = _packet_sha256(packet["items"])
    assert _run_model(packet, r"""
if (!globalThis.crypto) globalThis.crypto = require("node:crypto").webcrypto;
(async () => {
  await verifyPacket(packet);
  await assert.rejects(verifyPacket({...packet, packet_sha256: "a".repeat(64)}), /指纹/);
  await assert.rejects(verifyPacket({...packet, items: [...packet.items].reverse()}), /指纹/);
  for (const field of ["quote", "page", "before", "claim", "pdf", "artifact_sha256", "char_start"]) {
    const items = [{...packet.items[0], [field]: "changed"}, packet.items[1]];
    await assert.rejects(verifyPacket({...packet, items}), /指纹/);
  }
  console.log(JSON.stringify(packet.packet_sha256));
})().catch(err => { console.error(err); process.exitCode = 1; });
""") == packet["packet_sha256"]


def test_reviewer_name_is_trimmed_and_checked_by_unicode_code_point():
    assert _run_model(_packet(), r"""
const draft = newDraft(packet);
const review = reviewer => validateDraft(packet, {...draft, reviewer}).reviewer;
for (const invalid of ["", "  ", "\u200B", "\uFEFF甲", "人\u200B名", "a\u202Eb", "A\x00", "甲\t",
                       "a\x85b", "𠮷".repeat(201), "字".repeat(201)])
  assert.throws(() => review(invalid), /标注者/);
assert.equal(review("　乙　"), "乙");
console.log(JSON.stringify(review("  " + "𠮷".repeat(200) + "  ")));
""") == "𠮷" * 200


def test_node_draft_roundtrip_and_strict_import_contract():
    result = _run_model(_packet(), r"""
const fresh = newDraft(packet);
assert.match(fresh.packet_sha256, /^[a-f0-9]{64}$/);
assert.deepEqual(fresh.items, ["p01-a", "p01-b"].map(id =>
  ({id, checked: false, verdict: null, note: ""})));
assert.throws(() => validateDraft(packet, fresh));
fresh.reviewer = "   ";
assert.throws(() => validateDraft(packet, fresh));
fresh.reviewer = "  标注者 甲 ";
fresh.items[0].checked = true;
assert.equal(isComplete(fresh.items[0]), false);
fresh.items[0].verdict = "supports";
fresh.items[0].note = "用原文复核。";
assert.equal(isComplete(fresh.items[0]), true);
assert.equal(isComplete({...fresh.items[0], checked:false}), false);
const result = validateDraft(packet, JSON.parse(JSON.stringify(fresh)));
assert.deepEqual(result, {
  dataset_id: packet.dataset_id, dataset_sha256: packet.dataset_sha256,
  packet_sha256: packet.packet_sha256, reviewer: "标注者 甲",
  items: [{id:"p01-a", checked:true, verdict:"supports", note:"用原文复核。"},
          {id:"p01-b", checked:false, verdict:null, note:""}]
});
assert.deepEqual(validateDraft(packet, {...result, items:[...result.items].reverse()}), result);
for (const verdict of ["supports", "refutes", "insufficient", null]) {
  const modified = {...result, items:[{...result.items[0], verdict}, result.items[1]]};
  assert.deepEqual(validateDraft(packet, modified), modified);
}
for (const change of [
  {packet_sha256:undefined}, {packet_sha256:"0".repeat(64)},
  {dataset_id:"unknown"}, {dataset_sha256:"0".repeat(64)}, {reviewer:null}, {items:[]},
  {items:[result.items[0],result.items[0]]}, {items: [...result.items, result.items[0]]}
]) assert.throws(() => validateDraft(packet, {...result, ...change}));
for (const change of [{id:"wrong"}, {checked:1}, {verdict:"other"}, {verdict:""},
                      {note:null}, {note:"字".repeat(2001)}]) {
  const items = [{...result.items[0], ...change}, result.items[1]];
  assert.throws(() => validateDraft(packet, {...result, items}));
}
console.log(JSON.stringify(result));
""")
    assert result["items"][1]["verdict"] is None
