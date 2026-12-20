/** #1213 — the banner for a conversation none of whose picked recordings is available any more. */
import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render } from '@testing-library/svelte';

vi.mock('$stores/locale', async () =>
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

  it('points at the project when the project owns the scope, and never offers search-all', async () => {
    const choose = vi.fn();
    const editProject = vi.fn();
    const { getByTestId, queryByTestId } = render(ChatScopeUnavailableTestHost, {
      props: { reason: 'project', onChoose: choose, onEditProject: editProject },
    });

    expect(getByTestId('chat-scope-unavailable').textContent).toContain(
      'chat.scopeUnavailable.projectMessage'
    );
    // "Search all" would clear the conversation's own scope, which then inherits the dead project scope.
    expect(queryByTestId('chat-scope-unavailable-all')).toBeNull();
    await fireEvent.click(getByTestId('chat-scope-unavailable-project'));
    expect(editProject).toHaveBeenCalledOnce();
    await fireEvent.click(getByTestId('chat-scope-unavailable-choose'));
    expect(choose).toHaveBeenCalledOnce();
  });

  it('shows no project action when the conversation owns the scope', () => {
    const { queryByTestId } = render(ChatScopeUnavailable, { props: { reason: 'conversation' } });
    expect(queryByTestId('chat-scope-unavailable-project')).toBeNull();
    expect(queryByTestId('chat-scope-unavailable-all')).toBeTruthy();
  });
});
