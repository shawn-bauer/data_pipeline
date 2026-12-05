#!/usr/bin/env bash
# One local check script, run before each commit and by .github/workflows/ci.yml (Q2).
#
#   scripts/check.sh                 lint, format, types, unit+golden tests, secret scan, trace report
#   scripts/check.sh --integration   also run integration tests, only if a container runtime works
#   scripts/check.sh --hook          same as default; for use as a pre-commit hook
#   scripts/check.sh --help
#
# Bedrock-calling evaluations (marker bedrock_eval) are never run here; CI runs them
# nightly and on merge (AC-9.2.2). Every step runs even if an earlier one fails, so one
# pass shows all problems; the exit code is non-zero if any step failed.
set -euo pipefail

with_integration=0
for arg in "$@"; do
  case "$arg" in
    --integration) with_integration=1 ;;
    --hook) ;; # default checks; accepted so the hook entry point is explicit
    -h|--help) sed -n '2,10p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "check.sh: unknown argument: $arg" >&2; exit 2 ;;
  esac
done

# Resolve the repo root from this script's real location (follows a symlink to it), so the
# script works from any directory. Bash 3.2 compatible: no `readlink -f`.
src="${BASH_SOURCE[0]}"
while [ -L "$src" ]; do
  dir="$(cd -P "$(dirname "$src")" && pwd)"
  src="$(readlink "$src")"
  case "$src" in /*) ;; *) src="$dir/$src" ;; esac
done
script_dir="$(cd -P "$(dirname "$src")" && pwd)"
cd "$(git -C "$script_dir" rev-parse --show-toplevel)"

failed=()
step() { # step <name> <command...>
  local name="$1"; shift
  echo "==> $name"
  if "$@"; then :; else failed+=("$name"); echo "FAILED: $name" >&2; fi
}

run_integration() {
  local rc=0
  if ! uv run --locked python -c \
    'import sys; from tests.support.container import container_runtime_available as a; sys.exit(0 if a() else 1)'; then
    echo "integration: skipped, no usable container runtime (docker CLI or daemon unavailable)"
    return 0
  fi
  uv run --locked pytest -q -m 'integration and not bedrock_eval' || rc=$?
  if [ "$rc" -eq 5 ]; then echo "integration: no integration tests collected yet"; return 0; fi
  return "$rc"
}

step "ruff check" uv run --locked ruff check .
step "ruff format --check" uv run --locked ruff format --check .
step "mypy --strict" uv run --locked mypy --strict src tests tools
step "pytest (unit + golden)" uv run --locked pytest -q
if [ "$with_integration" -eq 1 ]; then
  step "pytest (integration)" run_integration
fi
step "secret scan: config/" uv run --locked python tools/secret_scan.py config
step "secret scan: tracked tree" uv run --locked python tools/secret_scan.py
step "P0 trace report (non-blocking)" uv run --locked python tools/p0_trace_check.py

if [ "${#failed[@]}" -gt 0 ]; then
  echo "check.sh: FAILED steps: ${failed[*]}" >&2
  exit 1
fi
echo "check.sh: all checks passed"
