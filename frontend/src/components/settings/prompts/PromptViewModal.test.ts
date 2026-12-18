/** `PromptViewModal` is the read-only view of one prompt; with no prompt it is closed. */
import { describe, it, expect, vi } from 'vitest';
import { render } from '@testing-library/svelte';
import type { SummaryPrompt } from '$lib/api/prompts';

vi.mock('$stores/locale');
vi.mock('$lib/utils/clipboard');

import PromptViewModal from './PromptViewModal.svelte';

const PROMPT = {
  uuid: 'p1',
  name: 'Standup notes',
  description: 'Daily',
  prompt_text: 'Summarise the standup',
  content_type: 'standup',
  is_system_default: false,
  linked_collections: [{ uuid: 'c1', name: 'Team' }],
} as unknown as SummaryPrompt;

describe('PromptViewModal', () => {
  it('is closed while there is no prompt', () => {
    render(PromptViewModal, { props: { prompt: null, onClose: vi.fn() } });
    expect(document.querySelector('.prompt-details')).toBeNull();
  });

  it('shows the details, the linked collections and the prompt text', () => {
    render(PromptViewModal, { props: { prompt: PROMPT, onClose: vi.fn() } });
    const rows = [...document.querySelectorAll('.detail-row')].map((r) => r.textContent);
    expect(rows.join(' ')).toContain('standup');
    expect(rows.join(' ')).toContain('Daily');
    expect(document.querySelector('.collection-tag')?.textContent).toBe('Team');
    expect(document.querySelector('.prompt-text-display')?.textContent).toBe(
      'Summarise the standup'
    );
  });

  it('omits the optional rows a prompt does not have', () => {
    const bare = { ...PROMPT, description: null, linked_collections: [] } as SummaryPrompt;
    render(PromptViewModal, { props: { prompt: bare, onClose: vi.fn() } });
    expect(document.querySelectorAll('.detail-row')).toHaveLength(2);
    expect(document.querySelector('.collection-tag')).toBeNull();
  });
});
