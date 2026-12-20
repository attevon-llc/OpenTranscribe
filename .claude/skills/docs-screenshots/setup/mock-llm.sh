#!/usr/bin/env bash
# Docs shots group "llm": a mock LLM provider so summaries and chat render with stable text.
# Shots: transcript-ai-summary, ai-summary-sections, chat-conversation-citations,
# chat-projects-sidebar, chat-sources-panel.
#
# Needs a capture stack started with the mock overlay:
#   ./opentr.sh start dev --fresh docs --with-mock-llm
# Setup selects the mock provider (OpenAI-compatible, http://mock-llm:5199/v1) through the settings
# API: mock-gpt for chat, mock-summary-json for summaries. Summaries are triggered only for the
# recordings shown (DOCS_SHOT_FILE_UUIDS, space separated; default the first three files).
# --undo deletes the summaries it made, the task assignments and both connections.
# Usage: mock-llm.sh [--undo] [--dry-run]
GROUP=llm
set -euo pipefail
# shellcheck source=_common.sh
source "$(dirname "${BASH_SOURCE[0]}")/_common.sh"

MOCK_URL=http://mock-llm:5199/v1

setup() {
    require_fresh_stack
    if [ "$DRY" = 1 ]; then
        echo "+ docker ps -q --filter label=com.docker.compose.project=$PROJECT --filter label=com.docker.compose.service=mock-llm (must exist: the stack needs --with-mock-llm)"
    else
        [ -n "$(service_container mock-llm)" ] || die "$PROJECT was not started with --with-mock-llm"
    fi
    api_login
    local conn
    for pair in "chat:mock-gpt" "summary:mock-summary-json"; do
        local task=${pair%%:*} model=${pair#*:} uuid
        conn=$(api POST /llm-settings "{\"name\":\"Docs mock $task\",\"provider\":\"openai\",\"model_name\":\"$model\",\"base_url\":\"$MOCK_URL\",\"api_key\":\"mock\",\"max_tokens\":32768,\"is_active\":$([ "$task" = chat ] && echo true || echo false)}")
        uuid=$(echo "$conn" | jget uuid)
        state_add "config=$uuid"
        api PUT "/llm-settings/task-assignments/$task" "{\"llm_config_uuid\":\"$uuid\"}" >/dev/null
        state_add "task=$task"
    done
    local files=${DOCS_SHOT_FILE_UUIDS:-}
    if [ -z "$files" ] && [ "$DRY" != 1 ]; then
        files=$(api GET "/files?limit=3" | python3 -c 'import json,sys; d=json.load(sys.stdin); d=d.get("items", d.get("files", [])) if isinstance(d, dict) else d; print(" ".join(str(f["uuid"]) for f in d[:3]))')
    fi
    for f in ${files:-"<file uuid>"}; do
        api POST "/files/$f/summarize" '{"force_regenerate":true}' >/dev/null
        state_add "summary=$f"
    done
}

undo() {
    require_fresh_stack
    api_login
    local f t c
    for f in $(state_lines summary); do api DELETE "/files/$f/summary" >/dev/null || true; done
    for t in $(state_lines task); do api PUT "/llm-settings/task-assignments/$t" '{"llm_config_uuid":null}' >/dev/null || true; done
    for c in $(state_lines config); do api DELETE "/llm-settings/config/$c" >/dev/null || true; done
    state_clear
}

main
