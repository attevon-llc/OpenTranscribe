/**
 * The Model step's list status line. The count and the "showing the first N" sentence are
 * translated with named placeholders; passing the wrong name left a literal `{{total}}` on screen.
 */
import { describe, it, expect, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/svelte';
import { OPENAI } from '$testMocks/llmCatalog';
import { formForProvider } from '$lib/settings/llmConfigForm';

vi.mock('$stores/app/locale', async () => (await import('$testMocks/localeMocks')).englishLocale());

const listed = vi.hoisted(() => ({ count: 3 }));

vi.mock('$lib/settings/llmModels', async (importOriginal) => ({
  ...(await importOriginal<typeof import('$lib/settings/llmModels')>()),
  listModels: vi.fn(async () => ({
    ok: true,
    models: Array.from({ length: listed.count }, (_, i) => ({ id: `model-${i}`, detail: '' })),
  })),
}));

import ModelStep from './ModelStep.svelte';

function mount() {
  const form = { ...formForProvider(OPENAI, 'x'), api_key: 'sk-test' };
  return render(ModelStep, { props: { provider: OPENAI, form } });
}

describe('ModelStep list status', () => {
  it('says how many models were found, with the number filled in', async () => {
    listed.count = 3;
    mount();
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('Models found: 3'));
    expect(screen.getByRole('status').textContent).not.toContain('{{');
  });

  it('says how many are shown when the list is cut off', async () => {
    listed.count = 150;
    mount();
    const note = await screen.findByText(/Showing the first/);
    expect(note.textContent).toBe('Showing the first 100. Type in the filter to narrow the list.');
  });
});
