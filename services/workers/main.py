"""Durable worker: executes queued workflows and resumes external-job waits.

Design (§3.2 workflow-worker):
- polls `workflow_instances` with status queued (claim is atomic in the engine);
- for `waiting_for_external_job` instances, periodically resumes them so
  poll-nodes can refresh run statuses (idempotent: run submission uses
  idempotency keys, so replays never duplicate jobs);
- graceful shutdown on SIGINT/SIGTERM.
"""
from __future__ import annotations

import asyncio
import os
import signal
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "packages"))
sys.path.insert(0, str(ROOT / "services" / "api"))

from sqlalchemy import select  # noqa: E402

from agents.runtime import AgentRunner  # noqa: E402
from agents.stub_logic import make_responder  # noqa: E402
from domain import models  # noqa: E402
from domain.db import get_session_factory  # noqa: E402
from domain.enums import TaskStatus  # noqa: E402
from experiments.run_service import RunService  # noqa: E402
from model_gateway.gateway import LocalStubProvider, build_provider_from_env  # noqa: E402
from observability.logging import configure_logging, get_logger  # noqa: E402
from retrieval.embeddings import get_embedding_provider  # noqa: E402
from retrieval.evidence_bundle.builder import make_bundle_builder  # noqa: E402
from retrieval.indexers import get_vector_index  # noqa: E402
from storage.object_store import get_object_store  # noqa: E402
from workflows.engine import WorkflowServices, resume_instance, run_instance  # noqa: E402
from workflows.graphs import register_all  # noqa: E402

log = get_logger("worker")


def build_services(session) -> WorkflowServices:
    provider = build_provider_from_env()
    if isinstance(provider, LocalStubProvider) and provider.responder is None:
        provider.responder = make_responder()
    return WorkflowServices(session=session, extras={
        "agent_runner": AgentRunner(session, provider),
        "bundle_builder": make_bundle_builder(
            get_vector_index(get_embedding_provider())),
        "run_service": RunService(session, get_object_store()),
    })


async def tick() -> int:
    """Process one batch; returns number of instances touched."""
    factory = get_session_factory()
    touched = 0
    async with factory() as session:
        queued = (await session.execute(
            select(models.WorkflowInstance.id)
            .where(models.WorkflowInstance.status == TaskStatus.QUEUED.value)
            .limit(5))).scalars().all()
        for wf_id in queued:
            try:
                await run_instance(session, wf_id, build_services(session))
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
            .limit(5))).scalars().all()
        for wf_id in waiting:
            try:
                async with factory() as s2:
                    wf = await s2.get(models.WorkflowInstance, wf_id)
                    if wf is not None:
                        wf.status = TaskStatus.QUEUED.value
                        await s2.commit()
                async with factory() as s3:
                    await resume_instance(s3, wf_id, build_services(s3),
                                          actor_id="worker")
                    await s3.commit()
                touched += 1
            except Exception as exc:
                log.error("resume %s failed: %s", wf_id, exc)
    return touched


async def main() -> None:
    configure_logging()
    register_all()
    interval = float(os.environ.get("WORKER_POLL_SECONDS", "2"))
    stop = asyncio.Event()

    def _stop(*_):
        stop.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            asyncio.get_running_loop().add_signal_handler(sig, _stop)
        except NotImplementedError:  # Windows
            signal.signal(sig, lambda *_: stop.set())

    log.info("workflow worker started (poll=%ss)", interval)
    while not stop.is_set():
        try:
            n = await tick()
            if n:
                log.info("processed %d workflow instance(s)", n)
        except Exception as exc:
            log.error("worker tick error: %s", exc)
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
        except asyncio.TimeoutError:
            pass
    log.info("worker stopped")


if __name__ == "__main__":
    asyncio.run(main())
