#!/usr/bin/env bash
# Docs shots group "share": two seeded users and one group, so the sharing pages have members.
# Shots: sharing-groups, sharing-shared-collection, sharing-shared-speakers, sharing-shared-prompts.
#
# Setup creates users "Avery Docs" and "Jordan Docs" (random passwords, never printed) through the
# admin API, a group "Docs team" with both as members, and shares one demo-bundle collection and
# one summary prompt with the group when DOCS_SHARE_COLLECTION_UUID / DOCS_SHARE_PROMPT_UUID are set.
# --undo deletes the group and both users (their shares go with them).
# Usage: share.sh [--undo] [--dry-run]
GROUP=share
set -euo pipefail
# shellcheck source=_common.sh
source "$(dirname "${BASH_SOURCE[0]}")/_common.sh"

random_password() { python3 -c 'import secrets; print("Dx1!" + secrets.token_urlsafe(18))'; }

setup() {
    require_fresh_stack
    api_login
    local group_uuid
    group_uuid=$(api POST /groups '{"name":"Docs team","description":"Shared work for the documentation shots"}' | jget uuid)
    state_add "group=$group_uuid"
    local who email user_uuid password
    for who in "Avery Docs:avery" "Jordan Docs:jordan"; do
        email="${who#*:}@docs.example.com"
        password='<random>'
        [ "$DRY" = 1 ] || password=$(random_password)
        user_uuid=$(api POST /admin/users "{\"email\":\"$email\",\"full_name\":\"${who%%:*}\",\"password\":\"$password\",\"role\":\"user\"}" | jget uuid)
        state_add "user=$user_uuid"
        api POST "/groups/$group_uuid/members" "{\"user_uuid\":\"$user_uuid\",\"role\":\"member\"}" >/dev/null
    done
    if [ -n "${DOCS_SHARE_COLLECTION_UUID:-}" ] || [ "$DRY" = 1 ]; then
        api POST "/collections/${DOCS_SHARE_COLLECTION_UUID:-<collection uuid>}/shares" "{\"target_type\":\"group\",\"target_uuid\":\"$group_uuid\",\"permission\":\"viewer\"}" >/dev/null
    fi
    if [ -n "${DOCS_SHARE_PROMPT_UUID:-}" ] || [ "$DRY" = 1 ]; then
        api POST "/prompts/shared/${DOCS_SHARE_PROMPT_UUID:-<prompt uuid>}/toggle" >/dev/null
        state_add "prompt=${DOCS_SHARE_PROMPT_UUID:-}"
    fi
}

undo() {
    require_fresh_stack
    api_login
    local p g u
    for p in $(state_lines prompt); do [ -z "$p" ] || api POST "/prompts/shared/$p/toggle" >/dev/null || true; done
    for g in $(state_lines group); do api DELETE "/groups/$g" >/dev/null || true; done
    for u in $(state_lines user); do api DELETE "/admin/users/$u" >/dev/null || true; done
    state_clear
}

main
