---
name: rl_experiment_design
description: 从项目论文和方法卡形成可审查的强化学习实验协议草稿，记录变量、预算、版本差异和待核验交接
triggers:
  - 强化学习实验设计
  - RL experiment design
  - 设计强化学习实验
  - 强化学习消融设计
version: 1.0
---
# 强化学习实验设计

这是协议准备流程，不是训练执行或科研结论审批。工具不可用时说明科研模块未启用，不声称保存记录。问题、资料不足时保存有缺口的草稿，不捏造配置或论文出处。

1. 确认项目与研究问题，使用 research_list_projects/research_get_project 获取真实项目 ID。检索和阅读项目资料，保留精确论文版本、Evidence、Claim 与 unverified 状态；区分论文事实、个人推断和待检验假设。
2. 使用 research_create_method_card 保存目标函数、观测假设、伪代码、训练/推理差异、关键超参数、失败模式和复现入口。代码映射只引用实际已知的完整 commit 与文件/符号；不把声明的映射称为已经验证的实现。
3. 构建完整 ExperimentSpec 草稿：hypothesis 含可反证规则与 rationale_claim_ids；声明环境/动作空间、算法支持范围、训练 seed 与 step 单位、独立评估协议、checkpoint 选择、分析聚合单位、条件差异和累计预算。算法支持范围未知时留空，不凭算法名称猜测。
已知后端时填写 backend.name/version/n_envs；当前仅检查 stable_baselines3 2.7.0 PPO/DQN 标量参数子集。用 research_import_artifact 导入实际环境、数据/清单和依赖锁资料，再将真实 ID 写入 artifact_bindings，role 为 environment/data/dependency_lock；不要伪造哈希。缺失资料继续作为缺口保留。

4. 用 research_validate_protocol 检查缺项和冲突；解释每个问题。相对首个条件的变量变化必须在 declared_factors 中声明，不为了通过检查而无依据改写实验假设。单 seed、未知信息和未核验来源应保留提示。
5. 使用 research_create_experiment 保存新草稿；修改已有实验时先 research_get_experiment 读精确旧版本，再用 research_revise_experiment 提交完整 draft 和最新 expected_revision。该接口不是局部 patch，省略字段会回到默认草稿值。409 时重读，旧版本不可覆盖。
6. 用 research_diff_experiment 与 research_export_protocol 展示字段差异、spec_hash、缺项和预算。title 改动可不改变 hash；校验通过只表示已实现的确定性规则未发现错误，不代表后端可执行、数据充分或获得训练授权。
7. 用 research_get_checklist 和 research_record_step 记录 protocol 阶段交接，填真实来源引用、已知问题和 next_actions。读取服务端实际状态后再总结。训练前的安装/冒烟/训练/比较/结论阶段都应保留为未记录，不提前填 passed。使用 research_export_checklist 交付可追溯的后续核对清单。

输出应同时包含研究问题、假设和反证条件、受控变量、精确版本、预算口径、来源与缺口。不要自行启动训练或把方法卡/协议标为 verified；已实现的通用检查不能替代后端专属 bootstrap、wrapper、奖励和数据隔离验证。
