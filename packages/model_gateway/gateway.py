"""Model gateway: vendor-neutral interface for LLM providers (spec §16.2).

Providers:
- OpenAICompatibleProvider: real HTTP calls to any OpenAI-compatible endpoint.
- LocalStubProvider: deterministic, offline, rule-based provider for development
  and tests. It is explicitly labelled (model name `researchos-local-stub`) and
  is never presented as real model judgment; it only recombines content given in
  the request context and never invents evidence references.
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx
from pydantic import BaseModel, ValidationError

from domain.errors import ModelProviderError


@dataclass
class ChatMessage:
    role: str  # system | user | assistant
    content: str


@dataclass
class InvocationUsage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0
    latency_ms: int = 0


@dataclass
class StructuredResult:
    data: dict[str, Any]
    raw_text: str
    usage: InvocationUsage
    provider: str
    model: str
    repaired: bool = False


class ModelProvider(Protocol):
    name: str

    async def invoke_structured(
        self,
        *,
        system: str,
        messages: list[ChatMessage],
        output_model: type[BaseModel],
        max_tokens: int = 4096,
        temperature: float = 0.2,
    ) -> StructuredResult: ...

    async def invoke_text(
        self, *, system: str, messages: list[ChatMessage], max_tokens: int = 4096
    ) -> tuple[str, InvocationUsage]: ...

    def capabilities(self) -> dict[str, Any]: ...


class OpenAICompatibleProvider:
    """Calls {api_base}/chat/completions with response_format=json_schema when able."""

    name = "openai_compatible"

    def __init__(
        self,
        *,
        api_base_url: str,
        api_key: str,
        model: str,
        timeout: float = 120.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        if not api_base_url:
            raise ModelProviderError(
                "openai_compatible provider 需要 MODEL_API_BASE_URL",
                suggested_action="configure_model_profile",
            )
        self.api_base_url = api_base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout = timeout
        self._client = client

    def capabilities(self) -> dict[str, Any]:
        return {
            "tool_use": True,
            "json_schema": True,
            "vision": False,
            "context_window": 128000,
            "data_policy": "external_api",
        }

    async def _post(self, payload: dict[str, Any]) -> dict[str, Any]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        url = f"{self.api_base_url}/chat/completions"
        try:
            if self._client is not None:
                resp = await self._client.post(url, json=payload, headers=headers, timeout=self.timeout)
            else:
                async with httpx.AsyncClient() as client:
                    resp = await client.post(url, json=payload, headers=headers, timeout=self.timeout)
        except httpx.HTTPError as exc:
            raise ModelProviderError(f"模型服务网络错误: {exc}") from exc
        if resp.status_code != 200:
            raise ModelProviderError(
                f"模型服务返回 {resp.status_code}",
                details={"body": resp.text[:500]},
            )
        return resp.json()

    async def invoke_structured(
        self,
        *,
        system: str,
        messages: list[ChatMessage],
        output_model: type[BaseModel],
        max_tokens: int = 4096,
        temperature: float = 0.2,
    ) -> StructuredResult:
        schema = output_model.model_json_schema()
        payload = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}]
            + [{"role": m.role, "content": m.content} for m in messages],
            "temperature": temperature,
            "max_tokens": max_tokens,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": output_model.__name__, "schema": schema},
            },
        }
        start = time.monotonic()
        body = await self._post(payload)
        latency = int((time.monotonic() - start) * 1000)
        try:
            text = body["choices"][0]["message"]["content"]
        except (KeyError, IndexError) as exc:
            raise ModelProviderError("模型响应缺少 choices") from exc
        usage_raw = body.get("usage", {})
        usage = InvocationUsage(
            prompt_tokens=usage_raw.get("prompt_tokens", 0),
            completion_tokens=usage_raw.get("completion_tokens", 0),
            latency_ms=latency,
        )
        repaired = False
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            # one repair pass: ask model to fix its own output (§14.6)
            repair_msgs = messages + [
                ChatMessage(role="assistant", content=text),
                ChatMessage(
                    role="user",
                    content="上次输出不是合法 JSON。只输出符合 schema 的 JSON，不要其他文字。",
                ),
            ]
            payload["messages"] = [{"role": "system", "content": system}] + [
                {"role": m.role, "content": m.content} for m in repair_msgs
            ]
            body = await self._post(payload)
            text = body["choices"][0]["message"]["content"]
            repaired = True
            try:
                data = json.loads(text)
            except json.JSONDecodeError as exc:
                raise ModelProviderError("模型输出无法解析为 JSON") from exc
        try:
            validated = output_model.model_validate(data)
        except ValidationError as exc:
            raise ModelProviderError(
                "模型输出未通过 schema 校验",
                details={"errors": exc.errors()[:5]},
            ) from exc
        return StructuredResult(
            data=validated.model_dump(mode="json"),
            raw_text=text,
            usage=usage,
            provider=self.name,
            model=self.model,
            repaired=repaired,
        )

    async def invoke_text(
        self, *, system: str, messages: list[ChatMessage], max_tokens: int = 4096
    ) -> tuple[str, InvocationUsage]:
        payload = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}]
            + [{"role": m.role, "content": m.content} for m in messages],
            "max_tokens": max_tokens,
        }
        start = time.monotonic()
        body = await self._post(payload)
        text = body["choices"][0]["message"]["content"]
        usage_raw = body.get("usage", {})
        return text, InvocationUsage(
            prompt_tokens=usage_raw.get("prompt_tokens", 0),
            completion_tokens=usage_raw.get("completion_tokens", 0),
            latency_ms=int((time.monotonic() - start) * 1000),
        )


@dataclass
class LocalStubProvider:
    """Deterministic offline provider for development and tests.

    Honesty contract:
    - outputs are derived ONLY from the request payload (no invented citations);
    - `provider`/`model` fields make its use visible in agent_invocations;
    - scientific quality of real deployments requires a real model provider.
    """

    name: str = "local_stub"
    model: str = "researchos-local-stub"
    responder: Any = None  # callable(system, messages, output_model) -> dict

    def capabilities(self) -> dict[str, Any]:
        return {
            "tool_use": False,
            "json_schema": True,
            "vision": False,
            "context_window": 32000,
            "data_policy": "local_only",
            "deterministic": True,
        }

    async def invoke_structured(
        self,
        *,
        system: str,
        messages: list[ChatMessage],
        output_model: type[BaseModel],
        max_tokens: int = 4096,
        temperature: float = 0.0,
    ) -> StructuredResult:
        start = time.monotonic()
        if self.responder is not None:
            data = self.responder(system=system, messages=messages, output_model=output_model)
        else:
            data = _default_stub_response(output_model, messages)
        validated = output_model.model_validate(data)
        return StructuredResult(
            data=validated.model_dump(mode="json"),
            raw_text=json.dumps(validated.model_dump(mode="json"), ensure_ascii=False),
            usage=InvocationUsage(latency_ms=int((time.monotonic() - start) * 1000)),
            provider=self.name,
            model=self.model,
        )

    async def invoke_text(
        self, *, system: str, messages: list[ChatMessage], max_tokens: int = 4096
    ) -> tuple[str, InvocationUsage]:
        user = messages[-1].content if messages else ""
        return f"[local-stub 摘要] {user[:400]}", InvocationUsage()


def _default_stub_response(output_model: type[BaseModel], messages: list[ChatMessage]) -> dict[str, Any]:
    """Build a minimal schema-valid instance for unknown schemas."""
    if hasattr(output_model, "model_construct"):
        try:
            required = {
                name: _placeholder_for(field.annotation, name)
                for name, field in output_model.model_fields.items()
                if field.is_required()
            }
            return output_model(**required).model_dump(mode="json")
        except Exception:
            pass
    return {}


def _placeholder_for(annotation: Any, name: str) -> Any:
    import typing

    origin = typing.get_origin(annotation)
    if origin in (list,):
        return []
    if origin is dict or origin is None and annotation is dict:
        return {}
    if annotation is str:
        return f"local-stub:{name}"
    if annotation is int:
        return 0
    if annotation is float:
        return 0.0
    if annotation is bool:
        return False
    if origin is typing.Union or str(origin) == "types.UnionType":
        args = [a for a in typing.get_args(annotation) if a is not type(None)]
        if args:
            return _placeholder_for(args[0], name)
    return None


def build_provider_from_env() -> ModelProvider:
    provider = os.environ.get("DEFAULT_MODEL_PROVIDER", "local_stub")
    if provider == "openai_compatible":
        return OpenAICompatibleProvider(
            api_base_url=os.environ.get("MODEL_API_BASE_URL", ""),
            api_key=os.environ.get("MODEL_API_KEY", ""),
            model=os.environ.get("DEFAULT_MODEL_NAME", ""),
            timeout=float(os.environ.get("MODEL_TIMEOUT_SECONDS", "120")),
        )
    if provider == "local_stub":
        return LocalStubProvider()
    raise ModelProviderError(f"未知模型供应商: {provider}", details={"provider": provider})
