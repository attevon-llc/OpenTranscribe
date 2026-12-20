#!/usr/bin/env bash
# The --with-* overlay table (files read from deploy/compose/overlays.tsv) and the nginx and PKI
# overlays of opentr.sh.
# Sourced by opentr.sh, never run on its own.

# The overlay table: deploy/compose/overlays.tsv names every compose overlay once (decision D2
# item 8; columns flag, file, kind, modes, shipped), and this script reads each overlay's file
# from it at run time, so a row change is a chain change. The `flag` column holds one or more
# selectors separated by `|`; the first row holding the selector (and, when a mode is given,
# listing that mode) wins.
OVERLAY_TSV="deploy/compose/overlays.tsv"

# Usage: overlay_tsv_file <selector> [mode]  -> the file of the first matching row, or nothing
overlay_tsv_file() {
    [ -f "$OVERLAY_TSV" ] || return 0
    awk -F'\t' -v sel="$1" -v mode="${2:-}" '
        NR > 1 {
            n = split($1, selectors, "|")
            for (i = 1; i <= n; i++) {
                if (selectors[i] == sel && (mode == "" || index("," $4 ",", "," mode ","))) {
                    print $2
                    exit
                }
            }
        }' "$OVERLAY_TSV"
}

# Usage: overlay_file_or_die <var> <selector> [mode]  -> sets <var> to the row's file.
# A missing table or row is a broken checkout, not an optional overlay: stop with the cause.
overlay_file_or_die() {
    local found
    found="$(overlay_tsv_file "$2" "${3:-}")"
    if [ -z "$found" ]; then
        if [ -f "$OVERLAY_TSV" ]; then
            echo "❌ $OVERLAY_TSV has no row for '$2'${3:+ in mode $3}" >&2
        else
            echo "❌ $OVERLAY_TSV not found: opentr.sh reads the compose overlay chain from it" >&2
        fi
        exit 2
    fi
    printf -v "$1" '%s' "$found"
}

# Flag variable -> the selector its row carries in the table, and the key of overlay_banner's
# case, for the plain "append -f <file>" --with-* overlays. Read by start_app
# (add_flag_overlay) and by the --fresh aux recording (overlay_file_for), so the two cannot
# drift. Columns: flag-var|selector|banner. Not here: pki (a computed overlay) and
# watch/backup/scratch-tmpfs (host-dir side effects; fact-checked as exempt by
# test_opentr_fresh_aux_isolation).
OVERLAY_TABLE=(
    "WITH_KEYCLOAK_TEST_FLAG|--with-keycloak-test|keycloak"
    "WITH_AUTHENTIK_TEST_FLAG|--with-authentik-test|authentik"
    "WITH_LDAP_TEST_FLAG|--with-ldap-test|ldap"
    "WITH_MOCK_LLM_FLAG|--with-mock-llm|mock_llm"
    "WITH_MOCK_ASR_FLAG|--with-mock-asr|mock_asr"
    "WITH_SMB_TEST_FLAG|--with-smb-test|smb"
    "WITH_MONITORING_FLAG|--with-monitoring|monitoring"
    "WITH_LLM_TEST_FLAG|--with-llm-test|llm_test"
    "WITH_EMBEDDINGS_FLAG|--with-embeddings|embeddings"
)

# Usage: overlay_field <flag-var> <2|3>  -> the row's selector (2) or banner key (3)
overlay_field() {
    local row
    for row in "${OVERLAY_TABLE[@]}"; do
        [ "${row%%|*}" = "$1" ] && {
            echo "$row" | cut -d'|' -f"$2"
            return
        }
    done
}
overlay_file_for() { overlay_tsv_file "$(overlay_field "$1" 2)"; }

