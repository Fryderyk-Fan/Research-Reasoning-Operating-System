"""Local sandbox execution adapter (real subprocess isolation, spec §10.3/§16.5).

Isolation properties (honest scope — see docs/research-policy.md):
- each run gets a fresh sandbox dir under RUN_SANDBOX_ROOT/<run_id>;
- repository code is copied in (no writes back to the user's checkout);
- environment is scrubbed of secrets; network is NOT blocked at OS level on the
  local backend — use the Docker backend (--network none) when network isolation
  is required; this limitation is surfaced in the adapter descriptor.
- hard timeout with process-tree kill; stdout/stderr streamed to log files.
"""
from __future__ import annotations

import asyncio
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

from experiments.execution_adapters.base import RunRequest, RunStatus, sanitize_env


class LocalSubprocessAdapter:
    kind = "local"

    def __init__(self, sandbox_root: str | Path | None = None) -> None:
        self.root = Path(sandbox_root or os.environ.get("RUN_SANDBOX_ROOT", "./data/runs"))
        self.root.mkdir(parents=True, exist_ok=True)
        self._processes: dict[str, subprocess.Popen] = {}

    def _run_dir(self, run_id: str) -> Path:
        return self.root / run_id

    def describe_isolation(self) -> dict[str, str]:
        return {
            "filesystem": "sandbox_copy",
            "env": "scrubbed",
            "network": "not_isolated_use_docker_for_network_isolation",
            "timeout": "process_tree_kill",
        }

    async def submit(self, request: RunRequest) -> RunStatus:
        run_dir = self._run_dir(request.run_id)
        if run_dir.exists():
            # idempotent resubmission of the same run_id
            status_file = run_dir / "status.txt"
            if status_file.exists():
                return await self.get_status(request.run_id)
        workdir = run_dir / "work"
        workdir.mkdir(parents=True, exist_ok=True)
        repo_src = Path(request.working_directory)
        if repo_src.exists():
            await asyncio.to_thread(
                shutil.copytree, repo_src, workdir, dirs_exist_ok=True,
                ignore=shutil.ignore_patterns(".git", "__pycache__", "node_modules", ".venv"),
            )
        log_path = run_dir / "stdout.log"
        err_path = run_dir / "stderr.log"
        (run_dir / "command.txt").write_text(
            " ".join(request.command), encoding="utf-8")
        env = sanitize_env()
        env.update({k: v for k, v in request.env.items()})
        env["RESEARCHOS_RUN_ID"] = request.run_id

        def _spawn() -> subprocess.Popen:
            creationflags = 0
            if sys.platform == "win32":
                creationflags = subprocess.CREATE_NEW_PROCESS_GROUP  # type: ignore[attr-defined]
            return subprocess.Popen(
                request.command,
                cwd=workdir,
                stdout=open(log_path, "wb"),
                stderr=open(err_path, "wb"),
                env=env,
                creationflags=creationflags,
                start_new_session=(sys.platform != "win32"),
            )

        try:
            proc = await asyncio.to_thread(_spawn)
        except FileNotFoundError as exc:
            (run_dir / "status.txt").write_text("failed", encoding="utf-8")
            (run_dir / "exit_code.txt").write_text("127", encoding="utf-8")
            return RunStatus(run_id=request.run_id, state="failed", exit_code=127,
                             message=f"命令不存在: {exc}")
        self._processes[request.run_id] = proc
        (run_dir / "status.txt").write_text("running", encoding="utf-8")
        (run_dir / "pid.txt").write_text(str(proc.pid), encoding="utf-8")
        asyncio.create_task(self._watch(request.run_id, proc, request.timeout_seconds))
        return RunStatus(run_id=request.run_id, state="running",
                         log_uri=str(log_path))

    async def _watch(self, run_id: str, proc: subprocess.Popen, timeout: int) -> None:
        run_dir = self._run_dir(run_id)
        try:
            exit_code = await asyncio.wait_for(asyncio.to_thread(proc.wait), timeout=timeout)
            state = "succeeded" if exit_code == 0 else "failed"
        except asyncio.TimeoutError:
            await self._kill_tree(proc)
            exit_code = -9
            state = "timed_out"
        (run_dir / "exit_code.txt").write_text(str(exit_code), encoding="utf-8")
        (run_dir / "status.txt").write_text(state, encoding="utf-8")
        self._processes.pop(run_id, None)

    async def _kill_tree(self, proc: subprocess.Popen) -> None:
        def _kill() -> None:
            try:
                if sys.platform == "win32":
                    subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                                   capture_output=True, timeout=15)
                else:
                    os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except (ProcessLookupError, PermissionError, subprocess.SubprocessError):
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass

        await asyncio.to_thread(_kill)

    async def get_status(self, run_id: str) -> RunStatus:
        run_dir = self._run_dir(run_id)
        if not run_dir.exists():
            return RunStatus(run_id=run_id, state="queued", message="尚未提交")
        state = (run_dir / "status.txt").read_text(encoding="utf-8").strip() \
            if (run_dir / "status.txt").exists() else "queued"
        exit_code = None
        if (run_dir / "exit_code.txt").exists():
            try:
                exit_code = int((run_dir / "exit_code.txt").read_text().strip())
            except ValueError:
                exit_code = None
        state_map = {"running": "running", "succeeded": "succeeded", "failed": "failed",
                     "timed_out": "timed_out", "cancelled": "cancelled"}
        return RunStatus(
            run_id=run_id,
            state=state_map.get(state, "running"),  # type: ignore[arg-type]
            exit_code=exit_code,
            log_uri=str(run_dir / "stdout.log"),
            external_job_id=(run_dir / "pid.txt").read_text().strip()
            if (run_dir / "pid.txt").exists() else None,
        )

    async def stream_logs(self, run_id: str):
        log_path = self._run_dir(run_id) / "stdout.log"
        if not log_path.exists():
            return
        with open(log_path, "rb") as fh:
            while True:
                line = await asyncio.to_thread(fh.readline)
                if not line:
                    status = await self.get_status(run_id)
                    if status.state in ("succeeded", "failed", "cancelled", "timed_out"):
                        return
                    await asyncio.sleep(0.5)
                    continue
                yield line.decode(errors="replace")

    async def cancel(self, run_id: str) -> RunStatus:
        proc = self._processes.get(run_id)
        if proc is not None and proc.poll() is None:
            await self._kill_tree(proc)
        run_dir = self._run_dir(run_id)
        if run_dir.exists():
            (run_dir / "status.txt").write_text("cancelled", encoding="utf-8")
        self._processes.pop(run_id, None)
        return await self.get_status(run_id)

    async def collect_artifacts(self, run_id: str) -> list[str]:
        run_dir = self._run_dir(run_id)
        if not run_dir.exists():
            return []
        out: list[str] = []
        for pattern in ("*.json", "*.csv", "*.png", "*.pt", "*.ckpt", "*.log", "*.txt"):
            for path in (run_dir / "work").rglob(pattern):
                if path.name in ("command.txt", "status.txt", "exit_code.txt", "pid.txt"):
                    continue
                out.append(str(path))
        for extra in ("stdout.log", "stderr.log"):
            p = run_dir / extra
            if p.exists():
                out.append(str(p))
        return sorted(set(out))
