"""Durable research workflow engine (spec §8, ADR-03).

Design:
- Definitions are explicit node graphs; nodes declare guards and handlers.
- Every transition appends to `workflow_events` (per-instance sequence) and the
  instance row carries the latest checkpoint (JSONB) for crash recovery.
- Human checkpoints suspend as `waiting_for_human` with an ApprovalRequest;
  deciding the approval re-queues the workflow (resume continues after the node).
- Cancellation is cooperative: checked before each node; side-effecting nodes
  receive `ctx["cancel_requested"]` and must stop issuing new external work.
- Idempotency: external submissions must derive keys from
  `f"{workflow_id}:{node_key}"` so replays cannot duplicate GPU jobs (§5.4).
"""
from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from domain import models
from domain.enums import ApprovalStatus, ResearchState, TaskStatus
from domain.errors import WorkflowBlockedError
from domain.events import EventType
from domain.policies.guards import can_transition, check_guard
from domain.repositories.events import append_event, audit
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

NodeHandler = Callable[[dict[str, Any], "WorkflowServices"], Awaitable["NodeResult"]]


@dataclass
class NodeResult:
    outcome: str = "continue"  # continue | wait_human | wait_external | complete | fail | blocked
    output: dict[str, Any] = field(default_factory=dict)
    next_node: str | None = None          # explicit routing override
    research_state: str | None = None     # state transition to apply
    guard_context: dict[str, Any] = field(default_factory=dict)
    approval: dict[str, Any] | None = None  # for wait_human: approval request spec
    error: str | None = None


@dataclass
class Node:
    key: str
    handler: NodeHandler
    guard: str | None = None
    research_state: str | None = None
    side_effecting: bool = False
    description: str = ""


@dataclass
class WorkflowDefinition:
    workflow_type: str
    nodes: list[Node]
    entry: str

    def node(self, key: str) -> Node:
        for n in self.nodes:
            if n.key == key:
                return n
        raise KeyError(f"未知节点: {key}")

    def next_after(self, key: str) -> str | None:
        keys = [n.key for n in self.nodes]
        idx = keys.index(key)
        return keys[idx + 1] if idx + 1 < len(keys) else None


@dataclass
class WorkflowServices:
    """Dependency bundle passed to node handlers."""

    session: AsyncSession
    extras: dict[str, Any] = field(default_factory=dict)

    def get(self, key: str, default: Any = None) -> Any:
        return self.extras.get(key, default)


DEFINITIONS: dict[str, WorkflowDefinition] = {}


def register(definition: WorkflowDefinition) -> None:
    DEFINITIONS[definition.workflow_type] = definition


# Research-state each workflow type starts from (§8.1). Execution-like
# workflows begin mid-lifecycle because their upstream phases already happened.
INITIAL_RESEARCH_STATES: dict[str, str] = {
    "idea_audit": ResearchState.OBSERVATION.value,
    "problem_investigation": ResearchState.OBSERVATION.value,
    "experiment_design": ResearchState.CRITICAL_REVIEW.value,
    "experiment_execution": ResearchState.PROTOCOL_VALIDATION.value,
    "theory_investigation": ResearchState.PROBLEM_FORMULATION.value,
    "result_interpretation": ResearchState.EXECUTION.value,
    "literature_synthesis": ResearchState.PROBLEM_FORMULATION.value,
    "decision_review": ResearchState.BELIEF_UPDATE.value,
    "reproduction": ResearchState.PROTOCOL_VALIDATION.value,
}


