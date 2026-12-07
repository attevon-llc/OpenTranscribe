/**
 * Provider-catalog fixtures for the LLM connection UI tests: one entry per credential kind and
 * per behaviour the form branches on, shaped like `GET /llm-settings/providers`. The UI reads
 * these fields, never a provider name, so a fixture with an invented provider id is as good as
 * a real one (and the catalog-driven tests use exactly that).
 */
import type { LLMProvider, ProviderDefaults, UserLLMSettings } from '$lib/api/llmSettings';

const entry = (o: Record<string, unknown>) =>
  ({
    default_base_url: null,
    max_context_length: null,
    note_keys: [],
    suggested_models: [],
    suggested_regions: [],
    supports_custom_url: false,
    requires_api_key: false,
    description: 'catalog description',
    ...o,
  }) as unknown as ProviderDefaults;

/** An API-key cloud provider with a model list. */
export const OPENAI = entry({
  provider: 'openai',
  default_model: 'gpt-4o-mini',
  default_base_url: 'https://api.openai.com/v1',
  max_context_length: 128000,
  requires_api_key: true,
  supports_custom_url: true,
  credential_kind: 'api_key',
  discovery: 'openai_models',
  base_url_hint: 'cloud',
});

/** A local server: no credential, an editable base URL, its own model list. */
export const OLLAMA = entry({
  provider: 'ollama',
  default_model: 'llama3.2:latest',
  default_base_url: 'http://localhost:11434',
  max_context_length: 128000,
  supports_custom_url: true,
  credential_kind: 'none',
  discovery: 'ollama_tags',
  base_url_hint: 'local',
});

/** Self-hosted, key optional, no default model. */
export const CUSTOM = entry({
  provider: 'custom',
  default_model: '',
  supports_custom_url: true,
  credential_kind: 'api_key',
  discovery: 'openai_models',
  base_url_hint: 'local',
});

/** AWS account fields, no base URL, no model list. */
export const BEDROCK = entry({
  provider: 'bedrock',
  default_model: 'global.anthropic.claude-haiku-4-5-20251001-v1:0',
  credential_kind: 'aws',
  discovery: 'none',
  base_url_hint: 'none',
  suggested_regions: ['us-east-1', 'eu-central-1'],
  suggested_models: ['global.anthropic.claude-haiku-4-5-20251001-v1:0'],
});

/** Server-side Google credentials, non-secret options, admin-only (a provider the UI has no code for). */
export const ADC_PROVIDER = entry({
  provider: 'vertex',
  default_model: 'google/gemini-3.8-flash',
  max_context_length: 1048576,
  credential_kind: 'gcp_adc',
  discovery: 'none',
  base_url_hint: 'none',
  note_keys: ['llm.note.vertex.credentials'],
  requires_admin: true,
  options: [
    {
      name: 'project_id',
      label_key: 'llm.option.vertex.projectId',
      help_key: 'llm.option.vertex.projectIdHelp',
      required: true,
      default: null,
      suggested: [],
    },
    {
      name: 'region',
      label_key: 'llm.option.vertex.region',
      help_key: 'llm.option.vertex.regionHelp',
      required: false,
      default: 'global',
      suggested: ['global', 'us-central1'],
    },
  ],
});

/** A provider no build has heard of: the picker and the form must still draw it. */
export const FUTURE_PROVIDER = entry({
  provider: 'brand-new',
  default_model: 'm-1',
  default_base_url: 'https://api.brand-new.example/v1',
  requires_api_key: true,
  supports_custom_url: true,
  credential_kind: 'api_key',
  discovery: 'openai_models',
  base_url_hint: 'cloud',
  note_keys: ['llm.note.brandNew.retention'],
});

export const CATALOG: ProviderDefaults[] = [
  OPENAI,
  OLLAMA,
  CUSTOM,
  BEDROCK,
  ADC_PROVIDER,
  FUTURE_PROVIDER,
];

/** A saved connection as the list endpoint returns it (derived fields included). */
export function savedConnection(o: Record<string, unknown> = {}): UserLLMSettings {
  return {
    uuid: 'cfg-1',
    user_id: 'u-1',
    name: 'My OpenAI',
    provider: 'openai' as LLMProvider,
    model_name: 'gpt-4o-mini',
    base_url: 'https://api.openai.com/v1',
    max_tokens: 128000,
    temperature: '0.3',
    is_active: true,
    is_enabled: true,
    is_own: true,
    is_shared: false,
    has_api_key: true,
    has_aws_credentials: false,
    test_status: 'success',
    last_tested: '2026-01-02T03:04:05Z',
    egress: 'remote',
    health: { state: 'never_used' },
    tasks: [],
    usage_30d: null,
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
    ...o,
  } as UserLLMSettings;
}
