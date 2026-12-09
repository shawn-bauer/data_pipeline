"""Safe XML parsing and the parser sandbox harness (WU14, AC-2.5.1 to AC-2.5.3).

Host side (connectors): ``DockerSandbox.run(parser, path, item_id=..., run_id=..., stage=...)``.
Parser side (inside the container): a callable ``parser(ParserInput) -> bytes`` that reads its
input through ``ParserInput`` and parses XML with ``kras.sandbox.xml_safe``.
"""

from kras.sandbox.harness import (
    DockerSandbox,
    SandboxConfigError,
    SandboxResult,
    SandboxUnavailable,
)
from kras.sandbox.limits import (
    DecompressionLimitExceeded,
    InputTooLarge,
    ParserInput,
    SandboxLimits,
)
from kras.sandbox.quarantine import QuarantineReason, QuarantineRecord

__all__ = [
    "DecompressionLimitExceeded",
    "DockerSandbox",
    "InputTooLarge",
    "ParserInput",
    "QuarantineReason",
    "QuarantineRecord",
    "SandboxConfigError",
    "SandboxLimits",
    "SandboxResult",
    "SandboxUnavailable",
]
