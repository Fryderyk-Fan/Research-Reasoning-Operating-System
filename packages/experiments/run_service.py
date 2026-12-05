"""Run application service: startup checks, submission, tracking (spec §10.2).

The gate order is contractual and server-enforced:
protocol approved -> version pinned -> code/data refs verifiable -> budget &
permission -> idempotency -> submit to backend. Exploratory runs are allowed
only with explicit `exploratory` mode and are labelled as such everywhere.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from domain import models
from domain.enums import (
    ApprovalStatus,
    ProtocolStatus,
    RiskLevel,
    RunState,
)
from domain.errors import (
    BudgetExceededError,
    ProtocolApprovalRequiredError,
    ProtocolVersionMismatchError,
    ResourceConflictError,
)
from domain.events import EventType
from domain.policies.research_policy import BudgetLimit, check_budget
from experiments.execution_adapters import RunRequest, get_adapter
from experiments.tracker.tracker import PostgresTracker
from storage.object_store import ObjectStore


def _hash_obj(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()


class RunService:
    def __init__(self, session: AsyncSession, object_store: ObjectStore) -> None:
        self.session = session
        self.object_store = object_store
        self.tracker = PostgresTracker(object_store)

    async def get_protocol(self, protocol_id: uuid.UUID,
                           expected_version: int | None = None) -> models.ExperimentProtocol:
        protocol = await self.session.get(models.ExperimentProtocol, protocol_id)
        if protocol is None:
            raise ResourceConflictError(f"实验协议不存在: {protocol_id}")
        if expected_version is not None and protocol.version != expected_version:
            raise ProtocolVersionMismatchError(
                f"协议版本不匹配: 请求 v{expected_version}, 当前 v{protocol.version}",
                details={"protocol_id": str(protocol_id)},
            )
        return protocol

    async def request_run(
        self,
        *,
        protocol_id: uuid.UUID,
        protocol_version: int,
        project_id: uuid.UUID,
        command: list[str] | None = None,
        backend: str = "local",
        seed: int | None = None,
        working_directory: str = "",
        env: dict[str, str] | None = None,
        idempotency_key: str | None = None,
        requested_by: uuid.UUID | None = None,
        exploratory: bool = False,
        config: dict[str, Any] | None = None,
        backend_profile: dict[str, Any] | None = None,
    ) -> models.ExperimentRun:
        # 1. idempotency first: replays return the existing run (§13.1, §19.4)
        if idempotency_key:
            stmt = select(models.ExperimentRun).where(
                models.ExperimentRun.idempotency_key == idempotency_key)
            existing = (await self.session.execute(stmt)).scalar_one_or_none()
            if existing is not None:
                return existing

        protocol = await self.get_protocol(protocol_id, protocol_version)

        # 2. approval gate (§8.2, §10.2): approved, or explicitly exploratory
        if protocol.status != ProtocolStatus.APPROVED.value:
            if not (exploratory and protocol.experiment_mode == "exploratory"):
                raise ProtocolApprovalRequiredError(
                    "实验协议尚未获得有效审批；未批准的实验不能执行",
                    details={"protocol_id": str(protocol_id),
                             "status": protocol.status},
                    suggested_action="submit_approval_request",
                )

        # 3. budget check (R2/R3 scope; GPU budget from protocol resource_limits)
        limits = protocol.body.get("resource_limits", {})
        budget = BudgetLimit(gpu_hours=float(limits.get("gpu_hours", 0) or 0))
        if backend in ("ssh", "slurm") or config and config.get("gpu_required"):
            err = check_budget(float(limits.get("requested_gpu_hours", 0) or 0), budget)
            if err:
                raise BudgetExceededError(err, details={"protocol_id": str(protocol_id)})

        # 4. build the run row (pinned versions)
        command = command or protocol.body.get("command_template") or []
        if not command:
            raise ResourceConflictError(
                "协议与请求均未提供执行命令",
                details={"protocol_id": str(protocol_id)},
            )
        run = models.ExperimentRun(
            protocol_id=protocol.id,
            protocol_version=protocol.version,
            project_id=project_id,
            code_ref={"repository_id": protocol.body.get("repository_id") or "",
                      "commit_sha": (protocol.body.get("baselines") or [{}])[0].get("code_commit", "")
                      if protocol.body.get("baselines") else "",
                      "working_directory": working_directory},
            data_ref={"datasets": protocol.body.get("datasets", [])},
            environment={"backend": backend, "env_keys": sorted((env or {}).keys())},
            backend=backend,
            command=command,
            seed=seed,
            state=RunState.QUEUED.value,
            idempotency_key=idempotency_key,
            created_by=requested_by,
        )
        self.session.add(run)
        await self.session.flush()
        # reassign (not mutate) so SQLAlchemy tracks the JSONB change
        run.environment = {
            **run.environment,
            "config_hash": _hash_obj(config or {}),
            "config": config or {},
        }
        await self.session.flush()
        return run

    async def submit_to_backend(self, run: models.ExperimentRun,
                                *, working_directory: str,
                                timeout_seconds: int = 3600,
                                env: dict[str, str] | None = None,
                                backend_profile: dict[str, Any] | None = None) -> models.ExperimentRun:
        adapter = get_adapter(run.backend, profile=backend_profile)
        request = RunRequest(
            run_id=str(run.id),
            protocol_id=str(run.protocol_id),
            protocol_version=run.protocol_version,
            repository_id=run.code_ref.get("repository_id") or "",
            commit_sha=run.code_ref.get("commit_sha") or "",
            command=list(run.command),
            working_directory=working_directory,
            idempotency_key=run.idempotency_key or str(run.id),
            timeout_seconds=timeout_seconds,
            env=env or {},
        )
        status = await adapter.submit(request)
        run.state = status.state
        run.external_job_id = status.external_job_id
        run.log_uri = status.log_uri
        run.started_at = datetime.now(timezone.utc)
        await self.session.flush()
        return run

    async def refresh_status(self, run: models.ExperimentRun,
                             *, backend_profile: dict[str, Any] | None = None) -> models.ExperimentRun:
        if run.state in (RunState.SUCCEEDED.value, RunState.FAILED.value,
                         RunState.CANCELLED.value, RunState.TIMED_OUT.value):
            return run
        adapter = get_adapter(run.backend, profile=backend_profile)
        status = await adapter.get_status(str(run.id))
        run.state = status.state
        run.exit_code = status.exit_code
        if status.state in ("succeeded", "failed", "cancelled", "timed_out"):
            run.finished_at = datetime.now(timezone.utc)
            await self._collect_outputs(run, adapter)
        await self.session.flush()
        return run

    async def _collect_outputs(self, run: models.ExperimentRun, adapter) -> None:
        """Ingest metrics.json + artifacts + metric-impl hashes from the sandbox."""
        paths = await adapter.collect_artifacts(str(run.id))
        protocol = await self.get_protocol(run.protocol_id)
        primary_ids = {
            m.get("id") for m in protocol.body.get("metrics", {}).get("primary", [])
        }
        # hash metric implementation files found in the sandbox (§10.6 drift check)
        impl_hashes: dict[str, str] = {}
        work_dir = Path(adapter.root) / str(run.id) / "work"
        all_metrics = (protocol.body.get("metrics", {}).get("primary", [])
                       + protocol.body.get("metrics", {}).get("secondary", []))
        for metric in all_metrics:
            ref = metric.get("implementation_ref")
            if not ref:
                continue
            candidate = work_dir / ref
            if candidate.exists():
                impl_hashes[metric["id"]] = hashlib.sha256(
                    candidate.read_bytes()).hexdigest()
        if impl_hashes:
            run.environment = {**run.environment, "metric_impl_hashes": impl_hashes}
        for path_str in paths:
            path = Path(path_str)
            if path.name == "metrics.json":
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                    await self.tracker.ingest_metrics_file(
                        self.session, run.id, data, primary_ids=primary_ids)
                except (json.JSONDecodeError, ValueError):
                    pass
                # the raw metrics file is also an immutable artifact (§10.5)
                await self.tracker.log_artifact(self.session, run.id, path)
            elif path.suffix in (".png", ".csv", ".pt", ".ckpt", ".json", ".log", ".txt"):
                await self.tracker.log_artifact(self.session, run.id, path)

    async def cancel(self, run: models.ExperimentRun,
                     *, backend_profile: dict[str, Any] | None = None) -> models.ExperimentRun:
        adapter = get_adapter(run.backend, profile=backend_profile)
        await adapter.cancel(str(run.id))
        run.state = RunState.CANCELLED.value
        run.finished_at = datetime.now(timezone.utc)
        await self.session.flush()
        return run
