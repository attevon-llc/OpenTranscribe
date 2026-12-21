"""Coded defaults and limits of speech-to-text: engine preference, cloud provider policy, provider timeouts."""

from typing import Literal

# The ASR engine preference (`asr_family`): which model family the engine uses. `whisper` runs
# the one chosen Whisper model for every file; `auto` (route by language between Parakeet and
# Whisper) and `parakeet` are opt-in and keep more models on the card. The deployment default is
# stored as SystemSettings `transcription.default_asr_family`; a user's own choice wins.
VALID_ASR_FAMILIES = ("auto", "parakeet", "whisper")
DEFAULT_ASR_FAMILY: Literal["auto", "parakeet", "whisper"] = "whisper"
ASR_FAMILY_DEFAULT_KEY = "transcription.default_asr_family"

# Read timeout for the OpenAI-compatible BYO ASR provider (#883): a self-hosted Whisper box can
# take most of an hour on a long recording; 1800 s matches the other long-running ASR providers.
ASR_OPENAI_COMPATIBLE_READ_TIMEOUT_S = 1800

# --- Cloud ASR provider policy (issue #1246) ---------------------------------------------
#: ``SystemSettings`` key: JSON list of the cloud provider ids a plain user may choose.
#: ABSENT (or the JSON ``null``) means every provider is allowed, which is what a
#: deployment did before the policy existed; an empty list means none.
ASR_CLOUD_PROVIDERS_FOR_USERS_KEY = "asr.cloud_providers_for_users"
#: ``SystemSettings`` key: ``"true"``/``"false"``. Whether a plain user may save a cloud
#: provider configuration (and key) of their own. Absent means true.
ASR_USERS_OWN_KEYS_KEY = "asr.users_may_add_own_keys"
#: ``SystemSettings`` key: ``self_hosted`` (every compatible local model) or ``hosted``
#: (commercially usable models only). Absent means ``self_hosted``; the cloud edition is always
#: ``hosted`` whatever is stored (``services/local_models/catalog_profile``).
ASR_MODEL_CATALOG_PROFILE_KEY = "asr.model_catalog_profile"
#: ``SystemSettings`` key: JSON record of the stored local-model choices the v0.7.0 upgrade
#: (``v496_replace_unserved_local_models``) rewrote to the default model because the engine does
#: not serve them, and whether an administrator has dismissed its notice
#: (``services/local_models/model_replacement``).
ASR_MODEL_REPLACEMENT_RECORD_KEY = "asr.unserved_model_replacement"
