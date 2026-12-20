"""9 大业务领域共用内核教学实验入口。"""

from .core import DomainPlugin, GateResult, RunResult, run_domain
from .registry import ALL_PLUGINS, SAMPLE_PAYLOADS

__all__ = ["DomainPlugin", "GateResult", "RunResult", "run_domain", "ALL_PLUGINS", "SAMPLE_PAYLOADS"]
