#!/bin/bash
# Start a fresh --with-pki stack once more when its PKI_TRUSTED_PROXIES was the fallback (sourced, never run).
#
# A --with-pki start derives PKI_TRUSTED_PROXIES from the compose project's docker network
# (scripts/ops/pki/generate-test-env.sh), but a fresh project's network exists only once `up` has run,
# so its first start falls back to 172.16.0.0/12; when the daemon placed the network outside that pool
# the backend then refuses every header-sourced cert ("no configured trusted proxy can vouch").
# docs-site/docs/authentication/pki.md's remedy is "start once more so the network exists": this does
# exactly that, and only when the derived value differs from the one the stack started with.
#
# Callers: scripts/ops/pki/run-pki-e2e-leg.sh (leg 3-pki) and scripts/release-tests/isolated-prod-env.sh.
# Needs scripts/lib/log.sh sourced, and the working directory to be the checkout the stack started from.
#
#   pki_settle_trust <compose project> <start command...>    0 settled · 1 could not settle

pki_settle_trust() {
    local project="$1" want have
    shift
    want="$(COMPOSE_PROJECT_NAME="$project" ./scripts/ops/pki/generate-test-env.sh \
        --print-trusted-proxies 2>/dev/null)" || {
            log_error "could not derive PKI trusted proxies"; return 1
        }
    have="$(sed -n 's/^PKI_TRUSTED_PROXIES=//p' scripts/ops/pki/test-certs/pki-test.env 2>/dev/null | tail -1)" || have=""
    # The fragment single-quotes every value (generate-test-env.sh _env_kv).
    have="${have#\'}"
    have="${have%\'}"
    [[ -n "$want" ]] || {
        log_error "empty derived PKI trusted proxies"; return 1
    }
    [[ "$want" == "$have" ]] && return 0
    echo "PKI trusted proxies were '$have', the project network gives '$want': starting once more"
    "$@" || {
        log_error "restart failed: $*"; return 1
    }
}
