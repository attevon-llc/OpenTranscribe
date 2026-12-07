/**
 * API client for LLM settings management
 */

import axiosInstance from '$lib/axios';
import type { components } from '$lib/api/generated/openapi';

type Schemas = components['schemas'];

// Wire types are the generated contract (`npm run generate:api-types`), never a second
// hand-written copy: a provider or failure class the server adds appears here by itself.
export type LLMProvider = Schemas['LLMProvider'];
export type ConnectionStatus = Schemas['ConnectionStatus'];
export type LLMTask = Schemas['LLMTask'];
export type LLMErrorCode = Schemas['LLMErrorCode'];
export type LLMTestReason = Schemas['LLMTestReason'];
export type LLMCredentialKind = Schemas['LLMCredentialKind'];
export type LLMModelDiscovery = Schemas['LLMModelDiscovery'];
export type LLMBaseUrlHint = Schemas['LLMBaseUrlHint'];
export type ConnectionHealth = Schemas['ConnectionHealthPublic'];
export type ConnectionUsage30d = Schemas['ConnectionUsage30d'];
export type UserLLMSettings = Schemas['UserLLMSettingsPublic'];
/** Request shapes with the server-defaulted fields optional. */
export type UserLLMSettingsCreate = Pick<
  Schemas['UserLLMSettingsCreate'],
  'name' | 'provider' | 'model_name'
> &
  Partial<Omit<Schemas['UserLLMSettingsCreate'], 'name' | 'provider' | 'model_name'>>;
export type UserLLMSettingsUpdate = Partial<Schemas['UserLLMSettingsUpdate']>;
export type ConnectionTestRequest = Schemas['ConnectionTestRequest'];
export type ConnectionTestResponse = Schemas['app__schemas__llm_settings__ConnectionTestResponse'];
export type ProviderDefaults = Schemas['ProviderDefaults'];
export type SupportedProvidersResponse = Schemas['SupportedProvidersResponse'];
export type LocalEndpointStatus = Schemas['LocalEndpointStatus'];
export type LocalEndpointsResponse = Schemas['LocalEndpointsResponse'];
export type ContextWindowStatus = Schemas['ContextWindowStatus'];
export type ContextWindowCapability = Schemas['ContextWindowCapability'];
export type ReasoningOffSwitch = Schemas['ReasoningOffSwitch'];
export type ReasoningCapability = Schemas['ReasoningCapability'];
export type BedrockServerCredentialStatus = Schemas['BedrockServerCredentialStatus'];

/**
 * Client timeout for the reasoning probe. Three real generations ran 107 s on a small local
 * model, past the 60 s default every other call uses. The server bounds the probe at 3 x
 * `LLM_REASONING_PROBE_TIMEOUT_S` (240 s, `backend/app/core/llm_defaults.py`); this waits a
 * little longer than that and stays under nginx's 300 s `proxy_read_timeout`.
 * `backend/tests/unit/test_llm_reasoning_probe_bounds.py` pins all three numbers together.
 */
export const REASONING_PROBE_TIMEOUT_MS = 270_000;

export interface UserLLMConfigurationsList {
  configurations: UserLLMSettings[];
  shared_configurations: UserLLMSettings[];
  active_configuration_id?: string; // UUID
  total: number;
  /**
   * Verdict per configuration uuid. **An absent uuid has never been probed** —
   * treat it as `'unknown'`, i.e. render no control. Keyed by config uuid for
   * convenience only; the underlying measurement belongs to the
   * (provider, endpoint, model) triple, so two configs naming the same model
   * share one verdict.
   */
  reasoning_off_switch?: Record<string, ReasoningOffSwitch>;
}

/**
 * User-friendly provider name for display: the `llm.provider.<id>` string when this build has
 * one, else the provider id itself (a catalog provider the locale files have no name for yet).
 * No provider is named here, so a provider the server adds needs no change in this file.
 *
 * `translate` must be passed in (e.g. `$t`) rather than read via `get(t)` internally so
 * Svelte 5 templates track it as a reactive dependency and re-render on language switch.
 */
