"""Workflow status / events / SSE stream / cancel / resume (FR-009, §13.3)."""
from __future__ import annotations

import asyncio
import json
import uuid

from fastapi import APIRouter, Query
from sse_starlette.sse import EventSourceResponse
from sqlalchemy import select

from app.deps import AuthDep, ServicesDep, SessionDep, get_project_scoped, workflow_services, write_audit
from domain import models
from domain.errors import NotFoundError
from domain.repositories.events import list_events
from workflows.engine import cancel_instance, resume_instance, run_instance

router = APIRouter()


def _snapshot(wf: models.WorkflowInstance) -> dict:
    return {
        "workflow_id": str(wf.id),
        "workflow_type": wf.workflow_type,
        "state": wf.status,
        "research_state": wf.research_state,
        "current_node": wf.current_node,
        "error": wf.error,
        "checkpoint": {k: v for k, v in (wf.checkpoint or {}).items()
                       if k != "waiting_approval_id"},
        "waiting_approval_id": (wf.checkpoint or {}).get("waiting_approval_id"),
        "created_at": wf.created_at.isoformat(),
    }


async def _get_scoped_workflow(session, auth, workflow_id: uuid.UUID):
    wf = await session.get(models.WorkflowInstance, workflow_id)
    if wf is None:
        raise NotFoundError("工作流不存在")
    await get_project_scoped(session, auth, wf.project_id)
    return wf


@router.get("/workflows/{workflow_id}")
async def get_workflow(workflow_id: uuid.UUID, auth: AuthDep, session: SessionDep):
    auth.require_read()
    wf = await _get_scoped_workflow(session, auth, workflow_id)
    return _snapshot(wf)


@router.post("/workflows/{workflow_id}/cancel")
async def cancel_workflow(workflow_id: uuid.UUID, auth: AuthDep, session: SessionDep):
    auth.require_write()
    await _get_scoped_workflow(session, auth, workflow_id)
    wf = await cancel_instance(session, workflow_id, actor_id=str(auth.user.id))
    await write_audit(session, auth, "workflow_cancelled", "workflow", str(workflow_id))
    return _snapshot(wf)


@router.post("/workflows/{workflow_id}/resume")
async def resume_workflow(workflow_id: uuid.UUID, services: ServicesDep):
    auth = services.auth
    auth.require_write()
    await _get_scoped_workflow(services.session, auth, workflow_id)
    wf = await resume_instance(services.session, workflow_id,
                               workflow_services(services, {}),
                               actor_id=str(auth.user.id))
    await write_audit(services.session, auth, "workflow_resumed", "workflow",
                      str(workflow_id))
    return _snapshot(wf)


@router.get("/workflows/{workflow_id}/audit")
async def workflow_audits(workflow_id: uuid.UUID, auth: AuthDep, session: SessionDep):
    """Structured agent outputs (premise audits etc.) for UI cards (§12.2)."""
    auth.require_read()
    await _get_scoped_workflow(session, auth, workflow_id)
    rows = (await session.execute(
        select(models.AgentInvocation, models.AgentOutput)
        .join(models.AgentOutput,
              models.AgentOutput.invocation_id == models.AgentInvocation.id)
        .where(models.AgentInvocation.workflow_id == workflow_id)
        .order_by(models.AgentInvocation.created_at))).all()
    audits = [
        {"phase": inv.phase, "role": inv.agent_type, "audit": out.payload,
         "context_visibility": inv.context_visibility,
         "model": f"{inv.model_provider}/{inv.model_name}"}
        for inv, out in rows if out.schema_name == "PremiseAudit"
    ]
    others = [
        {"phase": inv.phase, "role": inv.agent_type, "schema": out.schema_name,
         "payload": out.payload}
        for inv, out in rows if out.schema_name != "PremiseAudit"
    ]
    return {"audits": audits, "outputs": others}


@router.get("/workflows/{workflow_id}/events")
async def workflow_events(workflow_id: uuid.UUID, auth: AuthDep, session: SessionDep,
                          after_sequence: int = 0, limit: int = Query(default=500, le=2000)):
    auth.require_read()
    await _get_scoped_workflow(session, auth, workflow_id)
    events = await list_events(session, workflow_id, after_sequence, limit)
    return [{"event_id": str(e.id), "workflow_id": str(e.workflow_id),
             "sequence": e.sequence_no, "timestamp": e.created_at.isoformat(),
             "type": e.event_type, "actor": e.actor_id, "payload": e.payload}
            for e in events]


@router.get("/workflows/{workflow_id}/stream")
async def workflow_stream(workflow_id: uuid.UUID, auth: AuthDep, session: SessionDep,
                          after_sequence: int = 0):
    """SSE stream with sequence-based resume; clients dedup by sequence (§13.3).

    Reads use the request-scoped session so the stream observes exactly what the
    caller is authorized to see (and, in tests, the same transaction).
    """
    auth.require_read()
    await _get_scoped_workflow(session, auth, workflow_id)

    async def generator():
        last = after_sequence
        idle_rounds = 0
        while True:
            events = await list_events(session, workflow_id, last, 200)
            for event in events:
                last = event.sequence_no
                idle_rounds = 0
                yield {
                    "event": event.event_type,
                    "id": str(event.sequence_no),
                    "data": json.dumps({
                        "event_id": str(event.id),
                        "workflow_id": str(event.workflow_id),
                        "sequence": event.sequence_no,
                        "timestamp": event.created_at.isoformat(),
                        "type": event.event_type,
                        "payload": event.payload,
                    }, ensure_ascii=False),
                }
            wf = await session.get(models.WorkflowInstance, workflow_id)
            terminal = wf is not None and wf.status in (
                "completed", "failed", "cancelled", "blocked",
                "waiting_for_human", "waiting_for_external_job")
            if terminal and not events:
                idle_rounds += 1
                if idle_rounds >= 2:
                    yield {"event": "stream_end",
                           "data": json.dumps({"last_sequence": last})}
                    return
            await asyncio.sleep(0.5)

    return EventSourceResponse(generator())
