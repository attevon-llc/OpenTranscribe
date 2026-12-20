/**
 * One row of the chat history. Rename is inline (Enter commits, Escape and an unchanged or blank
 * title revert without an event), delete asks in place before it emits, and the archive button
 * becomes restore in the archived list. The row only emits; the store does the work.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/svelte';

vi.mock('$stores/locale', async () =>
  (await import('$testMocks/localeMocks')).englishLocale({ code: null })
);

import ConversationListItem from './ConversationListItem.svelte';
import type { ConversationSummary } from '$lib/types/chat';
import { defined } from '$testMocks/defined';

const conv = (over: Partial<ConversationSummary> = {}): ConversationSummary =>
  ({ uuid: 'c1', title: 'Budget review', message_count: 3, ...over }) as ConversationSummary;

function mount(props: Record<string, unknown> = {}) {
  const events = {
    select: vi.fn(),
    rename: vi.fn(),
    delete: vi.fn(),
    archive: vi.fn(),
  };
  render(ConversationListItem, {
    props: { conversation: conv(), ...props },
    events,
  } as never);
  return events;
}

beforeEach(() => {
  vi.clearAllMocks();
});

describe('ConversationListItem', () => {
  it('shows the title, selects on click and marks the active row', async () => {
    const events = mount({ active: true });

    expect(screen.getByTestId('chat-conversation-item')).toHaveClass('active');
    await fireEvent.click(screen.getByRole('button', { name: 'Budget review' }));

    expect(defined(events.select.mock.calls[0])[0].detail).toBe('c1');
  });

  it('shows a placeholder title for a conversation without one', () => {
    mount({ conversation: conv({ title: '' }) });

    expect(screen.getByTestId('chat-conversation-select')).toHaveTextContent('Untitled');
  });

  it('a row is not active unless told so', () => {
    mount();

    expect(screen.getByTestId('chat-conversation-item')).not.toHaveClass('active');
  });
});

describe('rename', () => {
  const startRename = async () => {
    await fireEvent.click(screen.getByTestId('chat-rename'));
    return (await screen.findByTestId('chat-rename-input')) as HTMLInputElement;
  };

  it('opens an input holding the current title', async () => {
    mount();

    const input = await startRename();

    expect(input.value).toBe('Budget review');
  });

  it('Enter commits the trimmed new title', async () => {
    const events = mount();
    const input = await startRename();

    await fireEvent.input(input, { target: { value: '  Q3 budget  ' } });
    await fireEvent.keyDown(input, { key: 'Enter' });

    await vi.waitFor(() => expect(events.rename).toHaveBeenCalledTimes(1));
    expect(defined(events.rename.mock.calls[0])[0].detail).toEqual({
      uuid: 'c1',
      title: 'Q3 budget',
    });
    expect(screen.queryByTestId('chat-rename-input')).toBeNull();
  });

  it('Escape reverts without an event', async () => {
    const events = mount();
    const input = await startRename();

    await fireEvent.input(input, { target: { value: 'Something else' } });
    await fireEvent.keyDown(input, { key: 'Escape' });

    await vi.waitFor(() => expect(screen.queryByTestId('chat-rename-input')).toBeNull());
    expect(events.rename).not.toHaveBeenCalled();
    expect(screen.getByTestId('chat-conversation-select')).toHaveTextContent('Budget review');
  });

  it('a blank or unchanged title emits nothing', async () => {
    const events = mount();
    let input = await startRename();
    await fireEvent.input(input, { target: { value: '   ' } });
    await fireEvent.keyDown(input, { key: 'Enter' });
    await vi.waitFor(() => expect(screen.queryByTestId('chat-rename-input')).toBeNull());

    input = await startRename();
    await fireEvent.keyDown(input, { key: 'Enter' });
    await vi.waitFor(() => expect(screen.queryByTestId('chat-rename-input')).toBeNull());

    expect(events.rename).not.toHaveBeenCalled();
  });

  it('leaving the field commits it', async () => {
    const events = mount();
    const input = await startRename();

    await fireEvent.input(input, { target: { value: 'Blurred' } });
    await fireEvent.blur(input);

    await vi.waitFor(() => expect(events.rename).toHaveBeenCalledTimes(1));
    expect(defined(events.rename.mock.calls[0])[0].detail.title).toBe('Blurred');
  });
});

describe('delete and archive', () => {
  it('asks in place first and emits only on confirm', async () => {
    const events = mount();

    await fireEvent.click(screen.getByTestId('chat-delete'));
    expect(events.delete).not.toHaveBeenCalled();
    expect(screen.getByText(/Delete this conversation/i)).toBeInTheDocument();
    await fireEvent.click(screen.getByTestId('chat-delete-confirm'));

    expect(defined(events.delete.mock.calls[0])[0].detail).toBe('c1');
  });

  it('cancelling the confirmation brings the row back and emits nothing', async () => {
    const events = mount();

    await fireEvent.click(screen.getByTestId('chat-delete'));
    await fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));

    expect(events.delete).not.toHaveBeenCalled();
    expect(screen.getByTestId('chat-conversation-select')).toBeInTheDocument();
  });

  it('archive emits the uuid and does not also select the row', async () => {
    const events = mount();

    await fireEvent.click(screen.getByTestId('chat-archive'));

    expect(defined(events.archive.mock.calls[0])[0].detail).toBe('c1');
    expect(events.select).not.toHaveBeenCalled();
  });

  it('the archive button reads Restore in the archived list', () => {
    mount({ showArchived: true });

    expect(screen.getByTestId('chat-archive')).toHaveAttribute('aria-label', 'Restore');
  });
});
