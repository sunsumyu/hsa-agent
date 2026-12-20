"""Offline unit tests for app/core/sandbox (Phase 1 deep-module seam)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from app.core.sandbox import (
    DockerSandboxAdapter,
    DockerSandboxConfig,
    FakeSandboxAdapter,
    SandboxInputRejectedError,
    SandboxRequest,
    SandboxResult,
    SandboxUnavailableError,
    build_docker_command,
    build_sandbox_env,
    collect_safe_artifacts,
    configure_sandbox_executor,
    configure_sandbox_from_env,
    get_sandbox_executor,
)


@pytest.fixture(autouse=True)
def _reset_executor():
    configure_sandbox_executor(None)
    yield
    configure_sandbox_executor(None)


def test_factory_fails_closed_without_backend():
    with pytest.raises(SandboxUnavailableError):
        get_sandbox_executor()


def test_factory_returns_fake_only_when_explicitly_allowed():
    executor = get_sandbox_executor(allow_fake=True)
    assert isinstance(executor, FakeSandboxAdapter)


def test_factory_prefers_configured_executor():
    adapter = FakeSandboxAdapter()
    configure_sandbox_executor(adapter)
    assert get_sandbox_executor() is adapter


def test_sandbox_env_excludes_host_secrets(monkeypatch):
    monkeypatch.setenv("ARGUS_ADMIN_TOKEN", "super-secret-token")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret-key")
    env = build_sandbox_env()
    assert "ARGUS_ADMIN_TOKEN" not in env
    assert "OPENAI_API_KEY" not in env
    assert env["PYTHONNOUSERSITE"] == "1"


def test_request_does_not_expose_network_or_host_env():
    fields = SandboxRequest.__dataclass_fields__
    assert "network" not in fields
    assert "env" not in fields
    assert "host_mounts" not in fields


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad_name",
    [
        "",
        "../secret.txt",
        "dir/file.csv",
        "dir\\file.csv",
        "C:evil.py",
        "file\x00.txt",
        ".hidden",
    ],
)
async def test_rejects_unsafe_input_filenames(bad_name: str):
    adapter = FakeSandboxAdapter()
    req = SandboxRequest(
        kind="file_parse",
        command=("python", "parse.py"),
        input_files={bad_name: b"data"},
    )
    with pytest.raises(SandboxInputRejectedError):
        await adapter.run(req)


@pytest.mark.asyncio
async def test_rejects_oversized_input_and_invalid_limits():
    adapter = FakeSandboxAdapter()
    with pytest.raises(SandboxInputRejectedError):
        await adapter.run(
            SandboxRequest(
                kind="python_analysis",
                command=("python", "run.py"),
                input_files={"data.csv": b"x" * 20},
                max_input_bytes=10,
            )
        )

    with pytest.raises(SandboxInputRejectedError):
        await adapter.run(SandboxRequest(kind="file_parse", command=()))

    with pytest.raises(SandboxInputRejectedError):
        await adapter.run(SandboxRequest(kind="file_parse", command=("python", "p.py"), timeout_s=0))

    with pytest.raises(SandboxInputRejectedError):
        await adapter.run(SandboxRequest(kind="file_parse", command=("python", "p.py"), memory_mb=16))


@pytest.mark.asyncio
async def test_truncates_logs_and_artifacts_and_preserves_flags():
    def _handler(_req: SandboxRequest) -> SandboxResult:
        return SandboxResult(
            exit_code=137,
            stdout="A" * 50,
            stderr="E" * 50,
            artifacts={"a.json": b"1" * 8, "b.json": b"2" * 8},
            timed_out=False,
            oom_killed=True,
            backend="fake-oom",
        )

    adapter = FakeSandboxAdapter(handler=_handler)
    result = await adapter.run(
        SandboxRequest(
            kind="python_analysis",
            command=("python", "analyze.py"),
            input_files={"snapshot.csv": b"id,amt\n1,100\n"},
            max_log_bytes=16,
            max_output_bytes=10,
        )
    )
    assert result.exit_code == 137
    assert result.oom_killed is True
    assert result.timed_out is False
    assert len(result.stdout.encode("utf-8")) == 16
    assert len(result.stderr.encode("utf-8")) == 16
    assert list(result.artifacts.keys()) == ["a.json"]


def test_collect_safe_artifacts_enforces_extensions_and_size(tmp_path: Path):
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    (out_dir / "metrics.json").write_bytes(b'{"ok":true}')
    (out_dir / "script.sh").write_bytes(b"echo hi")
    (out_dir / "big.json").write_bytes(b"x" * 100)

    collected = collect_safe_artifacts(
        out_dir,
        max_output_bytes=50,
        allowed_extensions=frozenset({".json"}),
    )
    assert collected == {"metrics.json": b'{"ok":true}'}


def test_collect_safe_artifacts_skips_symlinks(tmp_path: Path):
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    secret = tmp_path / "secret.txt"
    secret.write_bytes(b"TOP_SECRET")
    link = out_dir / "leak.txt"
    try:
        os.symlink(secret, link)
    except (OSError, NotImplementedError):
        pytest.skip("OS does not permit unprivileged symlinks in this environment")

    collected = collect_safe_artifacts(out_dir, max_output_bytes=1024)
    assert "leak.txt" not in collected


def test_build_docker_command_enforces_hardening_and_excludes_secrets(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("ARGUS_ADMIN_TOKEN", "leak-me-not")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-leak-me-not")
    in_dir = tmp_path / "in"
    out_dir = tmp_path / "out"
    in_dir.mkdir()
    out_dir.mkdir()

    req = SandboxRequest(
        kind="python_analysis",
        command=("python", "/in/analyze.py"),
        timeout_s=15,
        memory_mb=256,
        cpus=0.5,
    )
    cmd = build_docker_command(
        config=DockerSandboxConfig(),
        request=req,
        container_name="argus-sbx-test",
        in_dir=in_dir,
        out_dir=out_dir,
    )
    joined = " ".join(cmd)
    for flag in (
        "--rm",
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--user=65534:65534",
        "--pids-limit=64",
        "--memory=256m",
        "--memory-swap=256m",
        "--cpus=0.5",
        "--tmpfs=/tmp:rw,noexec,nosuid,size=128m",
        ":/in:ro",
        ":/out:rw",
    ):
        assert flag in joined, f"missing hardening flag: {flag}"
    assert "ARGUS_ADMIN_TOKEN" not in joined
    assert "OPENAI_API_KEY" not in joined
    assert cmd[-2:] == ["python", "/in/analyze.py"]


@pytest.mark.asyncio
async def test_docker_adapter_fails_closed_when_binary_missing(monkeypatch):
    monkeypatch.setattr("app.core.sandbox.docker_adapter.shutil.which", lambda _name: None)
    adapter = DockerSandboxAdapter()
    with pytest.raises(SandboxUnavailableError):
        await adapter.run(SandboxRequest(kind="file_parse", command=("python", "parse.py")))


@pytest.mark.asyncio
async def test_docker_adapter_materializes_inputs_collects_artifacts_and_cleans_up():
    seen_dirs: list[Path] = []

    async def _fake_runner(cmd: list[str], _timeout_s: int):
        in_mount = cmd[cmd.index("-v") + 1]
        in_dir = Path(in_mount.rsplit(":/in:ro", 1)[0])
        out_mount_idx = cmd.index("-v", cmd.index("-v") + 1) + 1
        out_dir = Path(cmd[out_mount_idx].rsplit(":/out:rw", 1)[0])
        seen_dirs.extend([in_dir.parent, in_dir, out_dir])

        assert (in_dir / "input.txt").read_bytes() == b"hello"
        (out_dir / "result.json").write_bytes(b'{"sum": 42}')
        (out_dir / "blocked.exe").write_bytes(b"nope")
        return 0, b"O" * 30, b"", False

    adapter = DockerSandboxAdapter(runner=_fake_runner)
    result = await adapter.run(
        SandboxRequest(
            kind="file_parse",
            command=("python", "parse.py"),
            input_files={"input.txt": b"hello"},
            max_log_bytes=12,
        )
    )
    assert result.exit_code == 0
    assert result.backend == "docker"
    assert len(result.stdout) == 12
    assert result.artifacts == {"result.json": b'{"sum": 42}'}
    assert result.oom_killed is False
    assert result.timed_out is False
    # 宿主机临时目录必须在返回后被清理
    assert seen_dirs and not seen_dirs[0].exists()


@pytest.mark.asyncio
async def test_docker_adapter_flags_oom_and_timeout():
    async def _oom_runner(_cmd: list[str], _timeout_s: int):
        return 137, b"", b"killed", False

    async def _timeout_runner(_cmd: list[str], _timeout_s: int):
        return -1, b"", b"sandbox execution timed out", True

    oom_res = await DockerSandboxAdapter(runner=_oom_runner).run(
        SandboxRequest(kind="python_analysis", command=("python", "boom.py"))
    )
    assert oom_res.oom_killed is True
    assert oom_res.timed_out is False

    to_res = await DockerSandboxAdapter(runner=_timeout_runner).run(
        SandboxRequest(kind="python_analysis", command=("python", "loop.py"))
    )
    assert to_res.timed_out is True
    assert to_res.oom_killed is False


def test_configure_sandbox_from_env_modes(monkeypatch):
    monkeypatch.delenv("ARGUS_SANDBOX_BACKEND", raising=False)
    assert configure_sandbox_from_env() is None
    with pytest.raises(SandboxUnavailableError):
        get_sandbox_executor()

    monkeypatch.setenv("ARGUS_SANDBOX_BACKEND", "disabled")
    assert configure_sandbox_from_env() is None

    monkeypatch.setenv("ARGUS_SANDBOX_BACKEND", "docker")
    assert configure_sandbox_from_env() == "docker"
    assert isinstance(get_sandbox_executor(), DockerSandboxAdapter)

    monkeypatch.setenv("ARGUS_SANDBOX_BACKEND", "unsafe-subprocess")
    with pytest.raises(SandboxUnavailableError, match="Unsupported ARGUS_SANDBOX_BACKEND"):
        configure_sandbox_from_env()
