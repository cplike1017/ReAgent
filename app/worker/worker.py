"""
Worker：独立进程，从 Redis 队列消费 Job 并执行 Agent。

执行模型：
    HTTP Gateway（FastAPI）
        ↓ XADD
    Redis Stream（agent:jobs:stream）
        ↓ XREADGROUP / XAUTOCLAIM / XACK
    Worker（本模块）
        ↓
    Agent Runtime（Session / Checkpoint / Context Builder / Tools）

启动多个 Worker（docker compose up --scale worker=3）时，
Consumer Group 把新消息分发给 Worker，PEL 保留未确认消息供超时接管。

第六阶段会在取到 Job 后把 trace_context 注入 contextvars，继续同一 Trace。
"""
import asyncio
from contextlib import AsyncExitStack, ExitStack, closing, suppress
import os
import signal

import redis.asyncio as aioredis

from app.agent.runtime import AgentRuntime
from app.checkpoint.repository import SQLiteCheckpointRepository
from app.config import Settings, get_settings
from app.llm.client import create_llm_client
from app.memory.embedding import create_embedding_client
from app.orchestrator.registry import ProfileRegistry
from app.orchestrator.repository import SQLiteOrchestrationRepository
from app.orchestrator.runner import OrchestratorRunner
from app.queue.consumer import process_job
from app.queue.producer import RedisJobQueue
from app.research.artifacts import ArtifactStore
from app.research.literature import ArxivClient
from app.research.repository import SQLiteResearchRepository
from app.research.service import ResearchService
from app.research.tools import register_research_tools
from app.session.repository import SQLiteSessionRepository
from app.tools.builtin import build_default_registry
from app.tools.approvals import ToolApprovalService
from app.tools.gateway import ToolGateway
from app.tools.invocations import SQLiteToolInvocationRepository
from app.tracing.recorder import TraceRecorder


def build_runtime_factory(settings: Settings, recorder: TraceRecorder | None = None):
    """每个任务创建独立运行时，Worker 退出时用 await factory.aclose() 释放共享资源。"""
    db = settings.database_url
    # Keep ownership here even when a later dependency fails to initialize.
    with ExitStack() as opening:
        session_repo = opening.enter_context(closing(SQLiteSessionRepository(db)))
        checkpoint_repo = opening.enter_context(closing(SQLiteCheckpointRepository(db)))
        invocation_repo = opening.enter_context(closing(SQLiteToolInvocationRepository(db)))
        approval_service = opening.enter_context(closing(ToolApprovalService(
            db, timeout_seconds=settings.tool_approval_timeout_seconds,
            poll_seconds=settings.tool_approval_poll_seconds,
        )))
        profile_registry = orchestration_repo = None
        if settings.orchestrator_enabled:
            profile_registry = ProfileRegistry(settings)
            orchestration_repo = opening.enter_context(closing(SQLiteOrchestrationRepository(db)))
        research_service = close_embedding = None
        if settings.research_enabled:
            repository = opening.enter_context(closing(SQLiteResearchRepository(db)))
            artifacts = ArtifactStore(settings.research_artifact_dir, settings.sandbox_dir,
                                      settings.research_max_artifact_bytes)
            literature = ArxivClient(settings)
            embedding = create_embedding_client(settings)
            close_embedding = getattr(embedding, "aclose", None)
            research_service = ResearchService(repository, artifacts, literature, embedding)
        resources = opening.pop_all()

    def factory() -> AgentRuntime:
        llm = create_llm_client(settings)
        registry = build_default_registry()
        if research_service is not None:
            register_research_tools(registry, research_service)
        orchestrator = None
        if settings.orchestrator_enabled:
            orchestrator = OrchestratorRunner(
                llm=llm,
                registry=registry,
                settings=settings,
                recorder=recorder,
                profile_registry=profile_registry,
                repository=orchestration_repo,
            )
        return AgentRuntime(
            llm=llm,
            registry=registry,
            tool_gateway=ToolGateway(
                registry, settings=settings, recorder=recorder,
                invocation_repo=invocation_repo, approval_service=approval_service,
            ),
            settings=settings,
            session_repo=session_repo,
            checkpoint_repo=checkpoint_repo,
            recorder=recorder,
            orchestrator=orchestrator,
        )

    async def aclose() -> None:
        nonlocal close_embedding
        callback, close_embedding = close_embedding, None
        try:
            if callback is not None:
                await callback()
        finally:
            resources.close()

    def close() -> None:
        """兼容同步调用方。带异步连接池的 Worker 应在原事件循环内 await aclose()。"""
        if close_embedding is None:
            resources.close()
            return
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            asyncio.run(aclose())
            return
        raise RuntimeError("请在当前事件循环中使用 await factory.aclose() 关闭异步 Embedding 客户端")

    factory.close = close
    factory.aclose = aclose
    factory.owns_runtime = True
    return factory


