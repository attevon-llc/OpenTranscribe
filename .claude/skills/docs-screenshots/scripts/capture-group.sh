#!/bin/bash
# Capture one requirement group of the docs screenshot manifest.
#
# Usage: capture-group.sh <group> --seed-bundle ID --commit SHA [--stack NAME] [--dry-run]
#   group: none llm watch mic grafana share
# Runs setup/<script> for the group, captures the group's shots from shots.toml, and always
# runs the same script with --undo on exit. Group "none" runs the capture only.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SETUP_DIR="${DOCS_SETUP_DIR:-$HERE/../setup}"
MANIFEST="${DOCS_MANIFEST:-$HERE/../../../../docs-site/static/img/screenshots/shots.toml}"
PY="${DOCS_PYTHON:-$HERE/../../../../backend/venv/bin/python}"

group="${1:-}"
[[ $# -gt 0 ]] && shift
case "$group" in
    none) script="" ;;
    llm) script="mock-llm.sh" ;;
    watch) script="watch.sh" ;;
    mic) script="mic.sh" ;;
    grafana) script="grafana.sh" ;;
    share) script="share.sh" ;;
    *)
        echo "unknown group '$group' (none llm watch mic grafana share)" >&2
        exit 2
        ;;
esac

dry=()
for arg in "$@"; do
    [[ "$arg" == "--dry-run" ]] && dry=(--dry-run)
done

if [[ -n "$script" ]]; then
    trap '"$SETUP_DIR/$script" --undo "${dry[@]}"' EXIT
    "$SETUP_DIR/$script" "${dry[@]}"
fi
"$PY" "$HERE/capture.py" --manifest "$MANIFEST" --requires "$group" "$@"
