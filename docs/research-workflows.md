# 精确协议版本的科研交接与复现清单

本轮 M2 增加 `ResearchStepResult`、复现清单和两份应用内 Skill。清单记录用户或 Agent 提供的外部资料，并检查来源和依赖；它不执行训练、不分析指标，也不证明论文结论已被复现。所有结果固定 `verification_status=unverified`，用量尚无运行时归属时返回 `cost_usage=null`。

## 存储与版本

沿用 `RESEARCH_ENABLED=true`，启用科研模块后的 API 启动会把科研数据库迁移至 v5；v4 新增交接结果表及项目内 Artifact/Evidence/Claim 关联表，v5 再增加[协议资料绑定](research-backends.md)，checklist 的 protocol_integrity_issues 显示协议输入的当前完整性问题，即使阶段未显式引用该资料也会阻断依赖。旧项目、协议、查询和 Session/Execution 数据保留。迁移在同一 SQLite 事务内执行；升级前按[备份说明](rl-research-foundation.md#6-备份恢复与回滚)备份。

交接工作流直接绑定 `(project_id, experiment_id, revision)`；不另建通用工作流引擎。即便 revision 2 和 revision 1 的 spec_hash 相同，也不会共享阶段记录。修改协议后应重新检查新版本，原记录仍可查看。

每个协议版本最多 1000 条只追加记录，sequence 从 1 连续递增。`expected_sequence` 必须等于当前清单的 `latest_sequence`；检查与插入处于同一写事务，跨连接并发只有一个提交成功，其他返回 409。没有修改/删除接口，数据库触发器也禁止覆盖/删除历史结果。

## 六个阶段与状态边界

阶段顺序固定为：

| step_id | 核对对象 | 当前能力 |
| --- | --- | --- |
| protocol | 精确协议及其缺项/冲突 | 复用该 revision 保存时的确定性校验 |
| installation | 外部安装记录 | 保存、核对关联来源文件完整性，不执行安装 |
| smoke | 外部冒烟记录 | 保存证据，不替代真实测试进程 |
| training | 外部训练记录 | 保存证据，不提供训练 Runner 或成功判定 |
| comparison | 指标可比性资料 | 要求有证据关联的 Claim，不计算科研统计 |
| conclusion | 论文结论支持资料 | 要求有证据关联的 Claim，仍需人工科学判断 |

调用方填写 `reported_outcome=passed/failed/unknown`，它始终只是声明。服务端生成状态：

| 状态 | 含义 |
| --- | --- |
| not_recorded | 清单中该阶段尚无记录 |
| needs_review | 记录没有已知阻断项，仍待核验；即使 reported_outcome=passed 也不是成功认证 |
| failed | 调用方报告阶段失败 |
| blocked | 存在协议缺项、调用方阻断项、来源损坏、未满足的依赖或不足的阶段证据 |
| stale | 当时依赖的上游记录已被重试替代，或更早上游导致依赖过期 |

每一级只读取同版本的前一级记录。前一级必须是 `needs_review` 且 reported_outcome 为 `passed`，下一阶段才不会因依赖被阻断；这种允许仅表示可以继续整理待核验材料，不是授权执行，也不是科学信任传递。声称安装/冒烟/训练通过却没有可校验来源时标记 blocked；比较/结论还必须关联至少一个含 Evidence 的 Claim。

每次记录都保存当时前序的 sequence。重试上游会使旧下游变成 stale，且逐级传递；不会自动恢复有效，需重新核对后追加下游记录。历史 GET `/steps` 返回保存时的原始状态，当前有效性必须看 `/checklist`。清单会重查当前阶段关联文件的 hash/大小，损坏来源明确标记 blocked，并阻断其后续阶段。

交接失败或阻断时仍可以保存诊断、缺口与下一步，并导出部分报告。这里只控制结构化记录和清单；没有给现有 Orchestrator 增加自动调度/停止机制，也不会拦截一般聊天正文。两份 Skill 要求模型遵守同样的证据边界。

## API 与工具

设 `base=/api/research/projects/{p}/experiments/{e}/revisions/{r}`：

| 方法/路径 | 工具 | 用途 |
| --- | --- | --- |
| POST `{base}/steps` | research_record_step | 追加交接，返回实际服务端状态 |
| GET `{base}/steps?limit=50&offset=0` | research_list_steps | 分页读取历史，limit 最多 200 |
| GET `{base}/checklist` | research_get_checklist | 当前依赖、来源完整性与协议缺口 |
| GET `{base}/checklist/export` | research_export_checklist | 导出含来源、缺口、下一步的 Markdown |

创建示例（尚无执行证据）：

```json
{
  "step_id": "installation",
  "expected_sequence": 1,
  "reported_outcome": "unknown",
  "summary": "尚未收到安装环境和日志。",
  "artifact_ids": [],
  "evidence_ids": [],
  "claim_ids": [],
  "blocking_issues": ["缺少固定提交对应的环境安装记录"],
  "next_actions": ["由执行者提供原始安装日志并归档到本项目"]
}
```

API body 就是上面的对象；工具使用 `{project_id, experiment_id, revision, result: {...}}`。其余三个工具接受精确协议标识，列表工具额外接受 limit/offset。

返回结果包含 schema_version、result_id、sequence、spec_hash、服务端 status、dependency_sequences、artifact_snapshots、unverified 状态和未知 usage。禁止调用方伪造 status、dependency_sequences、cost_usage、verification_status 等服务端字段。每次最多直接引用各 20 个 Artifact/Evidence/Claim，沿 Claim→Evidence 展开的不同产物总数最多 50。引用必须在本项目中，文件须通过 hash/大小检查；未知或跨项目引用不写入结果。模型声明、引用存在和文件完整性均不等于科学正确性。

报告包含当前六级清单及各级最新的完整交接；全历史继续通过 `/steps` 分页读取。数据与文件不变时重复导出一致；文件损坏后报告会反映当前阻断状态，不修改历史记录。

## 应用内工作流 Skill

- [rl_reproduction](../skills/rl_reproduction/SKILL.md)：例如“强化学习复现审查”。选择精确协议，分级检查已提供的资料，归档来源、记录结果并导出复现清单。
- [rl_experiment_design](../skills/rl_experiment_design/SKILL.md)：例如“强化学习实验设计”。从项目资料建立方法卡/假设、校验和保存草稿、审查版本差异，然后记录 protocol 阶段交接。

沿用 `SKILLS_ENABLED`、`SKILLS_DIR` 和既有触发词匹配/上下文注入。它们是 ReAgent 应用 Skills，不会安装到用户的 Codex Skills 目录，也不新增自动执行权限。科研工具关闭时只说明能力缺口，不能声称已落库。Web 科研工具现共 30 个；[独立 Worker](research-worker-v22.md) 通过同一开关注册工具并保留角色限制。

## 验证与后续

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_research_workflows.py tests/test_research_protocols.py tests/test_research_tools.py tests/test_skills.py
```

2026-09-22 实测：新增工作流测试 **21 passed**；全量 **551 passed、3 skipped、1 条既有 Starlette/AnyIO 警告**。三项跳过均为 Windows 符号链接权限限制。测试覆盖精确版本隔离、v3→v4/重开、独立连接并发、SQL 不可变性、跨项目来源、间接 Claim→Evidence→Artifact 来源、失败和过期依赖、损坏产物、API/工具一致性，以及 Skill 确实进入运行时上下文。独立只读审查无可操作问题；Python 编译、Node 语法和文档链接检查通过。

固定合成产物位于 `D:/others/Codex/research-workflows-m2-20260922/`：六级待核验记录、一次上游失败重试、前后清单、全部七条历史、数据库及 SHA-256 manifest。数据库重开后历史一致；失败重试使五个下游阶段变为 stale，原六条记录保持不变。这个运行没有真实模型调用、安装、训练或科学核验，也未部署到用户服务，不能替代真实任务验收。

下一步是 M2 的后端专属协议/配置检查、环境与数据 Artifact 指纹及真实复现任务评测。安装/训练进程验收、指标可比性计算和结论人工核验尚未实现，不能把本轮的记录与分级展示视为这些能力已完成。各项当前状态见[验收进度](rl-research-assistant-improvement-plan.md#m1-acceptance-backlog)。
