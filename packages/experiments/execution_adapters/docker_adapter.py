"""Docker execution adapter (spec §10.3, ADR-04).

Real implementation via the docker CLI (no SDK dependency): containers run with
--network none (unless overridden), memory/cpu limits, non-root user, read-only
repo mount with a writable /outputs volume. When the daemon is unreachable the
adapter reports SOURCE_UNAVAILABLE with setup guidance — it never fakes success.
Live integration tests are skipped automatically when no daemon is present.
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
from pathlib import Path

from domain.errors import SourceUnavailableError
from experiments.execution_adapters.base import RunRequest, RunStatus


class DockerAdapter:
    kind = "docker"

    def __init__(self, *, image: str = "python:3.11-slim", docker_bin: str = "docker",
                 network: str = "none", memory: str = "2g", cpus: str = "2.0",
                 state_root: str | Path | None = None) -> None:
        self.image = image
        self.docker_bin = docker_bin
        self.network = network
        self.memory = memory
        self.cpus = cpus
        self.state_root = Path(state_root or os.environ.get("RUN_SANDBOX_ROOT", "./data/runs"))
        self.state_root.mkdir(parents=True, exist_ok=True)

    async def _docker(self, *args: str, timeout: int = 60) -> tuple[int, str, str]:
        if shutil.which(self.docker_bin) is None:
            raise SourceUnavailableError(
                "未找到 docker CLI；安装 Docker 或改用 local 后端",
                suggested_action="install_docker_or_switch_backend",
            )
        proc = await asyncio.create_subprocess_exec(
            self.docker_bin, *args,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.TimeoutError:
            proc.kill()
            raise SourceUnavailableError("docker 命令超时") from None
        return proc.returncode or 0, out.decode(errors="replace"), err.decode(errors="replace")

    async def ping(self) -> bool:
        try:
            code, _, _ = await self._docker("info", "--format", "{{.ServerVersion}}", timeout=15)
            return code == 0
        except SourceUnavailableError:
            return False

    def container_name(self, run_id: str) -> str:
        return f"researchos-run-{run_id}"

    def build_run_argv(self, request: RunRequest, outputs_dir: Path) -> list[str]:
        """Pure function (unit-tested): construct the docker run command."""
        repo = Path(request.working_directory).resolve()
        argv = [
            "run", "-d",
            "--name", self.container_name(request.run_id),
            "--network", self.network,
            "--memory", self.memory,
            "--cpus", self.cpus,
            "--user", "65534:65534",
            "--read-only",
            "--tmpfs", "/tmp:size=512m",
            "-v", f"{repo}:/repo:ro",
            "-v", f"{outputs_dir.resolve()}:/outputs:rw",
            "-w", "/repo",
            "-e", f"RESEARCHOS_RUN_ID={request.run_id}",
        ]
        for key, value in request.env.items():
            if any(b in key.upper() for b in ("KEY", "SECRET", "TOKEN", "PASSWORD")):
                continue  # never forward secrets into containers
            argv += ["-e", f"{key}={value}"]
        argv.append(self.image)
        argv += request.command
        return argv

    async def submit(self, request: RunRequest) -> RunStatus:
        if not await self.ping():
            raise SourceUnavailableError(
                "Docker 守护进程不可达；请启动 Docker 或改用 local 后端",
                suggested_action="start_docker_or_switch_backend",
            )
        outputs_dir = self.state_root / request.run_id / "outputs"
        outputs_dir.mkdir(parents=True, exist_ok=True)
        argv = self.build_run_argv(request, outputs_dir)
        code, out, err = await self._docker(*argv, timeout=120)
        if code != 0:
            return RunStatus(run_id=request.run_id, state="failed",
                             message=f"docker run 失败: {err[:500]}")
        container_id = out.strip()
        (self.state_root / request.run_id / "container_id.txt").write_text(
            container_id, encoding="utf-8")
        return RunStatus(run_id=request.run_id, state="running",
                         external_job_id=container_id,
                         log_uri=f"docker://{container_id}")

    async def get_status(self, run_id: str) -> RunStatus:
        cid_file = self.state_root / run_id / "container_id.txt"
        if not cid_file.exists():
            return RunStatus(run_id=run_id, state="queued", message="尚未提交")
        cid = cid_file.read_text().strip()
        code, out, err = await self._docker(
            "inspect", "--format", "{{json .State}}", cid, timeout=30)
        if code != 0:
            return RunStatus(run_id=run_id, state="failed", external_job_id=cid,
                             message=f"inspect 失败: {err[:300]}")
        state = json.loads(out)
        running = state.get("Running", False)
        exit_code = state.get("ExitCode")
        timed_out = state.get("OOMKilled", False)
        if running:
            mapped = "running"
        elif timed_out:
            mapped = "timed_out"
        elif exit_code == 0:
            mapped = "succeeded"
        else:
            mapped = "failed"
        return RunStatus(run_id=run_id, state=mapped,  # type: ignore[arg-type]
                         exit_code=exit_code, external_job_id=cid,
                         log_uri=f"docker://{cid}")

    async def stream_logs(self, run_id: str):
        cid_file = self.state_root / run_id / "container_id.txt"
        if not cid_file.exists():
            return
        cid = cid_file.read_text().strip()
        proc = await asyncio.create_subprocess_exec(
            self.docker_bin, "logs", "-f", cid,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        )
        assert proc.stdout is not None
        async for line in proc.stdout:
            yield line.decode(errors="replace")
        await proc.wait()

    async def cancel(self, run_id: str) -> RunStatus:
        cid_file = self.state_root / run_id / "container_id.txt"
        if cid_file.exists():
            cid = cid_file.read_text().strip()
            await self._docker("kill", cid, timeout=30)
            await self._docker("rm", "-f", cid, timeout=30)
        return RunStatus(run_id=run_id, state="cancelled")

    async def collect_artifacts(self, run_id: str) -> list[str]:
        outputs = self.state_root / run_id / "outputs"
        if not outputs.exists():
            return []
        return sorted(str(p) for p in outputs.rglob("*") if p.is_file())
