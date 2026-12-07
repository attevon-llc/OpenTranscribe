import type {
  ConnectionTestRequest,
  LLMProvider,
  LocalEndpointStatus,
  ProviderDefaults,
  UserLLMSettings,
  UserLLMSettingsCreate,
} from '$lib/api/llmSettings';
import { connectFields, providerOptions } from '$lib/settings/llmCatalog';

/** The server's bounds on the context window (`LLM_CONTEXT_WINDOW_MIN/MAX`). */
const CONTEXT_WINDOW_MIN = 512;
const CONTEXT_WINDOW_MAX = 2_000_000;

/**
 * Issue #873: a new configuration's context window must never be a bare literal. This mirrors
 * the backend schema's own default (`UserLLMSettingsBase.max_tokens = 8192`) so an
 * uncatalogued provider still gets a sane starting point; the provider-select handler
 * overwrites it with `ProviderDefaults.max_context_length` as soon as a provider with a known
 * window is picked.
 */
export const SCHEMA_DEFAULT_MAX_TOKENS = 8192;

export interface LLMFormData {
  name: string;
  // A plain string, not LLMProvider: the form is blank before a provider is picked, and stored
  // legacy values (e.g. 'claude') are still compared against in the template.
  provider: string;
  model_name: string;
  api_key: string;
  base_url: string;
  max_tokens: number;
  temperature: string;
  is_active: boolean;
  is_shared: boolean;
  aws_region: string;
  aws_access_key_id: string;
  aws_secret_access_key: string;
  aws_session_token: string;
  clear_aws_credentials: boolean;
  /** Non-secret provider settings the catalog asks for (`ProviderDefaults.options`). */
  provider_options: Record<string, string>;
}

export function blankForm(): LLMFormData {
  return {
    name: '',
    provider: '',
    model_name: '',
    api_key: '',
    base_url: '',
    max_tokens: SCHEMA_DEFAULT_MAX_TOKENS,
    temperature: '0.3',
    is_active: true,
    is_shared: false,
    aws_region: '',
    aws_access_key_id: '',
    aws_secret_access_key: '',
    aws_session_token: '',
    clear_aws_credentials: false,
    provider_options: {},
  };
}

/** The form for editing `config`. The API key and AWS credentials are never pre-filled here. */
export function formFromConfig(config: UserLLMSettings): LLMFormData {
  return {
    name: config.name,
    provider: config.provider,
    model_name: config.model_name,
    api_key: '', // Populated afterwards if one is stored
    base_url: config.base_url || '',
    max_tokens: config.max_tokens,
    temperature: config.temperature,
    is_active: config.is_active,
    is_shared: config.is_shared || false,
    aws_region: config.aws_region || '',
    aws_access_key_id: '',
    aws_secret_access_key: '',
    aws_session_token: '',
    clear_aws_credentials: false,
    provider_options: stringOptions(config.provider_options),
  };
}

function stringOptions(options: UserLLMSettings['provider_options']): Record<string, string> {
  const out: Record<string, string> = {};
  for (const [key, value] of Object.entries(options ?? {})) {
    if (typeof value === 'string') out[key] = value;
  }
  return out;
}

/**
 * A new form for a freshly chosen provider: the catalog's base URL, model and context window,
 * and its options' defaults. Nothing else of the previous provider survives (a stale key or AWS
 * value must never travel to another provider).
 */
export function formForProvider(provider: ProviderDefaults, name = ''): LLMFormData {
  return {
    ...blankForm(),
    name,
    provider: provider.provider,
    base_url: provider.default_base_url || '',
    model_name: provider.default_model || '',
    max_tokens: provider.max_context_length ?? SCHEMA_DEFAULT_MAX_TOKENS,
    provider_options: Object.fromEntries(
      providerOptions(provider)
        .filter((o) => o.default)
        .map((o) => [o.name, o.default as string])
    ),
  };
}

/** A key id without a secret (or the reverse) can never authenticate. */
function isBedrockPairIncomplete(form: LLMFormData): boolean {
  return Boolean(form.aws_access_key_id.trim()) !== Boolean(form.aws_secret_access_key.trim());
}

/** Whether the Connect step's inputs are complete for `providerConfig`. */
export function isConnectStepValid(
  form: LLMFormData,
  providerConfig: ProviderDefaults | undefined,
  editing: boolean
): boolean {
  if (!form.name.trim() || !form.provider || !providerConfig) return false;
  const fields = connectFields(providerConfig);

  // An API key is required only for new configurations
  if (fields.apiKey === 'required' && !form.api_key.trim() && !editing) return false;

  // Providers that support custom URLs need one
  if (fields.baseUrl && !form.base_url.trim()) return false;

  if (fields.aws && isBedrockPairIncomplete(form)) return false;

  return fields.options.every((o) => !o.required || Boolean(form.provider_options[o.name]?.trim()));
}

