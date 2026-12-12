"""
队列消费者（Consumer 侧）：处理 Stream delivery -> 执行 Agent -> ACK / 重试。

重试（Retry）语义：
    max_attempts 默认 3。每次失败 attempt += 1 并重新入队；
    达到上限后标记 FAILED —— 避免无限重试。

Redis Job 终态与 ACK 在同一事务提交；重投使用同一回合检查点和工具调用标识。
"""
import asyncio
from typing import Awaitable, Callable

from app.agent.runtime import AgentRuntime
from app.errors import QueueError, error_to_dict
from app.queue.models import Job, JobStatus, StreamDelivery
from app.queue.producer import RedisJobQueue
from app.tools.schemas import UserContext
from app.tracing.context import current_span_id, current_trace_id, set_trace_context
from app.tracing.recorder import TraceRecorder
from app.tracing.span import trace_span

# 运行时工厂：() -> AgentRuntime（由 Worker 提供，负责组装 Session/Checkpoint 等依赖）
RuntimeFactory = Callable[[], Awaitable]


async def _execute_job(runtime, job: Job, message: str, user: UserContext | None):
    """恢复同一 Job 的快照；另一 Job 的会话快照不能用于本次恢复。"""
    if not isinstance(runtime, AgentRuntime):
        # 注入的轻量运行时仍按原有接口执行。
        return await runtime.run(message, session_id=job.session_id, user=user)
    session_id = job.session_id or f"session_{job.job_id}"
    checkpoint = (
        runtime.checkpoint_repo.load_latest_for_turn(session_id, job.job_id)
        if runtime.checkpoint_repo is not None
        else None
    )
    if checkpoint is not None:
        return await runtime.resume(
            session_id, checkpoint_id=checkpoint.checkpoint_id, user=user,
        )
    return await runtime.run(
        message, session_id=session_id, turn_id=job.job_id, user=user,
    )


async def _heartbeat_delivery(
    queue: RedisJobQueue,
    delivery: StreamDelivery,
    stop: asyncio.Event,
) -> None:
    interval = max(queue.heartbeat_ms / 1000, 0.001)
    while True:
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
            return
        except TimeoutError:
            if not await queue.touch(delivery):
                return


class _LeaseLost(QueueError):
    """The previous worker must stop producing results and side effects."""


async def _execute_with_lease(queue, delivery, runtime, job, message, user):
    stop = asyncio.Event()
    heartbeat = asyncio.create_task(_heartbeat_delivery(queue, delivery, stop))
    work = asyncio.create_task(_execute_job(runtime, job, message, user))
    try:
        done, _ = await asyncio.wait({work, heartbeat}, return_when=asyncio.FIRST_COMPLETED)
        if heartbeat in done:
            await heartbeat  # Propagate a Redis error separately from an observed takeover.
            raise _LeaseLost("任务已被接管")
        return work.result()
    finally:
        stop.set()
        if not work.done():
            work.cancel()
        await asyncio.gather(work, heartbeat, return_exceptions=True)


async def process_job(
    queue: RedisJobQueue,
    runtime_factory: Callable[[], "object"],
    delivery: StreamDelivery,
    recorder: TraceRecorder | None = None,
) -> Job:
    """
    消费一个 Job 的完整流程：
        QUEUED -> RUNNING -> SUCCEEDED
                        \\-> (重试) QUEUED (attempt+1)
                        \\-> FAILED (达到 max_attempts)

    Trace 传播：从 job.trace_context 恢复 trace_id / parent_span_id，
    让 worker.process 及其子 Span 与 Gateway 属于同一条 Trace。
    """
    job, started = await queue.start(delivery)
    if not started:
        return job
    recorder = recorder or getattr(queue, "recorder", None)
    # ---- 跨进程 Trace 传播：保存旧上下文，处理完恢复 ----
    old_trace, old_span = current_trace_id.get(), current_span_id.get()
    ctx = job.trace_context or {}
    set_trace_context(ctx.get("trace_id"), ctx.get("parent_span_id"))
    runtime = None
    try:
        message = (job.input or {}).get("message", "")
        # 从 Job 恢复调用方身份（Stage 5 权限校验用）
        user = UserContext(**job.user) if job.user else None
        runtime = runtime_factory()

        traced = recorder is not None and recorder.enabled
        if traced:
            async with trace_span(
                "worker.process",
                "worker",
                input={"job_id": job.job_id, "session_id": job.session_id},
                attributes={"job_id": job.job_id, "attempt": job.attempt},
                recorder=recorder,
            ) as span:
                result = await _execute_with_lease(queue, delivery, runtime, job, message, user)
                span.output = {
                    "session_id": result.session_id,
                    "steps": result.steps,
                    "tool_calls": len(result.tool_calls),
                }
        else:
            result = await _execute_with_lease(queue, delivery, runtime, job, message, user)

        payload = {
            "answer": result.answer,
            "session_id": result.session_id,
            "trace_id": result.trace_id,
        }
        return await queue.finish(
            delivery,
            status=JobStatus.SUCCEEDED,
            result=payload,
        )
    except _LeaseLost:
        current = await queue.get_job(job.job_id)
        if current is None:
            raise
        return current
    except Exception as exc:
        error = error_to_dict(exc)
        if job.attempt + 1 < queue.max_attempts:
            # Only retry the attempt we actually ran. A later owner may
            # already have enqueued a new attempt while this one was paused.
            retry = job.model_copy(update={
                "attempt": job.attempt + 1, "status": JobStatus.QUEUED, "error": error,
            })
            return await queue.retry(delivery, retry)
        # 用尽重试次数：最终失败
        return await queue.finish(
            delivery,
            status=JobStatus.FAILED,
            error=error,
        )
    finally:
        try:
            if runtime is not None and getattr(runtime_factory, "owns_runtime", False):
                try:
                    runtime.tool_gateway.close()
                finally:
                    close_llm = getattr(runtime.llm, "aclose", None)
                    if close_llm is not None:
                        await close_llm()
        finally:
            # 恢复调用前的 Trace 上下文，避免污染下一个 Job
            current_trace_id.set(old_trace)
            current_span_id.set(old_span)
