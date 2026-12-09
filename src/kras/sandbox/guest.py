"""Entry point that runs inside the sandbox container (``python -m kras.sandbox.guest``).

It loads the parser named on the command line, runs it on the read-only input at
``/sandbox/input`` through a bounded ``ParserInput``, and writes one result frame to the real
stdout (see ``kras.sandbox.protocol``). Parser exceptions never escape: they become a
quarantine frame. CPU, memory and wall-clock limits are enforced from outside by the
container, so a parser killed by them produces no frame and the host maps the exit state.

Problems that are not the input's fault (bad command line or limits JSON, for instance from
a stale image; a parser that cannot be imported; an input that cannot be opened) produce a
``config_error`` frame, which the host raises as ``SandboxConfigError`` without quarantining.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, NoReturn

from kras.sandbox.limits import LimitExceeded, ParserInput, SandboxLimits
from kras.sandbox.protocol import (
    load_parser,
    sha256_file,
    sha256_hex,
    validate_parser_ref,
    write_frame,
)
from kras.sandbox.quarantine import QuarantineReason, truncate
from kras.sandbox.xml_safe import XmlRefused

INPUT_PATH = Path("/sandbox/input")
CODE_DIR = Path("/sandbox/code")


def _quarantine(
    reason: QuarantineReason, message: str, observed: dict[str, Any] | None = None
) -> tuple[dict[str, Any], bytes]:
    return {
        "status": "quarantine",
        "reason": reason.value,
        "message": truncate(message),
        "observed": observed or {},
    }, b""


# traces: AC-2.5.3
def run_guest(
    parser_ref: str, input_path: Path, limits: SandboxLimits
) -> tuple[dict[str, Any], bytes]:
    """Run the parser; return the frame header and output bytes."""
    try:
        parser = load_parser(parser_ref)
    except Exception as exc:
        # Importing or resolving the parser runs module code (SyntaxError, a RuntimeError at
        # import, ...): none of it has seen the input, so it is a deployment problem.
        return _config_error(
            f"cannot load parser {parser_ref}: {type(exc).__name__}: {exc}"
        )
    try:
        # Hashed before the parser (and any untrusted code path) touches the input; the host
        # compares this with its own digest of the file it mounted (integrity of the mount).
        input_digest = sha256_file(input_path)
    except OSError as exc:
        return _config_error(f"cannot read input {input_path}: {exc}")
    header, payload = _run_parser(parser, input_path, limits)
    if header["status"] != "config_error":
        header["input_sha256"] = input_digest
    return header, payload


def _run_parser(
    parser: Callable[..., bytes], input_path: Path, limits: SandboxLimits
) -> tuple[dict[str, Any], bytes]:
    try:
        inp = ParserInput(input_path, limits)
    except OSError as exc:
        # The input is missing or not readable by this user: the operator mounted it badly
        # (or the file is private to another uid). That is not a verdict on the input.
        return _config_error(f"cannot read input {input_path}: {exc}")
    except Exception as exc:  # e.g. InputTooLarge: the input is at fault
        return _quarantine_for(exc)
    try:
        with inp:
            result = parser(inp)
            observed: dict[str, Any] = {"decompressed_bytes": inp.decompressed_bytes}
    except Exception as exc:  # untrusted parser: any failure quarantines the input
        return _quarantine_for(exc)
    return _finish(result, observed, limits)


def _config_error(message: str) -> tuple[dict[str, Any], bytes]:
    """An operator or deployment problem; the host raises ``SandboxConfigError``."""
    return {"status": "config_error", "message": truncate(message)}, b""


def _quarantine_for(exc: Exception) -> tuple[dict[str, Any], bytes]:
    """Map a failure of the parser or of the bounded input to a quarantine frame."""
    if isinstance(exc, LimitExceeded):
        return _quarantine(exc.reason, str(exc), exc.observed)
    if isinstance(exc, XmlRefused):
        return _quarantine(QuarantineReason.XML_DTD_REFUSED, str(exc))
    if isinstance(exc, MemoryError):
        return _quarantine(QuarantineReason.MEMORY_LIMIT, "parser raised MemoryError")
    return _quarantine(QuarantineReason.PARSER_ERROR, f"{type(exc).__name__}: {exc}")


def _finish(
    result: object, observed: dict[str, Any], limits: SandboxLimits
) -> tuple[dict[str, Any], bytes]:
    if not isinstance(result, bytes | bytearray):
        return _quarantine(
            QuarantineReason.PARSER_ERROR,
            f"parser must return bytes, returned {type(result).__name__}",
        )
    output = bytes(result)
    if len(output) > limits.max_output_bytes:
        return _quarantine(
            QuarantineReason.OUTPUT_LIMIT,
            f"output over max_output_bytes={limits.max_output_bytes}",
            {"output_bytes": len(output)},
        )
    return {
        "status": "ok",
        "output_bytes": len(output),
        "output_sha256": sha256_hex(output),
        "observed": observed,
    }, output


class _Arguments(argparse.ArgumentParser):
    """argparse that raises instead of printing usage and exiting."""

    def error(self, message: str) -> NoReturn:
        raise ValueError(message)


def _parse_arguments(argv: Sequence[str] | None) -> tuple[str, SandboxLimits]:
    """Parser reference and limits from the command line; ``ValueError`` on any problem
    (including a stale image whose ``SandboxLimits`` differs from the host's)."""
    args = _Arguments(prog="kras.sandbox.guest")
    args.add_argument("--parser", required=True)
    args.add_argument("--limits-json", required=True)
    ns = args.parse_args(argv)
    raw = json.loads(ns.limits_json)
    if not isinstance(raw, dict):
        raise ValueError("limits must be a JSON object")
    try:
        limits = SandboxLimits.from_dict(raw)
    except TypeError as exc:
        raise ValueError(str(exc)) from exc
    return validate_parser_ref(ns.parser), limits


def main(argv: Sequence[str] | None = None) -> int:
    # Keep the real stdout for the frame only; anything the parser prints goes to stderr.
    result_fd = os.dup(1)
    os.dup2(2, 1)
    try:
        parser_ref, limits = _parse_arguments(argv)
    except ValueError as exc:  # includes json.JSONDecodeError
        header, payload = _config_error(f"invalid sandbox arguments: {exc}")
    else:
        if CODE_DIR.is_dir():
            sys.path.append(str(CODE_DIR))
        header, payload = run_guest(parser_ref, INPUT_PATH, limits)
    with os.fdopen(result_fd, "wb") as out:
        write_frame(out, header, payload)
        out.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
