#!/bin/sh
set -eu

SKILL_ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
TEMPLATE="$SKILL_ROOT/assets/workflow"
TARGET=${1:-}

if [ -z "$TARGET" ]; then
  echo "Usage: $0 /absolute/path/to/run-directory" >&2
  exit 2
fi

case "$TARGET" in
  /*) ;;
  *)
    echo "ERROR: run directory must be an absolute path: $TARGET" >&2
    exit 2
    ;;
esac

if [ -x "$TARGET/wig.sh" ]; then
  printf '%s\n' "$TARGET"
  exit 0
fi

if [ -e "$TARGET" ] && [ -n "$(find "$TARGET" -mindepth 1 -maxdepth 1 -print -quit 2>/dev/null)" ]; then
  echo "ERROR: refusing to copy into a non-empty directory without wig.sh: $TARGET" >&2
  exit 2
fi

mkdir -p "$TARGET"
cp -R "$TEMPLATE/." "$TARGET/"
chmod +x "$TARGET/wig.sh" "$TARGET/scripts/wig_batch.py" "$TARGET/scripts/generate_default_voiceover.py"
"$TARGET/wig.sh" init >/dev/null
printf '%s\n' "$TARGET"