async def create_instance(
    session: AsyncSession,
    *,
    workflow_type: str,
    project_id: uuid.UUID,
    branch_id: uuid.UUID | None,
    context: dict[str, Any],
    created_by: uuid.UUID | None = None,
    idempotency_key: str | None = None,
) -> models.WorkflowInstance:
    if workflow_type not in DEFINITIONS:
        raise WorkflowBlockedError(f"未注册的工作流类型: {workflow_type}")
    if idempotency_key:
        stmt = select(models.WorkflowInstance).where(
            models.WorkflowInstance.idempotency_key == idempotency_key
        )
        existing = (await session.execute(stmt)).scalar_one_or_none()
        if existing is not None:
            return existing
    definition = DEFINITIONS[workflow_type]
    instance = models.WorkflowInstance(
        workflow_type=workflow_type,
        project_id=project_id,
        branch_id=branch_id,
        research_state=INITIAL_RESEARCH_STATES.get(
            workflow_type, ResearchState.OBSERVATION.value),
        status=TaskStatus.QUEUED.value,
        current_node=definition.entry,
        context=context,
        checkpoint={"node": definition.entry, "completed": []},
        idempotency_key=idempotency_key,
        created_by=created_by,
    )
    session.add(instance)
    await session.flush()
    await append_event(
        session, instance.id, EventType.WORKFLOW_CREATED,
        {"workflow_type": workflow_type, "entry": definition.entry},
        actor_id=str(created_by or "system"),
    )
    return instance


async def _claim(session: AsyncSession, workflow_id: uuid.UUID) -> models.WorkflowInstance | None:
    """Atomically transition queued -> running (safe under concurrent workers)."""
    stmt = (
        update(models.WorkflowInstance)
        .where(
            models.WorkflowInstance.id == workflow_id,
            models.WorkflowInstance.status.in_(
                [TaskStatus.QUEUED.value, TaskStatus.RUNNING.value]
            ),
        )
        .values(status=TaskStatus.RUNNING.value)
        .returning(models.WorkflowInstance.id)
    )
    claimed = (await session.execute(stmt)).scalar_one_or_none()
    if claimed is None:
        return None
    return await session.get(models.WorkflowInstance, workflow_id)


