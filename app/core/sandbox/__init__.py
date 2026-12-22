"""Unified strong-isolation sandbox execution seam for Argus-Agent."""

from app.core.sandbox.contracts import (
    SandboxExecutor,
    SandboxInputRejectedError,
    SandboxKind,
    SandboxRequest,
    SandboxResult,
    SandboxUnavailableError,
)
from app.core.sandbox.docker_adapter import (
    DEFAULT_ALLOWED_EXTENSIONS,
    DEFAULT_KIND_IMAGES,
    DockerSandboxAdapter,
    DockerSandboxConfig,
    build_docker_command,
)
from app.core.sandbox.factory import (
    configure_sandbox_executor,
    configure_sandbox_from_env,
    get_sandbox_executor,
    is_sandbox_configured,
    is_sandbox_file_parse_required,
)
from app.core.sandbox.fake_adapter import FakeSandboxAdapter
from app.core.sandbox.input_guard import (
    BASE_SANDBOX_ENV,
    build_sandbox_env,
    collect_safe_artifacts,
    truncate_text_bytes,
    validate_request,
    validate_safe_filename,
)
from app.core.sandbox.python_analysis import (
    PythonAnalysisResult,
    run_python_analysis_in_sandbox,
)

__all__ = [
    "BASE_SANDBOX_ENV",
    "DEFAULT_ALLOWED_EXTENSIONS",
    "DEFAULT_KIND_IMAGES",
    "DockerSandboxAdapter",
    "DockerSandboxConfig",
    "FakeSandboxAdapter",
    "PythonAnalysisResult",
    "SandboxExecutor",
    "SandboxInputRejectedError",
    "SandboxKind",
    "SandboxRequest",
    "SandboxResult",
    "SandboxUnavailableError",
    "build_docker_command",
    "build_sandbox_env",
    "collect_safe_artifacts",
    "configure_sandbox_executor",
    "configure_sandbox_from_env",
    "get_sandbox_executor",
    "is_sandbox_configured",
    "is_sandbox_file_parse_required",
    "run_python_analysis_in_sandbox",
    "truncate_text_bytes",
    "validate_request",
    "validate_safe_filename",
]
