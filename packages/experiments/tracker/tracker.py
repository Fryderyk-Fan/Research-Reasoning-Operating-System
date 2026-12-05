"""Experiment tracking: built-in Postgres tracker + MLflow adapter (§10.5)."""
from __future__ import annotations

import hashlib
import os
import uuid
from pathlib import Path
from typing import Any, Protocol

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from domain import models
from storage.object_store import ObjectStore


class Tracker(Protocol):
    async def log_metric(self, session: AsyncSession, run_id: uuid.UUID, name: str,
                         value: float, *, step: int | None = None, split: str = "other",
                         is_primary: bool = False) -> None: ...

    async def log_artifact(self, session: AsyncSession, run_id: uuid.UUID, path: Path,
                           artifact_type: str = "file") -> models.RunArtifact: ...


class PostgresTracker:
    """System-of-record tracker; artifacts go to the object store."""

    def __init__(self, object_store: ObjectStore) -> None:
        self.object_store = object_store

    async def log_metric(self, session: AsyncSession, run_id: uuid.UUID, name: str,
                         value: float, *, step: int | None = None, split: str = "other",
                         is_primary: bool = False) -> None:
        session.add(models.RunMetric(
            run_id=run_id, metric_name=name, value=float(value),
            step=step, split=split, is_primary=is_primary,
        ))
        await session.flush()

    async def log_artifact(self, session: AsyncSession, run_id: uuid.UUID, path: Path,
                           artifact_type: str = "file") -> models.RunArtifact:
        data = path.read_bytes()
        uri = await self.object_store.put_bytes(data, suffix=path.suffix)
        artifact = models.RunArtifact(
            run_id=run_id, artifact_type=artifact_type, uri=uri,
            content_hash=hashlib.sha256(data).hexdigest(), size_bytes=len(data),
            metadata_={"original_name": path.name},
        )
        session.add(artifact)
        await session.flush()
        return artifact

    async def ingest_metrics_file(self, session: AsyncSession, run_id: uuid.UUID,
                                  metrics_json: dict[str, Any],
                                  primary_ids: set[str] | None = None) -> int:
        """Ingest a metrics.json produced by an experiment script."""
        primary_ids = primary_ids or set()
        count = 0
        for name, payload in metrics_json.items():
            if isinstance(payload, (int, float)):
                await self.log_metric(session, run_id, name, float(payload),
                                      split="test" if name.endswith("_test") else "other",
                                      is_primary=name in primary_ids)
                count += 1
            elif isinstance(payload, dict):
                await self.log_metric(
                    session, run_id, name, float(payload.get("value", 0.0)),
                    step=payload.get("step"), split=payload.get("split", "other"),
                    is_primary=name in primary_ids or bool(payload.get("is_primary")),
                )
                count += 1
            elif isinstance(payload, list):
                for point in payload:
                    if isinstance(point, dict) and "value" in point:
                        await self.log_metric(
                            session, run_id, name, float(point["value"]),
                            step=point.get("step"), split=point.get("split", "other"),
                            is_primary=name in primary_ids,
                        )
                        count += 1
        return count


class MLflowTracker:
    """MLflow REST adapter (optional external tracking, spec §3.1)."""

    def __init__(self, tracking_uri: str | None = None) -> None:
        self.tracking_uri = (tracking_uri or os.environ.get("MLFLOW_TRACKING_URI", "")).rstrip("/")
        if not self.tracking_uri:
            from domain.errors import SourceUnavailableError

            raise SourceUnavailableError(
                "MLflow 未配置（MLFLOW_TRACKING_URI 为空）",
                suggested_action="configure_mlflow_or_use_builtin_tracker",
            )

    async def create_run(self, experiment_name: str, tags: dict[str, str]) -> str:
        async with httpx.AsyncClient(timeout=30) as client:
            exp = await client.post(f"{self.tracking_uri}/api/2.0/mlflow/experiments/get-by-name",
                                    params={"experiment_name": experiment_name})
            if exp.status_code == 200:
                experiment_id = exp.json()["experiment"]["experiment_id"]
            else:
                created = await client.post(
                    f"{self.tracking_uri}/api/2.0/mlflow/experiments/create",
                    json={"name": experiment_name})
                created.raise_for_status()
                experiment_id = created.json()["experiment_id"]
            run = await client.post(
                f"{self.tracking_uri}/api/2.0/mlflow/runs/create",
                json={"experiment_id": experiment_id,
                      "tags": [{"key": k, "value": v} for k, v in tags.items()]})
            run.raise_for_status()
            return run.json()["run"]["info"]["run_id"]

    async def log_metric(self, mlflow_run_id: str, name: str, value: float,
                         step: int = 0) -> None:
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(
                f"{self.tracking_uri}/api/2.0/mlflow/runs/log-metric",
                json={"run_id": mlflow_run_id, "key": name, "value": value, "step": step})
            resp.raise_for_status()
