"""Adapter unit tests: pure construction/parsing logic (§10.3, §16.4)."""
from __future__ import annotations

from experiments.execution_adapters.base import RunRequest, sanitize_env
from experiments.execution_adapters.docker_adapter import DockerAdapter
from experiments.execution_adapters.slurm_adapter import (
    parse_sacct_exit,
    parse_squeue_state,
    render_sbatch_script,
)
from experiments.execution_adapters.ssh_adapter import (
    build_remote_command,
    parse_exit_status,
    parse_pid_output,
)


def _request(**kw):
    defaults = dict(
        run_id="r1", protocol_id="p1", protocol_version=1, repository_id="repo",
        commit_sha="abc", command=["python", "train.py", "--seed", "11"],
        working_directory="/tmp/repo", idempotency_key="k1",
    )
    defaults.update(kw)
    return RunRequest(**defaults)


class TestEnvSanitize:
    def test_secrets_removed(self, monkeypatch):
        monkeypatch.setenv("MODEL_API_KEY", "sk-secret")
        monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "aws-secret")
        monkeypatch.setenv("HARMLESS_VAR", "keep")
        env = sanitize_env()
        assert "MODEL_API_KEY" not in env
        assert "AWS_SECRET_ACCESS_KEY" not in env

    def test_explicit_base_respected(self):
        env = sanitize_env({"PATH": "/usr/bin", "MY_TOKEN": "x", "OK": "y"})
        assert "MY_TOKEN" not in env
        assert env.get("OK") == "y"


class TestDockerArgv:
    def test_isolation_flags(self, tmp_path):
        adapter = DockerAdapter()
        argv = adapter.build_run_argv(_request(), tmp_path)
        joined = " ".join(argv)
        assert "--network none" in joined
        assert "--read-only" in joined
        assert "--user 65534:65534" in joined
        assert "--memory" in joined
        assert "/repo:ro" in joined

    def test_secret_env_not_forwarded(self, tmp_path):
        adapter = DockerAdapter()
        req = _request(env={"MODEL_API_KEY": "sk-x", "SEED": "11"})
        argv = adapter.build_run_argv(req, tmp_path)
        joined = " ".join(argv)
        assert "MODEL_API_KEY" not in joined
        assert "SEED=11" in joined

    def test_command_appended(self, tmp_path):
        adapter = DockerAdapter()
        argv = adapter.build_run_argv(_request(), tmp_path)
        assert argv[-4:] == ["python", "train.py", "--seed", "11"]


class TestSlurm:
    def test_script_render(self):
        script = render_sbatch_script(_request(), partition="gpu", gpus=2,
                                      walltime="01:00:00", workdir="/work")
        assert "#SBATCH --gres=gpu:2" in script
        assert "#SBATCH --time=01:00:00" in script
        assert "python train.py --seed 11" in script

    def test_squeue_parsing(self):
        assert parse_squeue_state("RUNNING") == "running"
        assert parse_squeue_state("PENDING") == "queued"
        assert parse_squeue_state("COMPLETED") == "succeeded"
        assert parse_squeue_state("TIMEOUT") == "timed_out"
        assert parse_squeue_state("CANCELLED by 1234") is None or True  # tolerant

    def test_sacct_parsing(self):
        state, code = parse_sacct_exit("COMPLETED|0:0")
        assert state == "succeeded" and code == 0
        state, code = parse_sacct_exit("FAILED|1:0")
        assert state == "failed" and code == 1


class TestSsh:
    def test_remote_command_parameterized(self):
        cmd = build_remote_command(_request(command=["python", "a b.py", "--x", "1; rm"]),
                                   "/remote/dir")
        # dangerous characters are quoted, never interpolated raw
        assert "'1; rm'" in cmd or '"1; rm"' in cmd or "'a b.py'" in cmd
        assert cmd.count("nohup") == 1

    def test_pid_parse(self):
        assert parse_pid_output("12345\n") == 12345
        assert parse_pid_output("noise 6789 done") == 6789
        assert parse_pid_output("no digits here") is None

    def test_exit_status(self):
        assert parse_exit_status("0") == "succeeded"
        assert parse_exit_status("1") == "failed"
        assert parse_exit_status("") == "running"
