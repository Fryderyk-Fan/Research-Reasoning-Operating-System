"""Test fixtures: real PostgreSQL (researchos_test), service facade, local auth.

Tests run against a real database — no mocked persistence. Each test executes
inside an outer transaction that is rolled back afterwards.
"""
from __future__ import annotations

import os
import sys
import uuid
from pathlib import Path

import pytest
import pytest_asyncio

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "packages"))

TEST_DB_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+asyncpg://researchos@127.0.0.1:54329/researchos_test"
)
os.environ.setdefault("DATABASE_URL", TEST_DB_URL)
os.environ.setdefault("DEFAULT_MODEL_PROVIDER", "local_stub")
os.environ.setdefault("OBJECT_STORE_BACKEND", "filesystem")
os.environ.setdefault("OBJECT_STORE_PATH", str(ROOT / "data" / "test-object-store"))
os.environ.setdefault("RUN_SANDBOX_ROOT", str(ROOT / "data" / "test-runs"))
os.environ.setdefault("AUTH_SECRET", "test-secret-not-for-production")
os.environ.setdefault("PDF_PARSER", "pypdf")

from domain.models import Base  # noqa: E402
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine  # noqa: E402

TRIGGER_SQL = """
CREATE OR REPLACE FUNCTION document_spans_tsv_update() RETURNS trigger AS $$
BEGIN
    NEW.text_tsv := to_tsvector('simple', coalesce(NEW.text, ''));
    RETURN NEW;
END
$$ LANGUAGE plpgsql;
"""
TRIGGER_SQL_DROP = "DROP TRIGGER IF EXISTS document_spans_tsv_trigger ON document_spans;"
TRIGGER_SQL2 = """
CREATE TRIGGER document_spans_tsv_trigger
BEFORE INSERT OR UPDATE OF text ON document_spans
FOR EACH ROW EXECUTE FUNCTION document_spans_tsv_update();
"""


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def db_engine():
    engine = create_async_engine(TEST_DB_URL, pool_size=5)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
        from sqlalchemy import text

        await conn.execute(text(TRIGGER_SQL))
        await conn.execute(text(TRIGGER_SQL_DROP))
        await conn.execute(text(TRIGGER_SQL2))
    yield engine
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


@pytest_asyncio.fixture()
async def db_session(db_engine):
    """Function-scoped session inside an outer transaction (rolled back)."""
    async with db_engine.connect() as conn:
        trans = await conn.begin()
        factory = async_sessionmaker(bind=conn, expire_on_commit=False)
        session = factory()
        nested = await session.begin_nested()

        from sqlalchemy import event

        @event.listens_for(session.sync_session, "after_transaction_end")
        def _restart_savepoint(sess, transaction):
            nonlocal nested
            if transaction.nested and not transaction._parent.nested:
                nested = sess.begin_nested()

        try:
            yield session
        finally:
            await session.close()
            if trans.is_active:
                await trans.rollback()


@pytest_asyncio.fixture()
async def svc(db_session):
    """Service facade bound to a fresh local identity (owner role)."""
    from appsvc import ResearchOS
    from appsvc.auth import AuthContext
    from domain import models

    suffix = uuid.uuid4().hex[:8]
    user = models.User(email=f"u_{suffix}@test.local", display_name="Tester")
    db_session.add(user)
    await db_session.flush()
    workspace = models.Workspace(owner_id=user.id, name=f"ws_{suffix}")
    db_session.add(workspace)
    await db_session.flush()
    db_session.add(models.WorkspaceMember(workspace_id=workspace.id,
                                          user_id=user.id, role="owner"))
    await db_session.flush()
    auth = AuthContext(user=user, workspace=workspace, role="owner")
    return ResearchOS(db_session, auth)


@pytest_asyncio.fixture()
async def project(svc):
    return await svc.create_project("跨尺度生成结构研究", "测试项目",
                                    ["phenomenon_explanation"])


@pytest_asyncio.fixture()
async def viewer_svc(db_session, svc):
    """Second identity in the SAME workspace with viewer role."""
    from appsvc import ResearchOS
    from appsvc.auth import AuthContext
    from domain import models

    viewer = models.User(email=f"v_{uuid.uuid4().hex[:8]}@test.local",
                         display_name="Viewer")
    db_session.add(viewer)
    await db_session.flush()
    db_session.add(models.WorkspaceMember(workspace_id=svc.auth.workspace.id,
                                          user_id=viewer.id, role="viewer"))
    await db_session.flush()
    auth = AuthContext(user=viewer, workspace=svc.auth.workspace, role="viewer")
    return ResearchOS(db_session, auth)


@pytest_asyncio.fixture()
async def outsider_svc(db_session):
    """Identity in a DIFFERENT workspace (tenant isolation tests)."""
    from appsvc import ResearchOS
    from appsvc.auth import AuthContext
    from domain import models

    suffix = uuid.uuid4().hex[:8]
    user = models.User(email=f"o_{suffix}@test.local", display_name="Outsider")
    db_session.add(user)
    await db_session.flush()
    workspace = models.Workspace(owner_id=user.id, name=f"ws_other_{suffix}")
    db_session.add(workspace)
    await db_session.flush()
    db_session.add(models.WorkspaceMember(workspace_id=workspace.id,
                                          user_id=user.id, role="owner"))
    await db_session.flush()
    auth = AuthContext(user=user, workspace=workspace, role="owner")
    return ResearchOS(db_session, auth)


FIXTURE_PDF = ROOT / "evals" / "fixtures" / "attention_is_all_you_need.pdf"


@pytest.fixture()
def sample_pdf_bytes() -> bytes:
    if not FIXTURE_PDF.exists():
        pytest.skip("示例 PDF 未下载（evals/fixtures/attention_is_all_you_need.pdf）")
    return FIXTURE_PDF.read_bytes()
