"""Run the startup checks against a running compose project.

    python -m kras.startup.cli --project kras --env-file .env [--compose-file docker/compose.yaml]
                               [--ca-file docker/certs/out/ca.pem]

Exit 0 when every check passes, 1 when any fails (each problem is printed), 2 on bad arguments
or when the stack cannot be inspected.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

from kras.startup.checks import run_checks
from kras.startup.probes import collect_facts


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="kras-startup-checks", description=__doc__)
    p.add_argument("--project", default="kras")
    p.add_argument("--env-file", type=Path, required=True)
    p.add_argument("--compose-file", type=Path, default=Path("docker/compose.yaml"))
    p.add_argument("--ca-file", type=Path, default=Path("docker/certs/out/ca.pem"))
    args = p.parse_args(argv)
    try:
        facts = collect_facts(
            project=args.project,
            compose_file=args.compose_file,
            env_file=args.env_file,
            ca_file=args.ca_file,
        )
    except (
        RuntimeError,
        OSError,
        KeyError,
        json.JSONDecodeError,
        subprocess.CalledProcessError,
        subprocess.TimeoutExpired,
    ) as exc:
        print(f"startup checks could not inspect the stack: {exc}", file=sys.stderr)
        return 2
    results = run_checks(facts)
    for r in results:
        print(f"{'ok  ' if r.ok else 'FAIL'} {r.check}")
        for problem in r.problems:
            print(f"       - {problem}")
    return 0 if all(r.ok for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
