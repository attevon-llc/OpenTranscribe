import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import { savedConnection } from '$testMocks/llmCatalog';
import { button, copy, typeId } from '$testMocks/llmStepper';

const api = vi.hoisted(() => ({ updateSettings: vi.fn(), testConfiguration: vi.fn() }));
vi.mock('$lib/api/llmSettings', async () => {
  const actual =
    await vi.importActual<typeof import('$lib/api/llmSettings')>('$lib/api/llmSettings');
  return { ...actual, LLMSettingsApi: { ...actual.LLMSettingsApi, ...api } };
});
vi.mock('$stores/app/locale', async () => (await import('$testMocks/localeMocks')).englishLocale());

import ReplaceKeyDialog from './ReplaceKeyDialog.svelte';

function mount() {
  const events = { replaced: vi.fn(), close: vi.fn() };
  render(ReplaceKeyDialog, {
    props: { config: savedConnection() },
    events: { replaced: () => events.replaced(), close: () => events.close() },
  } as never);
  return events;
}

beforeEach(() => {
  vi.clearAllMocks();
  api.updateSettings.mockResolvedValue(savedConnection());
  api.testConfiguration.mockResolvedValue({
    success: true,
    status: 'success',
    message: 'ok',
    response_time_ms: 80,
  });
});

describe('ReplaceKeyDialog', () => {
  it('shows an empty write-only field and cannot submit without a key', () => {
    mount();
    expect(
      screen.getByRole('dialog', { name: /Replace the API key of "My OpenAI"/ })
    ).toBeInTheDocument();
    expect((document.getElementById('api-key') as HTMLInputElement).value).toBe('');
    expect(document.getElementById('api-key')).toHaveAttribute('type', 'password');
    expect(button('llm.connections.replaceKey.submit')).toBeDisabled();
  });

  it('stores the key and then tests the saved connection with it', async () => {
    const events = mount();
    await typeId('api-key', '  sk-new  ');
    await fireEvent.click(button('llm.connections.replaceKey.submit'));
    await waitFor(() =>
      expect(api.updateSettings).toHaveBeenCalledWith('cfg-1', { api_key: 'sk-new' })
    );
    await waitFor(() => expect(api.testConfiguration).toHaveBeenCalledWith('cfg-1'));
    expect(
      await screen.findByText(/Connected\. gpt-4o-mini answered in 80 ms/)
    ).toBeInTheDocument();
    expect(events.replaced).toHaveBeenCalledTimes(1);
    expect((document.getElementById('api-key') as HTMLInputElement | null)?.value ?? '').toBe('');
  });

  it('keeps the new key and says why the test failed when it does not work', async () => {
    api.testConfiguration.mockResolvedValue({
      success: false,
      status: 'failed',
      message: 'x',
      reason_code: 'auth_failed',
    });
    mount();
    await typeId('api-key', 'sk-bad');
    await fireEvent.click(button('llm.connections.replaceKey.submit'));
    expect(await screen.findByText(/The provider rejected the API key/)).toBeInTheDocument();
    expect(screen.getByText(copy('llm.connections.replaceKey.saved'))).toBeInTheDocument();
  });

  it('shows a refused save inline and does not test', async () => {
    api.updateSettings.mockRejectedValue({
      response: { status: 422, data: { detail: 'bad key' } },
    });
    mount();
    await typeId('api-key', 'sk-x');
    await fireEvent.click(button('llm.connections.replaceKey.submit'));
    expect(await screen.findByRole('alert')).toHaveTextContent('bad key');
    expect(api.testConfiguration).not.toHaveBeenCalled();
  });

  it('closes from Cancel', async () => {
    const events = mount();
    await fireEvent.click(button('common.cancel'));
    expect(events.close).toHaveBeenCalled();
  });
});
