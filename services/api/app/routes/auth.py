"""Auth routes: register/login/me + API keys (local dev auth, ADR-05)."""
from __future__ import annotations

import os
import uuid

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.deps import AuthDep, SessionDep, get_auth, write_audit
from domain import models
from domain.errors import NotAuthorizedError, ValidationFailedError
from security.crypto import generate_api_key, hash_password, sign_token, verify_password

router = APIRouter()


class RegisterRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=8)
    display_name: str = ""
    workspace_name: str = "Default Workspace"


class LoginRequest(BaseModel):
    email: str
    password: str


class TokenResponse(BaseModel):
    access_token: str
    user_id: str
    workspace_id: str
    role: str


def _local_auth_enabled() -> bool:
    return os.environ.get("ALLOW_LOCAL_DEV_AUTH", "true").lower() == "true"


@router.post("/auth/register", response_model=TokenResponse, status_code=201)
async def register(body: RegisterRequest, session: SessionDep):
    if not _local_auth_enabled():
        raise NotAuthorizedError("本地注册已禁用；请配置 OIDC 或使用已有账户")
    existing = (await session.execute(
        select(models.User).where(models.User.email == body.email))).scalar_one_or_none()
    if existing is not None:
        raise ValidationFailedError("该邮箱已注册")
    user = models.User(email=body.email, display_name=body.display_name or body.email,
                       password_hash=hash_password(body.password))
    session.add(user)
    await session.flush()
    workspace = models.Workspace(owner_id=user.id, name=body.workspace_name)
    session.add(workspace)
    await session.flush()
    session.add(models.WorkspaceMember(workspace_id=workspace.id, user_id=user.id,
                                       role="owner"))
    await session.flush()
    from security.crypto import auth_secret

    token = sign_token({"sub": str(user.id)}, auth_secret())
    return TokenResponse(access_token=token, user_id=str(user.id),
                         workspace_id=str(workspace.id), role="owner")


@router.post("/auth/login", response_model=TokenResponse)
async def login(body: LoginRequest, session: SessionDep):
    if not _local_auth_enabled():
        raise NotAuthorizedError("本地登录已禁用")
    user = (await session.execute(
        select(models.User).where(models.User.email == body.email))).scalar_one_or_none()
    if user is None or not verify_password(body.password, user.password_hash):
        raise NotAuthorizedError("邮箱或密码错误")
    stmt = (
        select(models.WorkspaceMember)
        .where(models.WorkspaceMember.user_id == user.id).limit(1)
    )
    member = (await session.execute(stmt)).scalar_one_or_none()
    if member is None:
        raise NotAuthorizedError("用户不属于任何工作区")
    from security.crypto import auth_secret

    token = sign_token({"sub": str(user.id)}, auth_secret())
    return TokenResponse(access_token=token, user_id=str(user.id),
                         workspace_id=str(member.workspace_id), role=member.role)


@router.get("/auth/me")
async def me(auth: AuthDep):
    return {
        "user_id": str(auth.user.id),
        "email": auth.user.email,
        "display_name": auth.user.display_name,
        "workspace_id": str(auth.workspace.id),
        "workspace_name": auth.workspace.name,
        "role": auth.role,
    }


class ApiKeyCreate(BaseModel):
    name: str = "default"
    scopes: list[str] = ["mcp"]


@router.post("/auth/api-keys", status_code=201)
async def create_api_key(body: ApiKeyCreate, auth: AuthDep, session: SessionDep):
    auth.require_write()
    plaintext, key_hash = generate_api_key()
    row = models.ApiKey(user_id=auth.user.id, name=body.name, key_hash=key_hash,
                        scopes=body.scopes)
    session.add(row)
    await session.flush()
    await write_audit(session, auth, "api_key_created", "api_key", str(row.id))
    return {"id": str(row.id), "name": row.name, "api_key": plaintext,
            "note": "仅此一次返回明文；请妥善保存"}


@router.get("/auth/api-keys")
async def list_api_keys(auth: AuthDep, session: SessionDep):
    rows = (await session.execute(
        select(models.ApiKey).where(models.ApiKey.user_id == auth.user.id))).scalars().all()
    return [{"id": str(k.id), "name": k.name, "revoked": k.revoked,
             "created_at": k.created_at.isoformat()} for k in rows]


@router.delete("/auth/api-keys/{key_id}")
async def revoke_api_key(key_id: uuid.UUID, auth: AuthDep, session: SessionDep):
    row = await session.get(models.ApiKey, key_id)
    if row is None or row.user_id != auth.user.id:
        raise NotAuthorizedError("无权撤销该 Key")
    row.revoked = True
    await write_audit(session, auth, "api_key_revoked", "api_key", str(row.id))
    return {"id": str(row.id), "revoked": True}