export function llmProviderDisplayName(
  provider: string,
  translate: (key: string) => string
): string {
  const key = `llm.provider.${provider}`;
  const name = translate(key);
  return name && name !== key ? name : provider;
}

export class LLMSettingsApi {
  private static readonly BASE_PATH = '/llm-settings';

  /**
   * Get supported LLM providers with their default configurations
   */
  static async getSupportedProviders(): Promise<SupportedProvidersResponse> {
    const response = await axiosInstance.get(`${this.BASE_PATH}/providers`);
    return response.data;
  }

  /**
   * Discover which of this deployment's own dev/test LLM overlay services
   * (vLLM, Ollama, the mock LLM) are reachable right now. Takes no parameters —
   * the set of things it can ever report on is a fixed table on the server
   * (issue #644).
   */
  static async getLocalEndpoints(): Promise<LocalEndpointsResponse> {
    const response = await axiosInstance.get(`${this.BASE_PATH}/local-endpoints`);
    return response.data;
  }

  /** Admin only: does the server's own AWS credential chain resolve, and from what kind of source. */
  static async getBedrockServerCredentials(): Promise<BedrockServerCredentialStatus> {
    const response = await axiosInstance.get(`${this.BASE_PATH}/bedrock/server-credentials`);
    return response.data;
  }

  /**
   * Get all user's LLM configurations
   */
  static async getUserConfigurations(): Promise<UserLLMConfigurationsList> {
    const response = await axiosInstance.get(`${this.BASE_PATH}`);
    return response.data;
  }

  /**
   * Create new LLM configuration for the current user
   */
  static async createSettings(settings: UserLLMSettingsCreate): Promise<UserLLMSettings> {
    const response = await axiosInstance.post(`${this.BASE_PATH}`, settings);
    return response.data;
  }

  /**
   * Update an existing LLM configuration
   */
  static async updateSettings(
    configId: string,
    settings: UserLLMSettingsUpdate
  ): Promise<UserLLMSettings> {
    const response = await axiosInstance.put(`${this.BASE_PATH}/config/${configId}`, settings);
    return response.data;
  }

  /**
   * Delete a specific LLM configuration
   */
  static async deleteConfiguration(configId: string): Promise<{ detail: string }> {
    const response = await axiosInstance.delete(`${this.BASE_PATH}/config/${configId}`);
    return response.data;
  }

  /**
   * Delete all user's LLM configurations (revert to system defaults)
   */
  static async deleteSettings(): Promise<{ detail: string }> {
    const response = await axiosInstance.delete(`${this.BASE_PATH}/all`);
    return response.data;
  }

  /**
   * Set active LLM configuration
   */
  static async setActiveConfiguration(configId: string): Promise<UserLLMSettings> {
    const response = await axiosInstance.post(`${this.BASE_PATH}/set-active`, {
      configuration_id: configId,
    });
    return response.data;
  }

  /**
   * Test connection to LLM provider without saving settings
   */
  static async testConnection(testRequest: ConnectionTestRequest): Promise<ConnectionTestResponse> {
    const response = await axiosInstance.post(`${this.BASE_PATH}/test`, testRequest);
    return response.data;
  }

  /**
   * Test connection using current user's active LLM configuration
   */
  static async testCurrentSettings(): Promise<ConnectionTestResponse> {
    const response = await axiosInstance.post(`${this.BASE_PATH}/test-current`);
    return response.data;
  }

  /**
   * Toggle sharing on a configuration
   */
  static async toggleShare(configId: string, isShared: boolean): Promise<UserLLMSettings> {
    const response = await axiosInstance.put(`${this.BASE_PATH}/config/${configId}`, {
      is_shared: isShared,
    });
    return response.data;
  }

  /**
   * Test connection using a specific configuration
   */
  static async testConfiguration(configId: string): Promise<ConnectionTestResponse> {
    const response = await axiosInstance.post(`${this.BASE_PATH}/test-config/${configId}`);
    return response.data;
  }

