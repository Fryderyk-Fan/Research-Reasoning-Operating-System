"""Append-only workflow event log with per-instance sequencing (spec §5.4)."""
from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from domain import models


async def next_sequence(session: AsyncSession, workflow_id: uuid.UUID) -> int:
    stmt = select(func.coalesce(func.max(models.WorkflowEvent.sequence_no), 0)).where(
        models.WorkflowEvent.workflow_id == workflow_id
    )
    return int((await session.execute(stmt)).scalar_one()) + 1


async def append_event(
    session: AsyncSession,
    workflow_id: uuid.UUID,
    event_type: str,
    payload: dict[str, Any] | None = None,
    actor_id: str = "system",
) -> models.WorkflowEvent:
    seq = await next_sequence(session, workflow_id)
    event = models.WorkflowEvent(
        workflow_id=workflow_id,
        sequence_no=seq,
        event_type=str(event_type),
        actor_id=actor_id,
        payload=payload or {},
    )
    session.add(event)
    await session.flush()
    return event


async def list_events(
    session: AsyncSession, workflow_id: uuid.UUID, after_sequence: int = 0, limit: int = 500
) -> list[models.WorkflowEvent]:
    stmt = (
        select(models.WorkflowEvent)
        .where(
            models.WorkflowEvent.workflow_id == workflow_id,
            models.WorkflowEvent.sequence_no > after_sequence,
        )
        .order_by(models.WorkflowEvent.sequence_no)
        .limit(limit)
    )
    return list((await session.execute(stmt)).scalars().all())


async def audit(
    session: AsyncSession,
    *,
    actor_id: str,
    action: str,
    resource_kind: str = "",
    resource_id: str = "",
    workspace_id: uuid.UUID | None = None,
    old_refs: dict | None = None,
    new_refs: dict | None = None,
    request_id: str | None = None,
) -> models.AuditLog:
    entry = models.AuditLog(
        workspace_id=workspace_id,
        actor_id=actor_id,
        action=action,
        resource_kind=resource_kind,
        resource_id=resource_id,
        old_refs=old_refs or {},
        new_refs=new_refs or {},
        request_id=request_id,
    )
    session.add(entry)
    await session.flush()
    return entry
