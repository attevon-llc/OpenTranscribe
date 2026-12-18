#!/usr/bin/env bash
# Guards opentr.sh runs before it starts a stack: the watch-folder chown, the compose project
# name, the port preflight and the live-data markers.
# Sourced by opentr.sh, never run on its own.

# Hand the --with-watch folder to the container user. WATCH_HOST_PATH comes from the
# operator's environment and the chown is recursive, so a mistyped value (`/`, `$HOME`,
# `/mnt`) would re-own a whole tree. Refuse anything that resolves to the filesystem root,
# $HOME, or a top-level directory; the folder must sit at least two levels deep.
chown_watch_folder() {
    local dir="$1" real
    real="$(cd "$dir" 2>/dev/null && pwd -P)" || return 0
    if [ -z "$real" ] || [ "$real" = "/" ] || [ "$real" = "${HOME:-/}" ] || [[ "${real#/}" != */* ]]; then
        echo "⚠️  Not changing ownership of WATCH_HOST_PATH='$dir' (resolves to '$real'): too broad." >&2
        echo "   Point WATCH_HOST_PATH at a dedicated folder, e.g. ./watch." >&2
        return 0
    fi
    chown -R "${CONTAINER_UID_GID:-1000:999}" "$real" 2>/dev/null || true
}

# The compose project THIS invocation will use -- exactly what compose itself resolves:
# an explicit COMPOSE_PROJECT_NAME, else the directory basename.
#
# ⚠️ THERE IS EXACTLY ONE RIGHT ANSWER HERE, AND IT IS NOT "any project we might be".
# A tempting generalisation -- also accept `opentranscribe`, since that is what the
# installer names its stack -- was tried on 2026-09-08 and is WRONG, because the release
# REHEARSAL stacks deliberately run under that same stock name on the standard ports
# (scripts/CLAUDE.md: "they bind the standard 5173-5180 ports under the stock
# opentranscribe-* names ... by design"). Treating a leftover rehearsal stack as "ours,
# a re-up in place" waves the port preflight through, and `compose up` then dies on the
# first hard-coded container_name:
#     Conflict. The container name "/opentranscribe-opensearch" is already in use
# -- precisely the part-way-through startup failure the preflight exists to prevent.
# A leftover rehearsal stack is NOT this deployment, however similar its containers look.
#
# `ot_stop`'s OPENTR_STOP_PROJECT_LABEL/_ALT pair answers a DIFFERENT question -- "clean
# up anything of ours, including a leftover rehearsal stack" -- and must stay two-valued.
# ⚠️ The derived name must be NORMALISED, because compose normalises it and we are trying to
# match compose's own labels. compose-go's NormalizeProjectName lowercases, keeps only
# [a-z0-9_-], and strips leading separators. Echoing the raw basename was wrong for the single
# most common case there is: `git clone` of this repo makes a directory named with capitals, so
# compose labels every container with the lowercased form while this returned the raw one, and
# every `--filter label=com.docker.compose.project=$(ot_compose_project)` matched NOTHING. The
# port preflight would then see no container of ours and refuse every re-up in place.
#
# Invisible on a checkout whose directory is already lowercase -- which this machine's is,
# which is why it took CI (whose checkout is not) to catch it. Normalising an explicit
# COMPOSE_PROJECT_NAME too is deliberate: compose does that as well, so echoing it raw would
# reintroduce the same mismatch by the other route.
ot_compose_project() {
    local s="${COMPOSE_PROJECT_NAME:-${PWD##*/}}"
    s="${s,,}"
    s="${s//[^a-z0-9_-]/}"
    while [ -n "$s" ]; do
        case "$s" in
            [-_]*) s="${s#?}" ;;
            *) break ;;
        esac
    done
    echo "$s"
}

