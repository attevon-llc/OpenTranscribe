"""Content-redaction model names, category/entity tables and coded defaults.

The defaults are those of the DB-backed redaction settings.
"""

from typing import Final

# =============================================================================
# Content Redaction Settings
# =============================================================================
# Detection models. The engine serves them (Text.DetectPii's span model and Text.Classify,
# engine/models/manifest.toml); these are the Hugging Face repository ids the calls name.
REDACTION_PII_GLINER_MODEL = "knowledgator/gliner-pii-base-v1.0"
# Standard-architecture toxicity classifiers (load natively, NO trust_remote_code —
# avoids executing arbitrary remote code). toxic-bert is multi-label
# (toxic/severe_toxic/obscene/threat/insult/identity_hate).
REDACTION_TOXICITY_MODEL_EN = "unitary/toxic-bert"
REDACTION_TOXICITY_MODEL_MULTI = "unitary/multilingual-toxic-xlm-roberta"

# gRPC deadlines of one detector call to the engine (64 texts at most): a person waiting
# (a segment edit, a search page, a chat turn) and a worker's scan.
REDACTION_ENGINE_TIMEOUT_INTERACTIVE_S = 15.0
REDACTION_ENGINE_TIMEOUT_BULK_S = 120.0

# Current detection "model version" — bump to invalidate cached spans on a model
# upgrade (the admin re-index targets files whose redaction_model_version differs).
#
# "v2": the detectors moved from Python (v0.7.0 stamped "v1") to the engine. Parity with
# v0.7.0 per detector (docs/results/benchmark-corpus/parity_thresholds.json, the ot-pii and
# ot-engine-text tests):
#   - Presidio patterns and spaCy NER: spans identical (golden_patterns.rs, the PII-300 goldens,
#     tests/redaction/test_pii_engine_parity.py).
#   - GLiNER PII: spans identical, but scores only within 0.002 and a span may differ inside the
#     tie band at the threshold (gliner_parity.rs).
#   - Toxicity (toxic-bert, multilingual XLM-R): per-label scores within 1e-4 (bound 0.002), not
#     bit for bit.
# Cached toxicity and GLiNER rows therefore are not what a re-scan writes, and a read-time
# threshold can land on the other side of a score that moved, so every v1 file is re-detected.
REDACTION_MODEL_VERSION = "v2"

# Detector identifiers (which detectors a user/admin can toggle).
REDACTION_DETECTORS = ["profanity", "pii", "toxicity", "llm"]

# Language coverage per detector (ISO codes). A detector is SKIPPED for a transcript
# whose language is not listed, and the skip is reported to the user. The LLM detector
# is provider-dependent (no fixed list). GLiNER itself is multilingual but our Presidio
# NLP engine is English-only, so PII is en-only until a multilingual engine is added.
REDACTION_PROFANITY_LANGUAGES = ["en"]
REDACTION_PII_LANGUAGES = ["en"]
REDACTION_TOXICITY_LANGUAGES = ["en", "es", "fr", "it", "pt", "tr", "ru"]

# Categories that can be redacted (a span's `category`).
REDACTION_CATEGORIES = ["profanity", "pii", "toxicity", "custom"]

# PII entity types we surface (Presidio entity names + GLiNER labels mapped to these).
REDACTION_PII_ENTITIES = [
    "NAME",
    "EMAIL",
    "PHONE",
    "SSN",
    "CREDIT_CARD",
    "ADDRESS",
    "BANK_ACCOUNT",
    "IP_ADDRESS",
    "IBAN",
    "LOCATION",
    "ORGANIZATION",
]

# Mask styles.
REDACTION_STYLES = ["label", "asterisks", "first_letter", "blur"]

