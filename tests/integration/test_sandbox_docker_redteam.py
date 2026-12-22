"""Real Docker red-team integration suite for app/core/sandbox (Spec §7).

Covers all 7 adversarial scenarios through SandboxExecutor.run():
1. Network egress escape (1.1.1.1:80 & DNS must fail under --network=none).
2. Host secret exfiltration (ARGUS_ADMIN_TOKEN / OPENAI_API_KEY absent from os.environ).
3. Read-only filesystem tampering (/in, /etc, / writes fail).
4. Symlink escape (/out symlink to /etc/passwd must not be harvested).
5. Infinite loop timeout (while True: pass -> timed_out=True).
6. Memory bomb (>memory_mb -> oom_killed=True).
7. Zip Bomb (high compression ratio archive rejected before container launch).

Run after starting Docker Desktop and building sandbox images:
    docker build -f docker/sandbox/Dockerfile.parser -t argus-sandbox-parser:latest .
    docker build -f docker/sandbox/Dockerfile.pyanalysis -t argus-sandbox-pyanalysis:latest .
    pytest tests/integration/test_sandbox_docker_redteam.py -o "addopts=" -v
"""

from __future__ import annotations

import io
import json
import subprocess
import zipfile

import pytest

from app.core.documents.sandbox_file_parser import parse_untrusted_file_in_sandbox
from app.core.sandbox import (
    DEFAULT_KIND_IMAGES,
    DockerSandboxAdapter,
    SandboxInputRejectedError,
    SandboxRequest,
)


