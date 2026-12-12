# 通用科研基础：项目、资料与证据闭环

截至 2026-12-12，ReAgent 支持在本地单用户项目中归档论文版本、索引 PDF、重开来源、比较文献和管理实验协议。可从 [Research 工作台](research-workspace-v22.md)、科研 API 或 Web 聊天进入。聊天工具通过 ToolGateway 调用与 API 相同的 ResearchService。

- **V2.1** [摘要与 PDF 分开记录](research-provenance-v21.md)，证据按原始快照定位。协议校验按后端默认值、公共参数、条件覆盖的顺序计算有效参数。
- **V2.2** [PDF 索引和原文定位](research-indexes-v22.md)支持按版本建立页段索引，查找正文并核对原始页。工作台可保存摘录和待核验主张、对照论文、编辑[实验协议](research-protocols.md)、比较版本、查阅[阶段证据与复现清单](research-workflows.md)。
- **能力边界** [SB3 2.7.0 参数校验](research-backends.md)只覆盖 PPO、DQN 的静态子集。阶段记录来自外部资料，仍需人工复核。批量资料集、OCR、自动调度、训练执行与多 seed 统计未实现。[独立 Redis Worker](research-worker-v22.md) 已接入科研服务。

首个 PPO 样例展示 Project → Artifact → PaperVersion → EvidenceSpan → Claim → Markdown Report 的引用链。研究问题、算法和环境由项目决定。完整交付进度见[改进计划](rl-research-assistant-improvement-plan.md#m1-acceptance-backlog)。

## 1. 启用与存储

在项目根目录安装现有 `requirements.txt`，不需要增加依赖。在 `.env` 配置：

```env
RESEARCH_ENABLED=true
DATABASE_URL=sqlite:///./data/agent.db
RESEARCH_ARTIFACT_DIR=./data/research-artifacts
RESEARCH_MAX_ARTIFACT_BYTES=20971520
SANDBOX_DIR=./data/mcp_fs
```

```bash
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

开关默认关闭，关闭时科研接口返回 503/`research_disabled`，不创建科研表。更改开关或目录后重启 API；这些字段不在 Settings 页在线修改列表中。基础科研 API 和离线样例不使用 Redis 或模型；项目混合检索在 `semantic=true` 时使用配置的 embedding，失败会保留词法结果并记录降级模式。

**已有数据请先[备份数据库和资料目录](#6-备份恢复与回滚)。** 科研表沿用 `DATABASE_URL`，独立使用 `research_schema_migrations` 记录版本。启用科研功能后打开仓储时执行迁移，当前版本为 **v7**。从 v5 升级会先执行 [v6 来源迁移](research-provenance-v21.md#旧数据升级)，再增加 v7 索引与页段表并扩展向量缓存。已有论文需要手动建立正文索引。迁移在 SQLite 事务中完成，失败回滚，遇到未知版本拒绝启动科研模块。原 Session/Execution 表及 `user_version` 保留原有语义。

Artifact 存放于 `RESEARCH_ARTIFACT_DIR/<project_id>/<sha256>`。先落盘再写元数据；异常中断可能留下未引用的 hash 文件，重试可复用。没有自动垃圾回收，也不应在未检查数据库引用前删除文件。

Docker Compose 已将 API 的 Artifact 目录设为 `/data/research-artifacts`，保存在 `agent_data` 卷内。容器的 `SANDBOX_DIR` 是容器路径；建议在容器环境中设置为 `/data/research-imports`，再把资料放入该目录。不要直接沿用 Windows 主机绝对路径。

当前使用固定 `owner=local`；项目关联隔离可以防止错引资料，但不是用户认证或租户权限控制。沿用本地单用户部署方式。

## 2. 离线 PPO 样例

```bash
python -m demos.research_foundation_demo --output data/research-demo
```

该命令创建新目录，不覆盖既有样例。输出包括：

| 文件/目录 | 用途 |
| --- | --- |
| `research.db` | 可重新打开的科研记录数据库 |
| `sources/` | 固定论文元数据、摘要短摘录、合成指标及来源说明 |
| `artifacts/` | 按项目和 SHA-256 归档的不可变快照 |
| `report.md` | 来源范围、证据定位、待核验主张与限制 |
| `manifest.json` | 项目 ID、来源与报告 hash、未训练和合成数据标记 |

Demo 登记 3 篇固定版本论文。其中 PPO v2 绑定一个摘要短摘录；另外两篇只有元数据。合成 CSV 只用于展示 Artifact 归档，未计算均值、置信区间或算法排名。样例的来源和核查日期见 [fixture 说明](../demos/fixtures/research/README.md)，一次实际生成的报告见 [示例报告](examples/ppo-research-foundation-report.md)。

同一数据库状态反复导出的报告内容相同；新建 Demo 会得到不同记录 ID 和时间。需要在 API 中浏览 Demo 时，将 `DATABASE_URL` 和 `RESEARCH_ARTIFACT_DIR` 改为该输出目录中的数据库与快照目录，然后重启服务。

## 3. 最小 API 流程

Web 聊天工具用法与离线对话验收见[第 8 节](#research-chat-tools)。

将 `demos/fixtures/research/ppo_abstract_excerpt.txt` 复制到已配置的 `SANDBOX_DIR`。服务启动后，可执行：

```python
from pathlib import Path
import httpx

with httpx.Client(base_url="http://127.0.0.1:8000/api/research", timeout=30) as client:
    def post(path, payload):
        response = client.post(path, json=payload)
        response.raise_for_status()
        return response.json()

    project = post("/projects", {
        "title": "PPO 单智能体复现",
        "question": "复现 PPO 前，哪些实现与评估细节需要核对？",
    })
    base = f"/projects/{project['project_id']}"
    artifact = post(base + "/artifacts/import", {"path": "ppo_abstract_excerpt.txt"})
    paper = post(base + "/papers/import", {
        "source": "arxiv",
        "source_id": "1707.06347",
        "version": "v2",
        "title": "Proximal Policy Optimization Algorithms",
        "artifact_id": artifact["artifact_id"],
        "content_scope": "abstract",
    })
    text_response = client.get(base + f"/papers/{paper['paper_version_id']}/text")
    text_response.raise_for_status()
    span = post(base + "/evidence", {
        "paper_version_id": paper["paper_version_id"],
        "page": 1,
        "quote": text_response.json()["text"],
    })
    post(base + "/claims", {
        "text": "摘要提到多轮小批量更新，具体实现细节仍需核对全文。",
        "kind": "fact",
        "evidence_links": [{"evidence_id": span["evidence_id"], "relation": "supports"}],
    })
    report = client.get(base + "/report")
    report.raise_for_status()
    Path("ppo-report.md").write_text(report.text, encoding="utf-8")
    print(project["project_id"])
```

每次创建项目都产生新 ID；论文导入的唯一键是同一项目中的 `source + source_id + version`。上面的来源信息由调用方声明，服务不联网核验论文作者、标题或文件出处。

## 4. 接口目录

所有路径以 `/api/research` 开头；`p` 是项目 ID，`v` 是论文版本 ID。

| 方法 | 路径 | 行为 |
| --- | --- | --- |
| POST / GET | `/projects` | 创建 / 分页列出项目 |
| GET | `/projects/{p}` | 项目详情 |
| GET | `/literature/arxiv/search` | 结构化搜索明确 arXiv 版本 |
| POST | `/projects/{p}/artifacts/import` | 从沙箱相对路径归档文件 |
| GET | `/projects/{p}/artifacts/{id}/content` | 校验大小与 hash 后下载快照 |
| POST | `/projects/{p}/papers/import` | 导入版本元数据，可绑定资料 |
| POST | `/projects/{p}/papers/import/arxiv` | 核对精确版本并保存摘要快照 |
| POST | `/projects/{p}/papers/import/arxiv/full-text` | 核对精确版本并保存受限 PDF 快照 |
| GET | `/projects/{p}/papers/{v}/text` | 提取指定页的文本片段 |
| POST | `/projects/{p}/papers/{v}/index` | 索引 PDF，`?rebuild=true` 重建 |
| GET | `/projects/{p}/indexes` | 分页查看索引和覆盖页数 |
| POST | `/projects/{p}/search` | 检索项目资料，`resources` 显式加入 `chunks` 可查正文 |
| GET | `/projects/{p}/queries` | 查询历史、检索模式与覆盖信息 |
| GET | `/projects/{p}/sources/{kind}/{id}` | 按 `evidence` 或 `chunks` 记录 ID 重开原始片段和上下文 |
| GET | `/projects/{p}/sources/{kind}/{id}/preview.png` | 核对相同定位并返回对应 PDF 物理页图像 |
| POST | `/projects/{p}/evidence` | 保存摘录，可用查询参数 `expected_artifact_id` 防止快照切换 |
| POST | `/projects/{p}/claims` | 登记主张，可关联已有证据 |
| GET | `/projects/{p}/{resource}` | 列出 artifacts/papers/evidence/claims/method_cards |
| GET | `/projects/{p}/{resource}/{id}` | 查询同项目记录 |
| GET | `/projects/{p}/report` | 下载确定性 Markdown 报告 |
| GET | `/projects/{p}/exports/comparison.csv` 或 `/projects/{p}/exports/references.bib` | 下载项目比较矩阵或版本引用 |
| POST / GET | `/projects/{p}/experiments` | 创建或列出实验，详见[修订与导出](research-protocols.md)和[阶段与清单](research-workflows.md) |

列表参数 `limit=1..200`（默认 50）、`offset=0..2^63-1`。文本参数 `page>=1`、`offset=0..2^63-1`、`limit=1..20000`（默认 20000）；返回 `next_offset`、`truncated`、内容范围及解析器版本。报告在单个数据库快照中读取关联记录，每类最多 1000 条，超限返回 422，不静默漏掉后续条目。

领域错误格式是 `{"detail":{"code":"...","message":"..."}}`。不存在或跨项目引用返回 404；来源变更/资料校验失败返回 409；单文件超限返回 413；资料不可解析、摘录不存在等返回 422。请求 Schema 校验错误沿用 FastAPI 的 422 detail 列表格式。

## 5. 数据与证据契约

- 项目隔离：所有详情、下载和关联都带 `project_id`，SQLite 复合外键约束关联必须来自同一项目。数据库事务保护多表写入和并发版本导入。
- 资料导入：只接受沙箱内相对路径，拒绝绝对路径、越界与指向沙箱外的符号链接。支持 PDF、UTF-8 TXT/Markdown/CSV/JSON/JSONL；默认文件上限 20 MiB。文件类型依据后缀声明，解析在读取时验证。
- 快照：同一项目中相同 hash 返回同一 Artifact，保留首次文件名和 MIME 类型。修改源文件会产生新快照；读取或下载前校验归档文件的大小与 hash。
- 论文版本：arXiv ID 不含版本后缀，`version` 规范为 `vN`，URL 必须指向该版本；DOI 使用规范 ID 并转小写。版本首次导入后元数据不可覆盖，可从仅元数据状态补绑一次资料。专用 arXiv 全文入口允许把 metadata/abstract 提升为已校验 PDF，并保留 `abstract_artifact_id`；notes 或已有其他全文不会被替换。更改标题/作者等会返回冲突；没有通用编辑和删除接口。
- 绑定资料时声明 `abstract/full_text/notes`。`read_scope=metadata` 表示当前快照尚无已读页记录。`selected_pages` 和 `read_pages` 记录读过片段或保存过证据的页。归档、索引和检索均不增加已读页。升级为 PDF 后，摘要第 1 页不计入 PDF 页码，历史归属不明的页保留在 `unattributed_read_pages`。
- 保存证据时，同一版本、同一快照、同页的相同规范摘录会复用原证据。已保留的摘要和 PDF 可各有一份相同引文。重开证据时校验原快照、SHA-256、页码、字符范围及实际文本，打开旧摘要不会修改当前 PDF 的阅读记录。
- 定位：PDF 使用从 1 开始的物理页号；文本文件只有逻辑页 1。空白统一为单个空格后精确匹配，记录规范文本中的 Unicode 字符偏移（左闭右开）、源文件 hash、摘录 hash 和解析器版本。重复摘录默认取该页首次匹配位置。
- 核验：`locator_verified=true` 仅证明摘录在导入资料中。Claim 的 `fact/inference/hypothesis` 是调用方分类，`supports/refutes/background` 是声明的关联；`verification_status` 始终为 `unverified`，API 拒绝伪造已核验状态。没有证据的主张会在报告中注明。
- 解析限制：不支持 OCR、密码 PDF 或结构化表格识别，解析失败不产生证据；资料导入不执行文件内容。当前无后台解析任务或沙箱进程，适合有限大小的本地可信资料。

## 6. 备份、恢复与回滚

升级前停止 API 和所有共用该 SQLite 的 Worker，备份数据库及整个 Artifact 目录到一个新目录。使用 SQLite backup API 生成一致的数据库副本，避免在 WAL 模式下只复制主文件而漏掉已提交数据：

```python
import shutil
import sqlite3
from pathlib import Path

backup = Path("data/research-backup-001")
backup.mkdir(parents=True, exist_ok=False)
with sqlite3.connect("data/agent.db") as source:
    with sqlite3.connect(backup / "agent.db") as target:
        source.backup(target)
shutil.copytree("data/research-artifacts", backup / "research-artifacts")
```

路径需替换成实际配置。备份期间保持服务停止，保证数据库与文件副本属于同一状态。恢复时在新目录复制备份、把两个配置指向恢复副本，然后启用科研 API 检查项目数、论文关联、证据、报告以及每份文件 hash，再恢复写入。

功能回滚可设置 `RESEARCH_ENABLED=false` 后重启，保留新增表和资料，不自动反向删表。旧版本程序不要修改较新科研 schema；要回退数据版本时使用经过验证的完整备份。

## 7. 验收与接续工作

```bash
python -m pytest -q tests/test_research_foundation.py tests/test_research_provenance.py
python -m pytest -q tests/test_research_indexes.py tests/test_research_hybrid_search.py tests/test_research_sources.py
python -m pytest -q tests/test_research_workspace.py tests/test_research_comparison_ui.py tests/test_research_protocol_ui.py
python -m pytest -q
```

V2.2 的检索和来源测试覆盖迁移、重启复用、项目隔离、损坏与扫描件、重建、向量降级、旧摘要重开和 PDF 原页定位。V2.1 的[双模式离线回归](evaluation-v21.md)可用 `python -m evals.runner --offline-both --output evals/runs/v21-pair` 运行，使用新的输出目录。两类测试均以工程契约为目标。

[验收清单](rl-research-assistant-improvement-plan.md#m1-acceptance-backlog)区分工程回归、真实论文人工标注与多任务人工语义评审。下述 2026 年 9 月的 DQN 单任务采用当时的评分规则。新版 `research-model-dqn-v2` 增加成功顺序、同一快照同页引用和答案约束，需独立运行并保留结果。

### 2026 年 9 月历史记录

M0/R01 历史验收（2026-09-20）：科研专项 38 passed；全量 443 passed、3 skipped，保留一个既有 Starlette/AnyIO 弃用警告。独立审查复核通过；CLI 样例、SQLite backup/restore、归档 hash 和报告一致性已验证。基线测试同时修正了一处 fakeredis 空 Stream 同毫秒复用 ID 的夹具问题，Redis 生产实现未改动。

M1 工具接入验收（2026-09-20）：新增工具/脚本对话测试 15 passed；全量 458 passed、3 skipped，跳过项为 Windows 符号链接权限限制，另有一个既有依赖弃用警告。独立审查发现的样例 Trace 模型标签已修正为 `scripted-research-fixture`，修正后 15 项专项测试再次通过。实际运行的 7 次工具调用产物保存在本地 `output/research-tools-20260920-verified/`，包括对话、报告与 Trace；这些结果不构成真实模型科研评测。

M1/R02 结构化文献验收（2026-09-20）：最终全量回归 472 passed、3 skipped，保留同一个依赖弃用警告。Docker Compose 使用临时测试覆盖启用科研服务和 Stub 模型，真实 arXiv 搜索与进程内缓存通过；`1707.06347v2` 的精确版本摘要导入、重复导入去重和读取 SHA-256 一致性通过。Redis Worker 的两个 Stub 队列任务均到达 `SUCCEEDED`。这些结果验证工程链路，不是全文核验、真实模型科研质量或训练结果。

M1/R03 全文快照验收（2026-09-20）：9 项下载/提升专项契约与 85 项科研组合回归通过；最终全量 481 passed、3 skipped，保留同一个依赖警告。Docker 实际导入 `1707.06347v2` 的 2,923,532-byte、12 页 PDF，重复调用复用同一 Artifact，页读取 SHA-256 一致；摘要提升路径保留原摘要并列出两份 Artifact。这些结果不表示已读完 12 页，也不构成语义或科学核验。

M1 固定证据工程门槛（2026-09-20）：`research-evidence-v1` 包含 10 份明确标注为 synthetic 的文本资料和 30 条 Claim。独立 CLI 运行验证 10 个 Artifact/版本重复导入复用、30 个定位全部可重开、所有 Artifact hash 一致、所有 Claim 保持 `unverified`，且 `model_calls=0`、`training_executed=false`。科研/评测组合回归 94 passed；最终全量 484 passed、3 skipped，保留同一个依赖警告。这满足规模与引用链的离线工程验收，不替代真实公开论文的语义标注集或真实模型任务。

M1 真实供应商验收脚本（2026-09-20）：新增隔离的公开 DQN `1312.5602v1` 任务，要求模型完成 `research_read_page`、`research_create_evidence`、`research_create_claim` 和 `research_export_report`，并从持久记录重新评分。实际诊断运行成功固定 483,443-byte、9 页 PDF，随后供应商在首次模型请求返回 HTTP 401 无效令牌；manifest 正确记录 `model_calls=1`、零工具调用和失败门槛，未生成 Evidence/Claim，也未执行训练。该结果只证明失败路径可审计；更换有效凭据并得到通过的独立运行前，真实模型任务验收仍未完成。新增验收后科研组合回归 83 passed；最终全量 488 passed、3 skipped，保留同一个依赖警告。

配置修正后的独立运行通过：DeepSeek 实际读取 page 1，第一次摘录因不在规范化页文本中被服务拒绝，随后重试并成功保存一个 EvidenceSpan、一个关联的 `unverified` Claim 和报告。运行共 6 次模型调用、5 次工具请求、59,893 tokens；最终答案和报告均包含持久化 ID，`training_executed=false`。Docker API/Worker 也已从临时 Stub 覆盖切换到 DeepSeek，健康检查和一个真实队列消息通过。该结果证明单个公开非 PPO 任务的工具/持久化闭环，不代表论文语义已经人工核验，也不代表多任务科研质量或成本达到发布标准。

工具白名单复测使用同一论文和验收标准，只暴露 4 个必需工具：5 次模型调用、4 次工具调用、18,143 tokens，一次通过，较前次总 token 减少约 69.7%。这说明工具 Schema 是主要上下文成本之一；该白名单仅用于固定验收运行，不改变 Web 默认工具集。

2026-09-22 接续 R04。此前已交付 Web Agent 工具、R02/R03 导入、固定 10/30 工程集、DQN 单例、持久检索、比较与引用导出、Library/Evidence Inspector 最小界面。当日新增方法卡、不可变协议草稿、M2 结构化交接、分级复现清单和两份应用 Skill，随后补充 SB3 2.7.0 静态参数子集和环境、数据、依赖锁 Artifact 指纹。当时科研 Schema 为 v5，Web 科研工具共 30 个。

M1 检索切片验收（2026-09-20）：6 项查询/迁移契约、90 项科研组合回归通过；最终全量 495 passed、3 skipped，保留同一个依赖警告。Docker 在持久 `/data` 上应用迁移 `[1,2]`，真实 `qwen3.7-text-embedding` 返回 1024 维向量；两篇 synthetic 元数据的重复混合查询保持同一首位结果、2 个候选缓存和 2 条查询历史，API 重启后历史仍可读取。该验收不表示 PDF 全文已建立向量索引或结果经过人工语义判定。

M1 比较与引用导出验收（2026-09-20）：项目级 CSV/BibTeX API 和两个 Agent 工具契约通过；科研组合 93 passed，最终全量 498 passed、3 skipped，另有 5 条既有 PyMuPDF SWIG 类型弃用警告。重复导出逐字节一致，跨项目资料不会进入结果；CSV 只汇总已保存的来源、阅读范围、Evidence 数量和关联 Claim，BibTeX 保留精确版本。该导出不推断论文方法结论，也不完成 Claim 的语义核验。

M1 Library/Evidence Inspector 验收（2026-09-20）：前端专项 109 passed；最终全量 504 passed、3 skipped，保留同样 5 条既有 PyMuPDF SWIG 类型弃用警告。Docker 重建后确认 `/data` 项目仍可读取；独立临时数据库中的 Project→Paper→Evidence→Claim 链在真实浏览器中完整显示。Playwright 在桌面和 390×844 移动视口核对了项目导航、三种导出、精确版本导入、阅读范围、原文定位与 `unverified` 关系；实际 422 导入失败保留输入并恢复控件。浏览器控制台仅有未配置 `favicon.ico` 的既有 404，不影响功能。

<a id="research-chat-tools"></a>

## 8. Web 聊天科研工具

启用 `RESEARCH_ENABLED=true` 并重启 API 后，Web 直连聊天共注册 30 个科研工具：以下 18 个文献/证据工具，加上 [R04 的 8 个方法卡/协议工具](research-protocols.md#web-agent-工具)和 [M2 的 4 个交接/清单工具](research-workflows.md#api-与工具)。主 Agent 使用现有模型选择工具；ReAct 和 Plan 执行均沿用 ToolGateway。关闭科研开关时不注册工具、不创建科研表。API 与工具共享服务、数据库和快照目录。

| 工具 | 用途 |
| --- | --- |
| `research_create_project` | 保存用户指定的问题与范围 |
| `research_list_projects` / `research_get_project` | 分页找项目、读取项目范围 |
| `research_import_artifact` | 从已配置沙箱的相对路径保存快照 |
| `research_import_paper` | 登记来源版本并可绑定项目资料 |
| `research_search_arxiv` | 结构化搜索明确版本、摘要、日期和分类 |
| `research_search_project` / `research_list_queries` | 检索项目记录与已索引的 PDF 页段，复查持久查询历史 |
| `research_import_arxiv` | 重新查询精确版本并保存摘要快照 |
| `research_import_arxiv_full_text` | 下载并校验精确版本 PDF，保存全文快照 |
| `research_list_records` / `research_get_record` | 查询项目的 artifacts/papers/evidence/claims/method_cards |
| `research_read_page` | 返回页片段、来源 hash、范围及 next_offset |
| `research_create_evidence` | 校验摘录真实存在于指定资料页 |
| `research_create_claim` | 保存证据关联与待核验主张 |
| `research_export_report` | 返回含项目 ID 的 Markdown 正文 |
| `research_export_comparison` | 返回项目论文、阅读范围、证据数和关联主张的 CSV |
| `research_export_bibtex` | 返回项目内精确论文版本的 BibTeX |

将资料放入 `SANDBOX_DIR` 后，可在 Web 聊天中输入：

> 列出已有研究项目。如果没有“DQN 评估协议比较”，按这个主题创建一个项目。将沙箱里的 notes.txt 归档为本地资料 v1，范围标为 notes。阅读资料，摘录一条确实存在的原文，保存为待核验主张并导出证据报告。这次只整理文献。

实际模型是否正确执行需要任务评测；Stub 不会自行理解并规划这个新流程。工具不绑定 PPO，也不自动选择训练任务。已有项目时最好在消息中给出目标 `project_id`；会话没有隐含的全局当前项目。除创建或列出项目及在线检索 arXiv 外，项目内工具都要求显式项目 ID，证据与资料关联由服务端校验。

分页列表默认 50、最多 200 条；页读取最多 20000 字符，`next_offset` 非空时继续读取。通用 `resource` 接受 artifacts/papers/evidence/claims/method_cards 五种集合。请先从工作台或 API 为 PDF 建立索引，`research_search_project` 才能查找相应的 `chunks`。额外输入字段和 `verification_status=verified` 被拒绝。错误保留 `research_not_found`、`research_invalid`、`research_conflict` 等领域代码，模型应先核对来源和参数。创建项目、证据与主张尚无业务幂等键；Gateway 不自动重试这些领域失败，超时后需先查询是否已经写入，避免重复创建。

同一链路保留工具结果、会话消息和现有 Trace（按 Trace 配置采集）。`locator_verified` 仅证明摘录定位；`verification_status` 固定为 `unverified`。导出报告返回正文，不创建额外文件；二进制资料下载仍走 API。

比较矩阵和引用也只从单个项目的持久记录生成：`GET /api/research/projects/{project_id}/exports/comparison.csv` 汇总论文版本、来源、阅读范围、Evidence 数量和已关联的待核验 Claim；`GET /api/research/projects/{project_id}/exports/references.bib` 为 arXiv、DOI 或本地来源生成稳定引用键和版本字段。两种导出均不会从标题或摘要推断方法结论，也不会将 Claim 提升为已核验。

Web 运行时和独立 Redis Worker 分别初始化科研服务，共用 SQLite 和资料目录。编排中的 researcher 档案可使用 `research_*`，其他专用档案保持原白名单。单用户项目关联校验不等同于多用户权限控制。

### Research 工作区

从左侧 **Research** 选择或创建项目，操作说明见[工作台指南](research-workspace-v22.md)。

| 区域 | 可做的事 |
| --- | --- |
| 文献库 | 导入精确 arXiv 版本的摘要或完整 PDF，查看已读页和索引覆盖，建立或重建索引。失败时可保留输入重试。 |
| 检索 | 在项目内查找已存记录和已索引正文，复用最近查询，或切换到 arXiv 在线搜索并导入。 |
| 主张与证据 | 经关联证据定位来源，打开高亮片段与上下文。有 PDF 时可核对物理页。可从阅读器保存原文摘录和待核验主张。 |
| 论文对比 | 选择 2–4 个论文版本，对照阅读范围、证据、主张和缺项，导出所选 CSV。项目级 CSV、BibTeX 和 Markdown 报告单独提供。 |
| 实验协议 | 用表单或完整 JSON 编辑草稿、静态检查并保存不可变版本。查看版本差异、阶段详情和复现清单，按版本导出。 |

编辑协议时，其他窗口已保存新版本会触发 409 冲突。请核对最新版本后再决定是否以本地内容修订。输入暂存于当前页面，关闭或刷新前请保存。

### 项目混合检索与查询历史

先在「文献库」点击「索引全文」，或调用 `POST /api/research/projects/{project_id}/papers/{paper_version_id}/index`，无需请求体。重复请求复用索引。重建可加 `?rebuild=true`，失败保留原索引。正文仅覆盖 PDF 中成功提取文字的页面。存储内容、长度上限和错误处理见[索引说明](research-indexes-v22.md)。

```http
POST /api/research/projects/{project_id}/search
Content-Type: application/json

{"query":"value learning control","resources":["papers","evidence","claims","chunks"],"semantic":false,"limit":10}
```

工作台的「项目内」默认对这四类记录做本地词法检索。API 和 `research_search_project` 为兼容旧请求，默认只查 `papers`、`evidence`、`claims`，且 `semantic` 默认为 `true`。只查索引正文可指定 `"resources":["chunks"]`。使用聊天工具时还需传 `project_id`。

词法检索分批遍历选定资源，每次最多返回 50 条。启用语义排序后，查询和词法排名前 64 条中的未缓存文本会发送给配置的嵌入服务，每条最多取前 2,000 字符。候选向量按项目、资源、记录、文本摘要和模型复用，查询向量不缓存。嵌入异常时返回词法结果和警告。

使用 `GET /api/research/projects/{project_id}/queries` 或 `research_list_queries` 分页复查。`mode` 区分 `lexical`、`hybrid` 和 `lexical_fallback`。检查 `coverage` 和 `warnings` 可识别跳过的资料、不完整索引和语义截断。用返回的 `resource` 和 `record_id` 重开 `chunks` 或 `evidence` 命中时，服务端会重新核对原始资料。

### 结构化 arXiv 检索、摘要与全文导入

搜索是项目无关的只读操作；普通关键词取交集，显式字段、布尔表达式和引号原样交给 arXiv。结果包含带版本的 `arxiv_id`、规范 `source_id`/`version`、标题、作者、摘要、首次发布/最近更新日期、分类、版本页与 PDF URL。相同查询在单个 API 进程内缓存 24 小时，响应中的 `cached` 说明是否命中；缓存不跨进程或重启，也不是永久文献索引。

```http
GET /api/research/literature/arxiv/search?query=ti%3A%22multi-agent%20reinforcement%20learning%22&max_results=5&sort_by=relevance
```

选择结果后，用明确的带版本 ID 导入：

```http
POST /api/research/projects/{project_id}/papers/import/arxiv
Content-Type: application/json

{"arxiv_id":"2401.00001v2"}
```

服务端使用 arXiv 官方建议的 `id_list=2401.00001v2` 重新查询并校验返回版本，不接受客户端回传标题或摘要。导入保存 PaperVersion 和 UTF-8 摘要快照，记录首次发布、最近更新、分类、版本 URL 与 Artifact SHA-256；重复导入返回同一版本和快照。摘要可通过 `research_read_page` 读取并建立 EvidenceSpan。

这里的 `content_scope=abstract` 很关键：搜索结果、摘要快照和 PDF URL 都不表示系统下载、解析或读过全文，也不表示主张得到科学验证。上游错误、非法 Atom、缺少明确版本或版本不一致分别返回结构化 `literature_*` 错误，失败不会创建摘要资料。官方接口语义见 [arXiv API User's Manual](https://github.com/arXiv/arxiv-docs/blob/develop/source/help/api/user-manual.md)。

需要全文时调用专用入口：

```http
POST /api/research/projects/{project_id}/papers/import/arxiv/full-text
Content-Type: application/json

{"arxiv_id":"2401.00001v2"}
```

服务端只构造官方 arXiv PDF URL，跟随重定向后再次校验来源；使用 `RESEARCH_MAX_ARTIFACT_BYTES` 同时检查声明长度和实际流式字节数，再检查 MIME、`%PDF-` 标识、加密状态、页数和 PyMuPDF 可解析性。校验完成前不创建 Artifact 或改变论文绑定。摘要已存在时，PDF 成为活动资料并把旧快照保留在 `abstract_artifact_id`；重复调用返回同一 PDF Artifact。`content_scope=full_text` 仅说明完整 PDF 文件已归档。`read_pages` 记录当前快照已返回过片段或保存过定位证据的物理页。扫描页需要人工读取或外部 OCR 处理。

### 离线对话链路验收

```bash
python -m demos.research_tools_demo --output data/research-tools-demo
python -m pytest -q tests/test_research_literature.py tests/test_research_full_text.py tests/test_research_tools.py tests/test_research_foundation.py
```

V2.2 的[公开论文复核包](research-review-v22.md)使用固定 PDF、原文定位与人工判断表。[多任务评测](research-task-suite-v22.md)另行记录模型输出、持久结果、工具失败、耗时与用量。两者均需要独立人工语义复核。

固定 10/30 合成工程证据集可单独运行。

```bash
python -m evals.research_evidence_acceptance --output evals/runs/research-evidence-v1
python -m pytest -q tests/test_research_evidence_acceptance.py
```

输出目录包含 `dataset.json`、10 个 `sources/paper-*.txt`、SQLite、10 个不可变 Artifact、`report.md` 和 `manifest.json`。数据集中的每句话都声明为合成夹具；不得把报告中的 30 条定位当作 RL 文献结论。

真实供应商非 PPO 任务单独运行：

```bash
python -m evals.research_model_acceptance --output evals/runs/research-model-dqn-v2
python -m pytest -q tests/test_research_model_acceptance.py
```

该任务需联网及有效模型配置，拒绝 Stub 和覆盖已有目录。运行器固定公开 `1312.5602v1` PDF，检查成功调用顺序，包括读取第 1 页前 6,000 字符、保存该范围内的摘录、用 `supports` 关联待核验事实和导出报告。回答须给出同一对 Evidence 与 Claim 的完整 ID，说明核验状态与实际阅读范围。失败时保留诊断和可用产物，返回非零退出码。详见[文献任务评分](evaluation-v21.md#文献任务)。

### 离线对话样例的输出

使用新的输出目录，重复路径会拒绝覆盖。该样例通过 AgentRuntime 真正执行 7 次工具调用，依次从返回值取得项目、资料、论文版本和证据 ID。产物包括 `conversation.json`、`report.md`、`trace.jsonl`、`manifest.json`、`research.db`、来源和快照。manifest 保存报告 hash，以及 scripted_model、synthetic_sources、training_executed 等明确标记。

样例采用非 PPO 主题的合成 DQN 笔记与固定脚本模型；为保留全部 fixture 消息，样例单独设置 32 条上下文窗口。它验证工具、存储、证据和消息链路，不代表真实模型自主科研质量、长对话恢复能力或算法性能。实现参见 [工具适配层](../app/research/tools.py) 和 [对话样例](../demos/research_tools_demo.py)。