# Return 0 when host port $1 is published by a container belonging to THIS deployment
# (ot_compose_project), 1 otherwise -- including when nothing published it at all
# (a non-Docker listener is by definition not ours).
#
# ⚠️ THE EXEMPTION MUST BE PER PORT. It used to be all-or-nothing: if any container of
# ours was running, EVERY bound port counted as a re-up in place. Measured 2026-09-08 --
# the live stack holds 5173-5183 and an UNRELATED container held 9000, which the
# keycloak-test overlay's STEP_CA_PORT defaults to. The coarse exemption waives 9000
# along with our own ports, and `compose up` then aborts part way through on that bind
# error and strands services in `Created`: the #553 failure, reached through the code
# written to prevent it.
#
# ⚠️ NOT `docker ps | grep -q` -- see docker_runtime_has_nvidia's header. Captured first,
# so there is no pipe for the reader to close early and no SIGPIPE to invert the answer.
ot_port_holder_is_ours() {
    local port="$1" listing name ports holder="" label
    # ⚠️ NO PIPES anywhere in here, deliberately. Every reader that could sit downstream of
    # `docker ps`/`docker inspect` -- grep -q, head -1, cut | head -- exits before EOF, and
    # an external binary that queries a daemon has RPC-length gaps between its writes, so
    # SIGPIPE turns a match into a non-match under `set -o pipefail`. Here that inversion
    # would report OUR OWN container as a foreign holder and refuse every re-up. Measured
    # rate for `docker info` on this host: ~1 in 250, i.e. exactly rare enough to be filed
    # as flakiness. Capture, then match in the shell.
    listing="$(docker ps --format '{{.Names}}\t{{.Ports}}' 2>/dev/null)"
    while IFS=$'\t' read -r name ports; do
        [ -n "$name" ] || continue
        case "$ports" in
            *":${port}->"* | *".${port}->"*)
                holder="$name"; break
                ;;
        esac
    done <<<"$listing"
    # Nothing published it -- a non-Docker listener is by definition not ours.
    [ -n "$holder" ] || return 1
    label="$(docker inspect "$holder" \
        --format '{{index .Config.Labels "com.docker.compose.project"}}' 2>/dev/null)"
    [ -n "$label" ] || return 1
    [ "$label" = "$(ot_compose_project)" ]
}

# Return 0 if a TCP port is bound on localhost, 1 otherwise (bash /dev/tcp, no netstat/ss). $OT_PORT_PROBE, when set, is run as `$OT_PORT_PROBE <port>` instead, so tests need not depend on host ports.
fresh_port_in_use() {
    local port="$1"
    if [ -n "${OT_PORT_PROBE:-}" ]; then
        "${OT_PORT_PROBE:-}" "$port"; return
    fi
    (exec 3<>"/dev/tcp/127.0.0.1/${port}") 2>/dev/null && {
        exec 3>&- 3<&-; return 0
    }
    return 1
}

