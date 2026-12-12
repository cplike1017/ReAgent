# 方法卡与实验协议草稿（R04 首个切片）

当前交付用于准备、保存和核对实验协议。服务不会执行代码、提交训练、分析实验结果或判定科学结论。方法卡始终 `unverified`；ExperimentSpec 每个版本始终 `draft`。`validation.status=checks_passed` 只表示本版检查器未发现声明字段中的确定性错误，`training_authorized` 固定为 `false`。

## 启用与存储

沿用 `RESEARCH_ENABLED=true` 和现有 `DATABASE_URL`。启用后的 API 启动会以事务将科研 Schema 从 v1/v2 升至 v3，新增方法卡、引用关系、实验及协议版本表；保留原项目/资料/查询和 Session/Execution 表。升级前按[科研基础备份说明](rl-research-foundation.md#6-备份恢复与回滚)备份。此轮代码未部署或重启用户服务。

API、Web 工具共享现有 ResearchService 所持有的 repository。[独立 Worker](research-worker-v22.md) 在各自进程中打开共享仓库。关闭科研开关时，API 返回 503，工具不注册。当前是单用户的项目隔离，不是多租户认证。

## 方法卡

`POST /api/research/projects/{project_id}/method-cards` 接受：

```json
{
  "title": "待核对的方法卡",
  "paper_version_ids": [],
  "claim_ids": [],
  "research_question": "在等预算下比较两个配置",
  "objective": "",
  "pseudocode": "",
  "observation_assumptions": "",
  "training_inference_difference": "",
  "hyperparameters": {},
  "complexity": "",
  "failure_modes": [],
  "reproduction_entry": "",
  "code_mappings": []
}
```

返回 `method_card_id`、`content_hash`、`missing_fields`、`verification_status=unverified`。正文允许不完整；提供的论文/主张必须存在于该项目，否则 404 且不写入。代码映射可记录 `paper_component/repository/commit/path/symbol`；commit 必须是完整的 40 或 64 位小写十六进制值。这些字段是声明，不会自动读取仓库或证明代码实现了论文。

方法卡是不可原地编辑的记录；修订时创建新卡，旧协议继续引用旧卡。用通用记录接口 `GET /projects/{p}/method_cards` 和 `GET /projects/{p}/method_cards/{id}` 分页/读取；工具资源名同为 `method_cards`。此切片创建接口使用 `method-cards`，读取沿用通用资源名。

## ExperimentSpec

`POST /projects/{p}/experiments` 可以只提交 `{"title":"待补协议"}`。这会创建 revision 1，并列出需要补充的字段，HTTP 201 不表示协议通过检查。

完整草稿分为：

| 字段 | 内容 |
| --- | --- |
| `method_card_id` | 可选的本项目方法卡引用 |
| `hypothesis` | statement、rationale_claim_ids、expected_effect、falsification_rule |
| `code` | repository、commit、patch_sha256、dependency_lock_sha256 |
| `environment` | name、version、action_space、按顺序声明的 wrappers |
| `algorithm` | name、supported_action_spaces、hyperparameters |
| `training` | seeds、total_steps、step_unit |
| `evaluation` | seeds、episodes_per_checkpoint、policy_mode、checkpoint_selection、independent_environment、reward_metric |
| `analysis` | primary_metric、aggregation_unit、comparison_budget、step_unit |
| `conditions` | condition_id 与 parameters；首项为比较基线 |
| `declared_factors` | 允许相对基线变化的条件参数名 |
| `resources` | max_concurrent_runs、walltime_minutes_per_run、max_total_walltime_minutes |

可运行的合成配置见[非 PPO 草稿](examples/value-learning-protocol.json)。它只用于软件验收，算法/环境名称明确是 fixture，不代表真实算法性能。

动作空间由调用方声明，检查器只比较 `environment.action_space` 是否在 `algorithm.supported_action_spaces` 中；未知支持范围应留空，不按算法名字猜测。step 单位支持 `individual_env_transition/vector_step/joint_env_step/agent_transition/gradient_update`，不会隐式换算。参数值限于 JSON 标量；嵌套任意配置、NaN/Inf、未知字段和伪造的 hash/revision/status 均不接受。

确定性检查覆盖：

- 必填领域事实缺失；缺口包含字段路径和可操作的提示。
- 训练/评估 seed 重复、两组 seed 重叠、非独立评估环境；单训练 seed 作为警告保留。
- 声明的动作空间不兼容、训练/分析 step 单位混用、比较预算超过训练总步数。
- 把评估 episode 当成独立训练重复的聚合口径。
- 实验条件 ID 重复、相对基线的未声明变量变化。
- 按唯一条件数 × 唯一训练 seed 数估算计划运行数、总步数和累计 walltime；超过声明的累计 walltime 上限时报错。累计 walltime 是各运行预算之和，不是并发后的日历时间；缺失输入返回 `null`，不补成零。

格式错误返回 422；领域冲突可以保存为 `issues_found` 草稿。缺少来源或来源未核验会给出警告，检查通过不能覆盖警告中的人工审查责任。

## 不可变版本、差异与导出

所有路径以 `/api/research` 开头：

| 方法 | 路径 | 作用 |
| --- | --- | --- |
| POST | `/projects/{p}/protocols/validate` | 校验完整输入草稿及项目引用，不持久化 |
| POST / GET | `/projects/{p}/experiments` | 创建 revision 1 / 分页列出每个实验最新版本 |
| POST | `/projects/{p}/experiments/{e}/revisions` | 追加不可变版本 |
| GET | `/projects/{p}/experiments/{e}/revisions/{r}` | 读取精确版本和保存时的检查结果 |
| GET | `/projects/{p}/experiments/{e}/diff?from_revision=1&to_revision=2` | 比较草稿，返回 JSON-pointer 路径和前后值；列表按整体有序值比较 |
| GET | `/projects/{p}/experiments/{e}/revisions/{r}/export` | 下载确定性的 Markdown，包含完整协议、引用、hash、检查和预算 |

修订请求形如 `{"expected_revision":1,"draft":{"title":"完整的新草稿", "training":{...}}}`。`draft` 是**完整替换输入**，不是局部 patch；遗漏字段会使用草稿默认值并产生缺项。事务内先检查最新版本，再追加；旧版本提交返回 409。没有 PUT/DELETE 版本接口，数据库触发器也禁止覆盖/删除版本。

`spec_hash` 对补齐默认值后的草稿做 UTF-8 JSON 规范化（键排序、固定分隔符、禁止非有限数）。覆盖提交/补丁/依赖锁、协议、引用与预算；排除显示标题、记录 ID、时间、revision 和校验结果。仅改标题仍产生新 revision，但 hash 不变；改变评估协议等科学输入时 hash 改变。字典键顺序无关，列表顺序保留。M2 接续增加可选 backend 与环境/data/依赖锁 Artifact 绑定；无新增字段保留 v1 哈希，使用新增字段时按 v2 契约包含服务端快照，详见[后端与资料指纹](research-backends.md)。草稿仍不是可执行训练清单。

创建方法卡/实验暂不支持业务 Idempotency-Key；网络结果未知时先列表核对，不自动重复创建。修订重试会因 expected_revision 过期而冲突，不会覆盖既有版本。

## Web Agent 工具

R04 新增以下 8 个工具；后续 [M2 交接切片](research-workflows.md)又增加 4 个，当前科研工具总数为 30：

| 新增工具 | 主要参数 |
| --- | --- |
| `research_create_method_card` | project_id、draft |
| `research_create_experiment` | project_id、draft |
| `research_validate_protocol` | project_id、draft |
| `research_revise_experiment` | project_id、experiment_id、expected_revision、draft |
| `research_get_experiment` | project_id、experiment_id、revision |
| `research_list_experiments` | project_id、limit、offset |
| `research_diff_experiment` | project_id、experiment_id、from_revision、to_revision |
| `research_export_protocol` | project_id、experiment_id、revision |

方法卡读取复用 `research_list_records/research_get_record`。这些工具沿用 ToolGateway 的风险/策略和项目隔离。新增工具的真实模型任务效果、token 成本尚未测量；旧 DQN 四工具白名单结果不代表当前 30 工具的成本。

## 验证和未完成项

离线运行：

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_research_protocols.py tests/test_research_foundation.py tests/test_research_tools.py
```

2026-09-22 实测：新增 26 项协议测试；协议/基础组合 65 passed；全量 **530 passed、3 skipped、1 条既有 Starlette/AnyIO 警告**。三项跳过均为 Windows 符号链接权限限制。测试覆盖不完整草稿、冲突检查、项目引用、v2→v3 升级/重启、并发修订、SQL 不可变性、hash/diff、精确导出和 Web 工具/API 一致性。Python 编译、Node 语法及文档链接检查通过，独立只读审查无新增可操作问题。

额外离线产物位于 `D:/others/Codex/research-protocol-r04-20260922/`：合成资料、来源链、方法卡、两个协议 revision、diff、Markdown 和 SHA-256 manifest。revision 1 保留缺项，revision 2 通过本版确定性检查但保留来源未核验警告，数据库重开后记录一致。此轮零模型调用、未运行训练，未部署到正在运行的服务；没有浏览器 UI 改动或新增真实模型验收结论。

已补充 [SB3 2.7.0 PPO/DQN 静态参数子集与协议资料指纹](research-backends.md)。仍需后续实施：更完整后端能力/配置适配、代码实际核验、完整 RL 终止/bootstrap/wrapper/reward 规则、调参搜索预算、训练授权与执行、协议专用前端、结果统计。ResearchStepResult、复现/实验设计 Skill 与阶段证据清单已由 [M2 接续切片](research-workflows.md)交付；它们不提供阶段执行或科学核验。M1-A01—A05 继续按[路线图验收清单](rl-research-assistant-improvement-plan.md#m1-acceptance-backlog)跟踪。
