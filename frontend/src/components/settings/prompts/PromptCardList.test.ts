/**
 * `PromptCardList` renders one of the three prompt lists. The variant decides the badges and the
 * row actions (a built-in prompt cannot be edited, a shared one can only be cloned); every action is
 * handed back to the container, which owns the API calls.
 */
import { describe, it, expect, vi } from 'vitest';
import { fireEvent, render } from '@testing-library/svelte';
import type { SummaryPrompt } from '$lib/api/prompts';

vi.mock('$stores/locale');

import PromptCardList from './PromptCardList.svelte';

const PROMPT = {
  uuid: 'p1',
  name: 'Standup notes',
  description: 'Daily',
  prompt_text: 'text',
  content_type: 'standup',
  is_shared: true,
  tags: ['daily'],
  linked_collections: [{ uuid: 'c1', name: 'Team' }],
  author_name: 'Dana',
  author_role: 'admin',
  shared_by_name: 'Eve',
} as unknown as SummaryPrompt;

const TYPES = [{ value: 'standup', label: 'Stand-up' }];

function mount(variant: 'system' | 'own' | 'shared', extra: Record<string, unknown> = {}) {
  const handlers = {
    onActivate: vi.fn(),
    onView: vi.fn(),
    onEdit: vi.fn(),
    onDelete: vi.fn(),
    onClone: vi.fn(),
    onShareToggle: vi.fn(),
  };
  const view = render(PromptCardList, {
    props: {
      variant,
      prompts: [PROMPT],
      selectedPromptId: null,
      saving: false,
      contentTypes: TYPES,
      ...handlers,
      ...extra,
    },
  });
  return { ...view, handlers };
}

const buttons = (c: HTMLElement) =>
  [...c.querySelectorAll('.prompt-actions button')].map(
    (b) => [...b.classList].find((n) => n.endsWith('-button')) ?? ''
  );

describe('PromptCardList', () => {
  it('offers only activate and view on a built-in prompt, with the info tooltip', () => {
    const { container } = mount('system');
    expect(buttons(container)).toEqual(['activate-button', 'view-button']);
    expect(container.querySelector('.info-tooltip')).not.toBeNull();
    expect(container.querySelector('.tag-pills')).toBeNull();
    expect(container.querySelector('.linked-collections')).not.toBeNull();
  });

  it('offers activate, view, edit and delete on an own prompt, with its tags and share toggle', () => {
    const { container } = mount('own');
    expect(buttons(container)).toEqual([
      'activate-button',
      'view-button',
      'edit-button',
      'delete-config-button',
    ]);
    expect(container.querySelector('.tag-pill')?.textContent).toBe('daily');
    expect(container.querySelector('.share-badge')).not.toBeNull();
    expect(container.querySelector('.provider-share-row')).not.toBeNull();
  });

  it('offers activate, clone and view on a shared prompt, with the author lines and no collections', () => {
    const { container } = mount('shared');
    expect(buttons(container)).toEqual(['activate-button', 'clone-button', 'view-button']);
    expect(container.querySelector('.admin-badge')).not.toBeNull();
    expect(container.querySelectorAll('.shared-by')).toHaveLength(2);
    expect(container.querySelector('.linked-collections')).toBeNull();
    expect(container.querySelector('.config-item.shared')).not.toBeNull();
  });

  it('labels the card with the translated content type', () => {
    const { container } = mount('own');
    expect(container.querySelector('.config-provider')?.textContent?.trim()).toBe('Stand-up');
  });

  it('shows the active prompt as current instead of an activate button', () => {
    const { container } = mount('own', { selectedPromptId: 'p1' });
    expect(container.querySelector('.currently-active')).not.toBeNull();
    expect(container.querySelector('.activate-button')).toBeNull();
    expect(container.querySelector('.config-item.active')).not.toBeNull();
  });

  it('hands each action back with the prompt', async () => {
    const { container, handlers } = mount('own');
    await fireEvent.click(container.querySelector('.activate-button') as HTMLElement);
    await fireEvent.click(container.querySelector('.view-button') as HTMLElement);
    await fireEvent.click(container.querySelector('.edit-button') as HTMLElement);
    await fireEvent.click(container.querySelector('.delete-config-button') as HTMLElement);
    expect(handlers.onActivate).toHaveBeenCalledWith('p1');
    expect(handlers.onView).toHaveBeenCalledWith(PROMPT);
    expect(handlers.onEdit).toHaveBeenCalledWith(PROMPT);
    expect(handlers.onDelete).toHaveBeenCalledWith(PROMPT);
  });

  it('disables the mutating actions while a save is in flight', () => {
    const { container } = mount('own', { saving: true });
    for (const cls of ['.activate-button', '.edit-button', '.delete-config-button']) {
      expect(container.querySelector<HTMLButtonElement>(cls)?.disabled).toBe(true);
    }
    expect(container.querySelector<HTMLButtonElement>('.view-button')?.disabled).toBe(false);
  });

  it('clones a shared prompt', async () => {
    const { container, handlers } = mount('shared');
    await fireEvent.click(container.querySelector('.clone-button') as HTMLElement);
    expect(handlers.onClone).toHaveBeenCalledWith(PROMPT);
  });
});
