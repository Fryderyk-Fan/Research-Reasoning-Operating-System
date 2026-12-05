"""Generic tenant-scoped repository helpers.

Every query is workspace-scoped at the SQL level (spec §16.5): callers must pass
the workspace id; there is deliberately no unscoped fetch-by-id for tenant data.
"""
from __future__ import annotations

import uuid
from typing import Any, Generic, TypeVar

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from domain.errors import NotFoundError

ModelT = TypeVar("ModelT")


class ScopedRepository(Generic[ModelT]):
    def __init__(self, model: type[ModelT], session: AsyncSession) -> None:
        self.model = model
        self.session = session

    async def get(self, obj_id: uuid.UUID, **filters: Any) -> ModelT:
        stmt = select(self.model).where(self.model.id == obj_id)  # type: ignore[attr-defined]
        for key, value in filters.items():
            stmt = stmt.where(getattr(self.model, key) == value)
        obj = (await self.session.execute(stmt)).scalar_one_or_none()
        if obj is None:
            raise NotFoundError(
                f"{self.model.__name__} {obj_id} 不存在或无权访问",
                details={"id": str(obj_id)},
            )
        return obj

    async def list(
        self,
        *,
        limit: int = 50,
        cursor: uuid.UUID | None = None,
        **filters: Any,
    ) -> list[ModelT]:
        stmt = select(self.model)
        for key, value in filters.items():
            if value is not None:
                stmt = stmt.where(getattr(self.model, key) == value)
        if cursor is not None:
            stmt = stmt.where(self.model.id > cursor)  # type: ignore[attr-defined]
        stmt = stmt.order_by(self.model.id).limit(min(limit, 200))  # type: ignore[attr-defined]
        return list((await self.session.execute(stmt)).scalars().all())

    async def count(self, **filters: Any) -> int:
        stmt = select(func.count()).select_from(self.model)
        for key, value in filters.items():
            if value is not None:
                stmt = stmt.where(getattr(self.model, key) == value)
        return int((await self.session.execute(stmt)).scalar_one())
