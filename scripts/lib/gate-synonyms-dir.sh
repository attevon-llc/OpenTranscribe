#!/bin/bash
#
# scripts/lib/gate-synonyms-dir.sh — which host directory the stack's OpenSearch reads its
# search synonyms from (#1076 SQ-L). Sourced by run-integration-tests.sh; installs no trap.
#
# WHY: tests/integration/test_synonyms_refresh_opensearch.py writes the rule file on the HOST
# side of OpenSearch's config/analysis bind. A --fresh stack binds its own .fresh/<name>/
# directory through a compose overlay (scripts/lib/fresh-synonyms.sh), not an env var, so the
# default $MODEL_CACHE_DIR/opensearch-synonyms would be another stack's rules and the test
# would skip. The mount on the running container is the one fact both stack kinds share.
#
#   gate_synonyms_env   prints SEARCH_SYNONYMS_HOST_DIR=<dir>, or nothing with a warning on
#                       stderr. An operator-exported SEARCH_SYNONYMS_HOST_DIR wins (prints
#                       nothing: the export already reaches the phase). Needs st_container.

gate_synonyms_env() {
    [ -z "${SEARCH_SYNONYMS_HOST_DIR:-}" ] || return 0
    local ctr dir=""
    if ctr="$(st_container opensearch)" && [ -n "$ctr" ]; then
        dir="$(docker inspect "$ctr" --format '{{range .Mounts}}{{if eq .Destination "/usr/share/opensearch/config/analysis"}}{{.Source}}{{end}}{{end}}' 2>/dev/null)" || dir=""
    fi
    if [ -n "$dir" ]; then
        printf 'SEARCH_SYNONYMS_HOST_DIR=%s\n' "$dir"
    else
        echo "⚠ could not read the stack's synonyms directory; the synonyms refresh test will skip" >&2
    fi
    return 0
}
