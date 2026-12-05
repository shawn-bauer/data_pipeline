"""Detect whether a usable container runtime exists (for the integration skip)."""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Callable
from typing import Any

_Run = Callable[..., Any]
_Which = Callable[[str], str | None]


def container_runtime_available(
    *,
    which: _Which = shutil.which,
    run: _Run = subprocess.run,
    timeout: float = 10.0,
) -> bool:
    """True only if the ``docker`` CLI resolves AND its daemon answers ``docker info``.

    ``shutil.which`` returns None for a missing binary or a dangling symlink; the daemon
    probe covers a CLI with no running engine. Any OS error or timeout means unavailable.
    """
    exe = which("docker")
    if exe is None:
        return False
    try:
        proc = run(
            [exe, "info"],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return bool(proc.returncode == 0)
