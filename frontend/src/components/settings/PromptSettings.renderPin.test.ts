/**
 * Pins what `PromptSettings` renders today (all three lists, the empty state, and the create,
 * edit and view modals) so splitting it into parts cannot change the output. The snapshots hold
 * the normalised DOM (see `pinHtml`); behaviour is `PromptSettings.test.ts`.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, waitFor } from '@testing-library/svelte';
import type { SummaryPrompt } from '$lib/api/prompts';

const api = vi.hoisted(() => ({
  getAllPrompts: vi.fn(),
  getActivePrompt: vi.fn(),
  setActivePrompt: vi.fn(),
  createPrompt: vi.fn(),
  updatePrompt: vi.fn(),
  deletePrompt: vi.fn(),
  sharePrompt: vi.fn(),
  clonePrompt: vi.fn(),
}));
vi.mock('$lib/api/prompts', () => ({ PromptsApi: api }));
vi.mock('$stores/toast');
vi.mock('$stores/locale');

import PromptSettings from './PromptSettings.svelte';
import { pinHtml } from '$testMocks/domPin';

const prompt = (o: Partial<SummaryPrompt>): SummaryPrompt =>
  ({
    uuid: 'p',
    name: 'p',
    description: null,
    prompt_text: 'text',
    is_system_default: false,
    user_id: null,
    content_type: 'general',
    is_active: false,
    created_at: '',
    updated_at: '',
    ...o,
  }) as SummaryPrompt;

const COLLECTIONS = [{ uuid: 'c1', name: 'Team calls' }];
const ALL = [
  prompt({
    uuid: 'sys-uni',
    name: 'Universal',
    is_system_default: true,
    description: 'Works for anything',
    linked_collections: COLLECTIONS,
  }),
  prompt({
    uuid: 'mine',
    name: 'My prompt',
    is_owner: true,
    is_shared: true,
    content_type: 'meeting',
    description: 'Mine',
    tags: ['a', 'b'],
    linked_collections: COLLECTIONS,
    prompt_text: 'Summarise {transcript}',
  }),
  prompt({
    uuid: 'theirs',
    name: 'Their prompt',
    is_owner: false,
    author_name: 'Dana',
    author_role: 'admin',
    shared_by_name: 'Eve',
    tags: ['x'],
  }),
];

function serve(prompts: SummaryPrompt[], activeId: string | null) {
  api.getAllPrompts.mockResolvedValue(prompts);
  api.getActivePrompt.mockResolvedValue({
    active_prompt_id: activeId,
    active_prompt: prompts.find((x) => x.uuid === activeId) ?? null,
  });
}

async function mount() {
  const view = render(PromptSettings);
  await waitFor(() =>
    expect(view.container.querySelector('.prompt-settings .saved-configs-section')).not.toBeNull()
  );
  return view;
}

beforeEach(() => vi.clearAllMocks());

describe('render pin', () => {
  it('system, own and shared lists', async () => {
    serve(ALL, 'mine');
    const { container } = await mount();
    expect(pinHtml(container)).toMatchSnapshot();
  });

  it('the empty custom-prompts state', async () => {
    serve([ALL[0] as SummaryPrompt], 'sys-uni');
    const { container } = await mount();
    expect(pinHtml(container)).toMatchSnapshot();
  });

  it('the create modal with unsaved input', async () => {
    serve(ALL, 'mine');
    const { container } = await mount();
    await fireEvent.click(container.querySelector('.create-config-button') as HTMLElement);
    await fireEvent.input(document.querySelector('#name') as HTMLInputElement, {
      target: { value: 'Draft' },
    });
    expect(pinHtml(document.body)).toMatchSnapshot('create');
    await fireEvent.click(document.querySelector('.modal-footer .btn-secondary') as HTMLElement);
  });

  it('the edit modal', async () => {
    serve(ALL, 'mine');
    const { container } = await mount();
    await fireEvent.click(container.querySelector('.edit-button') as HTMLElement);
    expect(pinHtml(document.body)).toMatchSnapshot();
  });

  it('the view modal', async () => {
    serve(ALL, 'mine');
    const { container } = await mount();
    await fireEvent.click(container.querySelector('.view-button') as HTMLElement);
    expect(pinHtml(document.body)).toMatchSnapshot();
  });
});
