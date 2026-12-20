#!/bin/bash
# Shared helpers for the release-test scenarios' generated .env files.
# test-upgrade.sh writes the .env itself and embeds et_service_credentials; isolated-prod-env.sh builds its
# production .env with et_write_prod_env (the one generator the smoke legs on built images reuse).

set -euo pipefail

et_rand_hex() {
    # 32 random hex chars
    if command -v openssl >/dev/null 2>&1; then
        openssl rand -hex "${1:-32}"
    else
        python3 -c "import secrets; print(secrets.token_hex($1))" "${1:-32}"
    fi
}

# Production startup checks (startup_validation.py) refuse an unset/default FLOWER_PASSWORD and
# bundled MinIO without KMS auto-encryption, so every rehearsal .env that runs hardened must
# carry both, like a real install. Emits .env lines; the KMS key is generated per run.
et_service_credentials() {
    echo "FLOWER_PASSWORD=$(et_rand_hex 16)"
    echo "MINIO_KMS_SECRET_KEY=opentranscribe-key:$(python3 -c 'import base64,os;print(base64.b64encode(os.urandom(32)).decode())')"
    echo "MINIO_KMS_AUTO_ENCRYPTION=on"
}

# et_set_env FILE KEY VALUE: replace an active or commented `KEY=` line, else append.
et_set_env() {
    local file="$1" key="$2" value="$3"
    if grep -qE "^#? *${key}=" "$file"; then
        python3 - "$file" "$key" "$value" <<'PY'
import re, sys
path, key, value = sys.argv[1:4]
lines = open(path).read().splitlines()
done = False
for i, line in enumerate(lines):
    if not done and re.match(rf"^#? *{re.escape(key)}=", line):
        lines[i] = f"{key}={value}"; done = True
open(path, "w").write("\n".join(lines) + "\n")
PY
    else
        echo "${key}=${value}" >>"$file"
    fi
}

# et_write_prod_env EXAMPLE DEST: DEST is EXAMPLE with every secret the hardened backend refuses to boot
# without (backend/app/core/startup_validation.py) replaced by a fresh strong random value, and
# ENVIRONMENT=production. Container values arrive only through `env_file: .env`, which no shell export
# overrides, so a prod-chain stack needs a .env of its own: never the operator's. Values are never printed.
et_write_prod_env() {
    local example="$1" dest="$2" key line
    cp "$example" "$dest" && chmod 600 "$dest"
    while IFS= read -r key; do
        et_set_env "$dest" "$key" "$(et_rand_hex 24)"
    done < <(grep -E '^[A-Z_]+=CHANGE_ME' "$dest" | cut -d= -f1)
    # Split on the FIRST '=' by expansion: `IFS='=' read k v` drops a trailing '=' from v,
    # which strips the base64 padding off MINIO_KMS_SECRET_KEY and MinIO refuses to start.
    while IFS= read -r line; do
        et_set_env "$dest" "${line%%=*}" "${line#*=}"
    done < <(et_service_credentials)
    et_set_env "$dest" OPENSEARCH_ADMIN_PASSWORD "Ot-$(et_rand_hex 12)-aA1!"
    et_set_env "$dest" ENVIRONMENT production
}
