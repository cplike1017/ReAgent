"""Redis Stream Job queue with consumer-group delivery and explicit ACK."""

import asyncio
import hashlib
import json
from datetime import datetime, timezone
from typing import Literal

from redis.asyncio import Redis
from redis.exceptions import ResponseError, WatchError

from app.config import Settings
from app.errors import QueueError
from app.queue.models import Job, JobStatus, StreamDelivery
from app.tracing.recorder import TraceRecorder
from app.tracing.span import trace_span


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class RequestConflict(QueueError):
    """An idempotency key already names a different request."""


def _request_digest(job: Job, generated_session: bool) -> str:
    payload = {
        "session_id": None if generated_session else job.session_id,
        "input": job.input,
        "user": job.user,
    }
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


class RedisJobQueue:
    """Redis Stream work queue backed by Job Hashes and a consumer group."""

    def __init__(
        self,
        redis: Redis,
        settings: Settings,
        recorder: TraceRecorder | None = None,
    ) -> None:
        self._redis = redis
        self.stream_name = settings.queue_stream_name
        self.consumer_group = settings.queue_consumer_group
        self.claim_idle_ms = settings.queue_claim_idle_ms
        self.heartbeat_ms = settings.queue_heartbeat_ms
        self.read_block_ms = settings.queue_read_block_ms
        if self.heartbeat_ms <= 0 or self.heartbeat_ms >= self.claim_idle_ms:
            raise ValueError("queue heartbeat 必须大于 0 且小于 claim idle 时间")
        self.job_key_prefix = settings.job_key_prefix
        self.request_key_prefix = settings.request_key_prefix
        self.max_attempts = settings.max_attempts
        self.job_ttl = settings.job_ttl_seconds
        self.recorder = recorder
        self._group_ready = False
        self._group_lock = asyncio.Lock()
        self._claim_cursors: dict[str, str] = {}
        # PEL-only changes do not reliably invalidate WATCH on the Stream key.
        # Increment in the same transaction as a takeover or standalone ACK.
        self._pel_epoch = f"{self.stream_name}:{self.consumer_group}:epoch"

    def _job_key(self, job_id: str) -> str:
        return f"{self.job_key_prefix}{job_id}"

    def _request_key(self, request_id: str) -> str:
        return f"{self.request_key_prefix}{request_id}"

    @staticmethod
    def _job_to_mapping(job: Job) -> dict:
        data = job.model_dump(mode="json")
        for key in ("input", "user", "result", "error", "trace_context"):
            value = data.get(key)
            data[key] = json.dumps(value, ensure_ascii=False) if value is not None else ""
        return data

    @staticmethod
    def _job_from_mapping(raw: dict) -> Job:
        data = dict(raw)
        for key in ("input", "user", "result", "error", "trace_context"):
            value = data.get(key)
            if value in (None, ""):
                data[key] = None if key in {"result", "error"} else {}
            else:
                try:
                    data[key] = json.loads(value)
                except (TypeError, json.JSONDecodeError):
                    data[key] = None if key in {"result", "error"} else {}
        return Job(**data)

    async def ensure_consumer_group(self) -> None:
        if self._group_ready:
            return
        async with self._group_lock:
            if self._group_ready:
                return
            try:
                await self._redis.xgroup_create(
                    self.stream_name,
                    self.consumer_group,
                    id="0-0",
                    mkstream=True,
                )
            except ResponseError as exc:
                if "BUSYGROUP" not in str(exc):
                    raise QueueError(f"创建 Redis Consumer Group 失败: {exc}") from exc
            self._group_ready = True

    async def save_job(self, job: Job) -> Job:
        """Legacy administrative write. Workers must use a delivery receipt."""
        key = self._job_key(job.job_id)
        async with self._redis.pipeline(transaction=True) as pipe:
            try:
                await pipe.watch(key)
                raw = await pipe.hgetall(key)
                if raw and (raw.get("active_message") or raw.get("status") in {"SUCCEEDED", "FAILED"}
                            or int(raw.get("attempt", 0)) != job.attempt):
                    raise QueueError("任务已有执行凭证、已结束或重试次数已变化")
                pipe.multi()
                pipe.hset(key, mapping=self._job_to_mapping(job))
                pipe.expire(key, self.job_ttl)
                await pipe.execute()
            except WatchError as exc:
                raise QueueError("任务已变化，拒绝覆盖") from exc
        return job

    async def get_job(self, job_id: str) -> Job | None:
        raw = await self._redis.hgetall(self._job_key(job_id))
        return self._job_from_mapping(raw) if raw else None

    async def enqueue(self, job: Job, *, generated_session: bool = False) -> Job:
        digest = _request_digest(job, generated_session)
        if self.recorder is None or not self.recorder.enabled:
            return await self._enqueue_impl(job, digest)
        async with trace_span(
            "redis.enqueue",
            "queue",
            input={"job_id": job.job_id, "request_id": job.request_id},
            attributes={"job_id": job.job_id, "request_id": job.request_id},
            recorder=self.recorder,
        ) as span:
            enqueued = await self._enqueue_impl(job, digest)
            span.output = {"job_id": enqueued.job_id, "status": enqueued.status.value}
            return enqueued

    async def _enqueue_impl(self, job: Job, digest: str) -> Job:
        request_key = self._request_key(job.request_id)
        while True:
            async with self._redis.pipeline(transaction=True) as pipe:
                try:
                    await pipe.watch(request_key)
                    existing = await pipe.get(request_key)
                    if existing is not None:
                        raw = await pipe.hgetall(self._job_key(existing))
                        if not raw:
                            raise QueueError(f"幂等映射指向不存在的 Job: {existing}")
                        found = self._job_from_mapping(raw)
                        # Legacy hashes cannot prove that a random-looking session was generated.
                        previous = raw.get("request_digest") or _request_digest(found, False)
                        if previous != digest:
                            raise RequestConflict("该幂等键已用于不同请求", code="IDEMPOTENCY_CONFLICT")
                        return found

                    job_key = self._job_key(job.job_id)
                    await pipe.watch(job_key)
                    if await pipe.exists(job_key):
                        # A concurrent submission with the same request may have won.
                        if await pipe.get(request_key) is not None:
                            continue
                        raise QueueError("任务标识已被使用")
                    job.created_at = job.created_at or utc_now()
                    pipe.multi()
                    pipe.set(request_key, job.job_id, ex=self.job_ttl)
                    pipe.hset(self._job_key(job.job_id), mapping={
                        **self._job_to_mapping(job), "request_digest": digest,
                    })
                    pipe.expire(self._job_key(job.job_id), self.job_ttl)
                    pipe.xadd(self.stream_name, {"job_id": job.job_id, "attempt": job.attempt})
                    await pipe.execute()
                    return job
                except WatchError:
                    continue

    async def update_status(
        self,
        job_id: str,
        status: JobStatus,
        *,
        result: dict | None = None,
        error: dict | None = None,
    ) -> Job:
        job = await self.get_job(job_id)
        if job is None:
            raise QueueError(f"Job 不存在: {job_id}")
        job.status = status
        if result is not None:
            job.result = result
        if error is not None:
            job.error = error
        return await self.save_job(job)

    async def pop(
        self,
        timeout: float = 0,
        *,
        consumer_name: str = "worker",
    ) -> StreamDelivery | None:
        await self.ensure_consumer_group()
        block_ms = None if timeout <= 0 else max(1, int(timeout * 1000))
        rows = await self._redis.xreadgroup(
            self.consumer_group,
            consumer_name,
            {self.stream_name: ">"},
            count=1,
            block=block_ms,
        )
        if not rows:
            return None
        message_id, fields = rows[0][1][0]
        return await self._delivery_from_message(
            message_id,
            fields,
            consumer_name=consumer_name,
            claimed=False,
        )

    async def _delivery_from_message(
        self,
        message_id: str,
        fields: dict,
        *,
        consumer_name: str,
        claimed: bool,
        lease_version: int = 1,
    ) -> StreamDelivery | None:
        job_id = fields.get("job_id")
        job = await self.get_job(job_id) if job_id else None
        if (job is None or job.status in {JobStatus.SUCCEEDED, JobStatus.FAILED}
                or str(fields.get("attempt", job.attempt)) != str(job.attempt)):
            # A message for a missing/terminal job or an earlier attempt has no work left.
            async with self._redis.pipeline(transaction=True) as pipe:
                self._queue_ack(pipe, message_id)
                pipe.incr(self._pel_epoch)
                await pipe.execute()
            return None
        return StreamDelivery(message_id, job, consumer_name, claimed, lease_version)

    async def _claim_batch(self, consumer_name: str, min_idle_ms: int, start_id: str, count: int):
        # Capture the receipt version in the same transaction as XAUTOCLAIM.
        # Redis scans at most COUNT * 10 entries from start_id in a single call.
        async with self._redis.pipeline(transaction=True) as pipe:
            pipe.xautoclaim(
                self.stream_name, self.consumer_group, consumer_name, min_idle_ms,
                start_id=start_id, count=count,
            )
            pipe.xpending_range(
                self.stream_name, self.consumer_group, start_id, "+", 10 * count,
                consumername=consumer_name,
            )
            pipe.incr(self._pel_epoch)
            response, pending, _ = await pipe.execute()
        versions = {row["message_id"]: row["times_delivered"] for row in pending}
        return response[0], response[1], versions

    async def claim_stale(
        self,
        *,
        consumer_name: str,
        min_idle_ms: int | None = None,
        count: int = 1,
    ) -> list[StreamDelivery]:
        await self.ensure_consumer_group()
        cursor, messages, versions = await self._claim_batch(
            consumer_name, self.claim_idle_ms if min_idle_ms is None else min_idle_ms,
            start_id=self._claim_cursors.get(consumer_name, "0-0"), count=count,
        )
        self._claim_cursors[consumer_name] = cursor
        deliveries: list[StreamDelivery] = []
        for message_id, fields in messages:
            if message_id not in versions:
                # Never construct a receipt from a later, potentially superseded claim.
                continue
            delivery = await self._delivery_from_message(
                message_id, fields, consumer_name=consumer_name,
                claimed=True, lease_version=versions[message_id],
            )
            if delivery is not None:
                deliveries.append(delivery)
        return deliveries

    def _queue_ack(self, pipe, message_id: str) -> None:
        pipe.xack(self.stream_name, self.consumer_group, message_id)
        pipe.xdel(self.stream_name, message_id)

    async def _owns_delivery(self, pipe, delivery: StreamDelivery) -> bool:
        pending = await pipe.xpending_range(
            self.stream_name, self.consumer_group, delivery.message_id, delivery.message_id, 1,
        )
        if (not pending or pending[0]["consumer"] != delivery.consumer_name
                or pending[0]["times_delivered"] != delivery.lease_version):
            return False
        entries = await pipe.xrange(self.stream_name, delivery.message_id, delivery.message_id, count=1)
        if not entries:
            return False
        fields = entries[0][1]
        return (fields.get("job_id") == delivery.job.job_id
                and str(fields.get("attempt", delivery.job.attempt)) == str(delivery.job.attempt))

    async def _transition(
        self, delivery: StreamDelivery,
        action: Literal["start", "touch", "ack", "finish", "retry"],
        *, status: JobStatus | None = None, result: dict | None = None, error: dict | None = None,
    ) -> tuple[Job, bool]:
        """Check job state and the PEL receipt together before committing any side effect."""
        job_key = self._job_key(delivery.job.job_id)
        while True:
            async with self._redis.pipeline(transaction=True) as pipe:
                try:
                    await pipe.watch(job_key, self._pel_epoch)
                    raw = await pipe.hgetall(job_key)
                    if not raw:
                        raise QueueError(f"Job 不存在: {delivery.job.job_id}")
                    current = self._job_from_mapping(raw)
                    if (current.attempt != delivery.job.attempt
                            or current.status in {JobStatus.SUCCEEDED, JobStatus.FAILED}
                            or not await self._owns_delivery(pipe, delivery)):
                        return current, False
                    active = raw.get("active_message")
                    duplicate = current.status == JobStatus.RUNNING and active and active != delivery.message_id
                    if action == "start" and current.status == JobStatus.RUNNING and not duplicate:
                        if not delivery.claimed or raw.get("active_version") == str(delivery.lease_version):
                            # Starting the same receipt twice must not remove the active worker's entry.
                            return current, False

                    pipe.multi()
                    if duplicate or action == "ack":
                        self._queue_ack(pipe, delivery.message_id)
                        pipe.incr(self._pel_epoch)
                        acked, _, _ = await pipe.execute()
                        return current, bool(acked) and not duplicate

                    if action == "touch":
                        # JUSTID preserves the delivery count. WATCH prevents stealing back a new owner.
                        pipe.xclaim(
                            self.stream_name, self.consumer_group, delivery.consumer_name,
                            min_idle_time=0, message_ids=[delivery.message_id], justid=True,
                        )
                        refreshed, = await pipe.execute()
                        return current, delivery.message_id in refreshed

                    if action == "start":
                        current.status = JobStatus.RUNNING
                        pipe.hset(job_key, mapping={
                            "status": current.status.value, "active_message": delivery.message_id,
                            "active_version": delivery.lease_version,
                        })
                    else:
                        if action == "retry":
                            current.attempt += 1
                            current.status = JobStatus.QUEUED
                            pipe.xadd(self.stream_name, {"job_id": current.job_id, "attempt": current.attempt})
                        else:
                            current.status = status
                        current.result = result
                        current.error = error
                        pipe.hset(job_key, mapping=self._job_to_mapping(current))
                        pipe.hdel(job_key, "active_message", "active_version")
                        self._queue_ack(pipe, delivery.message_id)
                    pipe.expire(job_key, self.job_ttl)
                    await pipe.execute()
                    return current, True
                except WatchError:
                    continue

    async def start(self, delivery: StreamDelivery) -> tuple[Job, bool]:
        return await self._transition(delivery, "start")

    async def ack(self, delivery: StreamDelivery) -> int:
        _, acknowledged = await self._transition(delivery, "ack")
        return int(acknowledged)

    async def touch(self, delivery: StreamDelivery) -> bool:
        _, refreshed = await self._transition(delivery, "touch")
        return refreshed

    async def finish(
        self, delivery: StreamDelivery, *, status: JobStatus,
        result: dict | None = None, error: dict | None = None,
    ) -> Job:
        if status not in {JobStatus.SUCCEEDED, JobStatus.FAILED}:
            raise QueueError(f"finish 只接受终态，收到: {status.value}")
        job, _ = await self._transition(delivery, "finish", status=status, result=result, error=error)
        return job

    async def retry(self, delivery: StreamDelivery, job: Job) -> Job:
        if job.status != JobStatus.QUEUED or job.job_id != delivery.job.job_id:
            raise QueueError("retry 要求同一个任务处于 QUEUED 状态")
        # Only the error is supplied by the caller. The next attempt and payload
        # are derived from the Redis job protected by the original receipt.
        current, _ = await self._transition(delivery, "retry", error=job.error)
        return current

    async def pending_count(self) -> int:
        await self.ensure_consumer_group()
        summary = await self._redis.xpending(self.stream_name, self.consumer_group)
        return int(summary.get("pending", 0))

    async def queue_length(self) -> int:
        return int(await self._redis.xlen(self.stream_name))