# Resolve the host ports a NON-fresh stack will publish and refuse to start when
# one is already taken by something that is not us.
#
# `--fresh` has had this check since #347 (see the block in the fresh branch
# below); the ordinary `start` path never had one, and the failure mode is bad
# out of proportion to the cause: `docker compose up` aborts PART WAY THROUGH on
# the bind error, leaving every service it had not reached yet in `Created` --
# frontend, all eight celery workers, flower, docs -- while postgres/redis/minio/
# backend are up, so the stack looks half-alive rather than failed. E2E then
# errors at fixture setup and every celery-backed test fails, which reads as
# application breakage. Observed with an unrelated project holding 5183
# (DOCS_PORT); it cost a full debugging cycle on a branch that was fine.
#
# `--wait` does not cover this, despite the comment at the `up` call: the bind
# fails before any health check runs.
#
# Re-upping the SAME project is not a conflict -- `compose up -d` recreating
# changed services is the normal way to apply a .env edit -- so a port held by
# our own compose project is allowed through, matching the fresh path's rule.
preflight_ports_or_die() {
    local entry var base port busy="" holder
    for entry in "$@"; do
        var="${entry%%=*}"
        base="${entry#*=}"
        port="${!var:-$base}"
        [[ "$port" =~ ^[0-9]+$ ]] || port="$base"
        if fresh_port_in_use "$port"; then
            # Held by one of OUR OWN containers? That is a re-up in place -- `compose up -d`
            # recreating changed services is the normal way to apply a .env edit, and it is
            # also how an aux overlay is added to a running stack. Held by anything else:
            # a real conflict. Decided PER PORT -- see ot_port_holder_is_ours.
            if ! ot_port_holder_is_ours "$port"; then
                busy="$busy $port"
            fi
        fi
    done
    [ -z "$busy" ] && return 0
    echo ""
    echo "❌ Cannot start: these host ports are already bound:${busy}"
    for port in $busy; do
        holder="$(docker ps --format '{{.Names}}\t{{.Ports}}' 2>/dev/null | grep -E "[:.]${port}->" | cut -f1 | head -1)"
        if [ -n "$holder" ]; then
            echo "   ${port}  held by container '${holder}'"
        else
            echo "   ${port}  held by a non-Docker process on the host"
            echo "        find it with:  lsof -iTCP:${port} -sTCP:LISTEN -P -n"
        fi
    done
    echo ""
    echo "   Free the port, or run an isolated stack beside it:"
    echo "     ./opentr.sh start dev --fresh <name> --port-offset 100"
    echo ""
    echo "   Refusing rather than letting 'compose up' abort part way through and"
    echo "   leave half the services in 'Created' (issue #553)."
    exit 1
}

# Compute the resolved live data paths (NAS overlay active or not) and print
# them. Shared by the `data-paths` subcommand and the guardrail marker writer.
# Sets globals: DP_NAS_ACTIVE, DP_NAS_PATH, DP_PG_PATH, DP_OS_PATH.
resolve_data_paths() {
    DP_NAS_PATH="${MINIO_NAS_PATH:-}"
    DP_PG_PATH="${POSTGRES_DATA_PATH:-}"
    DP_OS_PATH="${OPENSEARCH_DATA_PATH:-}"
    if [ -n "$DP_NAS_PATH" ] || [ -n "$DP_PG_PATH" ] || [ -n "$DP_OS_PATH" ]; then
        DP_NAS_ACTIVE="true"
    else
        # shellcheck disable=SC2034  # read by print_data_paths in opentr-fresh-ops.sh
        DP_NAS_ACTIVE="false"
    fi
}

# Best-effort write of a live-data marker into each bind data dir so humans AND
# cleanup agents can see the directory is in use before deleting it. Never fails
# startup — a read-only or missing dir is silently skipped.
#
# Note: the PostgreSQL data dir legitimately ends up WITHOUT a marker — postgres
# requires an empty dir at initdb and then owns it 0700 as uid 70, so the host
# user can't drop a file in it. That's fine: the data-loss incident this guards
# against was an `rm -rf` of the PARENT (/mnt/nvm/opentranscribe), and the parent
# (plus the os + minio dirs) IS marked below.
write_live_data_markers() {
    local marker=".opentranscribe-live-data"
    local content="LIVE DATA — bind-mounted into the OpenTranscribe stack. DO NOT delete or 'clean up'. Managed by opentr.sh. See ./opentr.sh data-paths."
    local dir
    # Mark the leaf bind dirs AND the PARENTS of the pg/os dirs: the 2026-06
    # data-loss incident was an `rm -rf` of the parent (/mnt/nvm/opentranscribe),
    # not the leaf dirs. (The postgres leaf dir silently fails — see note above.)
    for dir in "$MINIO_NAS_PATH" "$POSTGRES_DATA_PATH" "$OPENSEARCH_DATA_PATH" \
        "${POSTGRES_DATA_PATH:+$(dirname "$POSTGRES_DATA_PATH")}" \
        "${OPENSEARCH_DATA_PATH:+$(dirname "$OPENSEARCH_DATA_PATH")}"; do
        [ -z "$dir" ] && continue
        [ "$dir" = "/" ] && continue
        [ -d "$dir" ] || continue
        printf '%s\n' "$content" >"${dir}/${marker}" 2>/dev/null || true
    done
}
