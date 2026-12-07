# v0.10.0 plan: bring your own model, and your own format

| | |
|---|---|
| Milestone | **v0.10.0** (GitHub milestone #7), theme "Bring your own model, and your own format" |
| Status | **PLAN ONLY. Nothing here is implemented.** Work starts **after v0.8.0 is finished** and merged. |
| Written | 2026-12-06, against `integration/v080-w9` @ `00653a264` (alembic head `v479_add_voiceprint_upgrade`; v0.8.0 lanes hold v480 to v483) |
| Issues | #380 Groq, #379 Gemini, #382 Vertex AI, #378 Tinfoil, #562 note templates, #564 Markdown export (remainder), #797 transcript import. Closed in this milestone already: #897 (dead `LLMSettingsApi` methods, display-name maps consolidated). |
| Owner addition (2026-12-06) | A professional "bring your own model" connection setup and management UI (section 9). |
| Read with | root `CLAUDE.md`; `backend/app/services/notes/llm-features.md`; `backend/app/services/chat/CLAUDE.md`; `backend/app/services/redaction/CLAUDE.md`; `backend/alembic/CLAUDE.md` + `backend/app/db/CLAUDE.md`; `frontend/CLAUDE.md`; the issue comments named per section (they hold the long-form evidence; this file restates everything a lane needs). |

A fresh implementation agent should be able to execute a lane from this file alone. Each
lane brief in section 13 names the sections it needs. **Every `file:line` below was read on
2026-12-06 against the tree named above.** v0.8.0 is still merging, so re-check each pointer
with `rg` before editing. Never trust a line number written in prose, including these.

---

## 0. Contents

1. Scope, goal and exit criteria
2. What changed since the issue plans were written (read first)
3. Owner rules and how this plan honours each one
4. Architecture A: one provider registry instead of `if provider ==` branches
5. Architecture B: credentials and secrets
6. Architecture C: egress and masking, keyed by provider
7. Architecture D: per-task model assignment, health, usage and cost
8. The four providers: vendor facts (official docs, cited)
9. Connection setup and management UI (owner addition)
10. Note templates (#562)
11. Formats: Markdown export remainder (#564) and the round-trippable JSON (#564/#797)
12. Transcript import (#797)
13. Lanes, waves and sequencing
14. Database migrations
15. API contract changes
16. Test plan
17. Exact file map
18. Owner decisions needed
19. Sources

---

## 1. Scope, goal and exit criteria

**Goal** (from `docs-site/docs/developer-guide/roadmap.md`, "v0.10.0"): let an operator use the
LLM they already pay for, and get transcripts and summaries out in the shape their workflow
wants.

**Exit criteria, verbatim from the roadmap, plus how each is checked here:**

| Exit criterion | Checked by |
|---|---|
| Each provider goes through the same connection test, model discovery, streaming and usage recording path as the existing ones. No provider-special-cased code in the chat service. | §4 registry; `test_llm_provider_registry.py` (every provider resolves every seam from its spec); `test_no_provider_branches_outside_registry.py` (AST guard: no `LLMProvider.<X>` comparison or provider string literal in `services/chat/**` or `api/endpoints/chat/**`); mock-LLM e2e per provider (§16.3). |
| The local-versus-remote redaction keying holds for every new provider: a remote provider receives masked text, and the classification fails closed. | §6; one line per provider in `test_llm_provider_locality.py`; the masking control pair (§16.4); a registry-wide test that every provider outside `{vllm, ollama, custom}` is remote. |
| A note template is selectable per file and round-trips through export. | §10, §11; e2e: pick "Standup" on a file, summarize, export Markdown and JSON, assert `summary_template` front matter and the JSON `summary.template` block; import the JSON (§12) and assert the template provenance survives. |

**Added by this plan (owner addition, §9):** the connection setup and management UI looks and
behaves like established "bring your own model" products, with a browser check and screenshots.

**Out of scope, stated so nobody starts it:**

- Local ASR, diarization and embedding models. v0.8.0 makes `ot-engine` the only local model
  runtime (`docs/design/v080_optimization_plan.md` §1-3); there is no Python model plug-in
  point to open. Cloud ASR providers are already pluggable (`services/asr/`), and remote
  embedding servers already have an egress guard (`services/embeddings/egress.py`). No change.
- Native (non-OpenAI-compatible) Gemini dialect, a `google-genai` or `google-cloud-aiplatform`
  SDK path, a LiteLLM dependency (reasons in §4.4 and §8).
- Vendor JSON import parsers (Otter, Rev, Fireflies, Descript). Every one of them exports SRT or
  VTT, which v1 imports. Phase 2, one parser each (§12.7).
- Attaching media to an imported transcript later (#797 JD3). Not precluded by the design.

---

## 2. What changed since the issue plans were written (read first)

The four provider issues carry a shared "REV 2" plan (2026-09-09) and #562/#564/#797 carry
plans from the same week. **The tree has moved a long way since.** These are the corrections;
where this file and an issue comment disagree, this file wins.

| Issue plan said | Now (2026-12-06) |
|---|---|
| `llm_service.py` is ~2,400 lines of `if provider ==`; seams at `llm_service.py:48-57`, `:170-193`, `:224-260`, `:2239-2278` | `llm_service.py` is 351 lines; `LLMService` is composed of `llm_*` mixins. Seams now: enum `core/enums.py:316` (`LLMProvider`); `PROVIDERS_REQUIRING_API_KEY`, `SDK_PROVIDERS` in `services/llm_types.py:30,42`; endpoint map `services/llm_transport.py:53-93` (`_build_endpoints`); headers `llm_transport.py:106-143` (`_get_headers`); env fallback `services/llm_factory.py:386-470` (`_get_provider_config`); catalog `api/endpoints/llm_provider_catalog.py:15-98`; stream parser `services/llm_stream.py` (`get_stream_parser`, ~:480); usage option `llm_stream.py:58` (`USAGE_OPTION_PROVIDERS`); payload quirks `services/llm_payloads.py:44,167,239,325`; Bedrock branches `llm_health.py:45`, `llm_http_stream.py:130`, `llm_service.py:182,195`, `llm_factory.py:136,233,264,440`, `api/endpoints/llm_connection_tests.py:138`, `api/endpoints/llm_settings.py:195`. |
| Two provider enums (service + schema) must agree; add `test_llm_provider_enum_parity.py` (P1) | **One enum** now: `core/enums.LLMProvider`, imported by `schemas/llm_settings.py:20`. P1 is moot. The catalog-completeness half of P1 is still worth a test (§16.1). |
| P2: every UI config is born at 4,096 tokens | **Fixed.** `LLMConfigModal.svelte:440` seeds `max_tokens` from `max_context_length`. |
| A14/A15 dead frontend methods; four display-name maps | **Fixed by #897 (closed).** One map: `frontend/src/lib/api/llmSettings.ts:235-244` (`LLM_PROVIDER_DISPLAY_KEYS`). |
| Spend: `record_event` has one call site; #790 owns spend | Token budget and metering landed (`llm_budget.py`, `llm_metering.py`, `llm_usage.py`, `llm_call_events.py`, `llm_spend_report.py`): every LLM call is settled at `chat_completion` / `chat_completion_stream`. `chat/pricing.py` prices only Anthropic; `local: true` events are free. #790 itself is still open. |
| Vertex SDK blocked: `google-genai` needs `websockets<17`, we pin 17.0.1 | **Stale.** `google-genai` 3.7.0 declares `websockets<18.0,>=13.0.0` and `google-auth[requests]<3.0.0,>=2.56.0`; we pin `websockets==17.4`, `google-auth==2.62.2`. The SDK is installable. The recommendation to use the OpenAI-compatible endpoint plus `google-auth` still stands, for the transport reasons in §8.3, but it is now a design choice, not a blocker. |
| Tinfoil SDK risk: `openai>=1.63.0` vs our `openai==3.3.0` | **Stale.** `tinfoil` 0.15.0 requires `openai>=3.26.0`; we pin `openai==3.55.1` (`requirements.txt:315`). Compatible. New transitive deps remain (`sigstore`, `pyopenssl`, `tinfoil-ehbp`, `pyasn1`, `platformdirs`). |
| #564: Markdown transcript export missing | **Landed** (`53ed7db74`, `e4f484803`): `VALID_FORMATS` includes `md` (`services/transcript_export_service.py:50`), builder `services/transcript_export_markdown.py`, YAML-safe front matter, explicit dispatch with an `AssertionError` fallthrough, UI entry in `TranscriptActionsBar.svelte:150`. **Remaining:** include the summary, the `summary_template` key, the shared generic section renderer (§11). |
| #562: `prompt_uuid` resolution has no access check | The endpoint now checks (`api/endpoints/summarization.py:155-156`, `require_usable_prompt_uuid`). The resolver branch `utils/prompt_manager.py:95-104` still trusts its input, and the last-resort `.first()` over any system prompt (`prompt_manager.py:255-262`) is still there. The four dispatch holes are still there (§10.3). |
| #797: `enrich_and_dispatch` in `postprocess.py`; chip list hardcoded | Moved to `tasks/transcription/enrich.py:31`. The plan is now derived from what was dispatched (`report_plan`), so the "chips spin forever" trap is gone. `_dispatch_speaker_attributes` (`enrich.py:164`) still cannot be suppressed by `downstream_tasks`. |
| Model IDs (Groq `openai/gpt-oss-120b` $0.15/$0.60; Gemini `gemini-3.8-flash`; Tinfoil `gpt-oss-120b`) | Groq `openai/gpt-oss-120b` still production, now **$0.33 in / $0.71 out**. Gemini: `gemini-3.8-flash` stable; Gemini 4 family exists (`gemini-4-hydrogen` in Google's compat examples); `gemini-2.5-pro` now routes to `gemini-3.8-flash`. Tinfoil `gpt-oss-120b` still served; catalog turned over again (`kimi-k3-1-pro`, `deepseek-v4-1-flash`, `inkling-2-small`). **Model IDs rot in weeks: they live only in the catalog `default_model` and `.env.example`, and are re-checked on the day.** |

**New finding (security, fix in this milestone):** `GET /api/llm-settings/config/{uuid}/api-key`
(`api/endpoints/llm_settings.py:443-477`) returns the **decrypted** API key to the browser, and
`LLMConfigModal.svelte:193-213` (`populateForm`) calls it to pre-fill the key field in edit mode.
Every other secret surface in the repo is write-only (Bedrock already refuses here). The
backend already supports using the stored key server-side by `config_id` for model discovery
(`llm_model_discovery.py:231-258`) and the connection test (`llm_connection_tests.py:73-91`), so
the read-back has no remaining purpose. Lane L-SEC deletes it (§5.3). File it as its own
`security` issue before the lane starts so the fix is traceable.

**New finding (egress, needs an owner ruling):** redaction is **off by default**
(`core/redaction_defaults.py:62`, `DEFAULT_REDACTION_ENABLED = False`), and both masking paths
(chat: `services/chat/masking.py`; batch: `llm_guard.resolve_llm_masking`, `llm_guard.py:100-123`)
only mask when the owner's effective policy has `enabled and redact_before_llm`. So on a stock
deployment a remote provider (OpenAI and Anthropic today, the four new ones tomorrow) receives
**unmasked** transcript text. The owner rule for this milestone is "remote providers never
receive unmasked PII". §6.3 lays out the options; decision **D1**.

**New finding (egress):** the optional LLM redaction detector (`services/redaction/detectors/llm.py`)
sends **raw** transcript chunks to the user's LLM in order to find PII, whatever the provider.
With a remote provider that is exactly the egress the policy exists to stop. §6.4 makes the
detector local-only.

---

## 3. Owner rules and how this plan honours each one

| Rule | Where |
|---|---|
| Industry-standard designs and maintained libraries; never hand-roll | Registry pattern (§4, cites Vercel AI SDK, LiteLLM, LibreChat); `google-auth` for ADC tokens (§8.3); `webvtt-py` for SRT/VTT/SBV parsing (§12.3); existing `utils/encryption` for secrets; existing pinned transport (`_endpoint_session`) reused, not replaced. Every custom piece states the library it was checked against. |
| Remote providers never receive unmasked PII; locality fails closed | §6. `llm_guard.is_local_provider` stays the only authority and is not edited for any new provider. D1 closes the "redaction off" gap. |
| LLM speaker-ID suggestions are never auto-applied | Unchanged. Per-task assignment (§7.1) only changes which connection produces suggestions. Imported speakers never auto-link to profiles (§12.5). Template detection (`content_type_detected`) is never applied (§10.6). |
| i18n in 12 locales (`ar de en es fr it ja ko nl pt ru zh`; `ar` RTL) | Every lane with UI copy adds keys to all 12 and translates prose; `npm run check:i18n` enforces parity only, so lane review checks translation; `ar` RTL checked in the browser step. |
| Integer keys inside, UUIDs outside | New tables use `id` integer PK + `uuid` column where exposed (§14); API paths and payloads carry UUIDs only; FKs are integers. |
| Thin handlers | New routes call one service function each (§15); validation in Pydantic schemas; no SQL in handlers (repository modules `*_queries.py`). |
| Long work to the job queue | Transcript import parses and writes in a Celery task (`imports.ingest_transcript`, `cpu` queue, `task_routes` entry); summary regeneration is already a task; connection tests stay synchronous but bounded (existing outbound rate limit and timeouts). |
| Every query has an index and a plan test | §14 names the index for each new query; §16.5 lists the `EXPLAIN` plan tests (repo precedent: query-plan tests under `backend/tests/integration/`, run in the wave on a throwaway DB). |

---

## 4. Architecture A: one provider registry instead of `if provider ==` branches

### 4.1 Why now

The roadmap exit criterion forbids provider special-casing in the chat service, and adding four
providers to today's layout means touching about 10 branch sites per provider (§2 table). The
issue plans deliberately did not refactor ("eleven seams, each varying across a different
partition"). The mixin split since then removed most of that argument: the seams are now small,
isolated functions, and nearly all of them branch on the same handful of facts per provider
(endpoint default, auth scheme, whether a key is required, stream dialect, whether
`stream_options` is accepted, whether discovery works, credential kind). Those facts are data.

### 4.2 Design

New module `backend/app/core/llm_providers.py` (as built by L-REG: in `core`, not `services`,
because `schemas` and `models` read it and the import-linter layer contract forbids them
`app.services`; pure data plus tiny accessors, no I/O, no
DB, importable without `llm_service`):

```python
class AuthScheme(StrEnum):
    BEARER = "bearer"          # Authorization: Bearer <key>
    X_API_KEY = "x_api_key"    # Anthropic: x-api-key + anthropic-version
    NONE = "none"              # Ollama
    GCP_ADC = "gcp_adc"        # Vertex: Bearer <ADC access token>, minted by google-auth
    AWS_SDK = "aws_sdk"        # Bedrock: boto3 credential chain / stored AWS blob

class StreamDialect(StrEnum):
    OPENAI_SSE = "openai_sse"; ANTHROPIC_SSE = "anthropic_sse"; OLLAMA_NDJSON = "ollama_ndjson"; SDK = "sdk"

class LLMModelDiscovery(StrEnum):
    OPENAI_MODELS = "openai_models"; OLLAMA_TAGS = "ollama_tags"; ANTHROPIC_MODELS = "anthropic_models"; NONE = "none"

class LLMCredentialKind(StrEnum):
    API_KEY = "api_key"; AWS = "aws"; GCP_ADC = "gcp_adc"; NONE = "none"

@dataclass(frozen=True)
class ProviderSpec:
    provider: LLMProvider
    default_chat_url: str | None          # None = must come from base_url (vllm/custom) or is derived (vertex)
    url_builder: Callable[[str], str]     # base_url -> chat URL (openai-style or ollama-style)
    auth: AuthScheme
    credential: LLMCredentialKind
    requires_api_key: bool
    stream_dialect: StreamDialect
    accepts_stream_usage_option: bool     # replaces USAGE_OPTION_PROVIDERS
    discovery: LLMModelDiscovery
    supports_custom_url: bool
    env_prefix: str | None                # "GROQ" -> GROQ_MODEL_NAME / GROQ_BASE_URL / GROQ_API_KEY
    extra_headers: Callable[[], dict[str, str]] | None = None   # OpenRouter referer/title
    payload_quirks: frozenset[str] = frozenset()                 # e.g. {"vllm_template_kwargs"}

PROVIDERS: Mapping[LLMProvider, ProviderSpec] = MappingProxyType({...})
def spec(provider: LLMProvider) -> ProviderSpec: ...
```

Rules:

1. **Locality is NOT a registry field.** `redaction.llm_guard.is_local_provider` stays the only
   place that decides it (root `CLAUDE.md`, "Chat retrieval trap"). A registry flag would be a
   second answer. A test (§16.4) asserts every registry provider outside `{vllm, ollama, custom}`
   classifies remote for any `base_url`, including `http://localhost:1/v1`.
2. **The seams read the spec, they do not branch on the name.** `_build_endpoints`,
   `_get_headers`, `_get_provider_config`, `get_stream_parser`, `apply_stream_payload`,
   `_endpoint_resolves`, `PROVIDERS_REQUIRING_API_KEY`, `SDK_PROVIDERS`, the catalog, model
   discovery routing and the connection test dispatch all become lookups. Delete the old
   frozensets and branch ladders in the same change (root `CLAUDE.md`: "never leave two paths
   doing the same job"); keep the public names only as thin derived views if a caller outside
   the LLM package imports them (check with `rg`), otherwise delete them.
3. **Payload quirks stay where the measurement lives.** The vLLM `chat_template_kwargs` /
   penalties block (`llm_payloads.py:167`) and Ollama's native shape (`:239`, `:325`) are keyed
   by a named quirk on the spec, not by provider name. `PROBEABLE_PROVIDERS`
   (`llm_reasoning.py:99`) and `DISCOVERABLE_PROVIDERS` (`llm_context_window.py:77`) stay as
   they are: their docstrings say an entry is earned by a live measurement, which is a
   different kind of fact from a static spec. None of the four new providers joins either.
4. **The catalog is generated from the spec** plus a small display table (description i18n key,
   `max_context_length`, `default_model`). The UI renders every provider-specific affordance from
   the catalog (§9.6), so the frontend has no `formData.provider === 'x'` branches left.
5. **`SDK_PROVIDERS` behaviour is dispatch, not equality.** The scattered `== LLMProvider.BEDROCK`
   checks (§2 table) become `spec.credential is LLMCredentialKind.AWS` or a small dispatch map
   (`SDK_STREAMERS = {LLMProvider.BEDROCK: llm_bedrock.stream_converse}`), so a second SDK
   provider, if one ever comes, is one entry.

### 4.3 Behaviour-preserving first

Lane L-REG does the refactor with **no new provider** and **no behaviour change**. Proof: the
existing suites (`test_llm_streaming.py`, `test_llm_nonstreaming_dialects.py`,
`test_llm_bedrock_wiring.py`, `test_llm_provider_locality.py`, `test_bedrock_connection.py`,
`test_env_template_sync.py`, `api/endpoints/test_llm_settings_routes.py`) pass with **only
import-path edits**, plus a new golden test that records, for every existing provider, the
endpoint, headers (key redacted), payload keys and stream-option decision before the refactor
and asserts them after. Write the golden test first, against the old code, and commit it
before touching the seams.

### 4.4 Libraries considered (cited)

- **Vercel AI SDK `createProviderRegistry`** keys models as `providerId:modelId` and resolves
  each provider from one registered record. Same idea, TypeScript; we copy the pattern, not the
  library. ([AI SDK provider registry](https://ai-sdk.dev/docs/reference/ai-sdk-core/provider-registry))
- **LiteLLM** is the established Python multi-provider router. **Rejected as a dependency**: our
  transport owns SSRF pinning (#444), per-call budget settlement (#790/D13) and provider-keyed
  masking, which a second request path would bypass; and LiteLLM's PyPI package was compromised
  twice in 2026 (1.82.7/1.82.8 in March, 1.107.0 on 2026-10-21), the second time shipping a
  credential stealer in Python startup files, in Docker images as well. For an app holding
  users' provider keys that is disqualifying. ([LiteLLM incident report](https://docs.litellm.ai/blog/security-incident-oct-21-2026), [Socket analysis](https://socket.dev/blog/litellm-compromise))
- **The `openai` Python client** (`openai==3.55.1`, already pinned for the ASR provider) could
  drive every OpenAI-compatible provider. Rejected for the same reason: it is a second HTTP
  stack beside `_endpoint_session`, which is the single construction point for every outbound
  LLM request (`llm_transport.py:144+`). The registry keeps one transport.

---

## 5. Architecture B: credentials and secrets

### 5.1 Credential kinds

| Kind | Providers | Stored | Resolved |
|---|---|---|---|
| `api_key` | openai, anthropic, openrouter, **groq, gemini, tinfoil**, optional for vllm/custom | `user_llm_settings.api_key`, AES-encrypted by `utils/encryption.encrypt_api_key` (unchanged) | `LLMService.credentials_from_row` (the one decryption point) |
| `aws` | bedrock | encrypted JSON blob in `api_key` (unchanged, `services/bedrock_settings.py`) | unchanged |
| `gcp_adc` | **vertex** | **nothing secret.** Project id and region are plain columns-in-JSON (see §5.2) | `google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])` on the server; token cached per service instance (§8.3) |
| `none` | ollama | nothing | n/a |

### 5.2 Vertex project and region

Vertex needs a project id and a region, neither of which is secret. Store them in the existing
`base_url` column? No: `base_url` is free-form and feeds the SSRF guard. Add them the Bedrock way:
the configuration row carries a small non-secret JSON (`provider_options JSONB NULL`, migration
v491, §14), validated by a Pydantic model per credential kind (`VertexOptions(project_id: str,
region: str = "global")`), so no provider-specific column ever lands on the table. Bedrock's
region can move into the same column later; not in this milestone (it works and is tested).

System fallback (env): `VERTEX_PROJECT_ID`, `VERTEX_REGION` (default `global`),
`VERTEX_MODEL_NAME`, mirroring `BEDROCK_REGION` / `BEDROCK_MODEL_NAME` in
`core/settings_providers.py`, with `GOOGLE_CLOUD_PROJECT` as a fallback for the project id using
the `""`-default plus `validate_auth_settings` fold that `config.py:423-424` uses for
`BEDROCK_REGION` (avoids the self-referential-default bug documented there).

### 5.3 Write-only secrets (lane L-SEC)

1. Delete `GET /llm-settings/config/{uuid}/api-key` (`api/endpoints/llm_settings.py:443-477`,
   the `_api_key_router` fragment in the router splice at `:492-504`), its client method
   `LLMSettingsApi.getConfigApiKey` (`frontend/src/lib/api/llmSettings.ts:446-449`) and the
   pre-fill in `LLMConfigModal.svelte:193-213`.
2. Edit mode shows the key as a masked placeholder ("Key saved, ending ...`abcd`" is NOT shown:
   we do not keep a suffix; show "API key saved" plus the date of the last change) and a
   **Replace key** button that reveals an empty write-only field. Omitting `api_key` on update
   keeps the stored one (already the behaviour, `llm-features.md` "edit mode reuses the stored
   key").
3. Discovery and "Test connection" in edit mode pass `config_id` and no key (both endpoints
   already accept it). The test endpoint's "own config only lends its key" rule stays
   (`llm_connection_tests.py:84-88`).
4. Regenerate `backend/openapi.json` and `frontend/src/lib/api/generated/openapi.d.ts`
   (`scripts/generate-openapi.py`, `npm run generate:api-types`); `npm run check:api-types` is the
   gate.
5. Red test first: an API test asserting `GET .../api-key` returns 404 (route absent) and a
   whole-surface test that no LLM settings response body ever contains the plaintext key used at
   create time (create, list, get, update, test, discovery).

Key rotation is "Replace key" (§9.3). The encryption key itself (server-side) is unchanged.

### 5.4 Never log a secret or a token

Vertex access tokens are bearer secrets for an hour. They go only into the `Authorization`
header built per request; never into `test_message`, logs, exceptions or provenance.
`file_provenance.record_stage` already refuses `api_key`/`base_url` fact names; add the
equivalent assertion to the Vertex wiring test (a failing ADC resolution's message is passed
through `bedrock_settings.scrub`-style scrubbing before it reaches `test_message`).

---

## 6. Architecture C: egress and masking, keyed by provider

### 6.1 The rule (unchanged code)

`redaction.llm_guard.is_local_provider(config)` (`llm_guard.py:214-282`) is a strict
allow-list: only `vllm`, `ollama` and `custom` can ever be local, and only when their
`base_url` resolves to loopback, RFC1918, link-local, ULA, or an unresolvable dot-free compose
name. Every other provider string returns `False`. **Groq, Gemini, Vertex and Tinfoil fall
through to remote with no edit, and editing that file for any of them is the defect.**

- **R1.** Every new provider is remote. A confidential-computing provider (Tinfoil) is a better
  remote provider, not a local one: the data still leaves the deployment.
- **R2.** Locality is a property of reachability, never of a vendor's claim.
- **R3.** One line per provider in `test_llm_provider_locality.py`, watched failing in a
  `git archive HEAD` red-check tree (prefix `ot-redcheck.`, under `<repo>/.claude/tmp/`) by
  temporarily adding the provider to `_LOCAL_HOSTED_PROVIDERS` there.
- **R4.** The gate controls masking and pricing (`chat/pricing.py` free only for `local: true`
  events) and the chat quota exemption. A locality mistake is a billing event too.

### 6.2 Per-task assignment keeps locality per call

With §7.1, the summary may run on a local vLLM while chat runs on Gemini. Locality is already
decided from the `LLMConfig` of the service in hand (chat: once per turn in
`chat/context_prep._mask_evidence`; metering: `llm_metering.py`). The assignment resolver
returns a service built from the assigned config, so nothing else changes. Test: same user,
summary assigned to a `custom` local mock and chat to a `groq` mock pointed at the same mock
server; assert chat's echoed prompt is masked and the summary's prompt is not (§16.4).

### 6.3 The redaction-off gap (decision D1)

Today masking needs the owner's policy to have `enabled and redact_before_llm`. Options:

| | What happens for a remote provider when redaction is off | Cost |
|---|---|---|
| **(a) Status quo + honesty** | Unmasked. The connection card's egress badge says "Remote: receives transcript text as-is because content redaction is off" with a link to enable it. | UI only. Does not satisfy the owner rule as written. |
| **(b) Remote floor, PII only (recommended)** | A new `SystemSettings` floor `redaction.mask_pii_for_remote_llm` (coded default **true** in `core/constants.py`, admin-editable, no env var) makes `resolve_llm_masking` and the chat masker treat the policy as `enabled=True, redact_before_llm=True, categories ⊇ {pii}` **whenever the call's provider is remote**. If PII spans are missing, the existing fail-closed path applies: batch raises `RedactionNotReadyError` and `llm_guard._dispatch_detection` queues the scan; chat masks the chunk whole. | One setting, two call sites, and PII detection runs for files sent to remote LLMs (the engine-hosted detector, v0.8.0). Users of OpenAI/Anthropic today see their first summary wait for a PII scan. Release-note item. |
| (c) Refuse remote unless redaction is on | Remote connections cannot be saved/used until the owner enables redaction with `redact_before_llm`. | Blunt; blocks users who accept the egress. |

Recommendation **(b)**, applied to all remote providers (old and new) so the rule has one shape.
Lane L-EGR owns it (backend only, behind the egress tests in §16.4).

### 6.4 The LLM redaction detector is local-only

`services/redaction/detectors/llm.py:80` builds the user's LLM and sends raw text to find PII.
Change: resolve the connection through the per-task resolver with task `redaction_detection`,
and if `is_local_provider(service.config)` is false, return `[]` with a logged, counted skip
reason (`llm_detector_skipped_remote`), never a call. The per-task assignment UI (§9.4) offers
only local connections for this task and explains why. Red test: a remote-configured detector
makes zero HTTP calls.

### 6.5 Provider data-use facts the UI and docs must state (official sources)

| Provider | Retention / training (paid API) | What the docs must say |
|---|---|---|
| Groq | "By default, Groq does not retain customer data for inference requests"; may log inputs/outputs up to 30 days for reliability/abuse; Zero Data Retention toggle in Data Controls. ([Groq: your data](https://console.groq.com/docs/your-data)) | Recommend enabling ZDR. |
| Gemini (AI Studio) | **Unpaid tier:** Google uses content "to provide, improve, and develop" products; "human reviewers may read, annotate, and process your API input and output"; "Do not submit sensitive, confidential, or personal information to the Unpaid Services." **Paid:** "Google doesn't use your prompts" to improve products; prompts logged for a limited period for abuse detection. EEA/CH/UK unpaid follows paid terms. ([Gemini API terms](https://aistudio.google.com/docs/terms)) | **Must use a paid (Cloud Billing) key.** The connection form shows this warning for `gemini`. |
| Vertex AI | GCP terms, enterprise data governance; ADC only on the OpenAI-compatible path. ([Vertex OpenAI compatibility](https://docs.cloud.google.com/vertex-ai/generative-ai/docs/start/openai)) | Enterprise/GCP-procurement path; token counts estimated if no usage block (§8.3). |
| Tinfoil | Inference in TEEs; SDKs verify attestation per connection and refuse on failure; "OpenAI-compatible clients don't perform connection-time attestation themselves... we strongly recommend using the proxy". ([coding agents guide](https://docs.tinfoil.sh/tutorials/coding-agents), [attestation architecture](https://docs.tinfoil.sh/verification/attestation-architecture), [FAQ](https://tinfoil.sh/security-and-privacy-faq)) | State plainly what is and is not verified by our client (D3). SOC 2 Type II; no FIPS or FedRAMP claim (#378 REV 2 §1.2, re-check on the day). |

---

## 7. Architecture D: per-task model assignment, health, usage and cost

### 7.1 Per-task assignment (owner addition)

Today a user has one active configuration (`UserSetting` `active_llm_config_id`, read in
`llm_factory._resolve_user_llm_settings`, `llm_factory.py:164-286`), and chat can pin a model
per conversation (`create_from_config_id`). Industry practice is a default model per task type:
Dify's "Default Models" sets a model per task (reasoning, embedding, rerank, speech-to-text,
TTS) ([Dify model configuration](https://docs.dify.ai/en/guides/model-configuration/readme));
LibreChat lets an endpoint name a separate `titleModel` for titles
([LibreChat custom endpoints](https://www.librechat.ai/docs/configuration/librechat_yaml/object_structure/custom_endpoint)).

**Tasks** (`core/enums.LLMTask`, StrEnum):

| Task | Callers today (factory call sites, `rg create_from_`) |
|---|---|
| `summary` | `tasks/summarization.py` (4), `api/endpoints/files/bulk_action_handlers.py` |
| `chat` | `api/endpoints/chat/messages.py` (default for new conversations; a conversation's pinned model still wins) |
| `speaker_suggestions` | `tasks/speaker_identification_task.py` (2) |
| `topics` | `tasks/topic_extraction.py`, `services/topic_extraction_service.py` (2), `api/endpoints/topics.py` (2) |
| `redaction_detection` | `services/redaction/detectors/llm.py` (local-only, §6.4) |

Resolution: `assigned connection for (user, task)` → else the user's active (default)
connection → else the system env provider (unchanged rules: an active-but-unusable assignment
raises `LLMConfigurationError`, never falls through, `llm-features.md` "Resolution order").
Implement as a `task: LLMTask | None = None` parameter on `create_from_settings`,
`create_from_user_settings`, `describe_for_user` and `is_configured_for_user`, threaded through
`_resolve_user_llm_settings`. Every caller in the table passes its task; a structural test
fails on a factory call in `app/` without `task=` (allowlist: `llm_status.py`, which reports the
default).

Storage: table `llm_task_assignment` (v490, §14): `id int PK`, `user_id int FK user ON DELETE
CASCADE`, `task varchar(32)`, `llm_config_id int FK user_llm_settings ON DELETE CASCADE`,
`created_at`, `updated_at`; `UNIQUE (user_id, task)`; index on `llm_config_id` (for "which tasks
use this connection" and for the cascade). A table, not more `UserSetting` keys, because the FK
gives referential integrity: deleting a connection removes its assignments and the task falls
back to the default, instead of leaving a dangling pointer that raises (the current
`active_llm_config_id` behaviour). Access is re-checked at resolution time (own, system, or
shared-usable, exactly the `shared_usable_by` predicate `_resolve_user_llm_settings` uses).

Budget: unchanged. `llm_budget` enforces at `chat_completion` / `chat_completion_stream`
whatever connection served the call.

### 7.2 Health per connection

Existing: `last_tested`, `test_status`, `test_message` on `user_llm_settings` (set by the
connection test). Add runtime health (v491): `last_used_at`, `last_error_at`,
`last_error_code varchar(64)` (a code from a closed set: `auth_failed`, `rate_limited`,
`model_not_found`, `quota_exceeded`, `timeout`, `provider_error`, `budget_refused`, `egress_refused`),
**never** provider error text (it can echo prompt content). Written by one helper,
`services/llm_connection_health.record_outcome(config_id, outcome)`, called from the metering
settle seam (`llm_metering._account_call`) so every feature is covered without per-feature code.
Writes are throttled (update `last_used_at` at most once a minute per config via a conditional
`UPDATE ... WHERE last_used_at < now() - interval '60 seconds'`), so a chat stream does not write
per token. The pattern is LiteLLM's per-deployment healthy/unhealthy list with the error kept
on the unhealthy entry ([LiteLLM health](https://docs.litellm.ai/docs/proxy/health)); we record
passively from real traffic instead of spending tokens on a background probe, and keep the
explicit "Test connection" for active checks.

### 7.3 Usage and cost per connection

`usage_event` (`models/usage_event.py:33`) records LLM usage via `llm_usage.py` /
`llm_call_events.py`, keyed by user, org, file and event type; the connection is not recorded.
Add `usage_event.llm_config_id int NULL FK user_llm_settings ON DELETE SET NULL` and index
`(llm_config_id, created_at)` (v492, §14). `LLMConfig` gains `config_id: int | None` (set by the
factories; `None` for the env system provider). The connection card shows tokens over the last
30 days and estimated cost where `chat/pricing.get_rate` prices the model ("not priced"
otherwise, matching the module's rule that a confident $0.00 is worse than a blank).

**Pricing for the new providers (D6):** recommend **no rate tables** in this milestone. Groq's
price for `openai/gpt-oss-120b` changed between 2026-09-09 and today; Gemini's Flash rate was
introductory with a dated rise; output billing includes thinking tokens. Tinfoil publishes live
per-model pricing on its public `GET /v1/models` (fields `inputTokenPricePer1M`,
`outputTokenPricePer1M`, `cachedInputTokenPricePer1M`), which makes it the one provider whose
rate could be read rather than transcribed; that is a follow-up issue for #790, not this
milestone.

---

## 8. The four providers: vendor facts (official docs, cited)

All four are added as **registry entries** (§4) in lane L-PROV, one commit each, in the order
Groq, Gemini, Vertex, Tinfoil (cheapest and least ambiguous first; Tinfoil last because its
scope is an owner decision). Each commit carries: enum member, spec, catalog entry, env
settings + `.env.example`, i18n name key in 12 locales, a provider note string in 12 locales
where §9.6 calls for one, the locality test line, a wiring test, recorded fixtures, docs.

### 8.1 Groq (#380)

| | Fact | Source |
|---|---|---|
| Base URL | `https://api.groq.com/openai/v1` (the `/v1` is load-bearing) | [Groq OpenAI compatibility](https://console.groq.com/docs/openai) |
| Auth | `Authorization: Bearer <key>`; do not validate a key prefix | same |
| Rejected params (400) | `logprobs`, `logit_bias`, `top_logprobs`, `messages[].name`; `n` must be 1; `temperature: 0` becomes `1e-8` | same |
| Default model | `openai/gpt-oss-120b`, 131,072 context / 65,536 completion, production; `openai/gpt-oss-20b` cheaper | [Groq models](https://console.groq.com/docs/models) |
| Deprecated | `llama-3.3-70b-versatile` shut down 2026-08-16 for free/developer tiers (replacement `openai/gpt-oss-120b`); `qwen/qwen3.6-27b` shut down 2026-09-14 | [Groq deprecations](https://console.groq.com/docs/deprecations) |
| Spec | `BEARER`, `API_KEY`, `requires_api_key=True`, `OPENAI_SSE`, `discovery=OPENAI_MODELS`, `supports_custom_url=True`, `accepts_stream_usage_option`: **True after one live call confirms the usage chunk** (fixtures recorded then); until then False | this plan, §16.6 |
| Guard | Add a registry-level `rejected_params` set and a unit test that `_prepare_openai_payload` never emits one for a provider that rejects it (protects against a future shared-payload change). | this plan |

### 8.2 Gemini via the OpenAI-compatible layer (#379)

| | Fact | Source |
|---|---|---|
| Base URL | `https://generativelanguage.googleapis.com/v1beta/openai/` | [Gemini OpenAI compatibility](https://aistudio.google.com/docs/openai) |
| Auth | `Authorization: Bearer $GEMINI_API_KEY` | same |
| Status | "Support for the OpenAI libraries is still in beta while we extend feature support." | same |
| Streaming | `stream: true` documented; `stream_options={'include_usage': True}` appears in an official sample | same |
| Reasoning | `reasoning_effort` mapped per model family; "Reasoning cannot be turned off for Gemini 3 or Gemini 4 models." `reasoning_effort` and `thinking_level`/`thinking_budget` cannot be combined | same |
| Unknown params | The compat page now says other parameters "will be silently ignored" (image section); AI Studio has historically returned 400 on `logprobs` and penalties. Treat as 400 (`rejected_params`). | same; #379 REV 2 §3 |
| Models list | `GET .../v1beta/openai/models` | same |
| Default model | `gemini-3.8-flash` (Stable). Gemini 4 models (`gemini-4-carbon`/`neon`/`hydrogen`, 1M context) exist without a stability badge. `max_context_length=1048576`. | [Gemini models](https://aistudio.google.com/docs/models) |
| Data use | Paid key required for transcripts (§6.5) | [Gemini API terms](https://aistudio.google.com/docs/terms) |
| Spec | as Groq; `[DONE]` sentinel not documented, so `parse_openai_sse` must end cleanly on stream close (test with a fixture that has no `[DONE]`) | #379 REV 2 §3 |

**Native dialect not taken** (D4 in the issue; recommendation unchanged): it needs a second
stream URL per provider, a new payload builder, extractor and parser, for nothing the three
acceptance criteria need.

### 8.3 Vertex AI via the OpenAI-compatible endpoint + `google-auth` (#382)

| | Fact | Source |
|---|---|---|
| Endpoint | `https://aiplatform.googleapis.com/v1/projects/{project_id}/locations/{location}/endpoints/openapi` (+ `/chat/completions`), `location = "global"` in Google's samples; regional hosts `https://{region}-aiplatform.googleapis.com/...` for data residency | [Vertex OpenAI compatibility](https://docs.cloud.google.com/vertex-ai/generative-ai/docs/start/openai) |
| Auth | "Only Google Cloud Auth is supported using the OpenAI library"; ADC access token passed as the bearer; no API keys on this path | same |
| Token lifetime | "Access tokens live for 1 hour by default. After expiration, they must be refreshed." | same |
| Model IDs | prefixed, e.g. `google/gemini-3.5-flash`; default `google/gemini-3.8-flash` if listed for Vertex on the day, else the newest listed Flash | same |
| Usage | `stream_options` is not in Vertex's supported list and unsupported params are ignored, so **no usage chunk is expected**: `accepts_stream_usage_option=False`, token counts are estimates, and the docs say so | #382 REV 2 §3 |

Implementation: `backend/app/services/llm_vertex_auth.py` (~60 lines) using
`google.auth.default(scopes=[cloud-platform])` and `credentials.refresh(google.auth.transport.requests.Request())`,
reading `credentials.token_state` (the `valid`/`expired` properties are deprecated since
google-auth 2.24.0). Token cached on the `LLMService` instance, refreshed under the existing
`self._session_lock` pattern (`llm_transport.py`), never minted at import time, a resolution
failure cached for the life of the service (no per-request metadata-server probes). `_get_headers`
reads the cached token via the `GCP_ADC` auth scheme. `google-auth` becomes a **declared direct
dependency** (today transitive via `google-cloud-speech`) in `requirements.txt`,
`requirements-lite.txt`, `requirements-ci.txt`; `./scripts/check-dependency-parity.sh` proves it.

Why not `google-genai` (now installable, §2): it is a second HTTP stack beside
`_endpoint_session` (no SSRF pinning, no shared retry policy), and Bedrock's SDK path already
shows the cost of a parallel transport (six special branches). Recorded as D5 in case the owner
prefers the SDK on principle.

Connection test: a real one-token generation (as Bedrock does), because it proves the IAM role
can invoke, which a models list cannot. Express-mode API keys do not work on the OpenAI
endpoint (#382 REV 2 §3.2); do not add an API-key field.

### 8.4 Tinfoil (#378)

| | Fact | Source |
|---|---|---|
| Base URL | `https://inference.tinfoil.sh/v1`, OpenAI-shaped | #378 REV 2 §3 |
| Models | Public unauthenticated `GET /v1/models`, entries carry `type`, `context_window` and live pricing. Today: chat models `gpt-oss-120b` (131,072), `gemma4-31b` (262,144), `llama3-3-70b`, `glm-5-3`, `deepseek-v4-1-flash`, `kimi-k3-1-pro`, `inkling-2-small`; plus safety, embedding, audio, tts, tool and decision models | live probe of `https://inference.tinfoil.sh/v1/models`, 2026-12-06 |
| Verification | SDK checks the attestation chain to the AMD root and the Sigstore bundle, pins TLS to the attested key: "If they differ, verification fails and no data is sent." | [Tinfoil attestation architecture](https://docs.tinfoil.sh/verification/attestation-architecture) |
| Plain clients | "OpenAI-compatible clients don't perform connection-time attestation themselves... we strongly recommend using the proxy"; local proxy at `http://127.0.0.1:3301/v1` | [Tinfoil coding-agents guide](https://docs.tinfoil.sh/tutorials/coding-agents), [tinfoil-cli](https://github.com/tinfoilsh/tinfoil-cli) |
| SDK | `pip install tinfoil`, `from tinfoil import TinfoilAI`; 0.15.0 requires `openai>=3.26.0`, `sigstore>=4.3.0`, `pyopenssl>=25.0.0`, `tinfoil-ehbp>=0.3.0` and more | [Tinfoil Python SDK](https://docs.tinfoil.sh/sdk/python-sdk), PyPI JSON |

Discovery must filter Tinfoil's list to `type == "chat"` (generic rule in the discovery code:
when entries carry a `type`, keep chat models only). Default model `gpt-oss-120b`; four of the
seven chat models today are Chinese-lab open weights, which matters to some public-sector
customers (#378 provenance comment): the default stays a US/EU-lab model, and pinning is an
operator practice (D3 sub-point).

**Scope is D3.** Recommended (a): ship the registry entry with an honest provider note
("Requests go to Tinfoil's enclaves, but this server does not verify the enclave attestation.
To verify it, run the Tinfoil proxy and point the base URL at it."), and a follow-up issue for
verified transport. Option (c), running `tinfoil-proxy` as an optional compose sidecar, is now
cheap and needs no Python dependency, but the sidecar is a local hostname: a `tinfoil` provider
pointed at it stays **remote** by construction (the provider-name test short-circuits before the
hostname, §6.1), which is the correct answer and the reason it must be the `tinfoil` provider,
never `custom`. The UI must never claim a cryptographic guarantee the client did not check.

---

## 9. Connection setup and management UI (owner addition)

### 9.1 Reference products (what "industry standard" means here)

| Product | Pattern we take | Source |
|---|---|---|
| **Open WebUI** | A "Manage Connections" list; **Add Connection** form with URL, API key, model-ID allowlist; a **Verify Connection** button that calls `/models` with the bearer and reports "Server connection verified"; a per-connection enable toggle that keeps settings; saving does not itself test | [Open WebUI: OpenAI-compatible connections](https://docs.openwebui.com/getting-started/quick-start/connect-a-provider/starting-with-openai-compatible) |
| **LiteLLM proxy UI** | Provider-specific credential fields (Vertex shows project, location, credentials); reusable named credentials; **Test Connection** "re-verifies the model against the provider using its stored credentials"; model info returned with keys masked; per-deployment health with the error kept on unhealthy entries | [LiteLLM model management](https://docs.litellm.ai/docs/proxy/model_management), [LiteLLM health](https://docs.litellm.ai/docs/proxy/health) |
| **Dify** | Provider cards with **Add API Key**; the key is validated before the provider becomes usable; **Default Models** per task type; empty default makes dependent features stop working (we show that state instead) | [Dify model configuration](https://docs.dify.ai/en/guides/model-configuration/readme) |
| **LibreChat** | `models.fetch` with `models.default` as fallback when fetching fails; a separate model per auxiliary task (`titleModel`); `dropParams` for providers that reject parameters (our `rejected_params`) | [LibreChat custom endpoints](https://www.librechat.ai/docs/configuration/librechat_yaml/object_structure/custom_endpoint) |
| **Vercel AI SDK** | One registry, `provider:model` identity; providers configured once and resolved by id | [AI SDK provider registry](https://ai-sdk.dev/docs/reference/ai-sdk-core/provider-registry) |

### 9.2 Add-connection flow (a stepper inside one modal)

Replaces the single long form in `LLMConfigModal.svelte` (1,068 lines today). Steps, each a
component, each keyboard-reachable, with Back/Next and a visible step indicator
(`aria-current="step"`):

1. **Choose provider.** A searchable grid of provider cards rendered from
   `GET /llm-settings/providers` (logo-free text cards: name, one-line description, an
   egress badge "Runs on your network" for `vllm`/`ollama`/`custom` hints and "Cloud provider"
   for the rest, and a credential-kind hint: "API key", "Google Cloud credentials", "AWS").
   Groups: "Cloud providers", "Self-hosted", "Other OpenAI-compatible".
2. **Connect.** Fields come from the catalog's `credential` and `supports_custom_url`:
   name; API key (write-only, `autocomplete="off"`, show/hide toggle); base URL (prefilled with
   `default_base_url`, editable only when `supports_custom_url`); Vertex project id and region
   (region as a combobox: `global` plus common regions); Bedrock region and optional AWS keys
   (existing `LLMBedrockFields.svelte`). Provider notes render here from catalog i18n keys
   (Gemini paid-key warning, Tinfoil attestation note, Vertex ADC note, Bedrock note).
3. **Choose model.** If `discovery != none`, a **Fetch models** button (auto-run once when the
   step opens and the credentials are present) lists models from the provider's endpoint, with a
   search box; the catalog `default_model` is preselected; a free-text field is always available
   (LibreChat's fallback rule) for providers whose list fails or is huge (OpenRouter). Context
   window: prefilled from the catalog or the measured value (`llm_context_window`), editable,
   with the existing explanation that it is the context window, not a response cap.
4. **Test connection.** Runs `POST /llm-settings/test` (new config) or
   `POST /llm-settings/test-config/{uuid}` (existing). Shows a clear result: success with
   latency and the model that answered, or failure with a **reason from a closed set** and a
   human sentence (auth failed: "The provider rejected the API key"; model not found; endpoint
   unreachable; blocked private endpoint (`LLM_ALLOW_PRIVATE_ENDPOINTS`); rate limited; ADC not
   available on the server). Never echo raw provider text.
5. **Save.** Enabled after a successful test. A secondary "Save without testing" is available
   after a failed or skipped test, records `test_status = untested`, and shows a warning badge on
   the card (Open WebUI saves untested; we allow it but make the state visible). Decision D7.

After save, if the user has no default connection yet, offer "Use this connection for all tasks"
(sets the default) or "Choose tasks..." (opens §9.4).

### 9.3 Connection management

`LLMSettings.svelte` (1,034 lines) is split: `LLMConnectionList.svelte`,
`LLMConnectionCard.svelte`, `LLMTaskAssignments.svelte`, `LLMEgressBadge.svelte`,
`LLMConnectionHealth.svelte`; existing `LLMUsagePanel`, `LLMUserSpendCard`, `LLMBudgetAdminCard`
stay.

Each card shows: name, provider display name, model, **egress badge** (§9.5), **health**
(§9.7), **tasks using it** (chips: Summary, Chat, Speaker suggestions, Topics, Redaction
detection), shared/owner info (existing), and actions in a menu:

- **Edit** (opens the stepper at step 2 with values, key masked).
- **Replace key** (write-only field; saving re-runs the test).
- **Test now**.
- **Disable / Enable** (`is_enabled`, v495; `is_active` is the exclusive default mirror). A
  disabled connection is skipped by the resolver, its task assignments fall back to the default,
  and the card says so. A disabled connection cannot be made the default (409
  `llm_connection_disabled`) and the default cannot be disabled (409
  `llm_default_connection_cannot_be_disabled`); a disabled default of someone using a shared
  connection is refused like a deleted one, never replaced by the system provider.
- **Delete** with a confirmation dialog that names the tasks that will fall back to the default
  ("Chat and Summary use this connection. They will use <default> after deletion."); typed
  confirmation is not needed.
- **Set as default**.

Secrets are never displayed after save (§5.3).

### 9.4 Per-task model selection

A "Models for each task" panel: one row per `LLMTask` with a select of enabled connections the
user may use (own, system, shared), "Default (<name>)" as the first option, and a one-line
explanation per task. Rules shown inline:

- `redaction_detection` lists **local connections only**, with the reason (§6.4).
- `speaker_suggestions` carries the existing note that suggestions are never applied
  automatically.
- A row whose assigned connection is disabled or failing shows the health state.

API in §15.

### 9.5 Egress visibility

Every connection card and every task row shows a badge computed **server-side** by
`is_local_provider` (exposed as `egress: "local" | "remote"` on `UserLLMSettingsPublic`; the
schema already imports the guard at `schemas/llm_settings.py`, see `rg is_local_provider
backend/app/schemas`). Remote badge tooltip and inline note: "Cloud provider. Transcript text is
masked for personal information before it is sent." plus, under D1 option (a) only, the
redaction-off warning. Local badge: "Runs on your network. Transcript text is not masked." The
badge never comes from the client (the classification needs DNS resolution and must fail closed).

### 9.6 No provider branches in the UI

Every provider-specific affordance comes from catalog fields: `credential_kind`, `discovery`,
`supports_custom_url`, `base_url_hint` (`local` | `cloud` | `none`), `note_keys` (i18n keys),
`default_model`, `max_context_length`, `suggested_regions`. A vitest test renders the stepper for
every catalog entry and asserts the right fields appear; an ESLint `no-restricted-syntax` rule
(or a unit test grepping `LLMConfig*.svelte`) forbids `provider === '<literal>'` in the settings
components.

### 9.7 Health and cost on the card

- Health: "Healthy" (last call succeeded), "Last error: <reason> at <time>" (from §7.2 codes),
  "Not tested", "Never used". Tooltip with last test result.
- Usage: tokens (30 days) and estimated cost from §7.3, or "not priced".

### 9.8 Standard UI requirements (checklist for review)

- Empty state (no connections): an explanation of what an LLM is used for here, a primary
  "Add connection" button, and a note that transcription works without one.
- Loading states: skeleton list; spinners on Fetch models / Test; buttons disabled while
  pending; no layout jump.
- Error states: inline, specific, with a retry; network failure distinct from provider failure.
- Keyboard: full stepper and menus by keyboard; focus moves to the step heading on step change;
  focus returns to the triggering control on close; `Escape` closes with an unsaved-changes guard
  (existing `isDirty` logic).
- Screen readers: labelled fields, `aria-describedby` for notes and errors, `aria-live="polite"`
  for test and fetch results, badges have text (not colour only).
- Light/dark parity: use the existing theme tokens; the style-literal guard hook must pass.
- i18n: all copy in 12 locales; prose translated (not English copies); `ar` RTL checked in the
  browser; base URLs and keys keep `dir="ltr"` (existing pattern).
- Frontend types from the contract (`npm run generate:api-types`), never hand-written unions:
  replace the hand-written `LLMProvider` union in `llmSettings.ts:7-14` with the generated type.

### 9.9 Browser check and screenshots (required in lane L-UI)

Type-check is not a feature check. The lane must, against `./opentr.sh start dev --fresh
v0100ui --with-mock-llm` (a fresh stack, never live data):

1. Walk the add flow for one provider of each credential kind (api_key via `groq` pointed at the
   mock, local `custom`, `vertex` with a stubbed ADC is not reachable from the UI: show the
   "ADC not available" failure state instead), the edit/replace-key/disable/delete flows, and
   the task panel, with `~/bin/browser-tools/browse.js` (`--display=:13` on XRDP per root
   `CLAUDE.md`, or the current display), capturing console errors (must be none).
2. Screenshots, light and dark, `en` and `ar`, for: empty state, provider picker, connect step,
   model step, test success, test failure, connection list with badges and health, task panel,
   delete confirmation. Saved for the docs via the `docs-screenshots` skill into
   `docs-site/static/img/screenshots/llm-connections/`.
3. Keyboard-only pass of the stepper; screen-reader labels spot-checked with the accessibility
   tree from Playwright (`page.accessibility.snapshot()`).

The lane report lists the screenshot paths and any console errors.

---

## 10. Note templates (#562)

Full evidence: #562 comments of 2026-09-01 and 2026-09-09 (still valid except where §2 says).

### 10.1 What exists

A note template **is** a `SummaryPrompt` (`models/prompt.py:33`), with `content_type`
(validated in `schemas/prompt.py:23-46`, browse route `api/endpoints/prompts.py:179`), a
per-user default (`UserSetting active_summary_prompt_id`), a per-collection default, and a
per-file explicit `prompt_uuid` (`POST /files/{uuid}/summarize`). There must not be a second
entity.

### 10.2 Envelope (decision D8, recommended)

`backend/app/services/summary_envelope.py`, a pure module: `ensure_envelope(parsed: dict) ->
dict` adds the six known keys if missing (`bluf`, `brief_summary`, `key_decisions`,
`action_items`, `follow_up_items`, `speakers_analysis`, as empty values), keeps every key the
prompt emitted, and records `metadata.envelope_filled` (which keys were synthesized). It runs
after `_parse_summary_response`, never instead of tightening it (that would break user
prompts). Curated built-ins set `envelope_version = 1`; user prompts stay `NULL`.

A shared **section rendering rule** (known keys first in a fixed order, then the remaining
top-level keys as `### <Title Cased Key>`, lists as bullets, objects as nested bullets) is
specified once in `summary_envelope.py` as `ordered_sections(summary) -> list[Section]` and used
by the Markdown exporter (§11) and mirrored by `SummaryDisplay.svelte` (which fixes the
unrendered `qa_panel` `Questions[]`). A shared JSON fixture set
(`backend/tests/fixtures/summary_shapes/*.json`, also read by the vitest test) keeps the two
implementations in step.

### 10.3 Provenance and the four dispatch holes

- Stamp `summary_data.metadata.template = {uuid, name, content_type, prompt_text_sha256}` in
  `tasks/summarization._persist_summary` (`tasks/summarization.py:333-375`), and record the
  template uuid in `record_stage(db, file_id, "summary", ...)` (extend `ProvenanceEntry` with
  `template_uuid`).
- `summary_schema_version` (`models/media.py:128`, written as `1` at `summarization.py:358`)
  becomes 2 for envelope summaries and gains a reader (the summary API returns it; the UI shows
  "made with an older template version" when `prompt_text_sha256` differs from the current
  prompt text, D10 = disclose, never auto-regenerate).
- Close the four holes so a retry reuses the template that produced the original (read
  `metadata.template.uuid` from the existing summary, else the collection default, else the
  user default): `tasks/summary_retry.py:140`, `api/endpoints/files/bulk_action_handlers.py:247`,
  `api/endpoints/files/reprocess_dispatch.py:108`,
  `services/task_recovery_post_transcription.py:108`. One helper,
  `services/summary_template_resolution.template_for_redispatch(db, media_file) -> str | None`.
  The test enumerates all four sites (and fails on a fifth `summarize_transcript_task` dispatch
  without `prompt_uuid`).
- Pin the resolver: `prompt_manager._resolve_active_prompt_record`'s `prompt_uuid` branch
  (`prompt_manager.py:95-104`) applies the same usable-by predicate as the user-default branch
  (defence in depth behind the endpoint check); the last-resort fallback
  (`prompt_manager.py:255-262`) returns only a `general` system prompt or `None`, never an
  internal one (`speaker_identification`).

### 10.4 Seeds and content types

Seed `standup`, `one_on_one`, `interview`, and `meeting` (D9: recommend four, since `meeting` is
legal but unseeded and the most requested) in `core/default_prompts.py` and
`initial_data._ensure_system_prompts`. Widen the allowed `content_type` set in every place it is
enumerated (`models/prompt.py` docstring, `schemas/prompt.py` two validators,
`api/endpoints/prompts.py` browse allow-list); a test asserts the four sets are equal. Each seed
emits the six envelope keys. Prompt text is written and validated on a transcript long enough to
hit the chunked path (`llm_chunking.py`), with the mock-LLM for structure and one real local
model run (GPU 1 vLLM) in the wave for quality.

### 10.5 Selection UI

The per-file template select in `SummaryActions.svelte` and the per-collection default already
exist; add the new types to `PromptSettings.svelte`'s type list, show the template name on the
summary header, and render the selector disabled with the existing "no LLM provider
configured" explanation when no LLM is configured (D11). i18n × 12.

### 10.6 Detection stays a suggestion

`content_type_detected` (emitted by the default prompt, read by nothing) stays unread in this
milestone. If surfaced later it is a suggestion chip, never applied.

### 10.7 Cost

Regeneration is covered by the token budget (`llm_budget`, per user per day). Add an idempotence
refusal: a second `POST /files/{uuid}/summarize` with the same template while one is queued or
running returns 409 (`summary_in_progress`), checked before dispatch.

---

## 11. Formats: Markdown export remainder (#564) and the round-trippable JSON

### 11.1 Markdown: include the summary

- `GET /files/{uuid}/export?export_format=md&include_summary=true` (default true when a summary
  exists). The endpoint (`api/endpoints/files/transcript_export.py:150-240`) loads
  `media_file.summary_data`, masks it with `redaction.summary_redaction.mask_summary` using
  **the same** `EffectiveRedactionConfig` and reveal set as the segments, and passes the masked
  dict to `build_markdown`. If masking raises `SummaryMaskingUnavailableError`, return **503**,
  never a summary-less export.
- `MarkdownMeta` gains `summary_template: str | None` (template name) and the builder writes
  `summary_template:` front matter and a `## Summary` section from `ordered_sections` (§10.2),
  then `## Transcript`.
- The `export_locked` floor applies to the summary too (it already governs `cfg`).
- Tests: golden bytes with a hostile title and a hostile summary leaf (`# heading`, `---`,
  `: "`); parse the front matter with `yaml.safe_load` (`pyyaml` is pinned); the redaction gate
  test parametrize (`tests/api/test_transcript_export_redaction_gate.py`, `ALL_FORMATS`) gains an
  `md+summary` case; a masking-outage case asserts 503.

### 11.2 JSON v2: round-trippable

`build_json` (`services/transcript_export_text.py:47-73`) emits `filename`, `duration`,
`segments[{start_time,end_time,speaker,text}]`, `comments`. Widen **additively**:

```json
{
  "schema": "opentranscribe.transcript",
  "schema_version": 2,
  "file": {"uuid": "...", "title": "...", "language": "en", "duration": 4350.2,
           "recorded_date": "2024-03-15", "recorded_date_source": "filename"},
  "speakers": [{"key": "spk_1", "label": "SPEAKER_00", "display_name": "Sarah Chen"}],
  "segments": [{"start_time": 0.0, "end_time": 4.1, "speaker": "Sarah Chen",
                "speaker_key": "spk_1", "text": "...",
                "words": [{"word": "...", "start": 0.0, "end": 0.3}]}],
  "summary": {"template": {"uuid": "...", "name": "Standup", "content_type": "standup",
                           "prompt_text_sha256": "..."},
              "data": {"bluf": "...", "...": "..."}},
  "comments": [],
  "redacted": true
}
```

`speaker` stays for existing consumers; `words` only when the source had them (word timings are
not in the API today, `schemas/media.py`; read them from `TranscriptSegment.words`); `summary`
only when `include_summary` and masked as in §11.1. Publish the schema as
`docs-site/static/schemas/opentranscribe-transcript-v2.json` (JSON Schema 2020-12) and validate
exports against it in tests with `jsonschema` if pinned (check `requirements-test.txt`; if absent,
validate with a Pydantic model `schemas/transcript_export.TranscriptExportV2`, which is also what
the importer parses, so one model serves both directions).

The round trip (exit criterion 3, #797 acceptance 4): export v2 → import (§12) → assert segment
times, text, speaker keys/labels/display names, language, recorded date + source, word timings
(when present) and summary template provenance survive; **assert field presence, not only
equality**.

---

## 12. Transcript import (#797)

Full evidence: #797 comment of 2026-09-09. Corrections in §2.

### 12.1 Shape

A media-less `MediaFile` (D12 = JD1: no new plane), written by a service extracted from
`backend/app/scripts/corpus_injection/` (`model.py`, `timings.py`, `rows.py`, the row-writing half
of `injector.py`) into `backend/app/services/transcript_import/`. The eval CLI becomes a thin
caller; the existing `test_corpus_injection_*` suites pass with import-path edits only. Do not
copy: move and delete.

### 12.2 Components

```text
services/transcript_import/
  model.py        # moved: Word, Turn, MeetingDoc
  timings.py      # moved
  rows.py         # moved, minus the rag_eval block (stays in corpus_injection)
  writer.py       # extracted: upsert_media_file, get_or_create_speakers, write_segments
  parsers/
    base.py       # TranscriptParser: parse(data: bytes, *, hints) -> MeetingDoc
    captions.py   # SRT, WebVTT, SBV via webvtt-py
    opentranscribe_json.py   # schema v1 (current export) and v2 (§11.2)
    registry.py   # extension/format -> parser
  service.py      # import_transcript(...): parse -> timings -> write -> dispatch
api/endpoints/imports.py           # POST /api/imports/transcript, GET /api/imports/formats
tasks/transcript_import_task.py    # imports.ingest_transcript, cpu queue, task_routes entry
```

### 12.3 Parsing library (cited)

`webvtt-py` 0.9.0 (MIT, no dependencies, released 2026-12-06) reads WebVTT, **SRT** (`from_srt`,
or `from_string(..., format="srt")`) and SBV; exposes `caption.voice` / `caption.voices` for
`<v Speaker>` spans and `start_in_milliseconds` / `end_in_milliseconds`; reads bytes via
`from_buffer`. One library covers the three caption formats.
([webvtt-py usage](https://webvtt-py.readthedocs.io/en/latest/usage.html), PyPI JSON). Pin
`webvtt-py==0.9.0` in `requirements.txt`, `requirements-lite.txt`, `requirements-ci.txt`
(parity script). `srt` 3.5.3 (last release 2023) was considered and not needed.

Speaker handling: VTT voice spans → speaker labels; SRT `Name:` prefix is a heuristic, applied
only when the user ticks "Speaker names are written as 'Name:' at the start of lines", and the
import result reports the distinct speaker count found so a one-speaker import of a meeting is
visible (#797 T15). Labels never go through `asr/base.normalize_speaker_label` (it hashes names
away).

### 12.4 Writer rules (from the injector, with the import differences)

- `status = COMPLETED`, `file_size = 0`, `content_type = "text/vnd.opentranscribe.imported-transcript"`
  (new value, distinct from the eval injector's), `source_kind = "import"` (v494, D13),
  `storage_path` = sentinel `no-media/user_{uid}/file_{fid}.imported` (D14), duration from
  `max(end_time)` or the source's declared value, never via the ASR storage helper.
- `recorded_date` only with provenance via `ingest_artifacts.recorded_date.resolve` +
  `recorded_date_service.apply_resolution` (the `ck_media_file_recorded_date_provenance` check).
- Duplicate cues: reuse `rows.separate_duplicate_spans` (the undeclared
  `uq_transcript_segment_content` index) and report the nudge count.
- Speakers: get-or-create (undeclared `UNIQUE(user_id, media_file_id, name)`), `verified=False`.
- Never park a row at `PENDING` (the orphan sweeper hard-deletes it after 30 minutes).
- `completed_at` set **only** if the import dispatched everything the post-transcription
  recovery sweep looks for (summary, topics, speaker LLM), otherwise left `NULL`, so the
  10-minute sweep cannot silently re-enable a summarization the user turned off (D15 = JD6).

### 12.5 Enrichment for a media-less file

Add `media: bool = True` to `enrich_and_dispatch` (`tasks/transcription/enrich.py:31`). With
`media=False` it dispatches search indexing, file facts, redaction detection, and (per the
import's options) summary and topics; it never dispatches speaker attributes (needs audio) or
clustering (needs voiceprints); the plan reports only what was dispatched (already the
behaviour). Imported speakers never auto-link to profiles: a name match is a suggestion the
user confirms (D16 = JD4). The UI shows "No voiceprint (imported transcript)" where a match
confidence would show.

### 12.6 Media-less safety

- **Storage seam refusal (D14):** `MinIOService` presign/get/stream refuse any key under
  `no-media/` with `StorageUnavailableError` (one check, at the seam every reader uses), so a
  forgotten guard fails closed as a 404 instead of a presigned URL to nothing.
- Guards and UI: reprocess/re-transcribe refused (`reprocess.py`, keyed on `source_kind`),
  waveform endpoints (`waveform.py`) 404, media download hidden and refused, player not mounted
  and stream URL not fetched (one `hasPlayableMedia(file)` helper in `frontend/src/lib/`, used
  by every gate on the file page), section heading three-way (audio / video / transcript), a
  provenance panel in place of the player ("Imported transcript, no media. Source: SRT, imported
  <date>").
- `transcript_chunks` `doc_type`: imports index as transcripts (no new `doc_type`), so the v0.11.0
  document plane's predicates are unaffected (#797 T8).
- Imported text is untrusted RAG input: data, never instructions; masking rules unchanged (§6).

### 12.7 API and UI

- `POST /api/imports/transcript` (multipart: `file`, `format` (required: `srt|vtt|sbv|ot_json`,
  no sniffing), `title?`, `language?`, `recorded_date?`, `speaker_prefix_names?`,
  `run_summary?`, `collection_uuid?`) → **202** `{import_uuid, file_uuid}`; size cap (setting,
  default 20 MB), UTF-8/BOM/CRLF tolerant, a separate validator (never widen the audio/video
  `validate_uploaded_file`).
- `GET /api/imports/formats` → the registry, so the UI has no second hardcoded list.
- Progress over the existing file WebSocket notifications.
- UI: an "Import transcript" entry beside Upload, a small dialog (file, format select from
  `/imports/formats`, options), and the result toast with the speaker-count note. i18n × 12.
- Bulk/folder import as a watch-source arm (JD5): phase 2 of this milestone if time allows
  (lane L-IMP3, optional), else rolls to the next release.

---

## 13. Lanes, waves and sequencing

### 13.1 Ground rules (root and user `CLAUDE.md`)

- Integration branch `integration/v0100`, cut from the v0.8.0 release merge. Each lane: its own
  worktree `<repo>/.claude/worktrees/v0100-<lane>`, branch `v0100/<lane>`, shared
  `backend/venv` symlink and shared `node_modules` (never install in a worktree; a lane that
  changes a requirements file installs once).
- Lanes run light checks only: their unit/contract tests (red then green), hooks on touched
  files (`scripts/safe-precommit.sh run --files <paths>`), `scripts/lane-check.sh`. No DB,
  compose, integration, e2e or GPU runs in a lane, except L-UI's browser step (§9.9), which uses
  a `--fresh` stack and is the explicit owner requirement.
- The coordinator merges finished lanes `--no-ff` and runs one wave sweep: full backend suite,
  `scripts/run-integration-tests.sh`, `scripts/e2e/run-e2e.sh` (with `--with-mock-llm`),
  `scripts/safe-precommit.sh run --all-files` and `--hook-stage pre-push`, migration tests on a
  throwaway DB, plan tests. Reds go back to one lane.
- Migrations: numbers reserved in §14; the coordinator re-chains `down_revision` at merge
  (procedure in `backend/app/db/CLAUDE.md`). Read `.claude/work/migration-chain-v080.md` first.
- Commit messages: conventional, one scope.

### 13.2 Lane table

| Lane | Issues | Files (main) | Model / effort | Depends on | Tests (lane) |
|---|---|---|---|---|---|
| **L-SEC** | new security issue (§2) | `api/endpoints/llm_settings.py`, `frontend/src/lib/api/llmSettings.ts`, `LLMConfigModal.svelte` (populateForm only), openapi | sonnet / medium | none | API: route gone; whole-surface "no plaintext key in any response"; vitest: edit mode makes no key fetch |
| **L-REG** | exit criterion 1 | `core/llm_providers.py` (new), `llm_types.py`, `llm_transport.py`, `llm_factory.py`, `llm_stream.py`, `llm_payloads.py`, `llm_health.py`, `llm_http_stream.py`, `llm_service.py`, `api/endpoints/llm_provider_catalog.py`, `llm_model_discovery.py`, `llm_connection_tests.py`, `schemas/llm_settings.py` (catalog fields) | **opus / high** (risky transport refactor) | none | golden seam test written first against old code; registry tests; AST guard (no provider branches outside registry); existing LLM suites green with import edits only |
| **L-EGR** | owner rule, D1 | `services/redaction/llm_guard.py` (masking floor only, never the allow-list), `services/chat/masking.py`, `core/constants.py`, `services/redaction/detectors/llm.py`, admin setting UI toggle + i18n | **opus / high** (security) | L-REG | unit: remote + redaction off ⇒ masked (or `RedactionNotReadyError`); local ⇒ unchanged; LLM detector makes zero calls for remote; red-check tree for each |
| **L-TPL1** | #562 phases 0-2 | `services/summary_envelope.py` (new), `services/summary_template_resolution.py` (new), `tasks/summarization.py`, `utils/prompt_manager.py`, the four dispatch sites, `services/file_provenance.py` + schema, migration v493 | sonnet / high | none | envelope property tests; four-sites enumeration test; resolver access test; fallback pin test; migration consistency test |
| **L-IMP1** | #797 phases 0-2 | move `corpus_injection` modules to `services/transcript_import/`; `parsers/*`; `enrich.py` `media=False`; requirements (+`webvtt-py`) | sonnet / high | none | parser units (BOM, CRLF, overlapping cues, literal `-->` in text, end<start, voice spans, SRT name prefix); corpus-injection suites unchanged; enrich no-audio dispatch test (red before) |
| **L-PROV** | #380, #379, #382, #378 | registry entries, `core/enums.py`, `core/settings_providers.py`, `.env.example`, `services/llm_vertex_auth.py` (new), requirements (`google-auth` declared), catalog, locales × 12, docs (`README.md`, `docs-site/docs/features/llm-integration.md`, `docs-site/docs/configuration/environment-variables.md`, `services/CLAUDE.md`, `services/notes/llm-features.md`) | sonnet / high | L-REG | per provider: wiring test, locality line (red-checked), recorded-fixture replay (§16.2), rejected-params guard; Vertex: stubbed `google.auth.default`, token caching under lock, no token in any log/message |
| **L-TASK** | owner addition (backend of §7, §9.4-9.7) | `core/enums.py` (`LLMTask`), `models/llm_task_assignment.py` (new), `services/llm_task_queries.py` (new), `llm_factory.py` (task param), every factory caller (§7.1 table), `services/llm_connection_health.py` (new), `llm_metering.py`, `llm_usage.py`, `models/usage_event.py`, schemas, `api/endpoints/llm_task_assignments.py` (new), migrations v490-v492 | sonnet / high | L-REG, L-SEC | resolver tests (assignment > default > system; disabled skipped; dangling impossible via FK); structural test: every factory call passes `task=`; health throttle test; usage per connection; plan tests listed (run in wave) |
| **L-EXP** | #564 remainder, JSON v2 | `api/endpoints/files/transcript_export.py`, `services/transcript_export_markdown.py`, `services/transcript_export_text.py`, `schemas/transcript_export.py` (new), JSON Schema doc | sonnet / high | L-TPL1 | golden md with summary; YAML parse; 503 on masking outage; gate parametrize; JSON v2 schema validation |
| **L-TPL2** | #562 phase 3-4 | `core/default_prompts.py`, `initial_data.py`, `schemas/prompt.py`, `api/endpoints/prompts.py`, `models/prompt.py`, `SummaryDisplay.svelte` (sections renderer), `PromptSettings.svelte`, `SummaryActions.svelte`, idempotence 409, locales × 12 | sonnet / high | L-TPL1 | whole-set seed envelope test; content-type set equality; vitest `qa_panel` renders `Questions[]`; shared shape fixtures; 409 before dispatch |
| **L-IMP2** | #797 phase 3 | `api/endpoints/imports.py`, `tasks/transcript_import_task.py`, `core/celery_routing.py`, `services/transcript_import/service.py`, storage seam refusal, guards (reprocess, waveform, download, speaker clusters), migration v494, frontend import dialog + `hasPlayableMedia` + file page gates + provenance panel, locales × 12 | sonnet / high | L-IMP1, L-EXP (v2 parser shares the Pydantic model) | API: 202, format required, size cap; unit: no-media key refused at the storage seam; vitest: player not mounted; integration/e2e listed as pending wave run |
| **L-UI** | owner addition §9 | `components/settings/LLM*` split (§9.3), stepper components, `LLMTaskAssignments.svelte`, `LLMEgressBadge.svelte`, `LLMConnectionHealth.svelte`, generated types, locales × 12, docs screenshots | sonnet / high (escalate to opus if the stepper state design stalls) | L-SEC, L-REG (catalog fields), L-TASK (API), L-PROV (providers to show) | vitest per component; catalog-driven rendering test; no-provider-literal guard; **browser check + screenshots (§9.9)** |
| **L-IMP3** (optional) | #797 JD5 | `services/watch_sources/` transcript-folder arm | sonnet / medium | L-IMP2 | watch-source unit tests |
| **L-DOCS** | all | `docs-site/docs/features/llm-integration.md` ("Bring your own model" guide with screenshots), `docs-site/docs/features/transcript-import.md` (new), export docs, `README.md` provider list (remove the provider **count** in prose), release notes draft | haiku / medium for mechanical, sonnet / medium for the guides | all | `docs-site` build check (`docs-site/CLAUDE.md` drift checks) |

### 13.3 Waves

| Wave | Lanes (parallel) | Coordinator sweep after merge |
|---|---|---|
| **W1** | L-SEC, L-REG, L-TPL1, L-IMP1 | full backend suite, LLM suites, corpus-injection suites, migration test v493, pre-commit all files + pre-push |
| **W2** | L-EGR, L-PROV, L-TASK, L-EXP, L-TPL2 | + mock-LLM e2e per provider (§16.3), masking control pairs (§16.4), migration tests v490-v492, plan tests, export gate suite |
| **W3** | L-UI, L-IMP2, (L-IMP3) | + import e2e (SRT, VTT, OT-JSON v2 round trip), file page no-media e2e, settings e2e, i18n parity, frontend build/check/test, visual review of L-UI screenshots |
| **W4** | L-DOCS, reds from W3 | full `scripts/run-dev-tests.sh --full`, opt-in live provider tests if keys are provided (§16.6), one real local-model quality run for the template seeds (GPU 1 vLLM, or GPU 2 if idle per root `CLAUDE.md`) |

Release through `./scripts/release.sh` (never by hand). The upgrade rehearsal covers v490-v495.

---

## 14. Database migrations

Numbers start at **v490** (v0.8.0 holds up to v483 and leaves room; read
`.claude/work/migration-chain-v080.md`, derive the head with
`python3 scripts/release-tests/lib/alembic-head.py backend`). Each revision: idempotent raw SQL
(`IF NOT EXISTS` / `DO $$ ... $$`), model + schema updates, a detection arm at the top of
`app/db/migrations.py::_detect_schema_version()`'s ladder, `test_v49x_migration_consistency.py`
using `assert_detected_at_or_after`, the ladder test counts. Procedure:
`backend/app/db/CLAUDE.md`.

| Rev | Lane | Change | Index / query it serves | Plan test |
|---|---|---|---|---|
| `v490_add_llm_task_assignment` | L-TASK | table `llm_task_assignment(id serial PK, user_id int NOT NULL FK user ON DELETE CASCADE, task varchar(32) NOT NULL, llm_config_id int NOT NULL FK user_llm_settings ON DELETE CASCADE, created_at, updated_at)`; `CHECK (task IN (...))` | `UNIQUE (user_id, task)` serves resolution `WHERE user_id=? AND task=?`; `ix_llm_task_assignment_config (llm_config_id)` serves "tasks using this connection" and the FK cascade | resolution and reverse lookup use index scans |
| `v491_add_llm_connection_health` | L-TASK (+ L-PROV for `provider_options`) | `user_llm_settings`: `last_used_at timestamptz`, `last_error_at timestamptz`, `last_error_code varchar(64)`, `provider_options jsonb` (Vertex project/region, §5.2) | written by primary key only; list query already served by `ix_user_llm_settings_user_provider (user_id, provider)` | list by user uses the index |
| `v492_add_usage_event_llm_config` | L-TASK | `usage_event.llm_config_id int NULL FK user_llm_settings ON DELETE SET NULL` | `ix_usage_event_llm_config_time (llm_config_id, created_at) WHERE llm_config_id IS NOT NULL` serves 30-day per-connection totals | per-connection sum uses the partial index |
| `v493_add_summary_prompt_template_fields` | L-TPL1 | `summary_prompt`: `envelope_version smallint NULL`, `prompt_text_sha256 char(64) NULL` (backfill sha for existing rows in the migration) | none new: lookups by `uuid` (existing unique) and by `content_type` (existing index) | browse-by-type uses the existing index |
| `v494_add_media_file_source_kind` | L-IMP2 | `media_file.source_kind varchar(20) NULL` (`NULL` ⇒ upload), `CHECK (source_kind IS NULL OR source_kind IN ('upload','import','url','watch'))` | `ix_media_file_user_source_kind (user_id, source_kind) WHERE source_kind IS NOT NULL` serves "my imported transcripts" filter | filter uses the partial index |
| `v495_add_llm_connection_is_enabled` | coordinator (§9.3 Disable/Enable) | `user_llm_settings.is_enabled boolean NOT NULL DEFAULT true` (`is_active` stays the exclusive default mirror) | none: connections are read by primary key, uuid or user_id | resolver skips a disabled connection; a disabled one cannot be the default; the default cannot be disabled |

`usage_event` is a large table: adding a nullable column without a default is a catalog-only
change in Postgres; build the index `CONCURRENTLY` (outside a transaction, the pattern other
revisions use for large tables, check `backend/alembic/CLAUDE.md`). Integer keys inside; every
new API surface exposes `uuid`s only (`llm_config` by its `uuid`, assignments by `task` name).

---

## 15. API contract changes

All under the existing routers; handlers call one service function; schemas in
`backend/app/schemas/`; regenerate `backend/openapi.json` and the frontend types.

| Change | Route | Notes |
|---|---|---|
| **Removed** | `GET /api/llm-settings/config/{uuid}/api-key` | §5.3 |
| Extended | `GET /api/llm-settings/providers` | `ProviderDefaults` gains `credential_kind`, `discovery`, `base_url_hint`, `note_keys: list[str]`, `rejected_params` (informational), `suggested_regions` (Vertex too) |
| Extended | `UserLLMSettingsPublic` (list/get) | `egress: "local"\|"remote"`, `health: {state, last_used_at, last_error_at, last_error_code}`, `tasks: list[LLMTask]`, `provider_options` (non-secret, Vertex), `usage_30d: {tokens, estimated_cost_usd \| null}` |
| Extended | `POST/PUT /api/llm-settings` | accepts `provider_options` (validated per credential kind); `api_key` write-only (unchanged) |
| Extended | `POST /api/llm-settings/test`, `/test-config/{uuid}` | response gains `reason_code` from the closed set (§9.2 step 4) |
| Extended | `GET /api/llm-settings/openai-compatible/models` | filters typed lists to chat models; used for groq/gemini/tinfoil; Vertex has no discovery |
| New | `GET /api/llm-settings/task-assignments` | `[{task, llm_config_uuid \| null, effective_config_uuid, effective_egress}]` |
| New | `PUT /api/llm-settings/task-assignments/{task}` | body `{llm_config_uuid \| null}`; 422 for a remote connection on `redaction_detection`; 404 for an inaccessible connection |
| Extended | `GET /api/files/{uuid}/export` | `include_summary: bool`; md front matter `summary_template`; json `schema_version: 2` |
| Extended | `POST /api/files/{uuid}/summarize` | 409 `summary_in_progress` |
| Extended | summary read | returns `summary_schema_version`, `metadata.template` |
| New | `POST /api/imports/transcript` | 202; §12.7 |
| New | `GET /api/imports/formats` | registry |
| New (admin) | system setting `redaction.mask_pii_for_remote_llm` | via the existing redaction admin settings endpoint (D1) |

---

## 16. Test plan

Every lane writes its tests **first**, watches them fail against the old code in a
`git archive HEAD` tree under `<repo>/.claude/tmp/ot-redcheck.<lane>/` (never by swapping files
in a shared checkout), then makes them pass. `python3 scripts/audit-tests.py backend/tests` must
report 0 new findings; `cd frontend && npm run test:audit` likewise.

### 16.1 Unit and contract (lanes)

- Registry: every `LLMProvider` member has a spec; every spec resolves endpoint, headers (no bearer
  header built from a blank key), stream parser and stream options; catalog equals
  `set(LLMProvider) - {CLAUDE}` (legacy alias); AST guard against provider branches outside
  `llm_providers.py` (allowlist with reasons for `llm_bedrock.py`).
- Golden seam snapshot (L-REG, written before the refactor).
- `test_env_template_sync.py` for every new env var, both directions.
- Enum-derived parametrizes (`test_llm_streaming.py`, `test_llm_nonstreaming_dialects.py`):
  confirm the new members expanded (`pytest -v | rg <name>`).

### 16.2 Mocked HTTP via recorded fixtures

- Fixtures in `backend/tests/fixtures/llm_providers/<provider>/`: `chat.json` (non-streaming
  response), `stream.sse` (raw bytes as received, including or excluding `[DONE]` as observed),
  `models.json`, `error_401.json`, `error_429.json` + headers. Recorded from a real call by the
  opt-in live test with `--record` (§16.6), secrets and request ids scrubbed by the recorder;
  until a live recording exists, hand-built from the vendor's documented examples and marked
  `"recorded": false` in a sidecar `meta.json`, which a test reports so nobody mistakes them for
  captures.
- Replay: a `ThreadingHTTPServer` stub on `127.0.0.1:0` (precedent:
  `tests/unit/test_http_probe.py:57`) serving the fixture bytes; the provider config's `base_url`
  points at it (the dynamic endpoint form makes this possible; Vertex's derived URL takes a test
  override), with `LLM_ALLOW_PRIVATE_ENDPOINTS` monkeypatched (precedent
  `tests/api/endpoints/test_llm_settings_routes.py`). The stub records the received request so
  tests assert headers (`Authorization` shape), payload keys (no rejected params) and the
  `stream_options` decision. No new HTTP-mocking dependency (vcrpy/pytest-recording would also
  intercept the pinned dial path and still try DNS for the vendor host; the stub needs neither).
- Vertex: `google.auth.default` patched to a stub credential whose `refresh` counts calls;
  assert one refresh per hour-equivalent, under concurrent requests (threads), and none at
  import.

### 16.3 Mock-LLM end to end (wave)

`./opentr.sh start dev --with-mock-llm` (or a `--fresh` stack). For each new provider, register a
config with `base_url=http://mock-llm:5199/v1`, model `mock-gpt`: chat turn (sources frame,
citations, persisted `chunks_used`), summarization, topic extraction, speaker suggestions, usage
event with `llm_config_id`, health `last_used_at` updated; `mock-error` ⇒ `provider_error` frame
and `last_error_code=provider_error`; `mock-empty` ⇒ error, not a silent empty answer.

### 16.4 Egress proofs (wave; do not skip)

- Locality lines per provider (red-checked).
- **Masking control pair** per provider: the same mock URL registered as the provider and as
  `custom`; `redact_before_llm` on, PII the detector actually detects (see
  `redaction/CLAUDE.md` on the Presidio phone-number trap); `mock-echo` returns the prompt;
  assert masked for the provider, unmasked for `custom`.
- D1 (b): the same pair with redaction **off**: masked (or deferred with `RedactionNotReadyError`
  and a dispatched scan) for the provider, unmasked for `custom`.
- Per-task split (§6.2) and the LLM detector local-only rule (§6.4).
- Registry-wide: every non-`{vllm,ollama,custom}` provider is remote for `base_url` values
  `http://localhost:1/v1`, `http://10.0.0.5/v1`, `http://mock-llm:5199/v1`, `None`.

### 16.5 Query-plan tests (wave, throwaway DB)

`EXPLAIN (FORMAT JSON)` assertions that each new query uses its index (§14): assignment by
`(user_id, task)`; assignments by `llm_config_id`; per-connection 30-day usage sum; imported-file
filter; prompt browse by `content_type`. Seed enough rows that the planner prefers the index
(follow the repo's existing plan-test fixtures; `rg -l "EXPLAIN" backend/tests`).

### 16.6 Live provider tests (opt-in)

`backend/tests/integration/test_llm_providers_live.py`, marker `opt_in_gate`, gated by
`gate_enabled("RUN_LIVE_LLM_PROVIDER_TESTS")` plus a per-provider credential
(`LIVE_GROQ_API_KEY`, `LIVE_GEMINI_API_KEY`, `LIVE_TINFOIL_API_KEY`, ADC + `LIVE_VERTEX_PROJECT_ID`);
each skipped with a reason when its credential is absent; registered in
`unit/test_gate_run_env_vars_are_live.py`. Per provider: one streamed turn (assert deltas, a
clean end, whether `[DONE]` and a usage chunk arrived, recorded as facts), one non-streamed call,
models list, a 401 with a bad key. `--record` rewrites §16.2 fixtures. **Only after this passes
for a provider does its spec set `accepts_stream_usage_option=True`.** Never run in CI.

### 16.7 Templates, formats, import (lanes + wave)

As listed in §10-12 and the lane table: envelope property test (`set(ensure_envelope(x)) ⊇
set(x)`), whole-set seed test, four-dispatch-sites test, `qa_panel` vitest, md golden + YAML
parse, 503 on masking outage, JSON v2 schema validation, parser edge cases, no-audio enrichment,
storage seam refusal, import e2e (SRT, VTT, OT-JSON v2), searchable with **non-zero** hits and
`chunk_count == expected`, chat citation resolves to a real segment, file page has no player and
no error text, round trip field presence.

### 16.8 Frontend

`npm run check`, `npm run build`, `npm run test`, `npm run check:i18n`, `npm run test:audit`,
`npm run check:api-types`; the browser step (§9.9) in L-UI and again by the coordinator in W3.

---

## 17. Exact file map

**New (backend)**

- `backend/app/core/llm_providers.py` (L-REG)
- `backend/app/services/llm_vertex_auth.py` (L-PROV)
- `backend/app/services/llm_connection_health.py` (L-TASK)
- `backend/app/services/llm_task_queries.py` (L-TASK, SQL for assignments)
- `backend/app/models/llm_task_assignment.py` (L-TASK)
- `backend/app/api/endpoints/llm_task_assignments.py` (L-TASK)
- `backend/app/services/summary_envelope.py` (L-TPL1)
- `backend/app/services/summary_template_resolution.py` (L-TPL1)
- `backend/app/schemas/transcript_export.py` (L-EXP; `TranscriptExportV2`)
- `backend/app/services/transcript_import/{__init__,model,timings,rows,writer,service}.py`, `parsers/{__init__,base,captions,opentranscribe_json,registry}.py` (L-IMP1/L-IMP2)
- `backend/app/api/endpoints/imports.py`, `backend/app/tasks/transcript_import_task.py` (L-IMP2)
- `backend/alembic/versions/v490_add_llm_task_assignment.py`, `v491_add_llm_connection_health.py`, `v492_add_usage_event_llm_config.py`, `v493_add_summary_prompt_template_fields.py`, `v494_add_media_file_source_kind.py`
- Tests: `tests/unit/test_llm_provider_registry.py`, `test_llm_seam_golden.py`, `test_no_provider_branches_outside_registry.py`, `test_llm_{groq,gemini,vertex,tinfoil}_wiring.py`, `test_llm_vertex_auth.py`, `test_llm_task_assignment.py`, `test_llm_factory_task_param_everywhere.py`, `test_llm_connection_health.py`, `test_remote_llm_masking_floor.py`, `test_llm_redaction_detector_local_only.py`, `test_summary_envelope.py`, `test_summary_redispatch_reuses_template.py`, `test_transcript_parsers.py`, `test_enrich_media_less.py`, `test_storage_refuses_no_media_keys.py`; `tests/api/test_llm_api_key_never_returned.py`, `test_llm_task_assignment_routes.py`, `test_transcript_import_routes.py`, `test_markdown_export_summary.py`, `test_json_export_v2.py`; `tests/integration/test_llm_providers_live.py`, `test_llm_query_plans_v0100.py`, `test_transcript_import_e2e.py`, `test_llm_provider_masking_pairs.py`; `tests/fixtures/llm_providers/**`, `tests/fixtures/summary_shapes/*.json`, `tests/fixtures/transcript_import/*.{srt,vtt,sbv,json}`; `v49x` migration consistency tests.

**Modified (backend)**

- LLM: `core/enums.py`, `core/settings_providers.py`, `core/constants.py`, `services/llm_types.py`, `llm_transport.py`, `llm_factory.py`, `llm_stream.py`, `llm_payloads.py`, `llm_health.py`, `llm_http_stream.py`, `llm_service.py`, `llm_metering.py`, `llm_usage.py`, `models/user_llm_settings.py`, `models/usage_event.py`, `schemas/llm_settings.py`, `api/endpoints/llm_settings.py`, `llm_provider_catalog.py`, `llm_model_discovery.py`, `llm_connection_tests.py`, `api/router.py`; factory callers in `api/endpoints/chat/messages.py`, `files/bulk_action_handlers.py`, `topics.py`, `services/topic_extraction_service.py`, `services/redaction/detectors/llm.py`, `tasks/speaker_identification_task.py`, `tasks/summarization.py`, `tasks/topic_extraction.py`.
- Egress: `services/redaction/llm_guard.py` (masking floor in `resolve_llm_masking` only; `_LOCAL_HOSTED_PROVIDERS` and `is_local_provider` untouched), `services/chat/masking.py`.
- Templates: `tasks/summarization.py`, `utils/prompt_manager.py`, `tasks/summary_retry.py`, `api/endpoints/files/bulk_action_handlers.py`, `api/endpoints/files/reprocess_dispatch.py`, `services/task_recovery_post_transcription.py`, `services/file_provenance.py` + `schemas/processing_provenance.py`, `models/prompt.py`, `schemas/prompt.py`, `api/endpoints/prompts.py`, `api/endpoints/summarization.py`, `core/default_prompts.py`, `initial_data.py`.
- Export: `api/endpoints/files/transcript_export.py`, `services/transcript_export_service.py`, `transcript_export_markdown.py`, `transcript_export_text.py`.
- Import: `scripts/corpus_injection/{injector,rows,model,timings}.py` (become callers / re-exports removed), `tasks/transcription/enrich.py`, `core/celery_routing.py`, `services/minio_service` (storage seam; find the presign/get choke point with `rg "def (presign|get_object|generate_presigned)" backend/app/services`), `api/endpoints/files/reprocess.py`, `files/waveform.py`, `files/__init__.py` (download), `speaker_clusters.py`, `models/media.py`.
- Requirements: `backend/requirements.txt`, `requirements-lite.txt`, `requirements-ci.txt` (`webvtt-py==0.9.0`; `google-auth` declared).
- Config: `.env.example` (GROQ_*, GEMINI_*, VERTEX_*, TINFOIL_*), `backend/openapi.json`.
- Docs/notes: `backend/app/services/CLAUDE.md`, `services/notes/llm-features.md`, `backend/app/tasks/CLAUDE.md`, `backend/app/models/CLAUDE.md`, `backend/alembic/CLAUDE.md` (reserve v490-v494 in the lane table).

**Frontend**

- New: `frontend/src/components/settings/llm/` (`ProviderPickerStep.svelte`, `ConnectStep.svelte`, `ModelStep.svelte`, `TestStep.svelte`, `ConnectionStepper.svelte`, `LLMConnectionList.svelte`, `LLMConnectionCard.svelte`, `LLMTaskAssignments.svelte`, `LLMEgressBadge.svelte`, `LLMConnectionHealth.svelte`, `ReplaceKeyDialog.svelte`), `frontend/src/lib/api/llmTaskAssignments.ts`, `frontend/src/lib/media/hasPlayableMedia.ts`, `frontend/src/components/import/ImportTranscriptDialog.svelte`, `frontend/src/lib/api/imports.ts`; tests beside each.
- Modified: `LLMConfigModal.svelte` (becomes the stepper host or is replaced; delete what is replaced), `LLMSettings.svelte`, `LLMBedrockFields.svelte`, `frontend/src/lib/api/llmSettings.ts` (generated types, delete `getConfigApiKey`, display keys for new providers), `components/SummaryDisplay.svelte` (sections renderer; find with `rg -l SummaryDisplay frontend/src`), `PromptSettings.svelte`, `SummaryActions.svelte`, `routes/files/[id]/+page.svelte` (player/waveform/heading gates, provenance panel), the upload entry point (import button), `frontend/src/lib/api/generated/openapi.d.ts`, `frontend/src/lib/i18n/locales/{ar,de,en,es,fr,it,ja,ko,nl,pt,ru,zh}.json`, `frontend/src/lib/i18n/untranslatedCheck.ts` (provider names as vendor terms).

**Docs site**

- `docs-site/docs/features/llm-integration.md`, `docs-site/docs/configuration/environment-variables.md`, `docs-site/docs/features/transcript-import.md` (new), the export feature page, `docs-site/static/schemas/opentranscribe-transcript-v2.json` (new), `docs-site/static/img/screenshots/llm-connections/*` (new), `README.md`.

---

## 18. Owner decisions needed

Each has a recommended default; lanes proceed on the default unless the owner rules otherwise
before the lane starts.

| # | Decision | Recommended default |
|---|---|---|
| **D1** | With redaction off, do remote providers get unmasked transcripts (today's behaviour)? | **DECIDED by owner 2026-12-07: option (b).** Add the `redaction.mask_pii_for_remote_llm` floor, default on, for all remote providers (§6.3 b). PII scans run for files sent to remote LLMs. |
| **D2** | Refactor to a provider registry in this milestone? | **Yes**, behaviour-preserving first (L-REG), because the exit criterion forbids provider branches and four providers would otherwise add ~40 branch sites. |
| **D3** | Tinfoil scope | **(a)** OpenAI-compatible entry with an honest "attestation not verified by this server; use the Tinfoil proxy to verify" note; follow-up issue for the SDK or the `tinfoil-proxy` sidecar. Default model `gpt-oss-120b` (a US-lab model). |
| **D4** | Gemini dialect | **OpenAI-compatible layer**; paid key required and stated in the UI. |
| **D5** | Vertex transport | **OpenAI-compatible endpoint + `google-auth` ADC token**, default location `global`, regional selectable. `google-genai` is installable now but would be a second transport. |
| **D6** | Price tables for the new providers | **No** (show tokens, "not priced"); follow-up for Tinfoil live pricing under #790. |
| **D7** | May a connection be saved without a passing test? | **Yes, with "Save without testing"**, recorded as untested and badged. |
| **D8** | Summary envelope (six keys + free sections) vs free-form | **Envelope**; user-authored prompts stay `envelope_version NULL` (unchanged behaviour). |
| **D9** | Which templates to seed | **Four**: `standup`, `one_on_one`, `interview`, `meeting`. |
| **D10** | Old summaries when a template is edited | **Nothing automatic; disclose staleness** via `prompt_text_sha256`. |
| **D11** | Template selector with no LLM configured | **Shown disabled with an explanation**, never hidden. |
| **D12** | Imported transcripts: media-less `MediaFile` or a new plane | **Media-less `MediaFile`** with `source_kind='import'`. |
| **D13** | Origin marker | **Column `media_file.source_kind`** (also usable by #365 later). |
| **D14** | `storage_path` for media-less rows | **Keep NOT NULL with a `no-media/` sentinel, refused at the storage seam** (one check, fails closed) plus guards keyed on `source_kind`. Alternative: nullable column, which touches ~90 read sites in ~50 files. |
| **D15** | Does an import trigger LLM summarization? | **On for single-file imports, off for bulk**, as an import option; `completed_at` set only when the sweep's steps were dispatched. |
| **D16** | Imported speakers and profiles | **Suggestion only, user confirms**; never auto-link by name. |
| **D17** | Per-task assignment scope | **Per user** (own, system and shared connections selectable). Organisation-wide per-task defaults are a follow-up. |
| **D18** | #796's round-trip criterion (v0.9.0) | **Amend #796** to require the versioned schema; the demonstration lands here (§11.2). |

---

## 19. Sources

Vendor and library documentation read on 2026-12-06:

- Groq: [OpenAI compatibility](https://console.groq.com/docs/openai), [models](https://console.groq.com/docs/models), [deprecations](https://console.groq.com/docs/deprecations), [your data](https://console.groq.com/docs/your-data)
- Gemini: [OpenAI compatibility](https://aistudio.google.com/docs/openai), [models](https://aistudio.google.com/docs/models), [Gemini API additional terms](https://aistudio.google.com/docs/terms)
- Vertex AI: [OpenAI compatibility](https://docs.cloud.google.com/vertex-ai/generative-ai/docs/start/openai)
- Tinfoil: [Python SDK](https://docs.tinfoil.sh/sdk/python-sdk), [attestation architecture](https://docs.tinfoil.sh/verification/attestation-architecture), [coding agents / proxy](https://docs.tinfoil.sh/tutorials/coding-agents), [security and privacy FAQ](https://tinfoil.sh/security-and-privacy-faq), [tinfoil-cli](https://github.com/tinfoilsh/tinfoil-cli), public `https://inference.tinfoil.sh/v1/models`
- PyPI JSON metadata: `tinfoil` 0.15.0, `google-genai` 3.7.0, `webvtt-py` 0.9.0, `srt` 3.5.3
- Libraries: [webvtt-py usage](https://webvtt-py.readthedocs.io/en/latest/usage.html)
- UI references: [Open WebUI connections](https://docs.openwebui.com/getting-started/quick-start/connect-a-provider/starting-with-openai-compatible), [LiteLLM model management](https://docs.litellm.ai/docs/proxy/model_management), [LiteLLM health](https://docs.litellm.ai/docs/proxy/health), [Dify model configuration](https://docs.dify.ai/en/guides/model-configuration/readme), [LibreChat custom endpoints](https://www.librechat.ai/docs/configuration/librechat_yaml/object_structure/custom_endpoint), [AI SDK provider registry](https://ai-sdk.dev/docs/reference/ai-sdk-core/provider-registry)
- LiteLLM supply-chain incidents: [LiteLLM incident report, 2026-10-21](https://docs.litellm.ai/blog/security-incident-oct-21-2026), [Socket analysis](https://socket.dev/blog/litellm-compromise)

Issue plans this file consolidates (long-form evidence; superseded where §2 says so): issues #380, #379, #382, #378
(REV 2 comments, 2026-09-09; gist `fde247c944bc3bfc855aaecc45d587a8`), #562
(2026-09-01 and 2026-09-09; gists `e01a6bc1d89be9460617a74607e9f5fa`,
`2b2e37bec36e7210818a664749002cc8`), #564 (2026-09-09), #797 (2026-09-09).
