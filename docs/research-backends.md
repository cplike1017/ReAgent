# 后端静态检查与协议资料指纹

2026-09-22 的 M2 接续切片为现有协议 API 和 30 个 Web 科研工具增加可选后端检查与 Artifact 绑定。当前只实现 `stable_baselines3` **2.7.0** 的 `PPO` / `DQN` 标量参数子集。没有安装或运行 SB3，不检查实际环境、代码或训练结果。`checks_passed` 仍不代表可执行或科学结论有效。

## 声明与检查范围

在完整 `ExperimentDraft` 中加入：

```json
{
  "backend": {"name": "stable_baselines3", "version": "2.7.0", "n_envs": 1},
  "algorithm": {
    "name": "PPO", "supported_action_spaces": ["discrete"],
    "hyperparameters": {"n_steps": 2048, "batch_size": 64, "normalize_advantage": true}
  },
  "artifact_bindings": [
    {"role": "environment", "artifact_id": "artifact_existing_environment"},
    {"role": "data", "artifact_id": "artifact_existing_data"},
    {"role": "dependency_lock", "artifact_id": "artifact_existing_lock"}
  ]
}
```

以上是字段片段，Artifact ID 必须替换为当前项目已导入资料的真实 ID；修订仍需提交完整草稿。环境资料可保存环境配置、wrapper 声明，data 可保存数据或数据清单，依赖文件可导入 UTF-8 `.txt` / `.json`。哈希只证明**所导入文件的字节**，不证明清单指向的外部数据、实际安装环境或运行配置一致。

`n_envs` 是每个训练任务的环境副本数，与 `max_concurrent_runs` 无关。此适配器要求训练预算采用 `individual_env_transition`。不声明 backend 时保留通用检查和 `backend_unchecked` 警告；未知名称、版本或算法返回 `unsupported_backend` 错误，可保存为有问题的草稿。`backend_check=checked_subset` 表示执行了本节子集检查，仍需检查 `status/issues`。

| 参数范围 | 支持字段与本地协议约束 |
| --- | --- |
| 共用 | learning_rate 正数；batch_size 正整数；gamma 在 [0,1] |
| PPO | n_steps、n_epochs 正整数；gae_lambda 在 [0,1]；clip_range 正数；clip_range_vf、target_kl 为 null 或正数；normalize_advantage 为严格布尔值 |
| DQN | buffer_size、train_freq、target_update_interval 正整数；learning_starts 非负整数；gradient_steps 整数且 ≥ -1；tau、exploration_fraction、exploration_initial_eps、exploration_final_eps 在 [0,1] |

这些类型和数值范围是**本地协议的有限约束**，不声称都是 SB3 构造器强制要求。整数不接受 bool、字符串或小数，最大值为 2^53−1；未知参数报 `backend_parameter_unsupported`。可调用 schedule、policy_kwargs、非标量配置及其他构造器选项需扩展适配器后使用。检查基础参数，并对每个条件执行 `基础 hyperparameters + condition.parameters 覆盖`；条件覆盖不能绕过校验。未声明的受支持参数采用所固定版本的默认值。

官方契约核对于 2026-09-22：