# Per-user redaction defaults (coded, DB-backed; the device/VRAM/GLiNER ops knobs are
# ``Settings`` fields, not constants). Mirrors DEFAULT_TRANSCRIPTION_* in core/constants.py.
# Redaction is OPT-OUT by default (off): it adds processing time and delays transcript
# display until the scan completes, so users enable it explicitly. Admins can force it.
DEFAULT_REDACTION_ENABLED = False
DEFAULT_REDACTION_DETECTORS = ["profanity", "pii", "toxicity"]  # llm opt-in
# PII is deliberately NOT a default masking category: name masking is aggressive on
# conversational transcripts (every "[NAME]" interrupts reading) and the primary ask
# is profanity/toxicity masking. PII spans are still DETECTED and cached (detectors
# above), so enabling the category later applies instantly at read time.
DEFAULT_REDACTION_CATEGORIES = ["profanity", "toxicity", "custom"]
# ORGANIZATION is INCLUDED, and the reason is measured (issue #499).
#
# It used to be excluded, on the grounds that spaCy over-tags acronyms as ORG and that
# "org names are rarely sensitive PII". The first half is true; the second missed that a
# PERSON'S NAME is sometimes what gets tagged ORG, and excluding the entity meant that
# name shipped in clear to a user who had explicitly asked for PII masking.
#
# MEASURED against the shipped detector (`en_core_web_sm`, the model this app configures
# — NOT the `en_core_web_lg` a bare AnalyzerEngine downloads):
#
#     "Blackwell will follow up"      -> ORGANIZATION @ 0.85   <- a surname. The leak.
#     "Acme Corporation", "Microsoft" -> ORGANIZATION @ 0.85   <- correct, now masked too
#     "SSN", "API", "CPU"             -> ORGANIZATION @ 0.85   <- noise, now masked too
#
# ⚠️ **A confidence threshold cannot separate those.** Presidio's own FAQ recommends
# tuning the acceptance threshold for exactly this problem, and it does not work here:
# `en_core_web_sm` returns a flat **0.85 for every NER hit**, real or noise. That is why
# `DEFAULT_REDACTION_PII_CONFIDENCE` is not the lever, and raising it only loses recall.
#
# The trade is therefore deliberate and one-directional: company names and acronyms get
# masked so that a misfiled person's name does not leak. That is the recall-over-precision
# choice the PII literature recommends (a missed name is a privacy incident; a masked
# company name is noise), and it only ever applies to users who opted into PII masking —
# `pii` is not in DEFAULT_REDACTION_CATEGORIES, so this is opt-in twice over.
#
# ⚠️ **This does NOT make name detection exhaustive, and the UI says so.** The same
# measurement found `en_core_web_sm` missing person names ENTIRELY — "Dax Okonkwo",
# "Rivera" and "Sterling" produced no span at all, not even a mislabelled one. Adding
# ORGANIZATION cannot recover those. The higher-recall path is the GLiNER detector
# (`REDACTION_PII_USE_GLINER`, default off), which is a PII-specific model rather than a
# general-purpose NER.
DEFAULT_REDACTION_PII_ENTITIES = list(REDACTION_PII_ENTITIES)
DEFAULT_REDACTION_STYLE = "label"
DEFAULT_REDACTION_TOXICITY_THRESHOLD = 0.5
DEFAULT_REDACTION_REDACT_BEFORE_LLM = True
DEFAULT_REDACTION_DEFAULT_EXPORT_REDACTED = True
# The remote-LLM floor (v0.10.0 decision D1, option b): text bound for a REMOTE provider is
# masked for PII whatever the owner's own redaction settings say, so turning redaction off
# never sends a transcript's PII to a third party. A LOCAL model is untouched (the text never
# leaves the machine; ``llm_guard.is_local_provider`` decides, failing closed). An admin may
# switch it off in Settings -> Redaction Policy (SystemSettings
# ``redaction.mask_pii_for_remote_llm``); there is no environment variable.
DEFAULT_REDACTION_MASK_PII_FOR_REMOTE_LLM = True

# Audio masking (#1196 phase 2): the recording itself, not only its text. Opt-in; an admin may
# force it (``redaction.force_mask_audio``).
DEFAULT_REDACTION_MASK_AUDIO = False
AUDIO_MASK_STYLES = ["mute", "tone"]
DEFAULT_REDACTION_AUDIO_MASK_STYLE: Final = "mute"
# Word timings are estimates, so every masked span is silenced from 150 ms before its first word
# to 150 ms after its last, and intervals closer than 300 ms after that merge into one. These
# are constants, not settings: a smaller pad leaves word onsets audible. Re-check the pad against
# the measured p90 word-timing error of the ASR family in use (it must stay above it).
AUDIO_MASK_PAD_S = 0.15
AUDIO_MASK_MERGE_GAP_S = 0.3
# The ramp at each interval edge, outside the interval, in the engine's ``Media.Redact``.
AUDIO_MASK_FADE_MS = 10
# Bump when the render itself changes (pad, fade, tone, codec): every cached copy re-renders.
AUDIO_MASK_RENDER_VERSION = "1"

# Substituted for a segment whose masking raised. Never fall back to the original
# text: under redact_before_llm the whole point is that unmaskable content must not
# reach a third-party provider. See services/redaction/llm_guard.py.
REDACTION_LLM_FAILSAFE_TEXT = "[redacted — masking unavailable]"
# How many times an LLM task may defer itself waiting for detection spans before
# failing. 10 × 60s covers a slow CPU scan; past that something is wrong, and a
# loud failure beats an unbounded retry loop.
REDACTION_LLM_MAX_DEFERRALS = 10

# PII detection confidence floor (Presidio/GLiNER scores below this are dropped).
DEFAULT_REDACTION_PII_CONFIDENCE = 0.4

# Redaction lifecycle statuses (MediaFile.redaction_status).
REDACTION_STATUS_PENDING = "pending"
REDACTION_STATUS_PROCESSING = "processing"
REDACTION_STATUS_DONE = "done"
REDACTION_STATUS_FAILED = "failed"

# Delay before the full re-scan a segment edit queues. Edits to the same file inside the
# window ride the one queued scan (services/redaction/rescan_coordination.py), so an
# edit-and-undo pair or a run of corrections costs one scan instead of one per edit.
REDACTION_EDIT_RESCAN_DELAY_SECONDS = 5
