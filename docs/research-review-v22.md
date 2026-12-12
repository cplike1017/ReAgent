# 公开论文与证据复核

这套材料用于 [M1-A02](rl-research-assistant-improvement-plan.md#m1-acceptance-backlog)。每篇论文有三条**待判断的主张**。其中包含故意改变条件的说法和需要其他证据才能判断的说法。请根据指定段落判断支持、反驳或证据不足。主张不能直接作为文献结论引用。

## 固定来源

[数据清单](../evals/datasets/rl_pdf_review_v1.json)保存 arXiv 版本、PDF 的 SHA-256、页码、规范化文本中的字符区间、引文摘要值和中文候选主张。以下页码是从 1 开始的 PDF 物理页，按三条主张的显示顺序列出。

| 编号 | 版本与原始来源 | 论文 | 页码 |
| --- | --- | --- | --- |
| 01 | [1312.5602v1](https://arxiv.org/abs/1312.5602v1) | Playing Atari with Deep Reinforcement Learning | 1、6、2 |
| 02 | [1509.06461v1](https://arxiv.org/abs/1509.06461v1) | Deep Reinforcement Learning with Double Q-learning | 4、2、1 |
| 03 | [1511.05952v1](https://arxiv.org/abs/1511.05952v1) | Prioritized Experience Replay | 1、4、1 |
| 04 | [1511.06581v1](https://arxiv.org/abs/1511.06581v1) | Dueling Network Architectures for Deep Reinforcement Learning | 1、6、5 |
| 05 | [1602.01783v1](https://arxiv.org/abs/1602.01783v1) | Asynchronous Methods for Deep Reinforcement Learning | 2、8、2 |
| 06 | [1707.06347v2](https://arxiv.org/abs/1707.06347v2) | Proximal Policy Optimization Algorithms | 1、6、3 |
| 07 | [1710.02298v1](https://arxiv.org/abs/1710.02298v1) | Rainbow: Combining Improvements in Deep Reinforcement Learning | 5、1、4 |
| 08 | [1509.02971v1](https://arxiv.org/abs/1509.02971v1) | Continuous control with deep reinforcement learning | 1、4、1 |
| 09 | [1801.01290v1](https://arxiv.org/abs/1801.01290v1) | Soft Actor-Critic: Off-Policy Maximum Entropy Deep Reinforcement Learning with a Stochastic Actor | 1、3、6 |
| 10 | [1802.09477v1](https://arxiv.org/abs/1802.09477v1) | Addressing Function Approximation Error in Actor-Critic Methods | 1、6、3 |

## 生成离线复核包

在项目根目录运行。只有 `fetch` 联网，从 arXiv 获取指定版本。已有十份 `<版本号>.pdf` 时可直接运行 `prepare`。请在 Git 忽略的目录保存论文、评审者信息和数据库。

```powershell
python -m evals.research_review fetch --papers evals/runs/rl-papers
python -m evals.research_review prepare --papers evals/runs/rl-papers --output evals/runs/review-01
python -m evals.research_review audit --run evals/runs/review-01
```

- 下载中断后可以重跑 `fetch`，它跳过校验成功的文件。已有文件或下载内容与清单不符时会停止，保留原件。请核对版本与快照，避免直接更换清单中的摘要值。
- `prepare` 要求新目录。程序验证 PDF 首页版本标记和文件摘要，通过科研服务重复导入检查去重，保存证据和待判断主张。每对记录先用 `background` 关联，主张状态保持 `unverified`。程序关闭数据库后，在副本中重新打开全部 30 个定位。
- 本次用 PyMuPDF 1.28.2 建立清单。解析器升级可能改变空白、断词或字符范围。出现偏移错误时应先用相同版本复核，不能自动匹配近似文字。SAC 的第 7 页在此版本有缺失图形资源的解析警告，本批次选取的第 1、3、6 页均能独立提取和显示。

## 逐条判断

1. 在浏览器中打开输出目录里的 `review.html`，保留旁边的 `papers/`。页面在本地运行，使用浏览器 Web Crypto 核对展示内容。原页、上下文和主张均不上传到模型。
2. 填写标注者姓名或代号。点击「打开 PDF」核对版本、页码、高亮原文和上下文，再勾选确认。
3. 判断原文与主张的关系。原文足以推出主张时选「支持」，明确矛盾时选「反驳」。缺少条件或数值、无法判断时选「证据不足」。可在备注中说明理由。
4. 离开前点击「导出 JSON」。输入只在当前页面暂存，可随时导入同一批次草稿。多名标注者应分别独立作答，分别保存到不同文件。

## 汇总与分歧

```powershell
python -m evals.research_review audit --run evals/runs/review-01 --reviews reviewer-a.json reviewer-b.json --output evals/runs/review-results-01.json
```

单人复核可只传一个文件。报告保留逐条判断和备注。`unreviewed` 统计无人完整判断的条目，`incomplete` 列出仍缺任一提交者判断的条目，`disagreements` 列出意见相左的条目。请保留分歧原稿和独立复核依据。程序不会多数表决，也不会改写科研库里的科学核验状态。

| 退出码 | 含义 |
| --- | --- |
| 0 | 不传 `--reviews` 时表示来源和展示校验通过。传入时还要求所有提交者已完成全部条目且无分歧。 |
| 1 | 已读入判断，仍有未完成条目或分歧。 |
| 2 | 输入或资料不符、标注者重复、文件已存在等错误。 |

校验涵盖数据库引用关系、PDF 和不可变快照、复核页、批次与展示指纹。请保留生成包时的代码版本。标注者姓名为自行填写，指纹用于发现材料变化，不认证身份或代替人工评审。

## 本轮工程验证

2026-12-12 已将十篇固定版本导入隔离项目并重开 30/30 处定位。浏览器验证草稿导出和恢复，命令行对未完成草稿返回 1。初始包没有人工判断。代码仓库只保存清单、生成器、说明和测试。原始 PDF、模型产物和评审数据留在本地。

与[两项真实模型任务](research-task-suite-v22.md)及[合成 10/30 回归](../evals/research_evidence_acceptance.py)分别记录。可用下列命令执行不联网的回归测试。

```powershell
python -m pytest -q tests/test_research_review.py tests/test_research_review_page.py
```
