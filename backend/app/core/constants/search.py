"""Coded defaults and limits of transcript search: paging, snippets, chunks, synonyms."""

# Neural search bootstrap self-heal (issue #625). See
# app/services/search/neural_bootstrap.py and its CLAUDE.md section for why this is a
# beat task rather than only a startup task.
NEURAL_BOOTSTRAP_STARTUP_DELAY_SECONDS = 15
NEURAL_BOOTSTRAP_BASE_BACKOFF_SECONDS = 600
NEURAL_BOOTSTRAP_MAX_BACKOFF_SECONDS = 21600
NEURAL_BOOTSTRAP_ALERT_AFTER_ATTEMPTS = 3
NEURAL_BOOTSTRAP_LOCK_TIMEOUT_SECONDS = 900
#: The one lock every caller of the neural bootstrap takes (startup, the beat self-heal, a write
#: that settles a pending parity verdict, the demo seed). Matches the beat task's name.
NEURAL_BOOTSTRAP_LOCK_KEY = "neural_search_bootstrap"

# Search & RAG constants
SEARCH_DEFAULT_PAGE_SIZE = 20
SEARCH_MAX_PAGE_SIZE = 100
SEARCH_MAX_SNIPPETS_PER_FILE = 10  # Top occurrences per file (reduces memory/latency)
# Semantic passage marks (#1076 SQ-H)
SEARCH_SEMANTIC_HIGHLIGHT_BUDGET_MS = 60  # time a page may spend picking its semantic passages
SEARCH_SEMANTIC_HIGHLIGHT_MAX_SENTENCES = 200  # sentences embedded per result page
# Did-you-mean (#1076 SQ-S): shown when a search finds fewer files than the threshold.
SEARCH_DIDYOUMEAN_MAX_RESULTS = 3
SEARCH_DIDYOUMEAN_MAX_QUERY_CHARS = 200  # bound on the text the phrase suggester analyses
SEARCH_DIDYOUMEAN_TIMEOUT_MS = 150  # server-side budget; a correction is optional

# SEARCH_HYBRID_MIN_SCORE lives in config.Settings (env-tunable, default 0.005) —
# services/search/result_processing.py reads settings.SEARCH_HYBRID_MIN_SCORE. A same-named
# constant here was dead and shadowed the real value when tuning.

# Org-collection read route for search (#1275, governance plan D-3): a chunk is readable by a
# caller when its ``collection_ids`` names an organization collection they may see. The ids
# are sent in a ``terms`` clause, so above this many the arm is dropped (falling back to the
# per-file ``accessible_user_ids`` term alone) and a WARNING is logged.
MAX_VISIBLE_COLLECTION_TERMS = 10_000

# How long a mutation (segment edit, speaker reassignment/merge, rediarize) waits
# before a real re-index actually runs (issue #666). A Redis SETNX debounce keyed
# per file coalesces bursts of edits — a user correcting twenty segments in a row
# queues one re-index, not twenty — at the cost of the edit being searchable this
# many seconds later rather than immediately.
TRANSCRIPT_REINDEX_DEBOUNCE_SECONDS = 15

# Transcript chunk size for search and RAG (services/search/chunking_settings.py). DB-backed
# (SystemSettings keys below, read through the settings cache, no restart); a change only applies
# to files indexed afterwards, so the admin UI offers a reindex. Words per chunk and the overlap
# between the pieces of a long speaker turn. The overlap must stay below the target.
SEARCH_CHUNK_TARGET_WORDS_KEY = "search.chunk_target_words"
SEARCH_CHUNK_OVERLAP_WORDS_KEY = "search.chunk_overlap_words"
DEFAULT_SEARCH_CHUNK_TARGET_WORDS = 200
DEFAULT_SEARCH_CHUNK_OVERLAP_WORDS = 40
SEARCH_CHUNK_TARGET_WORDS_RANGE = (50, 1000)
SEARCH_CHUNK_OVERLAP_WORDS_RANGE = (0, 200)

# --- Search synonyms (issue #1076 SQ-L) -------------------------------------------------
# ONE ``SystemSettings`` key holds ``{"enabled": bool, "rules": [str, ...]}`` as JSON, so the
# switch and the rules change atomically. Absent means OFF with no rules (the default).
SEARCH_SYNONYMS_SETTING_KEY = "search.synonyms"
# The rule file OpenSearch loads (``synonyms_path``), seen from the backend container. Shared
# with OpenSearch through the ``opensearch-synonyms`` model-cache bind mount, which OpenSearch
# sees as ``config/analysis``. A fixed path: an admin never supplies a file name.
SEARCH_SYNONYMS_DIR = "/search-synonyms"
SEARCH_SYNONYMS_FILE_NAME = "ot_synonyms.txt"
# Bounds on what an admin may save. Each is enforced twice: by the request schema (422 before
# the body is read into memory) and by ``synonym_rules.validate_rules``.
SEARCH_SYNONYMS_MAX_RULES = 2000
SEARCH_SYNONYMS_MAX_RULE_CHARS = 200
SEARCH_SYNONYMS_MAX_TERMS_PER_RULE = 10
