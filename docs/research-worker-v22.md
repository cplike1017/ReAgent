# V2.2 · 独立 Redis Worker 的科研工具

I01 覆盖 `POST /api/chat` 进入 Redis Stream 后，由独立 Worker 调用科研工具并保存结果的路径。Web 直连对话继续在 API 进程内执行。两个进程分别创建 `ResearchService`，共用同一份本地 SQLite 文件和资料目录。

## 启用与部署

在 API 和所有消费同一 Stream 的 Worker 上设置 `RESEARCH_ENABLED=true`，重启两端。默认关闭时 Worker 不注册 `research_*`，也不初始化科研表和科研向量客户端。切勿在同一消费组中混用开关不同的 Worker，否则同类任务能使用的工具会随消费者变化。

| 配置 | 两端要求 |
| --- | --- |
| `REDIS_URL`、`QUEUE_STREAM_NAME`、`QUEUE_CONSUMER_GROUP`、`JOB_KEY_PREFIX`、`REQUEST_KEY_PREFIX` | 指向同一队列、消费组与任务键空间 |
| `DATABASE_URL` | 指向同一 SQLite 文件，供项目、会话、工具幂等和审批记录使用。内存库无法在进程间共享 |
| `RESEARCH_ARTIFACT_DIR` | 两端都能读写同一快照目录。容器部署时挂载同一持久卷 |
| `SANDBOX_DIR`、`RESEARCH_MAX_ARTIFACT_BYTES` | 本地导入使用相同的沙箱文件和大小上限，只接受沙箱相对路径 |
| `EMBEDDING_PROVIDER` 及对应模型配置 | 使用相同的检索配置。离线验证用 `stub`，其向量仅用于测试调用链 |
| `POLICY_REQUIRE_CONFIRMATION_RISKS` | 按相同风险等级配置审批。例如配置 `medium` 时，建立项目和导入资料都需要批准 |

仓库的 Compose 配置将 API 与 Worker 的沙箱和资料目录分别设为 `agent_data` 卷中的 `/data/sandbox` 与 `/data/research-artifacts`。升级容器前请备份旧沙箱中的文件，按需将它们复制到共享沙箱。

从项目根目录启动独立 Worker 的命令为 `python -m app.worker.worker`。普通 Stub 聊天模型不会自行规划科研工具调用。下面的测试用脚本模型明确指定动作，无需配置模型服务。

## 隔离与关闭

- 每个任务新建模型、工具注册表和网关，沿用已有审批、幂等记录和子 Agent 工具白名单。研究员可见 `research_*`，写手和分析师的内置白名单不含这些工具。
- 资源 ID 必须属于请求指定的项目，跨项目引用会返回 `research_not_found`。系统仍按本地单用户设计，项目隔离不提供多租户身份授权。
- 一个进程内的任务共用科研仓库和向量客户端。Worker 退出时等待异步客户端关闭，释放 SQLite 连接，并关闭自行创建的 Redis 客户端。外部注入的队列由调用方管理。直接使用运行时工厂的异步调用方应在原事件循环内执行 `await factory.aclose()`。
- 聊天队列只执行已有科研工具，未增加训练调度或科学结论核验能力。

## 验收

在项目根目录的 Python 虚拟环境中运行 `python -m pytest -q tests/test_worker_research.py`。未设置 `REAGENT_TEST_REDIS_URL` 时只跳过真实 Redis 用例，其他测试覆盖开关、Web 工具一致性、角色权限、拒绝审批、跨项目访问、沙箱、幂等重放和资源关闭。

使用已启动的专用测试 Redis 进行跨进程验收。以下 PowerShell 示例假定测试实例监听本机 16487 端口。

```powershell
$env:REAGENT_TEST_REDIS_URL = "redis://127.0.0.1:16487/15"
python -m pytest -q tests/test_worker_research.py -k real_redis
```

测试经 FastAPI 测试客户端提交任务，另起 Python 子进程运行真实 Worker 主循环。脚本模型依次调用 `research_create_project`、`research_import_artifact`，只导入临时沙箱中的合成文本。子进程退出后，测试检查任务首次执行成功、待确认消息为零，并通过科研 API 逐项核对项目、资料 ID 和原文件字节。Redis 键使用每次运行独立的随机前缀，清理只匹配该前缀。该用例不访问外部模型或论文服务。
