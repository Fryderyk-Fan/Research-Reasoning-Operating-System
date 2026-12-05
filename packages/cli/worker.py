"""Workflow worker loop (CLI `researchos worker`).

Polls queued instances and periodically resumes waiting-for-external-job ones
so poll-nodes refresh run states. Submission idempotency keys make replays
safe; graceful shutdown on SIGINT/SIGTERM.
"""
from __future__ import annotations

import asyncio
import signal

from appsvc import ResearchOS, bootstrap_local
from domain import models
from domain.db import get_session_factory
from domain.enums import TaskStatus
from observability.logging import configure_logging, get_logger
from sqlalchemy import select
from workflows.engine import resume_instance, run_instance
from workflows.graphs import register_all

log = get_logger("worker")


async def _services(session):
    svc = ResearchOS(session, await bootstrap_local(session))
    return svc.workflow_services()


async def tick() -> int:
    factory = get_session_factory()
    touched = 0
    async with factory() as session:
        queued = (await session.execute(
            select(models.WorkflowInstance.id)
            .where(models.WorkflowInstance.status == TaskStatus.QUEUED.value)
            .limit(5))).scalars().all()
        for wf_id in queued:
            try:
                await run_instance(session, wf_id, await _services(session))
                await session.commit()
                touched += 1
            except Exception as exc:
                await session.rollback()
                log.error("workflow %s failed: %s", wf_id, exc)
    async with factory() as session:
        waiting = (await session.execute(
            select(models.WorkflowInstance.id)
            .where(models.WorkflowInstance.status
                   == TaskStatus.WAITING_FOR_EXTERNAL_JOB.value)
            .where(models.WorkflowInstance.workflow_type != "host_idea_audit")
            .limit(5))).scalars().all()
    for wf_id in waiting:
        try:
            async with factory() as s2:
                wf = await s2.get(models.WorkflowInstance, wf_id)
                if wf is not None:
                    wf.status = TaskStatus.QUEUED.value
                    await s2.commit()
            async with factory() as s3:
                await resume_instance(s3, wf_id, await _services(s3),
                                      actor_id="worker")
                await s3.commit()
            touched += 1
        except Exception as exc:
            log.error("resume %s failed: %s", wf_id, exc)
    return touched


async def run_worker(poll_seconds: float = 2.0) -> None:
    configure_logging()
    register_all()
    stop = asyncio.Event()

    def _stop(*_):
        stop.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            asyncio.get_running_loop().add_signal_handler(sig, _stop)
        except (NotImplementedError, RuntimeError):
            try:
                signal.signal(sig, lambda *_: stop.set())
            except ValueError:
                pass
    log.info("workflow worker started (poll=%ss)", poll_seconds)
    while not stop.is_set():
        try:
            n = await tick()
            if n:
                log.info("processed %d workflow instance(s)", n)
        except Exception as exc:
            log.error("worker tick error: %s", exc)
        try:
            await asyncio.wait_for(stop.wait(), timeout=poll_seconds)
        except TimeoutError:
            pass
    log.info("worker stopped")
