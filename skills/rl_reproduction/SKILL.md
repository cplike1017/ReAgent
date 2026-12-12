---
name: rl_reproduction
description: 按精确协议版本审查强化学习复现资料，生成有证据与缺口的分级清单；不执行训练
triggers:
  - 强化学习复现审查
  - 强化学习复现
  - RL reproduction
  - reproduction audit
version: 1.0
---
# 强化学习复现审查

先确认研究问题、目标论文版本及用户已有资料。此技能用于准备和审查，不提供执行训练、安装依赖或审批权限。若 research_* 工具不可用，说明需要启用科研模块并重启服务，给出未落库的准备建议，不声称已经保存。

1. 使用 research_list_projects/research_get_project 选择项目，再用 research_list_experiments 和 research_get_experiment 确认 experiment_id 与精确 revision；不要猜测 ID，也不要把最新修订自动当作用户指定的版本。
2. 用 research_get_checklist 读取协议缺项、分级状态和 latest_sequence。需要资料时先列出项目论文/证据/主张，使用 research_read_page 核对原文。方法卡、Spec 检查通过不表示已完成复现。
3. 按 protocol → installation → smoke → training → comparison → conclusion 逐级核对。区分安装记录、冒烟日志、完整训练产物、评估协议/预算可比性与是否支持论文结论；前一级的记录不能替代后一级证据。没有资料则保留 unknown/缺口，不替用户推断 passed。
4. 外部日志、结果和审查笔记先通过 research_import_artifact 从沙箱归档。需要论文定位时创建 Evidence，再关联 unverified Claim。只使用实际返回的项目 ID、Artifact/Evidence/Claim ID。日志 hash 正确仅证明文件完整，不证明日志来源真实或实验有效。
5. 用 research_record_step 保存 summary、reported_outcome、artifact_ids/evidence_ids/claim_ids、blocking_issues 和 next_actions。expected_sequence 使用刚读取的 latest_sequence；409 时重新读取并核对，不盲目重试。模型不得提交 status、dependency_sequences、verification_status 或 cost_usage。
6. 始终检查服务端返回的 status。failed/blocked/stale 阶段不支持后续有效性结论；上游重试后重新核对并追加下游记录。不要通过改写历史、去掉问题描述或换项目来掩盖依赖失败。缺少阶段证据时可以保存 unknown/failed 的诊断记录。
7. 使用 research_export_checklist 输出部分或完整的待核验清单。报告列出：精确协议 revision/hash、来源定位、各阶段证据、未解决问题、下一步和限制。needs_review 与 reported_outcome=passed 均不等于科学核验；cost_usage=null 表示未采集，不能改写成零成本。

比较和结论必须能够回到原始资料及有证据关联的 Claim。没有统计分析工具或训练 Runner 时，明确保留这些能力缺口，不调用通用 shell 工具绕过本工作流执行训练。通用模型回答也必须遵守这些证据边界。
