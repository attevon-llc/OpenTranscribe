#!/bin/bash
# The search synonyms rule directory of a `--fresh` deployment (#1076 SQ-L; the #347 isolation class).
# Sourced by scripts/lib/fresh-prod.sh, which opentr.sh sources; never run on its own. opentr.sh is at
# its file-size cap, so its hooks are existing lines: `fresh_prod_dispatch` calls the prepare step and
# `fresh_destroy` calls the reclaim step.
#
# docker-compose.yml binds ${SEARCH_SYNONYMS_HOST_DIR:-<MODEL_CACHE_DIR>/opensearch-synonyms} read-write
# into `backend` (it writes the rule file) and read-only into OpenSearch. A host bind is not
# namespaced by the compose project, so a fresh stack that kept the default would edit the LIVE stack's
# synonyms. The default stack's directory is created and chowned to $CONTAINER_UID_GID with the rest of
# the model cache (scripts/common.sh, fix_model_cache_permissions); a fresh stack's is made here.

# The directory a deployment owns outright, under its `.fresh/<name>/` state.
fresh_synonyms_dir() {
  echo "${FRESH_OVERLAY_DIR}/$(fresh_sanitize_name "$1")/opensearch-synonyms"
}

# Create the directory with the container's owner BEFORE `compose up` and export it for compose.
# A missing bind source is created root-owned by dockerd, and the backend (appuser) cannot write it.
# Ownership reuses fresh_prepare_diar_native_models_dir (docker helper, then chown; never 1000:1000,
# CONTAINER_UID_GID defaults to 1000:999). A no-op for a non-fresh start; a --dry-run only exports
# the path (it must not change the checkout).
fresh_synonyms_prepare() {
  [ -n "${FRESH_FLAG:-}" ] || return 0
  local dir
  dir="$(fresh_synonyms_dir "$FRESH_NAME")"
  if [ -n "${DRY_RUN_FLAG:-}" ]; then
    SEARCH_SYNONYMS_HOST_DIR="$(pwd -P)/$dir"
  else
    fresh_prepare_diar_native_models_dir "$dir" || true
    SEARCH_SYNONYMS_HOST_DIR="$(cd "$dir" && pwd -P)"
  fi
  export SEARCH_SYNONYMS_HOST_DIR
}

# Remove the directory on fresh-destroy, then the deployment's `.fresh/<name>/` parent if nothing
# else is left in it (rmdir refuses a non-empty directory). The files were written by the container
# user, so a failed removal retries after a docker-helper chown, and a leftover is reported, never
# claimed as removed.
fresh_synonyms_reclaim() {
  local dir
  dir="$(fresh_synonyms_dir "$1")"
  if [ -d "$dir" ]; then
    rm -rf "$dir" 2>/dev/null || true
    if [ -d "$dir" ] && command -v docker &>/dev/null; then
      docker run --rm -v "$(cd "$dir" && pwd -P):/reclaim" busybox:latest \
        chown -R "$(id -u):$(id -g)" /reclaim >/dev/null 2>&1 || true
      rm -rf "$dir" 2>/dev/null || true
    fi
    if [ -d "$dir" ]; then
      echo "⚠️  Could not remove the fresh synonyms directory: $dir (remove it by hand)"
      return 0
    fi
  fi
  rmdir "$(dirname "$dir")" 2>/dev/null || true
}
