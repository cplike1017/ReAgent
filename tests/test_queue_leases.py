"""Queue ownership is a property of a particular delivery, even across restarts."""
import asyncio
import os
from dataclasses import replace
from uuid import uuid4

import fakeredis.aioredis
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from redis.asyncio import Redis

from app.api.routes import router
from app.errors import QueueError
from app.queue.consumer import process_job
from app.queue.models import Job, JobStatus
from app.queue.producer import RedisJobQueue


REDIS_TEST_URL = os.environ.get("REAGENT_TEST_REDIS_URL")


@pytest.fixture(params=["memory"] + (["redis"] if REDIS_TEST_URL else []))
async def queues(request, settings):
    """Use isolated, per-test keys only, including on the optional Redis server."""
    prefix = f"reagent-test:{uuid4().hex}:"
    settings = settings.model_copy(update={
        "queue_stream_name": prefix + "stream",
        "job_key_prefix": prefix + "jobs:",
        "request_key_prefix": prefix + "requests:",
        "queue_heartbeat_ms": 10,
    })
    if request.param == "redis":
        clients = [Redis.from_url(REDIS_TEST_URL, decode_responses=True) for _ in range(2)]
    else:
        server = fakeredis.FakeServer()
        clients = [fakeredis.aioredis.FakeRedis(server=server, decode_responses=True) for _ in range(2)]
    try:
        yield tuple(RedisJobQueue(client, settings) for client in clients)
    finally:
        try:
            keys = [key async for key in clients[0].scan_iter(match=prefix + "*")]
            if keys:
                await clients[0].delete(*keys)
        finally:
            for client in clients:
                await client.aclose()


async def _deliver(queue, owner="A"):
    await queue.enqueue(Job(job_id="j", request_id="r", input={"message": "example"}))
    delivery = await queue.pop(consumer_name=owner, timeout=0.1)
    assert delivery is not None
    return delivery


@pytest.mark.parametrize("operation", ["touch", "ack", "retry", "start"])
async def test_previous_receipt_is_invalid_as_soon_as_message_changes_owner(queues, operation):
    a, b = queues
    old = await _deliver(a)
    assert (await a.start(old))[1]
    new, = await b.claim_stale(consumer_name="B", min_idle_ms=0)
    # Do not even wait for B to call start(). The PEL already belongs to B.
    if operation == "touch":
        assert await a.touch(old) is False
    elif operation == "ack":
        assert await a.ack(old) == 0
    elif operation == "retry":
        candidate = old.job.model_copy(update={"attempt": 1, "status": JobStatus.QUEUED})
        assert (await a.retry(old, candidate)).attempt == 0
    else:
        assert not (await a.start(old))[1]
    assert await b.pending_count() == 1
    assert await b.queue_length() == 1
    assert (await b.start(new))[1]
    assert (await b.finish(new, status=JobStatus.SUCCEEDED)).status == JobStatus.SUCCEEDED


async def test_reclaim_by_same_consumer_fences_prior_delivery_and_duplicate_start(queues):
    a, b = queues
    original = await _deliver(a)
    assert (await a.start(original))[1]
    middle, = await b.claim_stale(consumer_name="B", min_idle_ms=0)
    assert (await b.start(middle))[1]
    newest, = await a.claim_stale(consumer_name="A", min_idle_ms=0)
    assert (await a.start(newest))[1]
    assert not await a.touch(original)
    assert not await b.touch(middle)
    assert not (await a.start(newest))[1]
    assert await a.pending_count() == 1
    assert await a.touch(newest)
    assert await a.touch(newest)
    await a.finish(original, status=JobStatus.FAILED)
    assert (await a.finish(newest, status=JobStatus.SUCCEEDED)).status == JobStatus.SUCCEEDED


async def test_claim_between_owner_check_and_exec_invalidates_the_commit(queues, monkeypatch):
    a, b = queues
    old = await _deliver(a)
    assert (await a.start(old))[1]
    owns = a._owns_delivery
    claims = []

    async def race(pipe, delivery):
        valid = await owns(pipe, delivery)
        if not claims:
            claims.extend(await b.claim_stale(consumer_name="B", min_idle_ms=0))
        return valid

    monkeypatch.setattr(a, "_owns_delivery", race)
    assert (await a.finish(old, status=JobStatus.FAILED)).status == JobStatus.RUNNING
    assert len(claims) == 1
    assert await b.pending_count() == 1
    assert (await b.start(claims[0]))[1]
    assert await b.ack(claims[0]) == 1