async def run_instance(
    session: AsyncSession, workflow_id: uuid.UUID, services: WorkflowServices
) -> models.WorkflowInstance:
    """Execute a workflow until completion, suspension, or failure.

    Crash-safe: completed nodes are recorded in the checkpoint and never re-run.
    """
    instance = await _claim(session, workflow_id)
    if instance is None:
        instance = await session.get(models.WorkflowInstance, workflow_id)
        if instance is None:
            raise WorkflowBlockedError(f"工作流不存在: {workflow_id}")
        return instance
    definition = DEFINITIONS[instance.workflow_type]
    ctx: dict[str, Any] = dict(instance.context)
    completed: list[str] = list(instance.checkpoint.get("completed", []))
    node_key: str | None = instance.checkpoint.get("node") or definition.entry

    while node_key is not None:
        # refresh cancel flag from DB (cooperative cancellation)
        await session.refresh(instance, attribute_names=["status"])
        if instance.status == TaskStatus.CANCELLED.value:
            ctx["cancel_requested"] = True
            await append_event(session, instance.id, EventType.WORKFLOW_CANCELLED,
                               {"at_node": node_key}, actor_id="user")
            instance.checkpoint = {"node": node_key, "completed": completed}
            return instance

        node = definition.node(node_key)
        if node_key in completed:
            node_key = definition.next_after(node_key)
            continue

        # guard evaluation (§8.2)
        if node.guard:
            guard_result = check_guard(node.guard, ctx)
            if not guard_result.allowed:
                instance.status = TaskStatus.BLOCKED.value
                instance.error = {"guard": node.guard, "reason": guard_result.reason}
                await append_event(session, instance.id, EventType.NODE_FAILED,
                                   {"node": node_key, "guard": node.guard,
                                    "reason": guard_result.reason})
                return instance

        # research-state transition check
        if node.research_state:
            dst = ResearchState(node.research_state)
            src = ResearchState(instance.research_state)
            if dst != src and not can_transition(src, dst):
                instance.status = TaskStatus.BLOCKED.value
                instance.error = {"reason": f"非法状态转移 {src} -> {dst}"}
                return instance
            if dst != src:
                await append_event(session, instance.id, EventType.WORKFLOW_STATE_CHANGED,
                                   {"from": src.value, "to": dst.value, "node": node_key})
                instance.research_state = dst.value

        await append_event(session, instance.id, EventType.NODE_STARTED,
                           {"node": node_key, "description": node.description})
        instance.current_node = node_key
        await session.flush()

        try:
            result = await node.handler(ctx, services)
        except Exception as exc:  # node crash: keep checkpoint, mark failed
            instance.status = TaskStatus.FAILED.value
            instance.error = {"node": node_key, "error": str(exc)[:1000]}
            await append_event(session, instance.id, EventType.NODE_FAILED,
                               {"node": node_key, "error": str(exc)[:1000]})
            return instance

        if result.research_state:
            dst = ResearchState(result.research_state)
            src = ResearchState(instance.research_state)
            if dst != src:
                if not can_transition(src, dst):
                    instance.status = TaskStatus.BLOCKED.value
                    instance.error = {"reason": f"非法状态转移 {src} -> {dst} (node {node_key})"}
                    return instance
                await append_event(session, instance.id, EventType.WORKFLOW_STATE_CHANGED,
                                   {"from": src.value, "to": dst.value, "node": node_key})
                instance.research_state = dst.value

        ctx.update(result.output)

        if result.outcome == "wait_human":
            approval_spec = result.approval or {}
            approval = models.ApprovalRequest(
                workspace_id=ctx.get("workspace_id"),
                project_id=instance.project_id,
                workflow_id=instance.id,
                action_type=approval_spec.get("action_type", "human_review"),
                risk_level=approval_spec.get("risk_level", "R1"),
                context=approval_spec.get("context", {}),
                resource_scope=approval_spec.get("resource_scope", {}),
                cost_estimate=approval_spec.get("cost_estimate", {}),
                requested_by=approval_spec.get("requested_by", "system"),
                reason=approval_spec.get("reason", ""),
                expires_at=approval_spec.get("expires_at"),
            )
            session.add(approval)
            await session.flush()
            instance.status = TaskStatus.WAITING_FOR_HUMAN.value
            instance.context = dict(ctx)
            instance.checkpoint = {"node": node_key, "completed": completed,
                                   "waiting_approval_id": str(approval.id)}
            await append_event(session, instance.id, EventType.APPROVAL_REQUESTED,
                               {"approval_id": str(approval.id), "node": node_key,
                                "action_type": approval.action_type,
                                "risk_level": approval.risk_level})
            await audit(session, actor_id="system", action="approval_requested",
                        resource_kind="approval", resource_id=str(approval.id),
                        workspace_id=instance.project_id and ctx.get("workspace_id"),
                        new_refs={"workflow_id": str(instance.id)})
            return instance

        if result.outcome == "wait_external":
            instance.status = TaskStatus.WAITING_FOR_EXTERNAL_JOB.value
            instance.context = dict(ctx)
            instance.checkpoint = {"node": node_key, "completed": completed,
                                   "external": result.output}
            await append_event(session, instance.id, EventType.NODE_COMPLETED,
                               {"node": node_key, "waiting_external": True,
                                "external_ref": result.output.get("external_ref")})
            return instance

        if result.outcome == "blocked":
            instance.status = TaskStatus.BLOCKED.value
            instance.error = {"node": node_key, "reason": result.error}
            instance.context = dict(ctx)
            await append_event(session, instance.id, EventType.NODE_FAILED,
                               {"node": node_key, "blocked": True, "reason": result.error})
            return instance

        if result.outcome == "fail":
            instance.status = TaskStatus.FAILED.value
            instance.error = {"node": node_key, "error": result.error}
            instance.context = dict(ctx)
            await append_event(session, instance.id, EventType.NODE_FAILED,
                               {"node": node_key, "error": result.error})
            return instance

        # continue / complete
        completed.append(node_key)
        await append_event(session, instance.id, EventType.NODE_COMPLETED,
                           {"node": node_key, "output_keys": sorted(result.output.keys())})
        await append_event(session, instance.id, EventType.CHECKPOINT_SAVED,
                           {"node": node_key})
        instance.context = dict(ctx)
        instance.checkpoint = {"node": node_key, "completed": completed}

        if result.outcome == "complete":
            instance.status = TaskStatus.COMPLETED.value
            instance.current_node = None
            await append_event(session, instance.id, EventType.WORKFLOW_STATE_CHANGED,
                               {"status": TaskStatus.COMPLETED.value, "node": node_key})
            return instance

        node_key = result.next_node or definition.next_after(node_key)

    instance.status = TaskStatus.COMPLETED.value
    instance.current_node = None
    instance.context = dict(ctx)
    return instance


