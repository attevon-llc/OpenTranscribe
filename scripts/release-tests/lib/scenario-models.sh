#!/bin/bash
# scenario-models.sh: the model choice a provisioning scenario (D, the cold download; O, the offline
# package build) hands to scripts/ops/download-models.sh. Sourced, never run on its own.
#
# download-models.sh reads WHISPER_MODEL, OT_ENGINE_OPTIONAL_SETS and OT_ENGINE_INT8_MODELS from the
# deployment's .env whenever the environment leaves one empty (env_or_dotenv). Run from this host's
# checkout, that is the operator's .env, so a non-default Whisper model or an optional set there made
# the rehearsal depend on this machine: D's loopback mirror serves only the default sets (a 404), and
# O's build fetched the extra model from the internet (pre-flight R3, 2026-12-21).
#
#   rsm_export_scenario_models   export the scenario's values: the default Whisper model always, no
#                                optional set and no INT8 copy unless the caller's environment names
#                                them. `none` is a value no set or model carries, so the downloader
#                                matches nothing and never falls back to .env.

rsm_export_scenario_models() {
    WHISPER_MODEL=large-v3-turbo
    OT_ENGINE_OPTIONAL_SETS="${OT_ENGINE_OPTIONAL_SETS:-none}"
    OT_ENGINE_INT8_MODELS="${OT_ENGINE_INT8_MODELS:-none}"
    export WHISPER_MODEL OT_ENGINE_OPTIONAL_SETS OT_ENGINE_INT8_MODELS
}