overlay_banner() {
    case "$1" in
        mock_llm)
            echo "🤖 Adding mock LLM provider (deploy/compose/dev/docker-compose.mock-llm.yml)"
            echo "   From containers: http://mock-llm:5199/v1   From host: http://localhost:${MOCK_LLM_PORT:-5199}/v1"
            echo "   Models: mock-gpt (normal) mock-echo mock-empty mock-error mock-slow"
            ;;
        mock_asr)
            echo "🤖 Adding mock cloud ASR provider (deploy/compose/dev/docker-compose.mock-asr.yml)"
            echo "   From containers: http://mock-asr:5198   From host: http://localhost:${MOCK_ASR_PORT:-5198}"
            echo "   Scenarios: ok (default) error malformed upload-reject"
            ;;
        embeddings) embeddings_banner ;;
        llm_test)
            echo "🧠 Adding real LLM test provider (deploy/compose/dev/docker-compose.llm-test.yml)"
            echo "   vLLM — from containers: http://llm-test-vllm:8000/v1   from host: http://localhost:${LLM_TEST_PORT:-5195}/v1"
            echo "   Model: ${LLM_TEST_SERVED_NAME:-gemma-4-e4b}   GPU: ${LLM_TEST_GPU_DEVICE_ID:-2}"
            echo "   Ollama alternative (not auto-started): docker compose ... --profile ollama up -d llm-test-ollama"
            ;;
        ldap)
            echo "🔐 Adding LDAP test container (deploy/compose/dev/docker-compose.ldap-test.yml + deploy/compose/dev/docker-compose.ldap-test-trust.yml)"
            echo "   LDAPS: localhost:${LDAP_TEST_LDAPS_PORT:-6360}  (from containers: ldaps://lldap-test:6360)"
            echo "   Backend CA file (set as ldap_ca_cert_file): /etc/opentranscribe/ldap-test-ca.crt"
            echo "   Plain LDAP (host-side seeding only; the backend refuses it): localhost:${LDAP_TEST_PORT:-3890}"
            echo "   Web UI: http://localhost:${LDAP_TEST_UI_PORT:-17170}"
            ;;
        keycloak)
            echo "🔐 Adding Keycloak test container (deploy/compose/dev/docker-compose.keycloak.yml)"
            echo "   Keycloak URL: http://localhost:${KEYCLOAK_PORT:-8180}"
            echo "   Admin credentials: admin / admin"
            ;;
        authentik)
            echo "🔐 Adding Authentik test container (deploy/compose/dev/docker-compose.authentik.yml)"
            echo "   Authentik URL: http://localhost:${AUTHENTIK_PORT:-9022}"
            # Only the shipped default is shown; a password the operator configured is never echoed.
            if [ -n "${AUTHENTIK_BOOTSTRAP_PASSWORD:-}" ]; then
                echo "   Bootstrap credentials: ${AUTHENTIK_BOOTSTRAP_EMAIL:-admin@example.com} / (AUTHENTIK_BOOTSTRAP_PASSWORD from your environment)"
            else
                echo "   Bootstrap credentials: ${AUTHENTIK_BOOTSTRAP_EMAIL:-admin@example.com} / admin_password"
            fi
            ;;
        smb)
            echo "🗄️  Adding SMB test container (deploy/compose/dev/docker-compose.smb-test.yml)"
            echo "   SMB share: smb://localhost:${SMB_TEST_PORT:-4450}/media  (testuser / testpass)"
            ;;
        monitoring)
            echo "📈 Adding Monitoring overlay (deploy/compose/services/docker-compose.monitoring.yml)"
            echo "   Prometheus: http://localhost:${PROMETHEUS_PORT:-5186}"
            echo "   Grafana:    http://localhost:${GRAFANA_PORT:-5185}  (admin / \$GRAFANA_PASSWORD, default admin)"
            echo "   Alertmanager: http://localhost:${ALERTMANAGER_PORT:-5188}  (webhook token: ALERTMANAGER_WEBHOOK_TOKEN)"
            ;;
    esac
}

