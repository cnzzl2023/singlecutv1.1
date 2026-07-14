#!/bin/sh
set -eu

SKILL_ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
WORKFLOW_ROOT="${SINGLE_WORKFLOW_ROOT:-$PWD/tiktok-wig-single-run}"

if [ "${1:-}" = "--workspace" ]; then
  if [ "$#" -lt 2 ]; then
    echo "ERROR: --workspace requires an absolute directory" >&2
    exit 2
  fi
  WORKFLOW_ROOT=$2
  shift 2
fi

"$SKILL_ROOT/scripts/prepare_workflow.sh" "$WORKFLOW_ROOT" >/dev/null
RUNNER="$WORKFLOW_ROOT/wig.sh"

if [ "$#" -gt 0 ]; then
  exec "$RUNNER" "$@"
fi

"$RUNNER" doctor
if "$RUNNER" scan; then
  exec "$RUNNER" batch --preview
else
  status=$?
  if [ "$status" -eq 3 ]; then
    echo "No video found. Put MP4/MOV files in: $WORKFLOW_ROOT/input/videos/" >&2
    exit 3
  fi
  exit "$status"
fi
