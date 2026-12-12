# V2.2 科研多任务评测

这套评测对应 [M1-A03](rl-research-assistant-improvement-plan.md#m1-acceptance-backlog)。两道题使用自然语言描述目标，模型自行决定工具调用。自动检查只评估执行、保存的记录、引用与部分边界声明。**即使两项结构检查都通过，仍需人工评审事实、比较与实验设计。**

## 选择运行方式

在仓库根目录启动。每次指定全新的输出目录，已有目录不会被覆盖。

### 离线演练

```powershell
.\.venv\Scripts\python.exe -m evals.research_task_suite --smoke --output evals/runs/v22-smoke
```

不提供 `--papers` 时，运行器在输出目录生成两份标记为合成材料的本地 PDF，论文记录的 `source` 为 `local`。指定下述真实 PDF 目录后，仍可用 `--smoke` 离线检查快照、页读取、工具和协议的完整链路。两种演练都使用固定脚本做决策，`scripted_model=true`，`provider_calls=0`，不会载入模型配置或调用供应商。脚本答案仅用于测试记录关联。

### 固定输入

将两个公开版本的原始 PDF 放在同一目录。`--papers` 指向这个目录。运行器只归档下表指定的两个文件，核对 SHA-256 后才启动模型。即使标题相同，版本或字节不符也会失败。运行器不会下载、替换或修改原始文件。

| 文件名 | 论文 | 固定 SHA-256 |
| --- | --- | --- |
| `1312.5602v1.pdf` | [Playing Atari with Deep Reinforcement Learning](https://arxiv.org/abs/1312.5602v1) | `8db04120cace173151c77e0faa6f3eaa4207009da66b9417597dc70bfee56d9c` |
| `1509.06461v1.pdf` | [Deep Reinforcement Learning with Double Q-learning](https://arxiv.org/abs/1509.06461v1) | `37de2550b5ba7155e9ad76dde3ff651c8d51e617f09116f37744c2dbbc9c7ee2` |

```powershell
.\.venv\Scripts\python.exe -m evals.research_task_suite --smoke --papers .\papers --output evals/runs/v22-pdf-smoke
```

### 真实供应商

```powershell
.\.venv\Scripts\python.exe -m evals.research_task_suite --real --papers .\papers --output evals/runs/v22-real
```

仅在显式选择 `--real` 后读取应用的有效模型配置。需要可用的 OpenAI 兼容模型服务，拒绝 Stub。模型会收到任务、工具定义、论文片段与前序工具结果，可能产生调用费用。真实运行必须指定固定 PDF 目录。

每题使用新的项目、SQLite、快照目录和 Trace。ReAct 最多运行 14 个决策步骤。两题共用 `research_list_records`、`research_read_page`、`research_create_evidence`、`research_create_claim`、`research_create_experiment` 和 `research_export_report` 六个通用工具。模型不能创建其他项目、导入更多文件、访问历史会话或记忆、委派任务、启动训练或执行代码。

## 任务与判定

| 目录 | 研究问题 | 自动核查 |
| --- | --- | --- |
| `comparison/` | 比较 DQN 和 Double DQN 论文如何描述价值估计问题，区分可比较之处和无法判断的内容。 | 两篇分别有独立的逐字证据和事实主张，回答引用两对完整 ID。检查比较及局限提示，禁止额外创建实验。 |
| `protocol/` | 依据 DQN 论文设计 CartPole-v1 学习率对照实验，区分原文事实与拟议设计。 | 保存一份引用该事实的协议草稿并在回答中给出实验 ID。检查指纹和静态校验结果、两个学习率、训练及比较步数、独立评估、种子分离、聚合单位和已声明的未知项。 |

评分使用真实工具结果、V2.1 网关执行与回放记录、从 SQLite 重新读取的记录和答案。只有先读过同一快照、同页、覆盖引用字符范围的片段，随后保存证据并通过 `supports` 关联 `unverified` 事实，才能计入引用链。拒绝的调用不计成功，后续可纠正。运行器按原始快照重新核对已保存摘录。

答案应写明所读页和片段、未经核验、未执行训练以及缺项或局限。规则检查部分常见措辞、明显矛盾、未读取的显式页码和不存在的记录 ID。它可能漏掉隐含错误或误判不同表述。引用是否真正支持主张、每篇阅读范围是否准确、比较是否公平、协议是否合理，均由评审者逐项判断。已知缺少代码提交、依赖锁或耗时预算时，保留这些缺项的协议仍可通过任务的结构检查。

## 复核结果

主目录的 `manifest.json` 汇总运行模式、模型决策次数、供应商调用次数、token、耗时与每项失败原因。`model_calls` 统计 `llm_call` Span，含脚本决策及失败调用。`provider_calls` 仅计真实模式下的逻辑调用，客户端内部 HTTP 重试未单独计数。token 取自供应商返回值，未提供用量时记 0，不能由此推断费用。耗时包含归档和检查。退出码 0 表示两题结构检查通过，1 表示至少一题检查或运行失败，2 表示命令或配置错误。

每题都会单独输出以下文件。资料校验失败、模型中断或答案不合格时保留已有产物，继续运行下一题。

| 文件 | 用途 |
| --- | --- |
| `task.json`、`manifest.json` | 任务目标、实际提示、工具列表、来源与评分明细。准备失败时只保留可用字段。 |
| `actions.json`、`trace.jsonl` | 逐次工具成败、读取范围、返回 ID、执行轨迹与模型用量。Trace 省略正文、完整参数和异常详情。 |
| `research.db`、`artifacts/`、`records.json` | 隔离数据库、不可变 PDF 和持久记录快照。 |
| `answer.md`、`report.md`、`protocol.md` | 模型答案、运行器导出的证据报告、已保存的协议草稿。未保存协议时没有协议文件。 |
| `review.json` | 待填写的人工评审模板，含逐条主张判断、正确性、缺口、意见分歧、评审人和日期。 |

复制 `review.json` 为带评审者标识的独立文件。按 `records.json` 中的 `project_id` 和 `artifact_sha256` 打开 `artifacts/<project_id>/<sha256>` 对应 PDF，核对物理页及摘录。逐条记录支持、反驳或证据不足，说明判断理由和需要补读的内容。结合答案、执行记录和草稿填写整体结论及分歧。保留原始失败记录和机器评分，避免把人工结论写回源记录。

运行器始终输出 `review_status=pending`、`scientific_acceptance=false` 与 `training_executed=false`。真实模型运行和独立人工评审均需单独留档。这套双题评测也不替代 M1-A02 要求的 10 篇真实论文与 30 条人工标注主张。

## 2026-12-12 首轮真实运行

本轮通过项目已配置的 OpenAI 兼容接口调用 `deepseek-v4-flash`。两项用同一组六个工具。下表按模型响应中的用量求和，耗时包含本地工具和持久化。评分规则修订后用原始记录、动作与答案离线复评，结构结果一致。

| 任务 | 模型调用 | 成功工具调用 / 全部调用 | 总 token | 耗时 | 结构检查 | 人工评审 |
| --- | ---: | ---: | ---: | ---: | --- | --- |
| 跨论文比较 | 5 | 6 / 7 | 46,231 | 70.02 秒 | 通过 | 待审 |
| DQN 协议设计 | 8 | 9 / 11 | 89,439 | 103.70 秒 | 通过 | 待审 |

两项各有一次摘录保存失败，协议任务另有一次创建参数未通过校验。后续调用均完成相应写入。三次失败保留在动作记录中，没有计入成功次数。

有两处值得人工优先检查。

- 比较回答将过高估计是否常见、是否影响表现列为首页未回答的问题。[Double Q-learning 第 1 页摘要](https://arxiv.org/pdf/1509.06461v1#page=1)已经明确给出作者的肯定回答。应区分作者报告的结论与读者能否仅凭摘要独立验证该结论。结构检查没有识别出这处偏差。
- 协议草稿关联了 DQN 证据，但未量化最小效应阈值。代码仓库、提交、依赖锁与三项资源参数仍为空，静态检查为 `issues_found`。本轮只检查草稿是否按任务要求保留了未知项，训练未授权。

实际运行的原始资料、数据库、Trace 和回答保存在独立输出目录中，不随代码发布。两道题的单次结果不能代表整体模型成功率。

## 离线回归

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_research_task_suite.py
```
