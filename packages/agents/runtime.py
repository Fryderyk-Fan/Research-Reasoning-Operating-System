"""Agent runtime: envelope -> blind-safe context -> model -> validated output.

Anti-fabrication guarantee (spec §0.6, §6.5): after schema validation, every
evidence-like reference in the output is checked against the set of evidence IDs
actually provided in the agent's context. References not present in context are
stripped and recorded as violations; an output that cited only invalid
references is marked failed rather than silently trusted.
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from typing import Any

from domain import models
from domain.enums import AgentRole
from domain.errors import AgentSchemaInvalidError
from domain.schemas.agent_io import AgentTaskEnvelope
from model_gateway.gateway import ChatMessage, ModelProvider
from observability.logging import get_logger
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from agents.context_builder import build_context
from agents.roles import AgentConfig, config_for

log = get_logger(__name__)

EVIDENCE_REF_KEYS = {"evidence_refs", "supports", "challenges", "evidence", "source_refs"}


@dataclass
class AgentRunResult:
    output: dict[str, Any]
    invocation_id: uuid.UUID
    validation: dict[str, Any]
    provider: str
    model: str


def collect_allowed_evidence_ids(context_payload: dict[str, Any]) -> set[str]:
    """IDs the agent may legitimately cite: everything injected into its context."""
    allowed: set[str] = set()

    def walk(obj: Any) -> None:
        if isinstance(obj, dict):
            for key, value in obj.items():
                if key in {"evidence_id", "id", "claim_id", "run_id", "span_id",
                           "observation_id", "failure_case_id", "bundle_id"} and isinstance(value, str):
                    allowed.add(value)
                else:
                    walk(value)
        elif isinstance(obj, list):
            for item in obj:
                walk(item)

    walk(context_payload)
    return allowed


def _walk_refs(obj: Any, path: str = "") -> list[tuple[str, str]]:
    """Return (path, ref) for every value under evidence-ref-like keys."""
    found: list[tuple[str, str]] = []
    if isinstance(obj, dict):
        for key, value in obj.items():
            if key in EVIDENCE_REF_KEYS and isinstance(value, list):
                for item in value:
                    if isinstance(item, str):
                        found.append((f"{path}.{key}", item))
                    elif isinstance(item, dict):
                        found.extend(_walk_refs(item, f"{path}.{key}"))
            else:
                found.extend(_walk_refs(value, f"{path}.{key}"))
    elif isinstance(obj, list):
        for i, item in enumerate(obj):
            found.extend(_walk_refs(item, f"{path}[{i}]"))
    return found


def _strip_invalid_refs(obj: Any, allowed: set[str], violations: list[str], path: str = "") -> Any:
    if isinstance(obj, dict):
        out = {}
        for key, value in obj.items():
            if key in EVIDENCE_REF_KEYS and isinstance(value, list):
                kept = []
                for item in value:
                    if isinstance(item, str) and item not in allowed:
                        violations.append(f"{path}.{key}: {item}")
                    else:
                        kept.append(item)
                out[key] = kept
            else:
                out[key] = _strip_invalid_refs(value, allowed, violations, f"{path}.{key}")
        return out
    if isinstance(obj, list):
        return [_strip_invalid_refs(v, allowed, violations, f"{path}[{i}]") for i, v in enumerate(obj)]
    return obj


class AgentRunner:
    def __init__(
        self,
        session: AsyncSession,
        provider: ModelProvider,
        *,
        prompt_overrides: dict[str, str] | None = None,
    ) -> None:
        self.session = session
        self.provider = provider
        self.prompt_overrides = prompt_overrides or {}

    async def run(
        self,
        envelope: AgentTaskEnvelope,
        raw_context: dict[str, Any],
        *,
        output_model: type[BaseModel] | None = None,
        untrusted_texts: list[dict[str, str]] | None = None,
        workflow_id: uuid.UUID | None = None,
    ) -> AgentRunResult:
        config: AgentConfig = config_for(envelope.role)
        model = output_model or config.output_model
        built = build_context(
            raw_context, policy=envelope.visible_context_policy, untrusted_texts=untrusted_texts
        )
        allowed_ids = collect_allowed_evidence_ids(built.payload)

        invocation = models.AgentInvocation(
            workflow_id=workflow_id,
            task_id=envelope.task_id,
            agent_type=str(AgentRole(envelope.role)),
            phase=envelope.phase,
            input_refs=envelope.context_refs,
            model_provider=getattr(self.provider, "name", "unknown"),
            model_name=getattr(self.provider, "model", ""),
            prompt_version=config.prompt_version,
            context_visibility=built.visibility,
            status="running",
        )
        self.session.add(invocation)
        await self.session.flush()

        system_prompt = self.prompt_overrides.get(envelope.role, config.load_prompt())
        system_prompt += (
            "\n\n[输出契约] 只输出符合所给 JSON schema 的内容。"
            "只能引用上下文中真实存在的 evidence/claim/run/span ID；禁止编造来源。"
            "证据不足时输出 unknowns/uncertainty，而不是虚构确定性。"
        )
        user_payload = {
            "task_goal": envelope.task_goal,
            "phase": envelope.phase,
            "context": built.payload,
        }
        start = time.monotonic()
        try:
            result = await self.provider.invoke_structured(
                system=system_prompt,
                messages=[ChatMessage(role="user", content=_json(user_payload))],
                output_model=model,
            )
        except Exception as exc:
            invocation.status = "failed"
            invocation.error = {"error": str(exc)[:1000]}
            invocation.duration_ms = int((time.monotonic() - start) * 1000)
            await self.session.flush()
            raise

        data = result.data
        violations: list[str] = []
        invalid_refs = [(p, r) for p, r in _walk_refs(data) if r not in allowed_ids]
        if invalid_refs:
            data = _strip_invalid_refs(data, allowed_ids, violations)
            try:
                data = model.model_validate(data).model_dump(mode="json")
            except Exception as exc:  # stripping broke schema -> hard fail
                invocation.status = "failed"
                invocation.error = {"error": f"evidence ref 清洗后 schema 失效: {exc}"[:1000]}
                await self.session.flush()
                raise AgentSchemaInvalidError(
                    "Agent 输出包含上下文中不存在的证据引用且无法修复",
                    details={"violations": violations[:10]},
                ) from exc

        validation = {
            "schema": model.__name__,
            "schema_valid": True,
            "evidence_refs_checked": len(_walk_refs(data)),
            "evidence_ref_violations": violations,
            "context_visibility": built.visibility,
        }
        invocation.status = "completed"
        invocation.usage = {
            "prompt_tokens": result.usage.prompt_tokens,
            "completion_tokens": result.usage.completion_tokens,
            "cost_usd": result.usage.cost_usd,
            "repaired": result.repaired,
        }
        invocation.duration_ms = int((time.monotonic() - start) * 1000)
        output_row = models.AgentOutput(
            invocation_id=invocation.id,
            schema_name=model.__name__,
            payload=data,
            validation=validation,
        )
        self.session.add(output_row)
        await self.session.flush()
        invocation.output_refs = [str(output_row.id)]
        await self.session.flush()
        return AgentRunResult(
            output=data,
            invocation_id=invocation.id,
            validation=validation,
            provider=result.provider,
            model=result.model,
        )


def _json(obj: Any) -> str:
    import json

    return json.dumps(obj, ensure_ascii=False, default=str)
