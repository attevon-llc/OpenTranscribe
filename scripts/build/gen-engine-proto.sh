#!/bin/bash
# Generate (or drift-check) the Python stubs of the ot-engine contract.
#
# engine/proto/ot_engine/v1/engine.proto is the one contract between the backend and ot-engine.
# The Rust side generates its types at build time; the Python side commits what grpcio-tools'
# bundled protoc writes, so this script and the `engine-proto-drift` pre-commit hook keep the
# committed files equal to the proto.
#
# Why the proto is mapped onto a virtual path: grpcio-tools writes the service module with an
# absolute import named after the proto's path (grpc/grpc#9575 has no relative-import option).
# Mapping the proto's directory to app/engine_client/_gen with protoc's `-I<virtual>=<disk>`
# makes that import `from app.engine_client._gen import engine_pb2`, which resolves inside the
# backend, with no rewriting of generated code. The protobuf package (ot_engine.v1), and so
# every message name on the wire, is unchanged.
#
# The generator must not be newer than the runtime (protobuf cross-version runtime guarantee:
# https://protobuf.dev/support/cross-version-runtime-guarantee/). grpcio-tools is pinned in
# backend/requirements-dev.txt next to the grpcio and protobuf pins of requirements.txt; any
# other installed version is refused, because its output would differ and read as drift.

set -euo pipefail

usage() {
    cat <<'EOF'
Usage: scripts/build/gen-engine-proto.sh [--check] [--python EXE] [--proto-root DIR]

Generates backend/app/engine_client/_gen/{engine_pb2.py,engine_pb2.pyi,engine_pb2_grpc.py}
from engine/proto/ot_engine/v1/engine.proto with grpcio-tools.

  --check           generate into a temporary directory and compare with the committed stubs;
                    exit 1 when they differ (the pre-commit hook runs this)
  --python EXE      interpreter that has the pinned grpcio-tools
                    (default: backend/venv/bin/python)
  --proto-root DIR  directory holding ot_engine/v1/engine.proto (default: engine/proto)
  -h, --help        this text

Exit codes: 0 ok, 1 drift (--check), 2 usage or environment error.
EOF
}

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PYTHON="$REPO_ROOT/backend/venv/bin/python"
PROTO_ROOT="$REPO_ROOT/engine/proto"
CHECK=0
PROTO_REL="ot_engine/v1/engine.proto"
GEN_PKG="app/engine_client/_gen"
GEN_DIR="$REPO_ROOT/backend/$GEN_PKG"
GENERATED=(engine_pb2.py engine_pb2.pyi engine_pb2_grpc.py)

while [[ $# -gt 0 ]]; do
    case "$1" in
        --check)
            CHECK=1; shift
            ;;
        --python)
            PYTHON="${2:?--python needs a value}"; shift 2
            ;;
        --proto-root)
            PROTO_ROOT="${2:?--proto-root needs a value}"; shift 2
            ;;
        -h | --help)
            usage; exit 0
            ;;
        *)
            echo "gen-engine-proto: unknown argument: $1" >&2
            usage >&2; exit 2
            ;;
    esac
done

if ! command -v "$PYTHON" >/dev/null 2>&1; then
    echo "gen-engine-proto: no interpreter at $PYTHON" >&2
    exit 2
fi

PROTO_FILE="$PROTO_ROOT/$PROTO_REL"
if [[ ! -f "$PROTO_FILE" ]]; then
    echo "gen-engine-proto: no proto at $PROTO_FILE" >&2
    exit 2
fi

PINNED="$(sed -n 's/^grpcio-tools==\([^[:space:]#;]*\).*/\1/p' "$REPO_ROOT/backend/requirements-dev.txt")"
if [[ -z "$PINNED" ]]; then
    echo "gen-engine-proto: no grpcio-tools== pin in backend/requirements-dev.txt" >&2
    exit 2
fi
FOUND="$("$PYTHON" -c 'from importlib.metadata import version; print(version("grpcio-tools"))' 2>/dev/null || true)"
if [[ "$FOUND" != "$PINNED" ]]; then
    echo "gen-engine-proto: grpcio-tools $PINNED required, $PYTHON has '${FOUND:-none}'" >&2
    echo "  install backend/requirements-dev.txt into that environment" >&2
    exit 2
fi

OUT="$(mktemp -d)"
trap 'rm -rf "$OUT"' EXIT

"$PYTHON" -m grpc_tools.protoc \
    "-I$GEN_PKG=$(dirname "$PROTO_FILE")" \
    "--python_out=$OUT" \
    "--pyi_out=$OUT" \
    "--grpc_python_out=$OUT" \
    "$PROTO_FILE"

if [[ "$CHECK" -eq 1 ]]; then
    drift=0
    for name in "${GENERATED[@]}"; do
        if ! cmp -s "$OUT/$GEN_PKG/$name" "$GEN_DIR/$name"; then
            echo "gen-engine-proto: $GEN_PKG/$name is out of date with $PROTO_REL" >&2
            drift=1
        fi
    done
    if [[ "$drift" -eq 1 ]]; then
        echo "  regenerate with scripts/build/gen-engine-proto.sh and commit the result" >&2
        exit 1
    fi
    exit 0
fi

mkdir -p "$GEN_DIR"
for name in "${GENERATED[@]}"; do
    cp "$OUT/$GEN_PKG/$name" "$GEN_DIR/$name"
done
echo "gen-engine-proto: wrote ${GENERATED[*]} to backend/$GEN_PKG"
