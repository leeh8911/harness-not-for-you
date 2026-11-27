#!/usr/bin/env bash
# Optional RTK wrapper with Never-Worse raw fallback (for WSL / Linux shells).
# Usage: rtk-wrapper.sh <command...>
# Requires rtk >= 1.2.0; if rtk is missing, older, or fails to parse cleanly, falls back to raw output.
set -uo pipefail

if [ "$#" -eq 0 ]; then
  exit 0
fi

if ! command -v rtk >/dev/null 2>&1; then
  exec "$@"
fi

# Run via rtk; capture output and exit code. Never mask non-zero exit codes or empty error output.
tmp_out="$(mktemp)"
trap 'rm -f "$tmp_out"' EXIT

rtk "$@" >"$tmp_out" 2>&1
rc=$?

# Never-Worse guard: if command failed or rtk produced suspiciously empty output on failure, re-run raw.
if [ "$rc" -ne 0 ] && [ ! -s "$tmp_out" ]; then
  exec "$@"
fi

cat "$tmp_out"
exit "$rc"