async def test_receipt_cannot_target_another_job(queues):
    a, _ = queues
    old = await _deliver(a)
    other = await a.enqueue(Job(job_id="other", request_id="other", input={"message": "other"}))
    await a.finish(replace(old, job=other), status=JobStatus.FAILED)
    assert (await a.get_job(other.job_id)).status == JobStatus.QUEUED
    assert await a.pending_count() == 1
    assert (await a.start(old))[1]


async def test_active_job_cannot_be_overwritten_without_its_receipt(queues):
    a, b = queues
    delivery = await _deliver(a)
    assert (await a.start(delivery))[1]
    with pytest.raises(QueueError):
        await b.save_job(delivery.job)
    with pytest.raises(QueueError):
        await b.update_status("j", JobStatus.FAILED)
    with pytest.raises(QueueError):
        await b.enqueue(Job(job_id="j", request_id="new"))
    assert (await a.finish(delivery, status=JobStatus.SUCCEEDED)).status == JobStatus.SUCCEEDED


async def test_heartbeat_loss_cancels_running_work_without_ack_or_retry(queues):
    a, b = queues
    old = await _deliver(a)
    started, interrupted = asyncio.Event(), asyncio.Event()

    class Paused:
        async def run(self, *args, **kwargs):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                interrupted.set()

    task = asyncio.create_task(process_job(a, Paused, old))
    try:
        await asyncio.wait_for(started.wait(), timeout=2)
        new, = await b.claim_stale(consumer_name="B", min_idle_ms=0)
        done, _ = await asyncio.wait({task}, timeout=1)
        assert task in done and interrupted.is_set()
        assert (await task).status == JobStatus.RUNNING
        assert await b.pending_count() == 1
        assert (await b.start(new))[1]
        assert (await b.finish(new, status=JobStatus.SUCCEEDED)).attempt == 0
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_late_failure_does_not_spend_second_retry(queues):
    a, b = queues
    old = await _deliver(a)
    started, release = asyncio.Event(), asyncio.Event()

    class Failing:
        async def run(self, *args, **kwargs):
            raise RuntimeError("worker B failed")

    class Late:
        async def run(self, *args, **kwargs):
            started.set()
            await release.wait()
            raise RuntimeError("late error from A")

    task = asyncio.create_task(process_job(a, Late, old))
    try:
        await asyncio.wait_for(started.wait(), timeout=2)
        new, = await b.claim_stale(consumer_name="B", min_idle_ms=0)
        assert (await process_job(b, Failing, new)).attempt == 1
    finally:
        release.set()
        await asyncio.wait_for(task, timeout=2)
    job = await b.get_job("j")
    assert job.attempt == 1
    assert job.error["message"] == "worker B failed"
    assert await b.queue_length() == 1
    assert await b.pending_count() == 0


async def test_retry_cannot_skip_the_next_attempt_or_change_request_identity(queues):
    queue, _ = queues
    delivery = await _deliver(queue)
    forged = delivery.job.model_copy(update={"attempt": 1, "input": {"message": "different"}})
    await queue.retry(delivery, forged)
    assert (await queue.get_job("j")).input == {"message": "example"}
    # The old delivery must not spend a retry by passing the latest job's attempt.
    assert (await queue.retry(delivery, forged.model_copy(update={"attempt": 2}))).attempt == 1
    assert await queue.queue_length() == 1


@pytest.mark.parametrize("change", [
    {"message": "different"}, {"session_id": "chosen"}, {"user_id": "another"},
    {"roles": ["operator"]}, {"permissions": ["weather:read"]},
])
async def test_generated_session_allows_replay_but_changed_payload_conflicts(queues, change):
    queue, _ = queues
    app = FastAPI()
    app.include_router(router)
    app.state.queue, app.state.recorder = queue, None
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        body = {"idempotency_key": "same-key", "message": "original"}
        first, second = await asyncio.gather(*(client.post("/api/chat", json=body) for _ in range(2)))
        assert first.status_code == second.status_code == 202
        assert first.json() == second.json()
        conflict = await client.post("/api/chat", json=body | change)
        assert conflict.status_code == 409
        assert first.json()["session_id"] not in conflict.text
        assert await queue.queue_length() == 1