async def resume_instance(
    session: AsyncSession,
    workflow_id: uuid.UUID,
    services: WorkflowServices,
    *,
    actor_id: str = "user",
) -> models.WorkflowInstance:
    """Resume after approval decision / external job completion / manual resume."""
    instance = await session.get(models.WorkflowInstance, workflow_id)
    if instance is None:
        raise WorkflowBlockedError(f"工作流不存在: {workflow_id}")
    if instance.status == TaskStatus.CANCELLED.value:
        raise WorkflowBlockedError(
            "已取消的工作流不能恢复或产生新的副作用操作",
            details={"workflow_id": str(workflow_id)},
        )
    waiting_approval_id = instance.checkpoint.get("waiting_approval_id")
    if waiting_approval_id:
        approval = await session.get(models.ApprovalRequest, uuid.UUID(waiting_approval_id))
        if approval is not None and approval.decision == ApprovalStatus.PENDING.value:
            raise WorkflowBlockedError(
                "仍有未决定的审批，不能恢复",
                details={"approval_id": waiting_approval_id},
            )
        if approval is not None:
            ctx = dict(instance.context)
            ctx.setdefault("approval_decisions", {})[waiting_approval_id] = {
                "decision": approval.decision,
                "decided_by": str(approval.decided_by or ""),
                "note": approval.decision_note,
            }
            # a rejected approval blocks the node that requested it
            node_key = instance.checkpoint.get("node")
            if approval.decision != ApprovalStatus.APPROVED.value:
                instance.status = TaskStatus.BLOCKED.value
                instance.error = {"reason": f"审批被拒绝: {approval.decision_note}",
                                  "approval_id": waiting_approval_id}
                instance.context = dict(ctx)
                await append_event(session, instance.id, EventType.APPROVAL_DECIDED,
                                   {"approval_id": waiting_approval_id,
                                    "decision": approval.decision, "blocked": True},
                                   actor_id=actor_id)
                return instance
            # approved: mark node completed and advance
            completed = list(instance.checkpoint.get("completed", []))
            if node_key and node_key not in completed:
                completed.append(node_key)
            definition = DEFINITIONS[instance.workflow_type]
            instance.checkpoint = {
                "node": definition.next_after(node_key) if node_key else definition.entry,
                "completed": completed,
            }
            instance.context = dict(ctx)
    instance.status = TaskStatus.QUEUED.value
    await append_event(session, instance.id, EventType.WORKFLOW_RESUMED, {}, actor_id=actor_id)
    await session.flush()
    return await run_instance(session, workflow_id, services)


async def cancel_instance(
    session: AsyncSession, workflow_id: uuid.UUID, *, actor_id: str = "user"
) -> models.WorkflowInstance:
    instance = await session.get(models.WorkflowInstance, workflow_id)
    if instance is None:
        raise WorkflowBlockedError(f"工作流不存在: {workflow_id}")
    if instance.status in (TaskStatus.COMPLETED.value, TaskStatus.FAILED.value):
        return instance
    instance.status = TaskStatus.CANCELLED.value
    await append_event(session, instance.id, EventType.WORKFLOW_CANCELLED, {}, actor_id=actor_id)
    await audit(session, actor_id=actor_id, action="workflow_cancelled",
                resource_kind="workflow", resource_id=str(workflow_id))
    return instance


def utcnow() -> datetime:
    return datetime.now(UTC)
