"""cores.capabilities — Hot-pluggable agent capability contract & registry."""

from cores.capabilities.builtin_funnel import (
    FunnelPipelineRunner,
    LLMFallbackCapability,
    RuleFastTrackCapability,
    SmallModelClassifierCapability,
    register_builtin_capabilities,
)
from cores.capabilities.registry import (
    CapabilityChangeEvent,
    CapabilityMetadata,
    CapabilityPlugin,
    CapabilityRegistry,
    CapabilitySnapshot,
)

__all__ = [
    "CapabilityChangeEvent",
    "CapabilityMetadata",
    "CapabilityPlugin",
    "CapabilityRegistry",
    "CapabilitySnapshot",
    "FunnelPipelineRunner",
    "LLMFallbackCapability",
    "RuleFastTrackCapability",
    "SmallModelClassifierCapability",
    "register_builtin_capabilities",
]