/** Whether the Model step's inputs are complete. */
export function isModelStepValid(form: LLMFormData): boolean {
  return (
    Boolean(form.model_name.trim()) &&
    form.max_tokens >= CONTEXT_WINDOW_MIN &&
    form.max_tokens <= CONTEXT_WINDOW_MAX
  );
}

export function isFormValid(
  form: LLMFormData,
  providerConfig: ProviderDefaults | undefined,
  editing: boolean
): boolean {
  return isConnectStepValid(form, providerConfig, editing) && isModelStepValid(form);
}

/** Whether "Test connection" has what it needs (a new config must type its key; an edit may reuse it). */
export function isConnectionTestValid(
  form: LLMFormData,
  providerConfig: ProviderDefaults | undefined,
  editingHasStoredKey: boolean
): boolean {
  if (!form.provider || !form.model_name.trim() || !providerConfig) return false;
  const fields = connectFields(providerConfig);
  if (fields.baseUrl && !form.base_url.trim()) return false;
  if (fields.apiKey === 'required' && !editingHasStoredKey && !form.api_key.trim()) return false;
  return fields.options.every((o) => !o.required || Boolean(form.provider_options[o.name]?.trim()));
}

/**
 * The AWS fields belong to the `aws` credential kind only: every other provider's request
 * carries none of them, and a blank credential is simply not sent ("leave blank to keep it").
 */
export function awsFields(form: LLMFormData): Record<string, string> {
  const fields: Record<string, string> = {};
  const entries: Array<[string, string]> = [
    ['aws_access_key_id', form.aws_access_key_id],
    ['aws_secret_access_key', form.aws_secret_access_key],
    ['aws_session_token', form.aws_session_token],
  ];
  for (const [key, value] of entries) {
    if (value.trim()) fields[key] = value.trim();
  }
  return fields;
}

/** The credential and option fields a connection test sends, chosen by the provider's catalog entry. */
export function testCredentialFields(
  form: LLMFormData,
  providerConfig: ProviderDefaults
): Partial<ConnectionTestRequest> & { provider_options?: Record<string, string> } {
  const fields = connectFields(providerConfig);
  return {
    ...(fields.aws ? { aws_region: form.aws_region || undefined, ...awsFields(form) } : {}),
    ...(fields.options.length > 0 ? { provider_options: form.provider_options } : {}),
  };
}

/** A create or update body: the generated create shape plus what the catalog's options add. */
export type LLMSettingsPayload = UserLLMSettingsCreate & {
  provider_options?: Record<string, string>;
  clear_aws_credentials?: boolean;
};

export function buildPayload(
  form: LLMFormData,
  editing: boolean,
  providerConfig: ProviderDefaults
): LLMSettingsPayload {
  const {
    aws_region,
    aws_access_key_id: _id,
    aws_secret_access_key: _secret,
    aws_session_token: _token,
    clear_aws_credentials,
    provider_options,
    ...rest
  } = form;
  // Only a form that passed isFormValid reaches here, so `provider` is a real one.
  const base: LLMSettingsPayload = { ...rest, provider: form.provider as LLMProvider };
  // The key is write-only: a blank field means "keep the stored one", and an empty string
  // would make the server delete it.
  const apiKey = form.api_key.trim();
  if (apiKey) base.api_key = apiKey;
  else delete base.api_key;
  const fields = connectFields(providerConfig);
  if (fields.options.length > 0) base.provider_options = provider_options;
  if (!fields.aws) return base;
  return {
    ...base,
    aws_region,
    ...awsFields(form),
    ...(editing && clear_aws_credentials ? { clear_aws_credentials: true } : {}),
  };
}

/**
 * Everything a test result depends on. A result is shown only while this still matches the
 * form it was run for, so editing a field after a green test never leaves a stale "passed".
 */
export function testFingerprint(form: LLMFormData): string {
  return JSON.stringify([
    form.provider,
    form.model_name.trim(),
    form.base_url.trim(),
    form.api_key.trim(),
    form.aws_region,
    awsFields(form),
    form.clear_aws_credentials,
    form.provider_options,
  ]);
}

export function formatModelSize(size: number): string {
  if (size === 0) return '';
  const gb = (size / 1024 ** 3).toFixed(1);
  return `${gb}GB`;
}

/** Whether the detected-local-servers section shows at all. */
export function showsDiscovery(loading: boolean, endpoints: LocalEndpointStatus[]): boolean {
  return loading || endpoints.length > 0;
}

/** Expanded by default when something is reachable; a user's own toggle (`touched`) wins. */
export function discoveryExpanded(
  touched: boolean,
  expanded: boolean,
  endpoints: LocalEndpointStatus[]
): boolean {
  return touched ? expanded : endpoints.some((e) => e.reachable);
}
