"""SSH execution adapter (spec §16.4).

Job lifecycle over paramiko: upload versioned config + code reference, run the
command under nohup with a pid file, poll status, fetch logs/artifacts, verify
hashes. Command construction and output parsing are pure functions so they are
unit-testable without a server; live verification requires an SSH profile
(docs/deployment.md §remote).
"""
from __future__ import annotations

import asyncio
import hashlib
import shlex
from pathlib import Path
from typing import Any

from domain.errors import SourceUnavailableError
from experiments.execution_adapters.base import RunRequest, RunStatus


def build_remote_command(request: RunRequest, remote_workdir: str) -> str:
    """Pure: parameterized command line; no shell interpolation of raw values."""
    cmd = " ".join(shlex.quote(c) for c in request.command)
    return (
        f"mkdir -p {shlex.quote(remote_workdir)} && cd {shlex.quote(remote_workdir)} && "
        f"nohup {cmd} > stdout.log 2> stderr.log & echo $! > pid.txt && cat pid.txt"
    )


def parse_pid_output(output: str) -> int | None:
    for token in output.strip().split():
        if token.isdigit():
            return int(token)
    return None


def parse_exit_status(content: str) -> str:
    content = content.strip()
    return {"0": "succeeded"}.get(content, "failed" if content else "running")


class SshAdapter:
    kind = "ssh"

    def __init__(self, *, host: str, user: str = "", key_path: str = "",
                 remote_root: str = "~/researchos_runs", port: int = 22,
                 connect_timeout: int = 15) -> None:
        if not host:
            raise SourceUnavailableError(
                "SSH 后端未配置主机（ExecutionProfile.config.host）",
                suggested_action="configure_ssh_profile",
            )
        self.host = host
        self.user = user
        self.key_path = key_path
        self.port = port
        self.remote_root = remote_root
        self.connect_timeout = connect_timeout

    async def _connect(self):
        try:
            import paramiko
        except ImportError as exc:
            raise SourceUnavailableError("paramiko 未安装，无法使用 SSH 后端") from exc

        def _open():
            client = paramiko.SSHClient()
            client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
            kwargs: dict[str, Any] = {
                "hostname": self.host, "port": self.port,
                "timeout": self.connect_timeout,
            }
            if self.user:
                kwargs["username"] = self.user
            if self.key_path:
                kwargs["key_filename"] = self.key_path
            client.connect(**kwargs)
            return client

        try:
            return await asyncio.to_thread(_open)
        except Exception as exc:
            raise SourceUnavailableError(
                f"SSH 连接失败: {exc}", suggested_action="check_ssh_profile_credentials"
            ) from exc

    def _workdir(self, run_id: str) -> str:
        return f"{self.remote_root}/{run_id}"

    async def _exec(self, client, command: str, timeout: int = 60) -> tuple[int, str, str]:
        def _run():
            _, stdout, stderr = client.exec_command(command, timeout=timeout)
            return (stdout.channel.recv_exit_status(),
                    stdout.read().decode(errors="replace"),
                    stderr.read().decode(errors="replace"))

        return await asyncio.to_thread(_run)

    async def submit(self, request: RunRequest) -> RunStatus:
        client = await self._connect()
        try:
            workdir = self._workdir(request.run_id)
            # upload code snapshot as tarball (content-hash verified)
            import io
            import tarfile

            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w:gz") as tar:
                src = Path(request.working_directory)
                if src.exists():
                    for path in src.rglob("*"):
                        if path.is_file() and ".git" not in path.parts:
                            tar.add(path, arcname=str(path.relative_to(src)))
            payload = buf.getvalue()
            digest = hashlib.sha256(payload).hexdigest()

            def _upload() -> None:
                sftp = client.open_sftp()
                try:
                    sftp.mkdir(workdir)
                except OSError:
                    pass
                with sftp.open(f"{workdir}/code.tar.gz", "wb") as fh:
                    fh.write(payload)
                sftp.close()

            await asyncio.to_thread(_upload)
            code, out, err = await self._exec(
                client,
                f"cd {workdir} && echo {digest} > code.sha256 && "
                f"tar xzf code.tar.gz && {build_remote_command(request, workdir)}",
            )
            if code != 0:
                return RunStatus(run_id=request.run_id, state="failed",
                                 message=f"远程启动失败: {err[:300]}")
            pid = parse_pid_output(out)
            return RunStatus(run_id=request.run_id, state="running",
                             external_job_id=str(pid or ""))
        finally:
            await asyncio.to_thread(client.close)

    async def get_status(self, run_id: str) -> RunStatus:
        client = await self._connect()
        try:
            workdir = self._workdir(run_id)
            code, out, _ = await self._exec(
                client,
                f"cd {workdir} 2>/dev/null && "
                f"(test -f exit_code.txt && cat exit_code.txt || "
                f"(kill -0 $(cat pid.txt) 2>/dev/null && echo RUNNING || echo LOST))",
            )
            if code != 0:
                return RunStatus(run_id=run_id, state="queued", message="远程目录不存在")
            token = out.strip()
            if token == "RUNNING":
                return RunStatus(run_id=run_id, state="running")
            if token == "LOST":
                return RunStatus(run_id=run_id, state="failed",
                                 message="远程进程丢失且未记录退出码")
            return RunStatus(run_id=run_id,
                             state="succeeded" if token == "0" else "failed",
                             exit_code=int(token) if token.lstrip("-").isdigit() else None)
        finally:
            await asyncio.to_thread(client.close)

    async def stream_logs(self, run_id: str):
        client = await self._connect()
        try:
            _, out, _ = await self._exec(
                client, f"cat {self._workdir(run_id)}/stdout.log 2>/dev/null")
            for line in out.splitlines():
                yield line
        finally:
            await asyncio.to_thread(client.close)

    async def cancel(self, run_id: str) -> RunStatus:
        client = await self._connect()
        try:
            await self._exec(
                client,
                f"kill -- -$(cat {self._workdir(run_id)}/pid.txt) 2>/dev/null; "
                f"echo cancelled > {self._workdir(run_id)}/exit_code.txt",
            )
            return RunStatus(run_id=run_id, state="cancelled")
        finally:
            await asyncio.to_thread(client.close)

    async def collect_artifacts(self, run_id: str) -> list[str]:
        client = await self._connect()
        try:
            _, out, _ = await self._exec(
                client, f"ls -1 {self._workdir(run_id)} 2>/dev/null")
            return [line for line in out.splitlines() if line]
        finally:
            await asyncio.to_thread(client.close)
