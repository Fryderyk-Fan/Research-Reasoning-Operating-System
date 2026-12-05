"""Slurm execution adapter (spec §16.4).

Generates sbatch scripts, submits via sbatch, parses squeue/sacct output.
Script generation and status parsing are pure functions (unit-tested with
recorded scheduler outputs); live verification requires a Slurm cluster and is
explicitly marked as pending external integration (docs/deployment.md).
"""
from __future__ import annotations

import asyncio
import re
import shlex
from typing import Any

from domain.errors import SourceUnavailableError
from experiments.execution_adapters.base import RunRequest, RunStatus


def render_sbatch_script(
    request: RunRequest,
    *,
    partition: str = "gpu",
    account: str = "",
    gpus: int = 1,
    cpus: int = 8,
    mem: str = "32G",
    walltime: str = "04:00:00",
    workdir: str = ".",
) -> str:
    """Pure: render the sbatch submission script."""
    lines = [
        "#!/bin/bash",
        f"#SBATCH --job-name=researchos-{request.run_id}",
        f"#SBATCH --partition={partition}",
        f"#SBATCH --gres=gpu:{gpus}",
        f"#SBATCH --cpus-per-task={cpus}",
        f"#SBATCH --mem={mem}",
        f"#SBATCH --time={walltime}",
        f"#SBATCH --output=slurm-%j.out",
        f"#SBATCH --error=slurm-%j.err",
    ]
    if account:
        lines.insert(2, f"#SBATCH --account={account}")
    lines += [
        "set -euo pipefail",
        f"cd {shlex.quote(workdir)}",
        "echo $SLURM_JOB_ID > slurm_job_id.txt",
        " ".join(shlex.quote(c) for c in request.command),
        "echo $? > exit_code.txt",
    ]
    return "\n".join(lines) + "\n"


def parse_squeue_state(output: str) -> str | None:
    """Map squeue %T states to our run states."""
    state = output.strip().upper()
    mapping = {
        "PENDING": "queued", "CONFIGURING": "queued", "RUNNING": "running",
        "COMPLETING": "running", "COMPLETED": "succeeded", "FAILED": "failed",
        "CANCELLED": "cancelled", "TIMEOUT": "timed_out", "NODE_FAIL": "failed",
        "PREEMPTED": "cancelled",
    }
    return mapping.get(state)


def parse_sacct_exit(output: str) -> tuple[str | None, int | None]:
    """Parse `sacct -n -X -o State,ExitCode` output like 'COMPLETED|0:0'."""
    for line in output.strip().splitlines():
        parts = re.split(r"[|\s]+", line.strip())
        if len(parts) >= 2:
            state = parse_squeue_state(parts[0])
            exit_code = None
            m = re.match(r"(\d+):", parts[1])
            if m:
                exit_code = int(m.group(1))
            return state, exit_code
    return None, None


class SlurmAdapter:
    kind = "slurm"

    def __init__(self, *, profile: dict[str, Any] | None = None, via_ssh=None) -> None:
        self.profile = profile or {}
        self.via_ssh = via_ssh  # optional SshAdapter for remote submission

    async def _run(self, argv: list[str], timeout: int = 60) -> tuple[int, str, str]:
        if self.via_ssh is not None:
            client = await self.via_ssh._connect()
            try:
                return await self.via_ssh._exec(client, " ".join(shlex.quote(a) for a in argv),
                                                timeout=timeout)
            finally:
                await asyncio.to_thread(client.close)
        proc = await asyncio.create_subprocess_exec(
            *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.TimeoutError:
            proc.kill()
            raise SourceUnavailableError("Slurm 命令超时") from None
        return proc.returncode or 0, out.decode(errors="replace"), err.decode(errors="replace")

    async def submit(self, request: RunRequest) -> RunStatus:
        script = render_sbatch_script(
            request,
            partition=self.profile.get("partition", "gpu"),
            account=self.profile.get("account", ""),
            gpus=int(self.profile.get("gpus", 1)),
            cpus=int(self.profile.get("cpus", 8)),
            mem=self.profile.get("mem", "32G"),
            walltime=self.profile.get("walltime", "04:00:00"),
            workdir=request.working_directory,
        )
        code, out, err = await self._run(["sbatch", "--wrap", script])
        if code != 0:
            if "sbatch" in err and ("not found" in err or "No such" in err):
                raise SourceUnavailableError(
                    "未找到 sbatch；Slurm 后端需要集群或 SSH 跳板配置",
                    suggested_action="configure_slurm_profile",
                )
            return RunStatus(run_id=request.run_id, state="failed",
                             message=f"sbatch 失败: {err[:300]}")
        m = re.search(r"(\d+)", out)
        job_id = m.group(1) if m else ""
        return RunStatus(run_id=run_id_from(request), state="queued",
                         external_job_id=job_id)

    async def get_status(self, run_id: str) -> RunStatus:
        job_id = self._job_id(run_id)
        if not job_id:
            return RunStatus(run_id=run_id, state="queued")
        code, out, _ = await self._run(["squeue", "-j", job_id, "-h", "-o", "%T"])
        if code == 0 and out.strip():
            return RunStatus(run_id=run_id,
                             state=parse_squeue_state(out) or "running",  # type: ignore[arg-type]
                             external_job_id=job_id)
        code, out, _ = await self._run(["sacct", "-j", job_id, "-n", "-X",
                                        "-o", "State,ExitCode"])
        state, exit_code = parse_sacct_exit(out)
        return RunStatus(run_id=run_id,
                         state=state or "failed",  # type: ignore[arg-type]
                         exit_code=exit_code, external_job_id=job_id)

    def _job_id(self, run_id: str) -> str:
        return self.profile.get("job_map", {}).get(run_id, "")

    async def stream_logs(self, run_id: str):
        job_id = self._job_id(run_id)
        code, out, _ = await self._run(["cat", f"slurm-{job_id}.out"])
        for line in out.splitlines():
            yield line

    async def cancel(self, run_id: str) -> RunStatus:
        job_id = self._job_id(run_id)
        if job_id:
            await self._run(["scancel", job_id])
        return RunStatus(run_id=run_id, state="cancelled", external_job_id=job_id)

    async def collect_artifacts(self, run_id: str) -> list[str]:
        return []


def run_id_from(request: RunRequest) -> str:
    return request.run_id
