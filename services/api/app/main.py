"""FastAPI application factory (spec §13)."""
from __future__ import annotations

import time
from collections import defaultdict, deque

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from domain.db import get_engine
from domain.errors import ResearchOSError
from observability.logging import configure_logging, new_request_id
from workflows.graphs import register_all as register_workflows

_RATE_BUCKETS: dict[str, deque] = defaultdict(deque)


def create_app() -> FastAPI:
    configure_logging()
    register_workflows()
    app = FastAPI(
        title="ResearchOS API",
        version="0.1.0",
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        import os

        request.state.request_id = new_request_id()
        limit = int(os.environ.get("API_RATE_LIMIT_PER_MINUTE", "600"))
        client = request.client.host if request.client else "unknown"
        bucket = _RATE_BUCKETS[client]
        now = time.monotonic()
        while bucket and now - bucket[0] > 60:
            bucket.popleft()
        if len(bucket) >= limit:
            return JSONResponse(status_code=429, content={
                "error": {"code": "RATE_LIMITED", "message": "请求速率超限",
                          "details": {}, "recoverable": True,
                          "suggested_action": "retry_later"},
                "request_id": request.state.request_id,
            })
        bucket.append(now)
        response = await call_next(request)
        response.headers["X-Request-Id"] = request.state.request_id
        return response

    @app.exception_handler(ResearchOSError)
    async def researchos_error_handler(request: Request, exc: ResearchOSError):
        return JSONResponse(
            status_code=exc.http_status,
            content=exc.to_payload(getattr(request.state, "request_id", None)),
        )

    @app.exception_handler(Exception)
    async def unhandled_error_handler(request: Request, exc: Exception):
        return JSONResponse(status_code=500, content={
            "error": {"code": "INTERNAL_ERROR", "message": str(exc)[:300],
                      "details": {}, "recoverable": False,
                      "suggested_action": "check_logs"},
            "request_id": getattr(request.state, "request_id", None),
        })

    from app.routes import (
        approvals,
        auth,
        branches,
        claims,
        contracts,
        documents,
        evidence,
        experiments,
        health,
        jobs,
        projects,
        research,
        settings,
        timeline,
        workflows,
    )

    prefix = "/api/v1"
    app.include_router(auth.router, prefix=prefix, tags=["auth"])
    app.include_router(projects.router, prefix=prefix, tags=["projects"])
    app.include_router(contracts.router, prefix=prefix, tags=["contracts"])
    app.include_router(branches.router, prefix=prefix, tags=["branches"])
    app.include_router(documents.router, prefix=prefix, tags=["documents"])
    app.include_router(evidence.router, prefix=prefix, tags=["evidence"])
    app.include_router(claims.router, prefix=prefix, tags=["claims"])
    app.include_router(research.router, prefix=prefix, tags=["research"])
    app.include_router(workflows.router, prefix=prefix, tags=["workflows"])
    app.include_router(experiments.router, prefix=prefix, tags=["experiments"])
    app.include_router(approvals.router, prefix=prefix, tags=["approvals"])
    app.include_router(jobs.router, prefix=prefix, tags=["jobs"])
    app.include_router(settings.router, prefix=prefix, tags=["settings"])
    app.include_router(timeline.router, prefix=prefix, tags=["timeline"])
    app.include_router(health.router, tags=["health"])

    @app.on_event("startup")
    async def _startup() -> None:
        get_engine()  # warm the pool; migrations run via scripts/migrate.py

    return app


app = create_app()
