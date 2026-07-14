#!/bin/sh
set -eu

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)

if [ -n "${PYTHON:-}" ] && [ -x "$PYTHON" ]; then
  PY="$PYTHON"
else
  PY=$(command -v python3 || true)
fi

if [ -z "${PY:-}" ]; then
  echo "ERROR: Python 3 was not found. Set PYTHON to an absolute executable path." >&2
  exit 2
fi

exec "$PY" "$ROOT/scripts/wig_batch.py" --root "$ROOT" "$@"
