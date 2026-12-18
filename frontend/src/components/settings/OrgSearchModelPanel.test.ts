/**
 * The organization's search-model card (#978). The server decides every outcome; the card must show
 * the committed language numbers only when the server suggests it, offer only models other than the
 * current one, send the chosen model after a confirmation, say a typed refusal in the interface
 * language, and offer Cancel or Roll back only where the server says the open move allows it.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';

vi.mock('$stores/app/locale', async () => (await import('$testMocks/localeMocks')).englishLocale());

const api = vi.hoisted(() => ({
  get: vi.fn(),
  languageMix: vi.fn(),
  start: vi.fn(),
  cancel: vi.fn(),
  rollback: vi.fn(),
}));
vi.mock('$lib/api/searchSpaces', async (importOriginal) => {
  const actual = await importOriginal<typeof import('$lib/api/searchSpaces')>();
  return { ...actual, OrgSearchModelApi: api };
});
const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));
vi.mock('$stores/app/toast', () => ({ toastStore: toast }));

import OrgSearchModelPanel from './OrgSearchModelPanel.svelte';

const ENGLISH = 'huggingface/sentence-transformers/all-MiniLM-L6-v2';
const MULTI = 'huggingface/sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2';

const space = (model: string) => ({
  uuid: '00000000-0000-4000-8000-000000000001',
  space_key: 'k',
  model,
  dimension: 384,
  state: 'live',
});

const view = (over: Record<string, unknown> = {}) => ({
  current_space: space('sentence-transformers/all-MiniLM-L6-v2'),
  allowed_models: [ENGLISH, MULTI],
  open_run: null,
  recent_runs: [],
  ...over,
});

const mix = (over: Record<string, unknown> = {}) => ({
  total_files: 120,
  known_files: 100,
  non_english_files: 40,
  non_english_percent: 40,
  languages: [],
  suggest_multilingual: true,
  current_model_multilingual: false,
  english_baseline: {
    model_name: ENGLISH,
    benchmark: 'MIRACL-es (Tier A)',
    metric: 'nDCG@10',
    value: 0.657,
  },
  multilingual_baseline: {
    model_name: MULTI,
    benchmark: 'MIRACL-es (Tier A)',
    metric: 'nDCG@10',
    value: 0.762,
  },
  ...over,
});

const run = (over: Record<string, unknown> = {}) => ({
  uuid: '00000000-0000-4000-8000-000000000002',
  kind: 'tenant_move',
  state: 'building',
  organization_uuid: '00000000-0000-4000-8000-000000000003',
  source_space: space('sentence-transformers/all-MiniLM-L6-v2'),
  target_space: space('sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2'),
  created_at: '2026-12-01T10:00:00Z',
  total_batches: 3,
  can_cancel: true,
  can_rollback: false,
  ...over,
});

beforeEach(() => {
  vi.clearAllMocks();
  api.get.mockResolvedValue(view());
  api.languageMix.mockResolvedValue(mix());
});

describe('OrgSearchModelPanel', () => {
  it('shows the current model and the committed scores when the server suggests the multilingual one', async () => {
    render(OrgSearchModelPanel);

    expect((await screen.findByTestId('org-current-model')).textContent).toContain('MiniLM');
    const text = screen.getByTestId('org-language-mix').textContent ?? '';
    expect(text).toContain('40%');
    expect(text).toContain('0.762');
    expect(text).toContain('0.657');
  });

  it('shows the share but no suggestion when the server does not suggest a change', async () => {
    api.languageMix.mockResolvedValue(mix({ suggest_multilingual: false, non_english_percent: 5 }));
    render(OrgSearchModelPanel);

    const text = (await screen.findByTestId('org-language-mix')).textContent ?? '';
    expect(text).toContain('5%');
    expect(text).not.toContain('0.762');
  });

  it('offers only the models other than the current one and the size of the move', async () => {
    render(OrgSearchModelPanel);

    const select = (await screen.findByLabelText('Move to')) as HTMLSelectElement;
    expect([...select.options].map((o) => o.value)).toEqual([MULTI]);
    expect(screen.getByTestId('org-move-estimate').textContent).toContain('120');
  });

  it('asks before it sends the move, and sends the chosen model once confirmed', async () => {
    api.start.mockResolvedValue(undefined);
    render(OrgSearchModelPanel);
    await fireEvent.click(await screen.findByRole('button', { name: 'Change model' }));
    expect(api.start).not.toHaveBeenCalled();

    const buttons = await screen.findAllByRole('button', { name: 'Change model' });
    await fireEvent.click(buttons[buttons.length - 1]!);

    await waitFor(() => expect(api.start).toHaveBeenCalledWith(MULTI));
    expect(toast.success).toHaveBeenCalled();
  });

  it('says a refusal in the interface language', async () => {
    api.start.mockRejectedValue({
      response: { status: 409, data: { detail: { reason: 'disk_short', message: 'raw' } } },
    });
    render(OrgSearchModelPanel);
    await fireEvent.click(await screen.findByRole('button', { name: 'Change model' }));
    const buttons = await screen.findAllByRole('button', { name: 'Change model' });
    await fireEvent.click(buttons[buttons.length - 1]!);

    await waitFor(() => expect(toast.error).toHaveBeenCalled());
    expect(toast.error.mock.calls[0]![0]).toContain('high watermark');
  });

  it('replaces the picker with the open move, and offers Cancel only while it builds', async () => {
    api.get.mockResolvedValue(view({ open_run: run() }));
    api.cancel.mockResolvedValue(undefined);
    render(OrgSearchModelPanel);

    expect((await screen.findByTestId('org-open-run')).textContent).toContain('Building');
    expect(screen.queryByLabelText('Move to')).toBeNull();
    expect(screen.queryByRole('button', { name: 'Roll back' })).toBeNull();
    await fireEvent.click(screen.getByRole('button', { name: 'Cancel move' }));
    await waitFor(() => expect(api.cancel).toHaveBeenCalledTimes(1));
  });

  it('offers Roll back, with its deadline, once the move is done and still retained', async () => {
    api.get.mockResolvedValue(
      view({
        open_run: run({
          state: 'swapped',
          can_cancel: false,
          can_rollback: true,
          retention_ends_at: '2026-12-08T10:00:00Z',
        }),
      })
    );
    api.rollback.mockResolvedValue(undefined);
    render(OrgSearchModelPanel);

    await fireEvent.click(await screen.findByRole('button', { name: 'Roll back' }));
    await waitFor(() => expect(api.rollback).toHaveBeenCalledTimes(1));
    expect(screen.queryByRole('button', { name: 'Cancel move' })).toBeNull();
    expect(screen.getByText(/Rollback is possible until/)).toBeTruthy();
  });

  it('says so when the platform has allowed no other model', async () => {
    api.get.mockResolvedValue(view({ allowed_models: [ENGLISH] }));
    render(OrgSearchModelPanel);

    expect(await screen.findByText(/has not allowed another model/)).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Change model' })).toBeNull();
  });

  it('shows "not available" for a 404 (capability off) instead of an error', async () => {
    api.get.mockRejectedValue({ response: { status: 404 } });
    api.languageMix.mockRejectedValue({ response: { status: 404 } });
    render(OrgSearchModelPanel);

    expect(await screen.findByText(/not available for your organization/)).toBeTruthy();
    expect(screen.queryByRole('alert')).toBeNull();
  });
});
