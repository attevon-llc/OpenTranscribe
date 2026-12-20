#!/usr/bin/env bash
# Docs shots group "watch": a watch source with import history, on the stack's own object store.
# Shot: watch-sources-history.
#
# Setup seeds a throwaway bucket with two neutral audio files through backend/tests/e2e/watch_seed.py
# (the one seeding script), using the stack's own MINIO_ROOT_USER / MINIO_ROOT_PASSWORD from the
# environment (never printed, never read from .env), then points a watch source at the bucket and
# waits for its first run. No outside account is involved.
# --undo runs watch_seed.py --remove, which deletes the imported files, the source and the bucket.
# Usage: watch.sh [--undo] [--dry-run]
GROUP=watch
set -euo pipefail
# shellcheck source=_common.sh
source "$(dirname "${BASH_SOURCE[0]}")/_common.sh"

SEED="$ROOT/backend/tests/e2e/watch_seed.py"
PY="$ROOT/backend/venv/bin/python"

seed_env() {
    # The seeder reaches the stack through E2E_BACKEND_URL and the host-published object-store port.
    export E2E_BACKEND_URL="${API_URL%/api}"
}

setup() {
    require_fresh_stack
    api_login
    [ "$DRY" = 1 ] || {
        [ -f "$SEED" ] || die "missing $SEED"
        seed_env
    }
    local bucket
    if [ "$DRY" = 1 ]; then
        echo "+ $PY $SEED --create   (prints the bucket name; MINIO_* credentials from the environment)"
        bucket='<bucket>'
    else
        bucket=$("$PY" "$SEED" --create | tail -n 1)
    fi
    state_add "bucket=$bucket"
    local src body
    if [ "$DRY" = 1 ]; then
        body='{"name":"Docs bucket","source_type":"s3","s3_endpoint_url":"http://minio:9000","s3_bucket_name":"<bucket>","s3_access_key_id":"<MINIO_ROOT_USER>","s3_secret_key":"<MINIO_ROOT_PASSWORD>","s3_use_ssl":false}'
    else
        body=$(python3 -c 'import json,os,sys; print(json.dumps({"name": "Docs bucket", "source_type": "s3", "s3_endpoint_url": "http://minio:9000", "s3_bucket_name": sys.argv[1], "s3_region": "us-east-1", "s3_access_key_id": os.environ.get("MINIO_ROOT_USER", "minioadmin"), "s3_secret_key": os.environ["MINIO_ROOT_PASSWORD"], "s3_use_ssl": False}))' "$bucket") ||
            die "MINIO_ROOT_PASSWORD is not set in the environment"
    fi
    src=$(api POST /watch-sources "$body" | jget uuid)
    state_add "source=$src"
    api POST "/watch-sources/$src/scan" >/dev/null
    say "wait for the scan to import both files"
    if [ "$DRY" = 1 ]; then
        echo "+ poll GET \$API_URL/watch-sources/$src/files until both files are imported (max 300 s)"
        return
    fi
    local _
    for _ in $(seq 1 60); do
        if api GET "/watch-sources/$src/files?limit=50" | python3 -c 'import json,sys; sys.exit(0 if sum(f["status"] == "imported" for f in json.load(sys.stdin)["files"]) >= 2 else 1)'; then
            return 0
        fi
        sleep 5
    done
    die "the watch source did not import both files in 300 s"
}

undo() {
    require_fresh_stack
    api_login
    local b
    for b in $(state_lines bucket); do
        if [ "$DRY" = 1 ]; then
            echo "+ E2E_BACKEND_URL=\$API_URL $PY $SEED --remove --bucket $b"
        else
            seed_env
            "$PY" "$SEED" --remove --bucket "$b"
        fi
    done
    state_clear
}

main
