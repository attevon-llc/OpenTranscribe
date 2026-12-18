/** #1213 — the banner for a conversation none of whose picked recordings is available any more. */
import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render } from '@testing-library/svelte';

vi.mock('$stores/app/locale', async () =>
  (await import('$testMocks/localeMocks')).keyColonVarsLocale()
);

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