  /**
   * Read the recorded reasoning off-switch verdict for a configuration.
   * Never dials the provider.
   */
  static async getReasoningCapability(configId: string): Promise<ReasoningCapability> {
    const response = await axiosInstance.get(`${this.BASE_PATH}/config/${configId}/reasoning`);
    return response.data;
  }

  /**
   * Measure and record whether this model honours a "do not reason" request.
   * Costs three real generations against the configured endpoint, so this is
   * an explicit user action and never automatic.
   */
  static async probeReasoningCapability(configId: string): Promise<ReasoningCapability> {
    const response = await axiosInstance.post(
      `${this.BASE_PATH}/config/${configId}/reasoning-probe`,
      undefined,
      { timeout: REASONING_PROBE_TIMEOUT_MS }
    );
    return response.data;
  }

  /**
   * Read the recorded context-window measurement for a configuration.
   * Never dials the provider.
   */
  static async getContextWindow(configId: string): Promise<ContextWindowCapability> {
    const response = await axiosInstance.get(`${this.BASE_PATH}/config/${configId}/context-window`);
    return response.data;
  }

  /**
   * Discover and record the model's maximum context window. One metadata call
   * (`/v1/models` or `/api/show`) against the configured endpoint — cheap, but
   * still an explicit user action, never automatic.
   */
  static async probeContextWindow(configId: string): Promise<ContextWindowCapability> {
    const response = await axiosInstance.post(
      `${this.BASE_PATH}/config/${configId}/context-window-probe`
    );
    return response.data;
  }

  /**
   * Get available models from an Ollama instance
   */
  static async getOllamaModels(baseUrl: string): Promise<{
    success: boolean;
    models: Array<{
      name: string;
      size: number;
      modified_at: string;
      digest: string;
      details: Record<string, unknown>;
      display_name: string;
    }>;
    total: number;
    message: string;
  }> {
    const response = await axiosInstance.get(`${this.BASE_PATH}/ollama/models`, {
      params: { base_url: baseUrl },
    });
    return response.data;
  }

  /**
   * Get available models from an OpenAI-compatible API endpoint
   * @param baseUrl - The base URL of the API
   * @param apiKey - Optional API key (for new configs)
   * @param configId - Optional config ID (for edit mode - uses stored key)
   * @param provider - Optional provider; the server then uses that vendor's own models URL and
   *   id spelling (Gemini's root is not `/v1`)
   */
  static async getOpenAICompatibleModels(
    baseUrl: string,
    apiKey?: string,
    configId?: string,
    provider?: LLMProvider
  ): Promise<{
    success: boolean;
    models: Array<{
      name: string;
      id: string;
      owned_by: string;
      created: number;
    }>;
    total: number;
    message: string;
  }> {
    const response = await axiosInstance.get(`${this.BASE_PATH}/openai-compatible/models`, {
      params: {
        base_url: baseUrl,
        api_key: apiKey,
        config_id: configId,
        provider,
      },
    });
    return response.data;
  }

  /**
   * Test the encryption system
   */
  static async testEncryption(): Promise<{ status: string; message: string }> {
    const response = await axiosInstance.get(`${this.BASE_PATH}/encryption-test`);
    return response.data;
  }

  /**
   * Get available models from Anthropic API
   * @param apiKey - API key for Anthropic (required)
   * @param configId - Optional config ID (for edit mode - uses stored key)
   */
  static async getAnthropicModels(
    apiKey?: string,
    configId?: string
  ): Promise<{
    success: boolean;
    models: Array<{
      id: string;
      display_name: string;
      created_at: string;
      type: string;
    }>;
    total: number;
    message: string;
  }> {
    const response = await axiosInstance.get(`${this.BASE_PATH}/anthropic/models`, {
      params: {
        api_key: apiKey,
        config_id: configId,
      },
    });
    return response.data;
  }
}
