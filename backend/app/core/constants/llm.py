"""Coded defaults and limits of LLM calls: token estimates, context window bounds, token limits."""

# Token estimation constants for LLM services
CHARS_PER_TOKEN_ESTIMATE = 4.0  # Average characters per token
SUBWORD_TOKENIZATION_FACTOR = 1.3  # Factor for subword tokenization
TOKEN_ESTIMATION_BUFFER = 1.1  # 10% buffer for safety

# Bounds on a model context window, in tokens. Shared by the LLM settings validators and the
# chat context-estimate `assumed_context_window` parameter so the two cannot drift.
LLM_CONTEXT_WINDOW_MIN = 512
LLM_CONTEXT_WINDOW_MAX = 2_000_000

# --- LLM token limits (issue #790, owner decision D13) ----------------------------------
# A TOKEN limit, not a dollar one: prices change and a local model costs nothing per token,
# while tokens are what every call can be measured in. Every LLM feature (chat, summaries,
# topics, speaker identification, the LLM redaction detector) draws on the same budget at the
# shared ``LLMService`` call seam. ``0`` means unlimited, the default, so an upgrade changes
# nothing until an admin sets a limit. Edited in Settings -> AI usage (admin), no restart.
#: Tokens one user may spend per UTC day.
LLM_BUDGET_USER_DAILY_TOKENS_KEY = "llm.budget.user_daily_tokens"
DEFAULT_LLM_BUDGET_USER_DAILY_TOKENS = 0
#: Tokens the whole instance may spend per UTC calendar month.
LLM_BUDGET_INSTANCE_MONTHLY_TOKENS_KEY = "llm.budget.instance_monthly_tokens"
DEFAULT_LLM_BUDGET_INSTANCE_MONTHLY_TOKENS = 0
#: ``"true"`` exempts calls to a model on this deployment (``is_local_provider``) from both
#: limits. They are still counted, so the usage view stays complete.
LLM_BUDGET_LOCAL_UNLIMITED_KEY = "llm.budget.local_unlimited"
DEFAULT_LLM_BUDGET_LOCAL_UNLIMITED = False
#: Upper bound an admin may set for either limit (a typo guard, about 1e12 tokens).
LLM_BUDGET_MAX_TOKENS = 1_000_000_000_000
