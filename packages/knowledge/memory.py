"""Failure memory: conditioned negative results and similarity matching (§11).

`find_prior_failures` supports the anti-repetition workflow: it returns past
failures with their conditions so agents can require *new evidence, changed
conditions, or a different mechanism* before retrying — without imposing a
conservative bias that forbids retries outright (§11.3).
"""
from __future__ import annotations

import re
import uuid
from typing import Any

from domain import models
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

_TOKEN = re.compile(r"[A-Za-z0-9_]+|[一-鿿]")


def _tokens(text: str) -> set[str]:
    """Latin words + CJK bigrams (single CJK chars are too weak to match on)."""
    raw = _TOKEN.findall(text or "")
    tokens: set[str] = set()
    cjk_run: list[str] = []
    for t in raw:
        if "一" <= t <= "鿿":
            cjk_run.append(t)
        else:
            if len(t) > 1:
                tokens.add(t.lower())
            cjk_run = []
        if len(cjk_run) >= 2:
            tokens.add("".join(cjk_run[-2:]))
    return tokens


def _similarity(a: str, b: str) -> float:
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / max(1, min(len(ta), len(tb)))


def _conditions_match(stored: dict[str, Any], queried: dict[str, Any]) -> bool:
    if not queried:
        return False
    return all(not (key in stored and stored[key] != value) for key, value in queried.items())


async def find_prior_failures(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    idea_text: str,
    conditions: dict[str, Any] | None = None,
    limit: int = 10,
    include_cross_project: bool = False,
) -> list[dict[str, Any]]:
    conditions = conditions or {}
    stmt = select(models.FailureCase)
    if include_cross_project:
        # cross-project reuse keeps source project + scope (§11.5)
        project = await session.get(models.Project, project_id)
        if project is not None:
            stmt = stmt.where(models.FailureCase.project_id.in_(
                select(models.Project.id).where(
                    models.Project.workspace_id == project.workspace_id)
            ))
    else:
        stmt = stmt.where(models.FailureCase.project_id == project_id)
    rows = list((await session.execute(stmt)).scalars().all())

    matches: list[dict[str, Any]] = []
    for case in rows:
        sim = _similarity(idea_text, case.observed_behavior + " " +
                          " ".join(str(c) for c in case.conditions.values()))
        cond_match = _conditions_match(case.conditions, conditions)
        if sim < 0.15 and not cond_match:
            continue
        matches.append({
            "failure_case_id": str(case.id),
            "project_id": str(case.project_id),
            "source_project_id": str(case.project_id),
            "hypothesis_id": str(case.hypothesis_id) if case.hypothesis_id else None,
            "method_id": str(case.method_id) if case.method_id else None,
            "conditions": case.conditions,
            "condition_match": cond_match,
            "observed_behavior": case.observed_behavior,
            "status": case.status,
            "suspected_causes": case.suspected_causes,
            "ruled_out_causes": case.ruled_out_causes,
            "limitations": case.limitations,
            "retry_if": case.retry_if,
            "evidence_refs": case.evidence_refs,
            "review_status": case.review_status,
            "similarity": round(sim, 3),
        })
    matches.sort(key=lambda m: (m["condition_match"], m["similarity"]), reverse=True)
    return matches[:limit]


async def record_failure_case(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    observed_behavior: str,
    conditions: dict[str, Any],
    hypothesis_id: uuid.UUID | None = None,
    method_id: uuid.UUID | None = None,
    run_ids: list[str] | None = None,
    suspected_causes: list[dict[str, Any]] | None = None,
    limitations: list[str] | None = None,
    retry_if: list[str] | None = None,
) -> models.FailureCase:
    case = models.FailureCase(
        project_id=project_id,
        hypothesis_id=hypothesis_id,
        method_id=method_id,
        experiment_run_ids=run_ids or [],
        conditions=conditions,
        observed_behavior=observed_behavior,
        suspected_causes=suspected_causes or [],
        limitations=limitations or [],
        retry_if=retry_if or ["产生能直接检验机制的新方案", "发现原实现缺陷",
                              "关键条件（数据/预算/架构）发生变化"],
        evidence_refs=run_ids or [],
        review_status="pending_review",
    )
    session.add(case)
    await session.flush()
    return case
