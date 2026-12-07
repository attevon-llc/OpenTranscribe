import { describe, it, expect, vi, beforeEach } from 'vitest';
import type { ProviderDefaults } from '$lib/api/llmSettings';

const api = vi.hoisted(() => ({
  getOllamaModels: vi.fn(),
  getOpenAICompatibleModels: vi.fn(),
  getAnthropicModels: vi.fn(),
}));
vi.mock('$lib/api/llmSettings', () => ({ LLMSettingsApi: api }));

import { canListModels, listModels, type ModelListRequest } from './llmModels';

const provider = (o: Partial<ProviderDefaults>) => o as ProviderDefaults;
const request = (o: Partial<ModelListRequest> = {}): ModelListRequest => ({
  baseUrl: 'http://x/v1',
  apiKey: '',
  editing: null,
  ...o,
});

beforeEach(() => vi.clearAllMocks());

describe('canListModels', () => {
  it('follows the catalog discovery route, not the provider name', () => {
    expect(canListModels(provider({ discovery: 'none' }), request({ apiKey: 'k' }))).toBe(false);
    expect(canListModels(provider({ discovery: 'ollama_tags' }), request())).toBe(true);
    expect(canListModels(provider({ discovery: 'ollama_tags' }), request({ baseUrl: ' ' }))).toBe(
      false
    );
  });
  it('asks a keyed OpenAI-style route only with a typed or a stored key', () => {
    const p = provider({ discovery: 'openai_models', requires_api_key: true });
    expect(canListModels(p, request())).toBe(false);
    expect(canListModels(p, request({ apiKey: 'k' }))).toBe(true);
    expect(canListModels(p, request({ editing: { uuid: 'c', hasApiKey: true } }))).toBe(true);
    expect(
      canListModels(provider({ discovery: 'openai_models', requires_api_key: false }), request())
    ).toBe(true);
  });
  it('asks the Anthropic route only with a key', () => {
    const p = provider({ discovery: 'anthropic_models' });
    expect(canListModels(p, request())).toBe(false);
    expect(canListModels(p, request({ apiKey: 'k' }))).toBe(true);
  });
});

describe('listModels', () => {
  it('returns one list shape for every route, passing the provider to the OpenAI route', async () => {
    api.getOpenAICompatibleModels.mockResolvedValue({
      success: true,
      models: [{ id: 'm1', owned_by: 'org', name: 'm1', created: 0 }],
      total: 1,
      message: '',
    });
    const p = provider({ discovery: 'openai_models', provider: 'openai' });
    expect(
      await listModels(p, request({ apiKey: ' k ', editing: { uuid: 'c1', hasApiKey: true } }))
    ).toEqual({
      ok: true,
      models: [{ id: 'm1', detail: 'org' }],
    });
    expect(api.getOpenAICompatibleModels).toHaveBeenCalledWith('http://x/v1', 'k', 'c1', 'openai');

    api.getOllamaModels.mockResolvedValue({
      success: true,
      models: [{ name: 'llama', size: 0 }],
      total: 1,
      message: '',
    });
    expect(await listModels(provider({ discovery: 'ollama_tags' }), request())).toEqual({
      ok: true,
      models: [{ id: 'llama', detail: '' }],
    });

    api.getAnthropicModels.mockResolvedValue({
      success: true,
      models: [{ id: 'claude-x', display_name: 'Claude X', created_at: '', type: 'model' }],
      total: 1,
      message: '',
    });
    expect(
      await listModels(provider({ discovery: 'anthropic_models' }), request({ apiKey: 'k' }))
    ).toEqual({
      ok: true,
      models: [{ id: 'claude-x', detail: 'Claude X' }],
    });
    expect(api.getAnthropicModels).toHaveBeenCalledWith('k', undefined);
  });

  it('reports a refusal with the server sentence and keeps an empty list a success', async () => {
    api.getOllamaModels.mockResolvedValueOnce({
      success: false,
      models: [],
      total: 0,
      message: 'refused',
    });
    expect(await listModels(provider({ discovery: 'ollama_tags' }), request())).toEqual({
      ok: false,
      kind: 'refused',
      message: 'refused',
    });
    api.getOllamaModels.mockResolvedValueOnce({ success: true, models: [], total: 0, message: '' });
    expect(await listModels(provider({ discovery: 'ollama_tags' }), request())).toEqual({
      ok: true,
      models: [],
    });
  });

  it('tells a server that never answered from one that answered no', async () => {
    api.getOllamaModels.mockRejectedValueOnce(new Error('Network Error'));
    const down = await listModels(provider({ discovery: 'ollama_tags' }), request());
    expect(down).toMatchObject({ ok: false, kind: 'network' });
    api.getOllamaModels.mockRejectedValueOnce({
      response: { status: 400, data: { detail: 'blocked' } },
    });
    const refused = await listModels(provider({ discovery: 'ollama_tags' }), request());
    expect(refused).toMatchObject({ ok: false, kind: 'refused', message: 'blocked' });
  });
});
