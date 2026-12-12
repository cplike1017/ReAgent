# V2.2 · PDF 全文检索与原文定位

## 在科研工作区核对原文

1. 在「文献库」找到已绑定全文 PDF 的论文版本，点击「索引全文」。例如「已索引 2/3 页」表示有两页提取出文字，另一页需要人工查看。
2. 在「检索」中选择「项目内」，输入只在正文出现的术语。默认进行本地词法检索。勾选「启用语义排序」后，系统会将查询和未缓存的候选文本发送给配置的嵌入服务。
3. 在标为「全文」或「证据」的结果上点击「定位原文」。系统核对项目、资料哈希、页码、字符范围和实际原文后，展示命中片段与上下文。

创建索引和搜索均不修改阅读记录。打开原文后，当前快照的对应页才会记入已读范围。索引覆盖、阅读范围和主张的科学核验状态各自独立。

## 接口

下列路径均以 `/api/research/projects/{project_id}` 为前缀。需开启 `RESEARCH_ENABLED` 并使用同一个项目内的记录 ID。

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| POST | `/papers/{paper_version_id}/index` | 无请求体。本地校验并建立 PDF 索引，重复调用复用已有索引。加 `?rebuild=true` 可重新提取。 |
| GET | `/indexes?limit=50&offset=0` | 分页返回 `items` 和总数 `total`，每页最多 200 份。 |
| POST | `/search` | 搜索本项目的论文、已索引页段、证据或主张。 |
| GET | `/queries` | 查看保存的查询、检索模式、覆盖统计、警告及结果引用。 |
| GET | `/sources/chunks/{record_id}` | 从同一资料重新提取片段，返回 `before`、`highlight`、`after` 等定位信息。 |
| GET | `/sources/chunks/{record_id}/preview.png` | 查看对应 PDF 物理页。 |

建索引返回 `project_id`、`paper_version_id`、`artifact_id`、`artifact_sha256`、`page_count`、`indexed_pages`、`chunk_count`、`index_version`、`extraction_method` 和 `created_at`。重建先完整提取，成功后再以一个事务替换旧索引。提取失败保留原数据。

以下请求体也适用于 Agent 工具 `research_search_project`，调用工具时需额外传入 `project_id`。

```json
{
  "query": "target network",
  "resources": ["papers", "evidence", "claims", "chunks"],
  "semantic": false,
  "limit": 10
}
```

API 与工具保留此前的默认资源范围 `papers`、`evidence` 和 `claims`。显式加入 `chunks` 才检索 PDF 页段。若只查已索引的正文，请设置 `"resources": ["chunks"]`。API 的 `semantic` 缺省为 `true`，本地检索应显式设为 `false`。每次最多返回 50 条。

## 搜索覆盖和成本

- 词法检索按批次遍历所选资源，能命中第 1000 条之后的资料。论文记录检索元数据和摘要或文本笔记，文本资料最多取前 50,000 字节，拼接后的候选最多 50,000 字符。正文检索覆盖已成功索引的文字页。
- `coverage.scanned` 记录扫描总数。语义排序按词法分数选取前 64 条，每条最多发送前 2,000 字符，每批最多 16 条，另发送一次查询。未命中缓存时最多 5 次嵌入请求。`semantic_truncated` 为真时，语义候选仅覆盖其中一部分。低词法相关度的语义近义词可能因此漏检。
- `mode` 为 `lexical`、`hybrid` 或 `lexical_fallback`。嵌入失败时仍可查看词法命中及 `warnings`。候选向量按项目、资源类型、记录、输入摘要和模型复用。查询向量不缓存。
- `coverage.indexed_papers` 表示本次完整扫描的索引数。文件缺失或哈希不符时跳过该 PDF，计入 `skipped_papers`。页段被修改、缺失或检索期间发生重建时，`incomplete_indexes` 标明受影响的索引数。可先重试检索，再按需重建。

## 存储与限制

科研 SQLite 第 7 版迁移增加 PDF 索引和页段表，扩展向量缓存类型并保留旧记录。数据库内会保存规范化页段原文、查询和候选向量。备份时同时保存数据库与项目资料目录。

当前 `page-window-v1` 按页提取文本，将连续空白合并为单个空格。每段至多 900 字符，相邻窗口重叠约 120 字符。页码从 1 开始，`char_start` 和 `char_end` 是规范化页文本中从 0 开始的 Unicode 码点半开区间。定位以服务端返回的高亮片段为准。相同项目、版本、快照、解析方式、文本和位置会产生相同页段 ID。解析器版本变化后重建可能产生新 ID，请重新检索。

单份 PDF 限制为 2,000 页、400 万个规范化字符，并受项目资料大小配置约束。超限返回 HTTP 413。加密、无法解析、缺少全文或所有页面无文字层时返回 HTTP 422。系统不做 OCR。已损坏或缺失的资料需先按原 SHA-256 恢复，重建无法代替恢复原始文件。

## 离线回归

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_research_indexes.py tests/test_research_hybrid_search.py tests/test_research_sources.py
```
