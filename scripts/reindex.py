"""Rebuild vector/FTS indexes from PostgreSQL (indexes are derived, §3.3)."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "packages"))


async def main() -> None:
    from domain import models
    from domain.db import get_session_factory
    from retrieval.embeddings import get_embedding_provider
    from retrieval.indexers import get_vector_index
    from sqlalchemy import select

    factory = get_session_factory()
    index = get_vector_index(get_embedding_provider())
    async with factory() as session:
        spans = (await session.execute(
            select(models.DocumentSpan)
            .where(models.DocumentSpan.span_kind != "reference"))).scalars().all()
        count = 0
        for span in spans:
            doc = await session.get(models.Document, span.document_id)
            if doc is None:
                continue
            await index.upsert(session, owner_kind="span", owner_id=span.id,
                               workspace_id=doc.workspace_id, text=span.text[:2000])
            count += 1
        await session.commit()
        print(f"已重建 {count} 条 span 向量索引")
        print("全文索引由数据库触发器维护，无需重建")


if __name__ == "__main__":
    asyncio.run(main())
