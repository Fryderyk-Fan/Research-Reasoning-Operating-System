"""Local identity & role enforcement for the plugin deployment (ADR-09).

Plugin mode is single-user: `bootstrap_local` idempotently ensures one local
user + workspace and returns an AuthContext. API keys remain available for
non-stdio MCP transports. Role checks are identical to the former HTTP layer —
gates live here, not in the host agent.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass

from domain import models
from domain.errors import NotAuthorizedError
from domain.policies.research_policy import APPROVER_ROLES, READ_ROLES, WRITE_ROLES
from security.crypto import generate_api_key
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

LOCAL_EMAIL = "local@researchos.local"


@dataclass
class AuthContext:
    user: models.User
    workspace: models.Workspace
    role: str

    def require_read(self) -> None:
        if self.role not in READ_ROLES:
            raise NotAuthorizedError("当前角色无读取权限", details={"role": self.role})

    def require_write(self) -> None:
        if self.role not in WRITE_ROLES:
            raise NotAuthorizedError("当前角色无写权限", details={"role": self.role})

    def require_approver(self) -> None:
        if self.role not in APPROVER_ROLES:
            raise NotAuthorizedError("当前角色无审批权限", details={"role": self.role})


async def bootstrap_local(session: AsyncSession) -> AuthContext:
    """Ensure the local single-user identity exists (idempotent)."""
    user = (await session.execute(
        select(models.User).where(models.User.email == LOCAL_EMAIL)
    )).scalar_one_or_none()
    if user is None:
        user = models.User(email=LOCAL_EMAIL, display_name="本地研究者")
        session.add(user)
        await session.flush()
    row = (await session.execute(
        select(models.Workspace, models.WorkspaceMember.role)
        .join(models.WorkspaceMember,
              models.WorkspaceMember.workspace_id == models.Workspace.id)
        .where(models.WorkspaceMember.user_id == user.id)
        .limit(1)
    )).first()
    if row is None:
        workspace = models.Workspace(owner_id=user.id, name="Local Workspace")
        session.add(workspace)
        await session.flush()
        session.add(models.WorkspaceMember(workspace_id=workspace.id,
                                           user_id=user.id, role="owner"))
        await session.flush()
        role = "owner"
    else:
        workspace, role = row
    return AuthContext(user=user, workspace=workspace, role=role)


async def make_auth_context(session: AsyncSession, *, user_id: uuid.UUID,
                            workspace_id: uuid.UUID) -> AuthContext:
    """Build an AuthContext for an explicit identity (tests / multi-user)."""
    user = await session.get(models.User, user_id)
    workspace = await session.get(models.Workspace, workspace_id)
    member = (await session.execute(
        select(models.WorkspaceMember)
        .where(models.WorkspaceMember.user_id == user_id,
               models.WorkspaceMember.workspace_id == workspace_id)
    )).scalar_one_or_none()
    if user is None or workspace is None or member is None:
        raise NotAuthorizedError("身份或工作区不可用")
    return AuthContext(user=user, workspace=workspace, role=member.role)


async def issue_api_key(session: AsyncSession, user: models.User,
                        name: str = "mcp") -> tuple[str, models.ApiKey]:
    """Return (plaintext, row); only the hash is persisted."""
    plaintext, key_hash = generate_api_key()
    row = models.ApiKey(user_id=user.id, name=name, key_hash=key_hash,
                        scopes=["mcp"])
    session.add(row)
    await session.flush()
    return plaintext, row


async def auth_from_api_key(session: AsyncSession, api_key: str) -> AuthContext:
    from security.crypto import hash_api_key

    row = (await session.execute(
        select(models.ApiKey).where(models.ApiKey.key_hash == hash_api_key(api_key),
                                    models.ApiKey.revoked.is_(False))
    )).scalar_one_or_none()
    if row is None:
        raise NotAuthorizedError("API Key 无效或已撤销")
    member = (await session.execute(
        select(models.WorkspaceMember)
        .where(models.WorkspaceMember.user_id == row.user_id).limit(1)
    )).scalar_one_or_none()
    if member is None:
        raise NotAuthorizedError("API Key 对应用户不属于任何工作区")
    return await make_auth_context(session, user_id=row.user_id,
                                   workspace_id=member.workspace_id)
