"""Execution backend interface (spec §10.3)."""
from __future__ import annotations

from typing import Literal, Protocol

from pydantic import BaseModel


class RunRequest(BaseModel):
    run_id: str
    protocol_id: str
    protocol_version: int
    repository_id: str
    commit_sha: str
    command: list[str]
    working_directory: str
    environment_profile_id: str = ""
    budget_id: str = ""
    idempotency_key: str
    timeout_seconds: int = 3600
    env: dict[str, str] = {}
    gpu_required: bool = False


class RunStatus(BaseModel):
    run_id: str
    state: Literal["queued", "running", "succeeded", "failed", "cancelled", "timed_out"]
    log_uri: str | None = None
    external_job_id: str | None = None
    exit_code: int | None = None
    message: str = ""


class ResearchExecutionAdapter(Protocol):
    kind: str

    async def submit(self, request: RunRequest) -> RunStatus: ...
    async def get_status(self, run_id: str) -> RunStatus: ...
    async def stream_logs(self, run_id: str): ...
    async def cancel(self, run_id: str) -> RunStatus: ...
    async def collect_artifacts(self, run_id: str) -> list[str]: ...


def sanitize_env(base: dict[str, str] | None = None) -> dict[str, str]:
    """Environment scrubbing: never leak secrets into run sandboxes (§10.2).

    - base=None: start from os.environ and keep only an allowlist.
    - explicit base: treat entries as deliberate additions; drop only
      secret-pattern keys (KEY/SECRET/TOKEN/PASSWORD/CREDENTIAL).
    """
    import os

    if base is not None:
        out = dict(base)
        for banned in ("KEY", "SECRET", "TOKEN", "PASSWORD", "CREDENTIAL"):
            for key in list(out):
                if banned in key.upper() and not key.upper().startswith("RESEARCHOS_RUN_"):
                    out.pop(key, None)
        return out
    allow = {"PATH", "SYSTEMROOT", "SYSTEMDRIVE", "COMSPEC", "PATHEXT", "TEMP", "TMP",
             "HOME", "USERPROFILE", "LANG", "LC_ALL", "PYTHONPATH", "PYTHONIOENCODING",
             "NUMBER_OF_PROCESSORS", "OS", "WINDIR", "PROGRAMDATA", "APPDATA",
             "LOCALAPPDATA", "HOMEDRIVE", "HOMEPATH", "PUBLIC", "COMMONPROGRAMFILES"}
    out = {}
    for key, value in os.environ.items():
        if key.upper() in allow or key.upper().startswith(("RESEARCHOS_RUN_", "CUDA_")):
            out[key] = value
    for banned in ("KEY", "SECRET", "TOKEN", "PASSWORD", "CREDENTIAL"):
        for key in list(out):
            if banned in key.upper() and not key.upper().startswith("RESEARCHOS_RUN_"):
                out.pop(key, None)
    return out
