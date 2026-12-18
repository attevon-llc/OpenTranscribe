# LLM features and the token budget

Moved from `services/CLAUDE.md`; every rule still applies.

## LLM features (optional)

Provider facts (endpoint, auth, dialect, credential kind, catalog) live only in the registry `app/core/llm_providers.py`; never branch on a provider name. `ProviderSpec.requires_admin` (Vertex: it spends the server's identity) makes create/update/test admin-only via `assert_provider_allowed` in `api/endpoints/llm_config_helpers.py`; using an admin-shared connection stays open. `LLMService` is composed of `llm_*` mixins: `services/llm/llm_transport.py` (endpoints, headers, pinned session, send), `services/llm/llm_factory.py` (every `create_from_*`, credential/config resolution; refers to `LLMService` and its errors through function-local imports because `llm_service` imports it) plus the metering/payload/summarization/etc. mixins. `services/llm/llm_vertex_auth.py` mints Vertex AI's bearer from Google Application Default Credentials (a process-wide token source; never log a token). Provider handling, per-model reasoning capability (measured, `services/llm/llm_reasoning.py`, #64) and the measured context window (`services/llm/llm_context_window.py`, #533/#833): `backend/app/services/llm/llm-features.md`. Both capabilities are MEASURED per model, never assumed from a name. **Every feature names its task** (`create_from_settings(user_id, task=LLMTask.X)`; the user's per-task connection beats their default; `test_llm_factory_task_param_everywhere.py` fails a call without `task=`), and each real call stamps its connection's health and usage (`services/llm/llm_connection_health.py`, `usage_event.llm_config_id`): see the notes file.

**Token limits (#790, D13) are enforced at ONE seam: `LLMService.chat_completion` and
`chat_completion_stream`** (`services/llm/llm_budget.py`). Every feature (chat and its planning calls,
summaries, topics, speaker ID, the LLM redaction detector) reaches the provider through those two
methods, so never add a per-feature check; a new LLM caller is covered by going through them. The
limit is TOKENS per user per UTC day and per instance per UTC month (`SystemSettings`
`llm.budget.*`, 0 = unlimited, admin UI Settings -> AI usage, `/admin/llm-budget`, per-user spend `/users` via `services/llm/llm_spend_report.py`; their SQL is `services/llm/llm_budget_queries.py` and `services/llm/llm_spend_queries.py`), so an unpriced
provider cannot slip past it. Accounting is a reserve-then-settle on `llm_token_budget` with one
conditional `UPDATE` per counter (race-safe under READ COMMITTED). A refusal raises
`LLMBudgetExceededError` (`code` `llm_budget_exceeded`, or `llm_budget_unavailable` when a set
limit cannot be checked: it fails closed); the stream yields it as an `error` event with that
code. `llm_usage_run` re-raises a refusal at exit even when the feature swallowed the call's
error, and each task records the code via `llm_budget.refusal_of`, never as success. Whose daily
limit applies: `LLMService.budget_user_id` (set by the per-user factories), else the open run's
file owner. Only the connection test (`validate_connection`) and the admin reasoning probe
(`chat_completion_raw`) are not limited. Pricing (`chat/pricing.py`) is free only for an event
recorded `local: true`, never by provider name.
