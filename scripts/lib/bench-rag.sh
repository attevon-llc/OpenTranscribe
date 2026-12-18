#!/bin/bash
# `./opentr.sh bench rag`: the retrieval-quality benchmark (#403 Stage 1), moved here from
# opentr.sh, whose size is ratcheted. Sourced by opentr.sh; `bench_rag` is the whole arm and is
# called as `bench_rag "${@:3}"` (the arguments after `bench rag`). It exits the script with the
# harness's own status, as the arm did.

bench_rag() {
    # Retrieval-quality benchmark (#403 Stage 1) — a PEER of the GPU arms
    # above, not a mode of them. It measures nDCG/recall/MRR over an
    # already-injected eval corpus and needs no GPU, no ASR and no LLM.
    #
    # It runs against a --fresh deployment rather than the otbench stack,
    # because the corpus is injected there by scripts/bench/inject-eval-corpus.sh
    # and the measurement must be reproducible against a NAMED, isolated
    # dataset. Same lesson as #399: address the target deployment's own
    # container names and published ports, never the dev stack's — a bench
    # arm that validates the wrong stack reports the wrong number.
    RAG_FRESH_NAME=""
    RAG_PORT_OFFSET=""
    RAG_ARGS=()
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --fresh | --port-offset)
                if [[ $# -lt 2 ]]; then
                    echo "❌ $1 requires a value."
                    exit 1
                fi
                # start sanitizes the name into the project/offset-file name; match it.
                if [[ "$1" == "--fresh" ]]; then
                    RAG_FRESH_NAME="$(fresh_sanitize_name "$2")"
                else
                    RAG_PORT_OFFSET="$2"
                fi
                shift 2
                ;;
            *)
                RAG_ARGS+=("$1"); shift
                ;;
        esac
    done

    if [[ -n "$RAG_FRESH_NAME" && -z "$RAG_PORT_OFFSET" ]]; then
        RAG_OFFSET_FILE=".fresh/${RAG_FRESH_NAME}.offset"
        if [[ -f "$RAG_OFFSET_FILE" ]]; then
            RAG_PORT_OFFSET="$(tr -d '[:space:]' <"$RAG_OFFSET_FILE")"
        else
            echo "❌ No offset recorded for fresh deployment '${RAG_FRESH_NAME}' (${RAG_OFFSET_FILE})."
            echo "   Pass --port-offset N, or check './opentr.sh fresh-list'."
            exit 1
        fi
    fi
    RAG_PORT_OFFSET="${RAG_PORT_OFFSET:-0}"
    if ! [[ "$RAG_PORT_OFFSET" =~ ^[0-9]+$ ]]; then
        echo "❌ --port-offset must be a non-negative integer, got '${RAG_PORT_OFFSET}'."
        exit 1
    fi

    # Verify the deployment we are about to measure is actually up, by ITS
    # container names (otfresh-<name>-*), before exporting anything.
    if [[ -n "$RAG_FRESH_NAME" ]]; then
        RAG_OS_CONTAINER="otfresh-${RAG_FRESH_NAME}-opensearch"
        if [ "$(docker ps --format '{{.Names}}' | grep -c "^${RAG_OS_CONTAINER}$")" -eq 0 ]; then
            echo "❌ '${RAG_OS_CONTAINER}' is not running — the corpus is indexed there."
            echo "   Start it:  ./opentr.sh start dev --fresh ${RAG_FRESH_NAME} --port-offset ${RAG_PORT_OFFSET}"
            exit 1
        fi
    fi

    # OT_EVAL_PYTHON exists because a git worktree does not carry the venv:
    # it lives in the main checkout, and the harness runs on the host.
    RAG_PYTHON="${OT_EVAL_PYTHON:-backend/venv/bin/python}"
    if [[ ! -x "$RAG_PYTHON" ]]; then
        echo "❌ No usable interpreter at '${RAG_PYTHON}'."
        echo "   Create backend/venv (see 'Backend / venv' in CLAUDE.md), or set"
        echo "   OT_EVAL_PYTHON=/path/to/venv/bin/python (needed in a worktree)."
        exit 1
    fi
    if ! "$RAG_PYTHON" -c "import pytrec_eval" 2>/dev/null; then
        echo "❌ The metric engine is missing. It is an EVAL-ONLY dependency, kept out of"
        echo "   requirements.txt and the published images for licence reasons:"
        echo "   ${RAG_PYTHON} -m pip install -r backend/requirements-eval.txt"
        exit 1
    fi

    # Assigned, not defaulted: opentr.sh has already loaded .env, whose hosts
    # are docker-network names (`postgres`, `opensearch`). The harness runs on
    # the HOST, against published ports, so those names do not resolve.
    RAG_HOST="${OT_EVAL_HOST:-localhost}"
    export POSTGRES_HOST="$RAG_HOST"
    export OPENSEARCH_HOST="$RAG_HOST"
    export MINIO_HOST="$RAG_HOST"
    export REDIS_HOST="$RAG_HOST"
    export POSTGRES_PORT=$((5176 + RAG_PORT_OFFSET))
    export REDIS_PORT=$((5177 + RAG_PORT_OFFSET))
    export MINIO_PORT=$((5178 + RAG_PORT_OFFSET))
    export OPENSEARCH_PORT=$((5180 + RAG_PORT_OFFSET))

    echo "🔎 RAG retrieval benchmark (#403 Stage 1)"
    [[ -n "$RAG_FRESH_NAME" ]] && echo "   Deployment: otfresh-${RAG_FRESH_NAME} (offset +${RAG_PORT_OFFSET})"
    echo "   OpenSearch: ${OPENSEARCH_HOST}:${OPENSEARCH_PORT}   Postgres: ${POSTGRES_HOST}:${POSTGRES_PORT}"
    echo "   No GPU, no ASR, no LLM — retrieval only (D6)."
    echo ""
    # Exit with the harness's own status. opentr.sh ends in `exit 0`, so a
    # bench arm that just runs a command reports success however it failed —
    # and this one is meant to be usable as a gate.
    "$RAG_PYTHON" scripts/bench/benchmark_rag.py "${RAG_ARGS[@]}"
    exit $?
}
