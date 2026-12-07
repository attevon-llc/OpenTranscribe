/**
 * The API key is WRITE-ONLY after save: editing a configuration never fetches or pre-fills the
 * key (the reveal route is gone), shows a "saved" state with a "Replace key" button, and a blank
 * key on save means "keep the stored one".
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import type { ProviderDefaults, UserLLMSettings } from '$lib/api/llmSettings';

const api = vi.hoisted(() => ({
  getLocalEndpoints: vi.fn(),
  getBedrockServerCredentials: vi.fn(),
  createSettings: vi.fn(),
  updateSettings: vi.fn(),
  testConnection: vi.fn(),
}));

vi.mock('../../lib/api/llmSettings', async () => {
  const actual = await vi.importActual<typeof import('../../lib/api/llmSettings')>(
    '../../lib/api/llmSettings'
  );
  return { ...actual, LLMSettingsApi: { ...actual.LLMSettingsApi, ...api } };
});

vi.mock('../../stores/toast', () => ({
  toastStore: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}));

vi.mock('$stores/auth', async () => {
  const { writable } = await import('svelte/store');
  return { user: writable({ role: 'user' }) };
});

vi.mock('$stores/locale', () => ({
  t: {
    subscribe: (run: (value: (key: string) => string) => void) => {
      run((key: string) => key);
      return () => {};
    },
  },
}));

import LLMConfigModal from './LLMConfigModal.svelte';
import { LLMSettingsApi } from '$lib/api/llmSettings';

const OPENAI: ProviderDefaults = {
  provider: 'openai',
  default_model: 'gpt-4o-mini',
  default_base_url: 'https://api.openai.com/v1',
  requires_api_key: true,
  supports_custom_url: true,
  max_context_length: 128000,
  description: 'OpenAI',
};

function saved(): UserLLMSettings {
  return {
    uuid: 'cfg-1',
    user_id: 'u-1',
    name: 'Saved OpenAI',
    provider: 'openai',
    model_name: 'gpt-4o-mini',
    base_url: 'https://api.openai.com/v1',
    max_tokens: 2000,
    temperature: '0.3',
    is_active: true,
    has_api_key: true,
    created_at: '',
    updated_at: '',
  } as UserLLMSettings;
}

function renderEdit() {
  return render(LLMConfigModal, {
    props: { show: true, editingConfig: saved(), supportedProviders: [OPENAI] },
  } as never);
}

beforeEach(() => {
  vi.clearAllMocks();
  api.getLocalEndpoints.mockResolvedValue({ endpoints: [], private_endpoints_allowed: true });
});

describe('write-only API key', () => {
  it('the client has no call that reads a stored key back', () => {
    expect('getConfigApiKey' in LLMSettingsApi).toBe(false);
  });

  it('edit mode shows a saved state and no key input', async () => {
    renderEdit();
    await waitFor(() =>
      expect(screen.getByTestId('api-key-saved')).toHaveTextContent('llm.apiKeySaved')
    );
    expect(document.getElementById('api-key')).toBeNull();
    expect(screen.getByRole('button', { name: 'llm.replaceApiKey' })).toBeInTheDocument();
  });

  it('Replace key reveals an empty field, and keeping the stored key restores the saved state', async () => {
    renderEdit();
    await fireEvent.click(await screen.findByRole('button', { name: 'llm.replaceApiKey' }));
    const input = document.getElementById('api-key') as HTMLInputElement;
    expect(input.value).toBe('');
    await fireEvent.input(input, { target: { value: 'sk-typed' } });
    await fireEvent.click(screen.getByRole('button', { name: 'llm.keepSavedApiKey' }));
    expect(screen.getByTestId('api-key-saved')).toBeInTheDocument();
    expect(document.getElementById('api-key')).toBeNull();
  });

  it('saving without replacing sends no api_key', async () => {
    api.updateSettings.mockResolvedValue({ uuid: 'cfg-1' });
    renderEdit();
    await fireEvent.input(await screen.findByLabelText('llm.configName'), {
      target: { value: 'Renamed' },
    });
    await fireEvent.click(screen.getByRole('button', { name: /llm\.updateConfiguration/ }));
    await waitFor(() => expect(api.updateSettings).toHaveBeenCalled());
    expect(api.updateSettings.mock.calls[0][1]).not.toHaveProperty('api_key');
  });

  it('a replaced key is sent', async () => {
    api.updateSettings.mockResolvedValue({ uuid: 'cfg-1' });
    renderEdit();
    await fireEvent.click(await screen.findByRole('button', { name: 'llm.replaceApiKey' }));
    await fireEvent.input(document.getElementById('api-key') as HTMLInputElement, {
      target: { value: 'sk-new' },
    });
    await fireEvent.click(screen.getByRole('button', { name: /llm\.updateConfiguration/ }));
    await waitFor(() => expect(api.updateSettings).toHaveBeenCalled());
    expect(api.updateSettings.mock.calls[0][1]).toMatchObject({ api_key: 'sk-new' });
  });

  it('the connection test uses the stored key through config_id', async () => {
    api.testConnection.mockResolvedValue({ success: true, message: 'ok' });
    renderEdit();
    await fireEvent.click(await screen.findByRole('button', { name: /llm\.testConnection/ }));
    await waitFor(() => expect(api.testConnection).toHaveBeenCalled());
    const body = api.testConnection.mock.calls[0][0];
    expect(body.config_id).toBe('cfg-1');
    expect(body.api_key).toBeUndefined();
  });
});
