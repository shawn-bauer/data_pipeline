"""Minimal entry point: activate the configuration and report the result.

    KRAS_STATE_DIR=/var/lib/kras python -m kras.config.cli [--initialize] [--config-root DIR]

Exit codes: 0 activated; 1 refused or failed (the reason is on stderr); 2 bad arguments.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

from kras.config.runtime import build_production_runtime
from kras.config.state_files import state_dir_from_environ
from kras.config.types import ConfigError, StoreCorrupt

EXIT_OK = 0
EXIT_REFUSED = 1


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="kras-config", description=__doc__)
    p.add_argument(
        "--initialize",
        action="store_true",
        help="permit the first activation when the activation store is missing and "
        "the audit log knows nothing",
    )
    p.add_argument(
        "--allow-dirty",
        action="store_true",
        help="start although config/ is not a verified, clean VCS state (warns)",
    )
    p.add_argument(
        "--config-root",
        type=Path,
        default=Path("config"),
        help="the config/ directory (default: ./config)",
    )
    return p


# traces: AC-0.6.1, AC-0.6.2
def main(
    argv: Sequence[str] | None = None, environ: Mapping[str, str] | None = None
) -> int:
    args = _parser().parse_args(argv)
    env = os.environ if environ is None else environ
    logging.basicConfig(
        level=logging.INFO, format="%(levelname)s %(name)s: %(message)s"
    )
    try:
        state_dir = state_dir_from_environ(env)
        runtime = build_production_runtime(
            state_dir,
            args.config_root.resolve(),
            initialize=args.initialize,
            allow_dirty=args.allow_dirty,
        )
    except StoreCorrupt as exc:
        print(
            f"refused: state file is corrupt, operator action needed: {exc}",
            file=sys.stderr,
        )
        return EXIT_REFUSED
    except (ConfigError, OSError) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return EXIT_REFUSED
    print(f"config {runtime.config.version} activated as {runtime.identity}")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