- PPO 支持当前模型中的四类动作空间；启用优势归一化时，batch_size 和 n_steps × n_envs 必须大于 1。rollout 无法被 batch_size 整除只给 warning。默认参与检查的 n_steps=2048、batch_size=64、normalize_advantage=true。依据：[SB3 2.7.0 PPO 源码](https://stable-baselines3.readthedocs.io/en/v2.7.0/_modules/stable_baselines3/ppo/ppo.html)。
- DQN 只支持 discrete 动作空间，调用方自行声明的 supported_action_spaces 不会覆盖此限制。依据：[SB3 2.7.0 DQN 源码](https://stable-baselines3.readthedocs.io/en/v2.7.0/_modules/stable_baselines3/dqn/dqn.html)。
- PPO 完整 rollout 可能导致实际采样步数超过声明预算；本地给预算整除提示，统计比较必须记录真实 transition 数。依据：[PPO learn 文档](https://stable-baselines3.readthedocs.io/en/v2.7.0/modules/ppo.html)。

尚不检查 observation shape、策略网络、终止/截断与 bootstrap、wrapper 执行、reward 缩放、DQN replay/采样边界的完整语义。缺少环境/数据/依赖绑定均给 warning；不把无数据需求的实验强制伪造为有数据实验。

## 保存、指纹与兼容

绑定最多 20 项，相同 role + Artifact ID 不可重复；dependency_lock 最多一份。验证、创建、修订共用服务端路径：项目内查找 → 校验文件 SHA-256 和大小 → 写入 role、Artifact ID、SHA-256、size_bytes 快照。调用方不能提交快照哈希。不存在或跨项目引用返回 404；文件损坏返回 409，创建/修订事务回滚。单独调用 repository 时，绑定资料而未提供 ArtifactStore 也会拒绝保存。

`code.dependency_lock_sha256` 必须与绑定锁文件哈希一致；不一致作为协议错误保存，不能视为有效协议。绑定本身不替调用方修改声明。

- `hash_version=1`：无 backend 且无绑定的草稿继续按旧字段集规范化，旧 spec_hash 可重算一致。
- `hash_version=2`：规范化版本封装，包含完整草稿（排除 title）和服务端资料快照；资料内容、role、引用、后端或协议变化会改变 hash。Artifact ID 属于指纹，因此它是项目内版本指纹，不是跨项目科学等价性判定。
- 字典键排序，列表顺序保留；同一快照集按 role / ID 排序。title、记录时间、实验 ID、revision、校验结果不纳入 hash。
- 保存过的 r04-v1 检查结果不重新运行。新检查标记 m2-v2；旧数据库 JSON、旧 hash 和历史交接不改写。读取旧记录会补充新模型的默认元数据，导出不保证与旧版应用逐字节相同。

启用科研模块的 API 启动时增加 SQLite **v5** 迁移，仅新增协议资料关联表及同项目外键。按[备份说明](rl-research-foundation.md#6-备份恢复与回滚)管理升级；本轮只验证隔离测试数据库，未迁移用户运行中的服务。

## 当前完整性与历史记录

读取精确 revision 的 checklist 时额外返回 `protocol_integrity_issues`。即使阶段没有显式引用协议资料，也会重新检查协议快照；损坏会阻断已记录的协议阶段及依赖阶段。尚未记录的阶段仍显示 not_recorded，顶层问题始终可见。新增交接也会包含当前协议完整性问题。

阶段结果和保存时的协议检查保持不变；文件修复后当前完整性检查可恢复，但曾在损坏期间写入的 blocked 交接需追加新的复核记录。协议输入快照不会被当作安装/训练等阶段的输出证据；显式传入或经 Evidence/Claim 间接引用同 SHA 文件，仍需提供输入以外的阶段产物。

## 验收边界

测试入口：`python -m pytest tests/test_research_backend_fingerprints.py -q`。覆盖后端版本、动作空间、归一化、参数覆盖与类型、API/工具一致性、哈希版本、旧 JSON 迁移、跨项目/伪造绑定、损坏传播和历史保留。

M2 仍需真实任务评测和更完整后端契约；[M1-A01—A05 与 I01](rl-research-assistant-improvement-plan.md#m1-acceptance-backlog)继续保留为未完成验收任务。


2026-09-22 最终验收：新增 29 项回归；项目 `.venv` 全量 **580 passed、3 skipped、1 条既有 Starlette/AnyIO 警告**（147.24 秒）。独立审查发现的条件误报与输入/输出混用已修复并复查。编译、文档链接及 diff 检查通过。

隔离合成产物：`D:/others/Codex/research-backend-fingerprints-20260922/`。包含两份 revision、两条交接、损坏前/损坏时/修复后的清单、协议导出、数据库与 21 个文件的 SHA-256 manifest；数据库重开记录一致。零真实模型调用，未安装后端或训练，未迁移运行中的服务或发布源码。
