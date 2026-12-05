/** #1213 — the banner for a conversation whose every picked recording was destroyed. */
import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render } from '@testing-library/svelte';

vi.mock('$stores/locale', () => ({
  t: {
    subscribe: (run: (value: (key: string, opts?: Record<string, unknown>) => string) => void) => (
      run((k, opts) => (opts ? `${k}:${JSON.stringify(opts)}` : k)), () => {}
    ),
  },
  locale: { subscribe: (run: (value: string) => void) => (run('en'), () => {}) },
}));

import ChatScopeUnavailable from './ChatScopeUnavailable.svelte';
import ChatScopeUnavailableTestHost from './ChatScopeUnavailableTestHost.svelte';

describe('ChatScopeUnavailable', () => {
  it('explains the problem and offers both ways forward', () => {
    const { getByTestId } = render(ChatScopeUnavailable);
    expect(getByTestId('chat-scope-unavailable').textContent).toContain(
      'chat.scopeUnavailable.message'
    );
    expect(getByTestId('chat-scope-unavailable-choose')).toBeTruthy();
    expect(getByTestId('chat-scope-unavailable-all')).toBeTruthy();
  });

  it('dispatches choose and searchAll from the two buttons', async () => {
    const choose = vi.fn();
    const all = vi.fn();
    const { getByTestId } = render(ChatScopeUnavailableTestHost, {
      props: { onChoose: choose, onSearchAll: all },
    });

    await fireEvent.click(getByTestId('chat-scope-unavailable-choose'));
    expect(choose).toHaveBeenCalledOnce();
    expect(all).not.toHaveBeenCalled();

    await fireEvent.click(getByTestId('chat-scope-unavailable-all'));
    expect(all).toHaveBeenCalledOnce();
  });
});
