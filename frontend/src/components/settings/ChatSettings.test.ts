import { describe, it, expect, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/svelte';

vi.mock('$stores/app/locale', async () => (await import('$testMocks/localeMocks')).keyLocale());

const getChatUserSettings = vi.fn();
vi.mock('$lib/api/chatApi', () => ({
  getChatUserSettings: (...a: unknown[]) => getChatUserSettings(...a),
  updateChatUserSettings: vi.fn(),
}));

import ChatSettings from './ChatSettings.svelte';

const base = {
  system_prompt: '',
  use_context_default: true,
  default_search_mode: 'hybrid',
  final_chunks: null,
};

async function toggle() {
  const el = await screen.findByTestId('chat-settings-rerank');
  return el.matches('input') ? el : el.querySelector('input') ?? el;
}

describe('ChatSettings rerank toggle', () => {
  it.each([
    [null, false, false],
    [null, true, true],
    [false, true, false],
  ])('stored %s, effective %s renders checked=%s', async (stored, effective, checked) => {
    getChatUserSettings.mockResolvedValue({
      ...base,
      rerank_enabled: stored,
      effective_rerank_enabled: effective,
    });
    render(ChatSettings);
    const el = await toggle();
    await waitFor(() => {
      const on = el.getAttribute('aria-checked') ?? String((el as HTMLInputElement).checked);
      expect(on).toBe(String(checked));
    });
  });
});