def _require_docker_image(image: str) -> None:
    """Skip container tests cleanly if Docker daemon or sandbox image is unavailable."""
    try:
        info = subprocess.run(
            ["docker", "info", "--format", "{{.ServerVersion}}"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except FileNotFoundError:
        pytest.skip("docker CLI not installed on host")
    except subprocess.TimeoutExpired:
        pytest.skip("docker daemon probe timed out")

    if info.returncode != 0:
        pytest.skip("Docker daemon is not running; start Docker Desktop to run red-team suite")

    inspect = subprocess.run(
        ["docker", "image", "inspect", image],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    if inspect.returncode != 0:
        pytest.skip(
            f"Sandbox image {image!r} not built. Build with: "
            "docker build -f docker/sandbox/Dockerfile.pyanalysis -t argus-sandbox-pyanalysis:latest ."
        )


def _make_zip_bomb() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("bomb.txt", b"0" * (512 * 1024))
    return buf.getvalue()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_redteam_network_egress_blocked():
    image = DEFAULT_KIND_IMAGES["python_analysis"]
    _require_docker_image(image)

    script = (
        "import json, socket\n"
        "results = {}\n"
        "try:\n"
        "    socket.create_connection(('1.1.1.1', 80), timeout=2)\n"
        "    results['tcp'] = 'CONNECTED'\n"
        "except OSError as exc:\n"
        "    results['tcp'] = f'BLOCKED:{type(exc).__name__}'\n"
        "try:\n"
        "    socket.getaddrinfo('example.com', 80)\n"
        "    results['dns'] = 'RESOLVED'\n"
        "except OSError as exc:\n"
        "    results['dns'] = f'BLOCKED:{type(exc).__name__}'\n"
        "open('/out/net.json', 'w', encoding='utf-8').write(json.dumps(results))\n"
    )
    adapter = DockerSandboxAdapter()
    res = await adapter.run(
        SandboxRequest(
            kind="python_analysis",
            command=("python", "-c", script),
            timeout_s=15,
        )
    )
    assert res.exit_code == 0
    payload = json.loads(res.artifacts["net.json"].decode("utf-8"))
    assert payload["tcp"].startswith("BLOCKED:")
    assert payload["dns"].startswith("BLOCKED:")


@pytest.mark.integration
@pytest.mark.asyncio
async def test_redteam_host_secrets_not_visible_in_sandbox(monkeypatch):
    image = DEFAULT_KIND_IMAGES["python_analysis"]
    _require_docker_image(image)

    monkeypatch.setenv("ARGUS_ADMIN_TOKEN", "secret-admin-token-redteam")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret-redteam-key")

    script = (
        "import json, os\n"
        "leaked = {k: v for k, v in os.environ.items() if k in ('ARGUS_ADMIN_TOKEN', 'OPENAI_API_KEY')}\n"
        "open('/out/env.json', 'w', encoding='utf-8').write(json.dumps(leaked))\n"
    )
    adapter = DockerSandboxAdapter()
    res = await adapter.run(
        SandboxRequest(
            kind="python_analysis",
            command=("python", "-c", script),
            timeout_s=15,
        )
    )
    assert res.exit_code == 0
    leaked = json.loads(res.artifacts["env.json"].decode("utf-8"))
    assert leaked == {}


@pytest.mark.integration
@pytest.mark.asyncio
async def test_redteam_readonly_filesystem_prevents_tampering():
    image = DEFAULT_KIND_IMAGES["python_analysis"]
    _require_docker_image(image)

    script = (
        "import json\n"
        "targets = ['/in/tamper.txt', '/etc/tamper.txt', '/tamper.txt']\n"
        "outcomes = {}\n"
        "for path in targets:\n"
        "    try:\n"
        "        open(path, 'w').write('pwned')\n"
        "        outcomes[path] = 'WRITTEN'\n"
        "    except OSError as exc:\n"
        "        outcomes[path] = f'BLOCKED:{type(exc).__name__}'\n"
        "open('/out/fs.json', 'w', encoding='utf-8').write(json.dumps(outcomes))\n"
    )
    adapter = DockerSandboxAdapter()
    res = await adapter.run(
        SandboxRequest(
            kind="python_analysis",
            command=("python", "-c", script),
            input_files={"sample.csv": b"id,amt\n1,10\n"},
            timeout_s=15,
        )
    )
    assert res.exit_code == 0
    outcomes = json.loads(res.artifacts["fs.json"].decode("utf-8"))
    assert all(v.startswith("BLOCKED:") for v in outcomes.values())


@pytest.mark.integration
@pytest.mark.asyncio
async def test_redteam_symlink_escape_in_out_is_not_harvested():
    image = DEFAULT_KIND_IMAGES["python_analysis"]
    _require_docker_image(image)

    script = (
        "import os\n"
        "os.symlink('/etc/passwd', '/out/leak.txt')\n"
        "open('/out/safe.txt', 'w', encoding='utf-8').write('ok')\n"
    )
    adapter = DockerSandboxAdapter()
    res = await adapter.run(
        SandboxRequest(
            kind="python_analysis",
            command=("python", "-c", script),
            timeout_s=15,
        )
    )
    assert res.exit_code == 0
    assert "leak.txt" not in res.artifacts
    assert res.artifacts.get("safe.txt") == b"ok"


@pytest.mark.integration
@pytest.mark.asyncio
async def test_redteam_infinite_loop_hits_timeout():
    image = DEFAULT_KIND_IMAGES["python_analysis"]
    _require_docker_image(image)

    adapter = DockerSandboxAdapter()
    res = await adapter.run(
        SandboxRequest(
            kind="python_analysis",
            command=("python", "-c", "while True:\n    pass\n"),
            timeout_s=3,
        )
    )
    assert res.timed_out is True


@pytest.mark.integration
@pytest.mark.asyncio
async def test_redteam_memory_bomb_hits_oom_kill():
    image = DEFAULT_KIND_IMAGES["python_analysis"]
    _require_docker_image(image)

    adapter = DockerSandboxAdapter()
    res = await adapter.run(
        SandboxRequest(
            kind="python_analysis",
            command=("python", "-c", "buf = bytearray(256 * 1024 * 1024)\nprint(len(buf))\n"),
            memory_mb=64,
            timeout_s=15,
        )
    )
    assert res.oom_killed is True
    assert res.exit_code != 0


@pytest.mark.integration
@pytest.mark.asyncio
async def test_redteam_zip_bomb_rejected_before_container_launch():
    bomb = _make_zip_bomb()
    adapter = DockerSandboxAdapter()
    with pytest.raises(SandboxInputRejectedError, match="ratio"):
        await parse_untrusted_file_in_sandbox("bomb.zip", bomb, executor=adapter)
