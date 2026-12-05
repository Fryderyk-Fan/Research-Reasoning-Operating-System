"""FastAPI dependencies: auth, RBAC, service composition (spec §16.5, §13.1)."""
from __future__ import annotations

import os
import uuid
from dataclasses import dataclass
from typing import Annotated, Any

from fastapi import Depends, Header, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from agents.runtime import AgentRunner
from agents.stub_logic import make_responder
from domain import models
from domain.db import get_session_factory
from domain.enums import WorkspaceRole
from domain.errors import NotAuthorizedError, NotFoundError
from domain.policies.research_policy import APPROVER_ROLES, READ_ROLES, WRITE_ROLES
from domain.repositories.events import audit
from experiments.run_service import RunService
from model_gateway.gateway import LocalStubProvider, ModelProvider, build_provider_from_env
from retrieval.embeddings import get_embedding_provider
from retrieval.evidence_bundle.builder import make_bundle_builder
from retrieval.indexers import get_vector_index
from security.crypto import auth_secret, hash_api_key, verify_token
from storage.object_store import ObjectStore, get_object_store

_provider: ModelProvider | None = None
_object_store: ObjectStore | None = None


def get_provider() -> ModelProvider:
    global _provider
    if _provider is None:
        provider = build_provider_from_env()
        if isinstance(provider, LocalStubProvider) and provider.responder is None:
            provider.responder = make_responder()
        _provider = provider
    return _provider


def get_store() -> ObjectStore:
    global _object_store
    if _object_store is None:
        _object_store = get_object_store()
    return _object_store


async def db_session() -> AsyncSession:  # type: ignore[misc]
    factory = get_session_factory()
    async with factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


SessionDep = Annotated[AsyncSession, Depends(db_session)]


@dataclass
class AuthContext:
    user: models.User
    workspace: models.Workspace
    role: str

    def require_write(self) -> None:
        if self.role not in WRITE_ROLES:
            raise NotAuthorizedError("当前角色无写权限", details={"role": self.role})

    def require_approver(self) -> None:
        if self.role not in APPROVER_ROLES:
            raise NotAuthorizedError("当前角色无审批权限", details={"role": self.role})

    def require_read(self) -> None:
        if self.role not in READ_ROLES:
            raise NotAuthorizedError("当前角色无读取权限", details={"role": self.role})


async def get_auth(
    request: Request,
    session: SessionDep,
    authorization: Annotated[str | None, Header()] = None,
    x_api_key: Annotated[str | None, Header()] = None,
) -> AuthContext:
    user: models.User | None = None
    if x_api_key:
        key_hash = hash_api_key(x_api_key)
        stmt = select(models.ApiKey).where(models.ApiKey.key_hash == key_hash,
                                           models.ApiKey.revoked.is_(False))
        api_key = (await session.execute(stmt)).scalar_one_or_none()
        if api_key is None:
            raise NotAuthorizedError("API Key 无效或已撤销")
        user = await session.get(models.User, api_key.user_id)
    else:
        token: str | None = None
        if authorization and authorization.lower().startswith("bearer "):
            token = authorization.split(None, 1)[1]
        else:
            # SSE (EventSource) cannot set headers; accept query token (§13.3)
            token = request.query_params.get("access_token")
        if token:
            payload = verify_token(token, auth_secret())
            if payload is None:
                raise NotAuthorizedError("访问令牌无效或已过期")
            user = await session.get(models.User, uuid.UUID(payload["sub"]))
    if user is None or user.status != "active":
        raise NotAuthorizedError("未认证或账户不可用",
                                 suggested_action="login_or_configure_api_key")

    stmt = (
        select(models.Workspace, models.WorkspaceMember.role)
        .join(models.WorkspaceMember,
              models.WorkspaceMember.workspace_id == models.Workspace.id)
        .where(models.WorkspaceMember.user_id == user.id)
        .limit(1)
    )
    row = (await session.execute(stmt)).first()
    if row is None:
        raise NotAuthorizedError("用户不属于任何工作区")
    workspace, role = row
    request.state.auth = AuthContext(user=user, workspace=workspace, role=role)
    return request.state.auth


AuthDep = Annotated[AuthContext, Depends(get_auth)]


@dataclass
class Services:
    session: AsyncSession
    auth: AuthContext
    store: ObjectStore
    provider: ModelProvider

    @property
    def agent_runner(self) -> AgentRunner:
        return AgentRunner(self.session, self.provider)

    @property
    def vector_index(self):
        return get_vector_index(get_embedding_provider())

    @property
    def bundle_builder(self):
        return make_bundle_builder(self.vector_index)

    @property
    def run_service(self) -> RunService:
        return RunService(self.session, self.store)


def get_services(session: SessionDep, auth: AuthDep) -> Services:
    return Services(session=session, auth=auth, store=get_store(),
                    provider=get_provider())


ServicesDep = Annotated[Services, Depends(get_services)]


async def get_project_scoped(session: AsyncSession, auth: AuthContext,
                             project_id: uuid.UUID) -> models.Project:
    """Tenant guard: project must belong to the caller's workspace."""
    project = await session.get(models.Project, project_id)
    if project is None or project.workspace_id != auth.workspace.id:
        raise NotFoundError("项目不存在或无权访问", details={"id": str(project_id)})
    return project


async def write_audit(session: AsyncSession, auth: AuthContext, action: str,
                      resource_kind: str, resource_id: str,
                      old_refs: dict | None = None, new_refs: dict | None = None,
                      request: Request | None = None) -> None:
    await audit(
        session,
        actor_id=str(auth.user.id),
        action=action,
        resource_kind=resource_kind,
        resource_id=resource_id,
        workspace_id=auth.workspace.id,
        old_refs=old_refs,
        new_refs=new_refs,
        request_id=getattr(request.state, "request_id", None) if request else None,
    )


def workflow_services(services: Services, workflow_ctx: dict[str, Any]):
    from workflows.engine import WorkflowServices

    return WorkflowServices(session=services.session, extras={
        "agent_runner": services.agent_runner,
        "bundle_builder": services.bundle_builder,
        "run_service": services.run_service,
    })
