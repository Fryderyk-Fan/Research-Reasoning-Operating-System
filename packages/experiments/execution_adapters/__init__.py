from experiments.execution_adapters.base import (
    ResearchExecutionAdapter,
    RunRequest,
    RunStatus,
)
from experiments.execution_adapters.docker_adapter import DockerAdapter
from experiments.execution_adapters.local_adapter import LocalSubprocessAdapter
from experiments.execution_adapters.slurm_adapter import SlurmAdapter
from experiments.execution_adapters.ssh_adapter import SshAdapter


def get_adapter(kind: str, *, profile: dict | None = None) -> ResearchExecutionAdapter:
    profile = profile or {}
    if kind == "local":
        return LocalSubprocessAdapter()
    if kind == "docker":
        return DockerAdapter(
            image=profile.get("image", "python:3.11-slim"),
            network=profile.get("network", "none"),
            memory=profile.get("memory", "2g"),
            cpus=profile.get("cpus", "2.0"),
        )
    if kind == "ssh":
        return SshAdapter(
            host=profile.get("host", ""), user=profile.get("user", ""),
            key_path=profile.get("key_path", ""),
            remote_root=profile.get("remote_root", "~/researchos_runs"),
            port=int(profile.get("port", 22)),
        )
    if kind == "slurm":
        return SlurmAdapter(profile=profile)
    raise ValueError(f"未知执行后端: {kind}")


__all__ = [
    "DockerAdapter", "LocalSubprocessAdapter", "ResearchExecutionAdapter",
    "RunRequest", "RunStatus", "SlurmAdapter", "SshAdapter", "get_adapter",
]