async def run_worker(
    settings: Settings | None = None,
    *,
    shutdown_event: asyncio.Event | None = None,
    worker_id: str = "worker",
    queue: RedisJobQueue | None = None,
) -> None:
    """Worker 主循环：claim stale / read group -> 处理 -> ACK -> 循环。

    :param queue: 可注入的队列（测试用 fakeredis；缺省按 settings.redis_url 自建）
    """
    settings = settings or get_settings()
    recorder = TraceRecorder(
        settings.trace_file,
        enabled=settings.trace_enabled,
        capture_content=settings.trace_capture_content,
    )
    async with AsyncExitStack() as resources:
        if queue is None:
            redis = aioredis.from_url(settings.redis_url, decode_responses=True)
            resources.push_async_callback(redis.aclose)
            queue = RedisJobQueue(redis, settings, recorder=recorder)
        runtime_factory = build_runtime_factory(settings, recorder=recorder)
        resources.push_async_callback(runtime_factory.aclose)

        print(
            f"[{worker_id}] 启动，监听 Stream {queue.stream_name} "
            f"group={queue.consumer_group}（max_attempts={settings.max_attempts}）",
            flush=True,
        )
        while shutdown_event is None or not shutdown_event.is_set():
            claimed = await queue.claim_stale(consumer_name=worker_id, count=1)
            delivery = claimed[0] if claimed else None
            if delivery is None and shutdown_event is None:
                delivery = await queue.pop(
                    timeout=settings.queue_read_block_ms / 1000,
                    consumer_name=worker_id,
                )
            elif delivery is None:
                pop_task = asyncio.create_task(
                    queue.pop(
                        timeout=settings.queue_read_block_ms / 1000,
                        consumer_name=worker_id,
                    )
                )
                stop_task = asyncio.create_task(shutdown_event.wait())
                done, _ = await asyncio.wait(
                    {pop_task, stop_task},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if stop_task in done:
                    pop_task.cancel()
                    with suppress(asyncio.CancelledError):
                        await pop_task
                    break
                stop_task.cancel()
                with suppress(asyncio.CancelledError):
                    await stop_task
                delivery = pop_task.result()
            if delivery is None:
                continue
            job = delivery.job
            print(
                f"[{worker_id}] 消费 job={job.job_id} message={delivery.message_id} "
                f"status={job.status.value} attempt={job.attempt}",
                flush=True,
            )
            try:
                await process_job(queue, runtime_factory, delivery, recorder=recorder)
            except Exception as exc:  # process_job 已兜底，这里防御最后一层
                print(f"[{worker_id}] job={job.job_id} 处理异常: {exc}", flush=True)
            done = await queue.get_job(job.job_id)
            if done is not None:
                print(
                    f"[{worker_id}] job={job.job_id} -> {done.status.value}"
                    + (f"（重试至 attempt={done.attempt}）" if done.attempt else ""),
                    flush=True,
                )
    print(f"[{worker_id}] 已退出", flush=True)


async def main() -> None:
    settings = get_settings()
    worker_id = os.environ.get("WORKER_ID", f"worker-{os.getpid()}")
    shutdown_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, shutdown_event.set)
        except NotImplementedError:
            pass  # Windows 上部分信号不支持 add_signal_handler
    try:
        await run_worker(settings, shutdown_event=shutdown_event, worker_id=worker_id)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    asyncio.run(main())
