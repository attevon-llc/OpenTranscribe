#!/usr/bin/env bash
# The one option parser shared by opentr.sh start and reset.
# Sourced by opentr.sh, never run on its own.
# shellcheck disable=SC2034  # every flag global set here is read by opentr-start.sh and opentr-reset.sh

# Function to start the environment
# One option parser for `start` and `reset`, so the two cannot drift apart (they had: a flag
# parsed by one and silently dropped by the other). Every flag lands in a global the callers
# read. `reset` deletes data, so it refuses the options that address an isolated deployment.
parse_stack_options() {
    local verb="$1"
    shift
    image_source_reset_options
    GPU_SCALE_FLAG=""
    GPU_DEVICE_OVERRIDE=""
    GPU_SCALE_DEFAULT_WORKER_OVERRIDE=""
    NAS_FLAG=""
    WITH_PKI_FLAG=""
    WITH_LDAP_TEST_FLAG=""
    WITH_MOCK_LLM_FLAG=""
    WITH_MOCK_ASR_FLAG=""
    WITH_SCRATCH_TMPFS_FLAG=""
    WITH_LLM_TEST_FLAG=""
    WITH_EMBEDDINGS_FLAG=""
    WITH_ENGINE_SWEEP_FLAG=""
    WITH_FAST_DIARIZATION_FLAG=""
    WITH_KEYCLOAK_TEST_FLAG=""
    WITH_AUTHENTIK_TEST_FLAG=""
    WITH_WATCH_FLAG=""
    WITH_SMB_TEST_FLAG=""
    WITH_MONITORING_FLAG=""
    WITH_BACKUP_FLAG=""
    LITE_FLAG=""
    DEMO_FLAG=""
    CPU_FLAG=""
    NO_NAS_FLAG=""
    FRESH_FLAG=""
    FRESH_NAME=""
    PORT_OFFSET=""
    DRY_RUN_FLAG=""
    SEED_BENCHMARK_FLAG=""
    NO_BINDMOUNT_FLAG=""

    while [ $# -gt 0 ]; do
        if [ "$verb" = "reset" ]; then
            case "$1" in
                --fresh | --port-offset | --seed-benchmark)
                    # A fresh deployment is meant to be ISOLATED, so `reset --fresh` would reset the
                    # REAL stack, not an isolated one. Refuse it and point at the correct workflow.
                    echo "❌ 'reset' does not support $1."
                    echo "   To recreate an isolated stack from scratch:"
                    echo "     ./opentr.sh fresh-destroy <name>      # remove its containers + volumes"
                    echo "     ./opentr.sh start dev --fresh <name>  # start it clean"
                    exit 1
                    ;;
            esac
        fi
        case "$1" in
            --build | --pull | --no-build | --local-images)
                image_source_parse_option "$@"
                shift "$(image_source_option_arity "$1")"
                ;;
            --gpu-scale)
                GPU_SCALE_FLAG="--gpu-scale"
                shift
                ;;
            --gpu-scale-default-worker)
                GPU_SCALE_DEFAULT_WORKER_OVERRIDE="${2:-<none>}"; shift
                [ $# -gt 0 ] && shift
                ;;
            --gpu-device)
                shift
                # A missing value would abort on `set -u`; fail with something readable.
                if [ $# -eq 0 ] || [ "${1#-}" != "$1" ]; then
                    echo "❌ --gpu-device requires a GPU index (e.g. --gpu-device 1)"
                    exit 1
                fi
                GPU_DEVICE_OVERRIDE="$1"
                shift
                ;;
            --nas)
                NAS_FLAG="--nas"
                shift
                ;;
            --no-nas)
                NO_NAS_FLAG="--no-nas"
                shift
                ;;
            --fresh)
                FRESH_FLAG="--fresh"
                shift
                # Optional name argument (anything not starting with '-').
                if [ $# -gt 0 ] && [ "${1#-}" = "$1" ]; then
                    FRESH_NAME="$1"
                    shift
                fi
                ;;
            --port-offset)
                shift
                # A missing value would abort on `set -u`; fail with something readable.
                if [ $# -eq 0 ] || [ "${1#-}" != "$1" ]; then
                    echo "❌ --port-offset requires a value (e.g. --port-offset 100)"
                    exit 1
                fi
                PORT_OFFSET="$1"
                shift
                ;;
            --dry-run)
                DRY_RUN_FLAG="--dry-run"
                shift
                ;;
            --seed-benchmark)
                SEED_BENCHMARK_FLAG="--seed-benchmark"
                shift
                ;;
            --no-bindmount)
                NO_BINDMOUNT_FLAG="--no-bindmount"
                shift
                ;;
            --lite)
                LITE_FLAG="--lite"
                shift
                ;;
            --demo)
                DEMO_FLAG="--demo"
                LITE_FLAG="--lite"
                shift
                ;;
            --cpu)
                CPU_FLAG="--cpu"
                shift
                ;;
            --with-pki)
                WITH_PKI_FLAG="--with-pki"
                shift
                ;;
            --with-ldap-test)
                WITH_LDAP_TEST_FLAG="--with-ldap-test"
                shift
                ;;
            --with-mock-llm)
                WITH_MOCK_LLM_FLAG="--with-mock-llm"
                shift
                ;;
            --with-mock-asr)
                WITH_MOCK_ASR_FLAG="--with-mock-asr"
                shift
                ;;
            --with-scratch-tmpfs)
                WITH_SCRATCH_TMPFS_FLAG="--with-scratch-tmpfs"
                shift
                ;;
            --with-llm-test)
                WITH_LLM_TEST_FLAG="--with-llm-test"
                shift
                ;;
            --with-embeddings | --with-embeddings=*)
                embeddings_parse_flag "$1" || exit 2
                shift
                ;;
            --with-engine-sweep)
                WITH_ENGINE_SWEEP_FLAG="--with-engine-sweep"; shift
                ;;
            --with-fast-diarization)
                WITH_FAST_DIARIZATION_FLAG="--with-fast-diarization"; shift
                ;;
            --with-keycloak-test)
                WITH_KEYCLOAK_TEST_FLAG="--with-keycloak-test"; shift
                ;;
            --with-authentik-test)
                WITH_AUTHENTIK_TEST_FLAG="--with-authentik-test"; shift
                ;;
            --with-watch)
                WITH_WATCH_FLAG="--with-watch"
                shift
                ;;
            --with-smb-test)
                WITH_SMB_TEST_FLAG="--with-smb-test"
                shift
                ;;
            --with-monitoring)
                WITH_MONITORING_FLAG="--with-monitoring"
                shift
                ;;
            --with-backup)
                WITH_BACKUP_FLAG="--with-backup"
                shift
                ;;
            *)
                # Fatal, not a warning: a typo of --fresh (`--frsh t1`) used to be skipped and the
                # command then ran against the LIVE stack -- for `reset`, deleting its data.
                echo "❌ Unknown flag: $1 (see ./opentr.sh help)" >&2
                exit 2
                ;;
        esac
    done
}
