/**
 * Model listing for the connection setup's Model step.
 *
 * Which route lists a provider's models is the catalog's `discovery` field, not its name. The
 * three routes answer in three shapes; this returns them as one list so the step renders a
 * single picker. A failure is a RESULT (the step shows it inline, in a live region), never a
 * toast: the user asked for this list and is looking at it.
 */
import { LLMSettingsApi, type ProviderDefaults } from '$lib/api/llmSettings';
import { getErrorMessage, getErrorStatus } from '$lib/utils/apiError';
import { formatModelSize } from '$lib/settings/llmConfigForm';

export interface DiscoveredModel {
  id: string;
  /** What to show beside the id (a size, an owner or a display name); may be empty. */
  detail: string;
}

export type ModelListResult =
  | { ok: true; models: DiscoveredModel[] }
  /** `network`: the OpenTranscribe server could not be reached; `refused`: it answered no. */
  | { ok: false; kind: 'network' | 'refused'; message: string };

export interface ModelListRequest {
  baseUrl: string;
  /** What the user typed; blank in edit mode, where the stored key is used. */
  apiKey: string;
  /** The connection being edited, when it already stores a key. */
  editing: { uuid: string; hasApiKey: boolean } | null;
}

/** Whether the route this provider uses has what it needs (a URL, a key) to be asked. */
export function canListModels(provider: ProviderDefaults, request: ModelListRequest): boolean {
  const hasKey = Boolean(request.apiKey.trim()) || Boolean(request.editing?.hasApiKey);
  switch (provider.discovery) {
    case 'ollama_tags':
      return Boolean(request.baseUrl.trim());
    case 'openai_models':
      return Boolean(request.baseUrl.trim()) && (!provider.requires_api_key || hasKey);
    case 'anthropic_models':
      return hasKey;
    default:
      return false;
  }
}

async function fetchList(provider: ProviderDefaults, request: ModelListRequest) {
  const key = request.apiKey.trim() || undefined; // only send a key the user typed
  const stored = request.editing?.uuid; // the server uses the stored key when none is sent
  switch (provider.discovery) {
    case 'ollama_tags': {
      const r = await LLMSettingsApi.getOllamaModels(request.baseUrl);
      return {
        ...r,
        models: r.models.map((m) => ({ id: m.name, detail: formatModelSize(m.size) })),
      };
    }
    case 'anthropic_models': {
      const r = await LLMSettingsApi.getAnthropicModels(key, stored);
      return { ...r, models: r.models.map((m) => ({ id: m.id, detail: m.display_name })) };
    }
    default: {
      const r = await LLMSettingsApi.getOpenAICompatibleModels(
        request.baseUrl,
        key,
        stored,
        provider.provider
      );
      return { ...r, models: r.models.map((m) => ({ id: m.id, detail: m.owned_by || '' })) };
    }
  }
}

/** The provider's models, or why they could not be listed. */
export async function listModels(
  provider: ProviderDefaults,
  request: ModelListRequest
): Promise<ModelListResult> {
  try {
    const result = await fetchList(provider, request);
    if (result.success && result.models.length > 0) return { ok: true, models: result.models };
    // `success` with no models is "nothing to pick", not a failure of the request.
    if (result.success) return { ok: true, models: [] };
    return { ok: false, kind: 'refused', message: result.message };
  } catch (err: unknown) {
    const answered = getErrorStatus(err) !== undefined;
    return { ok: false, kind: answered ? 'refused' : 'network', message: getErrorMessage(err, '') };
  }
}