# Append a table overlay to $COMPOSE_FILES when its flag is set. Call order at the call
# site IS the compose chain order. Usage: add_flag_overlay <flag-var>
add_flag_overlay() {
    [ -n "${!1:-}" ] || return 0
    local file
    overlay_file_or_die file "$(overlay_field "$1" 2)"
    if [ -f "$file" ]; then
        COMPOSE_FILES="$COMPOSE_FILES -f $file"
        overlay_banner "$(overlay_field "$1" 3)"
    else
        echo "⚠️  --with-$(echo "${1#WITH_}" | sed 's/_FLAG$//' | tr 'A-Z_' 'a-z-') specified but $file not found"
    fi
}

# HTTPS overlay when NGINX_SERVER_NAME is set (production only; dev's Vite needs no proxy).
# Shared by start_app and reset_and_init. Appends to COMPOSE_FILES in the calling shell.
add_nginx_overlay() {
    if [ -n "$NGINX_SERVER_NAME" ] && [ "$ENVIRONMENT" = "prod" ]; then
        local nginx_file
        overlay_file_or_die nginx_file env:NGINX_SERVER_NAME prod
        if [ -f "$nginx_file" ]; then
            # Check for SSL certificates
            CERT_FILE="${NGINX_CERT_FILE:-./nginx/ssl/server.crt}"
            KEY_FILE="${NGINX_CERT_KEY:-./nginx/ssl/server.key}"

            if [ ! -f "$CERT_FILE" ] || [ ! -f "$KEY_FILE" ]; then
                echo ""
                echo "⚠️  SSL certificates not found!"
                echo "   Expected: $CERT_FILE and $KEY_FILE"
                echo ""
                echo "   Generate certificates with:"
                echo "   ./scripts/ops/generate-ssl-cert.sh $NGINX_SERVER_NAME --auto-ip"
                echo ""
                echo "   Or disable NGINX by commenting out NGINX_SERVER_NAME in .env"
                exit 1
            fi

            COMPOSE_FILES="$COMPOSE_FILES -f $nginx_file"
            # nginx is the front door, so the frontend's plain-HTTP port defaults to loopback
            # (issue #1332); FRONTEND_BIND_HOST from .env (sourced at startup) still wins. Mirrors
            # opentranscribe.sh's pin_frontend_bind_host.
            export FRONTEND_BIND_HOST="${FRONTEND_BIND_HOST:-127.0.0.1}"
            echo "🔒 Adding NGINX reverse proxy (HTTPS enabled)"
            echo "   Server name: $NGINX_SERVER_NAME"
            echo "   Access URL: https://$NGINX_SERVER_NAME"
        else
            echo "⚠️  NGINX_SERVER_NAME is set but $nginx_file not found"
        fi
    elif [ -n "$NGINX_SERVER_NAME" ] && [ "$ENVIRONMENT" = "dev" ]; then
        echo "ℹ️  NGINX_SERVER_NAME is set but skipped in dev mode (Vite serves frontend directly)"
    fi
}

# Append the PKI/mTLS overlay to $COMPOSE_FILES if --with-pki was passed.
# Replaces two ~25-line blocks that used to be duplicated verbatim in
# start_app() and reset() (issue: PKI test-env injection design doc).
#
# Dev vs prod: deploy/compose/dev/docker-compose.pki-dev.yml swaps in a Dockerfile.prod nginx in
# front of the bind-mounted dev backend (real mTLS, no image rebuild needed for
# a backend fix); deploy/compose/docker-compose.pki.yml is the prod/nginx overlay. Either way
# deploy/compose/dev/docker-compose.dev.yml / deploy/compose/docker-compose.prod.yml must already be in
# $COMPOSE_FILES — start_app()/reset() add PKI after that base chain.
#
# Certificate generation and the test-env fragment are delegated to
# scripts/ops/pki/generate-test-env.sh, which is the ONLY thing that decides
# whether certs need (re)issuing — see that script's header. This function
# never opens .env; PKI_HTTPS_PORT/PKI_HTTP_PORT are read from whatever the
# shell already has (a fresh deployment will have offset them beforehand).
add_pki_overlay() {
    if [ -z "$WITH_PKI_FLAG" ]; then
        return
    fi

    local pki_compose_file pki_certs_file
    overlay_file_or_die pki_compose_file --with-pki "$ENVIRONMENT"
    overlay_file_or_die pki_certs_file --with-pki:certs "$ENVIRONMENT"

    if [ ! -f "$pki_compose_file" ]; then
        echo "⚠️  --with-pki specified but $pki_compose_file not found"
        return
    fi

    # --dry-run writes nothing: skip generating; the overlay is still listed in the chain.
    if [ -z "$DRY_RUN_FLAG" ]; then
        if ! ./scripts/ops/pki/generate-test-env.sh --quiet \
            --https-port "${PKI_HTTPS_PORT:-5182}" --http-port "${PKI_HTTP_PORT:-5187}"; then
            echo "❌ Failed to generate PKI test env (scripts/ops/pki/generate-test-env.sh)"
            exit 1
        fi
        set -a
        # Generated just above by generate-test-env.sh, so ShellCheck cannot follow it (wiki SC1091).
        # shellcheck source=/dev/null
        source scripts/ops/pki/test-certs/pki-test.env
        set +a
    fi

    COMPOSE_FILES="$COMPOSE_FILES -f $pki_compose_file -f $pki_certs_file -f scripts/ops/pki/test-certs/pki-test.compose.yml"
    echo "🔐 Adding PKI authentication overlay ($pki_compose_file + generated test-env fragment)"
    echo "   Access URL: ${PKI_E2E_URL:-https://localhost:${PKI_HTTPS_PORT:-5182}}"
    echo "   Import client certificate from: scripts/ops/pki/test-certs/clients/"
    if [ "$ENVIRONMENT" = "dev" ]; then
        echo "   ℹ️  Dev PKI frontend is a BUILT image — a *frontend* change still needs"
        echo "      ./opentr.sh rebuild-frontend. Only the backend hot-reloads."
    fi
}

# The overlays start_app and reset_and_init both add after the mode overlays, in chain order:
# NAS storage, the database role split, nginx, lite/demo, PKI, the mock providers, the scratch
# tmpfs, the engine, the LLM test provider and the embeddings sidecars. One body, so the two
# commands cannot drift (they had, flag by flag, before the option parser was shared).
add_shared_stack_overlays() {
    if [ -n "$NAS_FLAG" ]; then
        local nas_file
        overlay_file_or_die nas_file --nas
        if [ -f "$nas_file" ]; then
            # Validate required directories exist
            NAS_PATH="${MINIO_NAS_PATH:-/mnt/nas/opentranscribe-minio}"
            PG_PATH="${POSTGRES_DATA_PATH:-/mnt/nvm/opentranscribe/pg}"
            OS_PATH="${OPENSEARCH_DATA_PATH:-/mnt/nvm/opentranscribe/os}"

            # Create directories if they don't exist
            [ -n "$DRY_RUN_FLAG" ] || mkdir -p "$NAS_PATH" "$PG_PATH" "$OS_PATH" 2>/dev/null || true

            # Check mount points are accessible
            if [ -z "$DRY_RUN_FLAG" ] && [ ! -d "$NAS_PATH" ]; then
                echo "❌ NAS path not accessible: $NAS_PATH"
                echo "   Ensure NAS is mounted and set MINIO_NAS_PATH in .env"
                exit 1
            fi

            COMPOSE_FILES="$COMPOSE_FILES -f $nas_file"
            echo "💾 Adding custom storage overlay ($nas_file)"
            echo "   MinIO media:  $NAS_PATH"
            echo "   PostgreSQL:   $PG_PATH"
            echo "   OpenSearch:   $OS_PATH"
        else
            echo "⚠️  --nas specified but $nas_file not found"
        fi
    fi

    # Optional database role split: auto-load when POSTGRES_APP_USER is set (.env or shell).
    if [ -n "${POSTGRES_APP_USER:-}" ] && [ -f "deploy/compose/docker-compose.db-roles.yml" ]; then
        COMPOSE_FILES="$COMPOSE_FILES -f deploy/compose/docker-compose.db-roles.yml"
        echo "🔒 DB role split overlay AUTO-LOADED (POSTGRES_APP_USER is set; workers run without owner credentials)"
    fi

    add_nginx_overlay

    add_lite_and_demo_overlays "$LITE_FLAG" "$DEMO_FLAG"

    # Add PKI overlay if requested (dev routes to deploy/compose/dev/docker-compose.pki-dev.yml,
    # prod to deploy/compose/docker-compose.pki.yml; cert generation + the test-env fragment
    # are handled inside add_pki_overlay -> scripts/ops/pki/generate-test-env.sh)
    add_pki_overlay

    add_flag_overlay WITH_MOCK_LLM_FLAG

    add_flag_overlay WITH_MOCK_ASR_FLAG

    # Add the opt-in tmpfs override for the pipeline_scratch handoff volume if requested
    # (issue #661 E5). No isolation dispatch needed: the overlay declares neither `ports:`
    # nor `container_name:`, only a driver override for the already project-namespaced
    # `pipeline_scratch` volume — see the --fresh aux-isolation exemption comment in
    # backend/tests/unit/tooling/test_opentr_fresh_aux_isolation.py.
    if [ -n "$WITH_SCRATCH_TMPFS_FLAG" ]; then
        if [ -f "deploy/compose/docker-compose.scratch-tmpfs.yml" ]; then
            COMPOSE_FILES="$COMPOSE_FILES -f deploy/compose/docker-compose.scratch-tmpfs.yml"
            echo "🧠 Adding RAM-backed scratch volume override (deploy/compose/docker-compose.scratch-tmpfs.yml)"
            echo "   pipeline_scratch is now tmpfs, size=${SCRATCH_TMPFS_SIZE:-2g}"
        else
            echo "⚠️  --with-scratch-tmpfs specified but deploy/compose/docker-compose.scratch-tmpfs.yml not found"
        fi
    fi

    # The engine (in docker-compose.yml): its card, secret, models directory and GPU file.
    # Shared with rebuild-backend.
    engine_configure

    add_flag_overlay WITH_LLM_TEST_FLAG
    add_flag_overlay WITH_EMBEDDINGS_FLAG
    embeddings_configure
}
