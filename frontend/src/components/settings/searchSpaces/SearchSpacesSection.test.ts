/**
 * The platform administrator's embedding-model screens (#978): served models, spaces, the personal
 * scope's model (a tenant move, confirmed first), the organization allow-list and the cursor-paged
 * runs with Cancel and Roll back only where the server allows them.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/svelte';

vi.mock('$stores/app/locale', async () => (await import('$testMocks/localeMocks')).englishLocale());

const api = vi.hoisted(() => ({
  overview: vi.fn(),
  setAllowedModels: vi.fn(),
  listRuns: vi.fn(),
  movePersonalScope: vi.fn(),
  cancelRun: vi.fn(),
  rollbackRun: vi.fn(),
}));
vi.mock('$lib/api/searchSpaces', async (importOriginal) => {
  const actual = await importOriginal<typeof import('$lib/api/searchSpaces')>();
  return { ...actual, SearchSpacesApi: api };
});
const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));
vi.mock('$stores/app/toast', () => ({ toastStore: toast }));

import SearchSpacesSection from './SearchSpacesSection.svelte';

const ENGLISH = 'huggingface/sentence-transformers/all-MiniLM-L6-v2';
const MULTI = 'huggingface/sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2';
const PERSONAL = '00000000-0000-4000-8000-0000000000a1';

const ref = (model: string, uuid: string, state = 'live') => ({
  uuid,
  space_key: `key-${uuid}`,
  model,
  dimension: 384,
  state,
});

const slot = (model: string, catalog: string, over: Record<string, unknown> = {}) => ({
  model,
  catalog_name: catalog,
  fingerprint: 'abcdef0123456789'.repeat(4),
  dimension: 384,
  window_tokens: 256,
  dtype_class: 'fp32',
  replicas: 2,
  tenants: 3,
  space_keys: [],
  ram_mb_cpu: null,
  vram_mb_fp32: null,
  vram_mb_fp16: null,
  ...over,
});

const overview = (over: Record<string, unknown> = {}) => ({
  provider: 'remote',
  max_spaces: 3,
  personal_space_uuid: PERSONAL,
  catalog_models: [ENGLISH, MULTI],
  allowed_models: [ENGLISH],
  slots: [
    slot('sentence-transformers/all-MiniLM-L6-v2', ENGLISH),
    slot('sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2', MULTI, {
      fingerprint: '0123456789abcdef'.repeat(4),
      ram_mb_cpu: 700,
    }),
  ],
  spaces: [
    {
      space: ref('sentence-transformers/all-MiniLM-L6-v2', PERSONAL),
      health: 'ok',
      tenants: 3,
      doc_count: 1200,
      size_bytes: 5 * 1024 * 1024,
    },
    {
      space: ref('someone/else', '00000000-0000-4000-8000-0000000000a2'),
      health: 'not_served',
      tenants: 0,
      doc_count: null,
      size_bytes: null,
    },
  ],
  ...over,
});

const run = (n: number, over: Record<string, unknown> = {}) => ({
  uuid: `00000000-0000-4000-8000-0000000001${String(n).padStart(2, '0')}`,
  kind: 'tenant_move',
  state: 'retired',
  organization_uuid: null,
  source_space: ref('sentence-transformers/all-MiniLM-L6-v2', PERSONAL),
  target_space: ref('sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2', 'b'),
  created_at: `2026-12-0${n}T10:00:00Z`,
  total_batches: 1,
  can_cancel: false,
  can_rollback: false,
  ...over,
});

beforeEach(() => {
  vi.clearAllMocks();
  api.overview.mockResolvedValue(overview());
  api.listRuns.mockResolvedValue({ runs: [], next_cursor: null });
});

describe('served models and spaces', () => {
  it('lists each served model with its servers, tenants and memory (or that it is unmeasured)', async () => {
    render(SearchSpacesSection);

    const rows = await screen.findAllByTestId('served-slot');
    expect(rows).toHaveLength(2);
    expect(rows[0]!.textContent).toContain('Not measured yet');
    expect(rows[1]!.textContent).toContain('RAM 700 MB');
    expect(within(rows[0]!).getAllByRole('cell')[2]!.textContent).toBe('2');
  });

  it('shows a space the servers do not serve as such, and unknown size as unknown, not zero', async () => {
    render(SearchSpacesSection);

    const rows = await screen.findAllByTestId('space-row');
    expect(rows[0]!.textContent).toContain('Serving');
    expect(rows[0]!.textContent).toContain('5.0 MB');
    expect(rows[1]!.textContent).toContain('Model not served');
    expect(rows[1]!.textContent).toContain('Unknown');
  });

  it('warns before anyone tries a move when the search provider is not remote', async () => {
    api.overview.mockResolvedValue(overview({ provider: 'opensearch' }));
    render(SearchSpacesSection);

    expect(await screen.findByText(/need SEARCH_EMBEDDING_PROVIDER=remote/)).toBeTruthy();
  });

  it('offers a retry when the overview cannot be read', async () => {
    api.overview.mockRejectedValueOnce(new Error('down')).mockResolvedValue(overview());
    render(SearchSpacesSection);

    await fireEvent.click(await screen.findByRole('button', { name: 'Retry' }));
    expect((await screen.findAllByTestId('served-slot')).length).toBe(2);
  });
});

describe('the personal scope model', () => {
  async function chooseOther() {
    const select = (await screen.findByLabelText('Model')) as HTMLSelectElement;
    await fireEvent.change(select, { target: { value: MULTI } });
  }

  it('starts as the current model with no move offered', async () => {
    render(SearchSpacesSection);

    const select = (await screen.findByLabelText('Model')) as HTMLSelectElement;
    expect(select.value).toBe(ENGLISH);
    expect(screen.queryByRole('button', { name: 'Move to this model' })).toBeNull();
  });

  it('asks before it moves, then sends the chosen model', async () => {
    api.movePersonalScope.mockResolvedValue(undefined);
    render(SearchSpacesSection);
    await chooseOther();

    await fireEvent.click(screen.getByRole('button', { name: 'Move to this model' }));
    expect(api.movePersonalScope).not.toHaveBeenCalled();
    const buttons = await screen.findAllByRole('button', { name: 'Move to this model' });
    await fireEvent.click(buttons[buttons.length - 1]!);

    await waitFor(() => expect(api.movePersonalScope).toHaveBeenCalledWith(MULTI));
    expect(toast.success).toHaveBeenCalled();
  });

  it('says a typed refusal in the interface language and puts the choice back', async () => {
    api.movePersonalScope.mockRejectedValue({
      response: { status: 409, data: { detail: { reason: 'not_served' } } },
    });
    render(SearchSpacesSection);
    await chooseOther();
    await fireEvent.click(screen.getByRole('button', { name: 'Move to this model' }));
    const buttons = await screen.findAllByRole('button', { name: 'Move to this model' });
    await fireEvent.click(buttons[buttons.length - 1]!);

    await waitFor(() => expect(toast.error).toHaveBeenCalled());
    expect(toast.error.mock.calls[0]![0]).toContain(
      'not served by any configured embedding server'
    );
    expect((screen.getByLabelText('Model') as HTMLSelectElement).value).toBe(ENGLISH);
  });
});

describe('the organization allow-list', () => {
  it('saves exactly what is ticked, and only once something changed', async () => {
    api.setAllowedModels.mockResolvedValue([ENGLISH, MULTI]);
    render(SearchSpacesSection);
    const panel = await screen.findByTestId('allow-list-panel');
    const save = within(panel).getByRole('button', { name: 'Save' }) as HTMLButtonElement;
    expect(save.disabled).toBe(true);

    const boxes = within(panel).getAllByRole('checkbox') as HTMLInputElement[];
    expect(boxes.map((b) => b.checked)).toEqual([true, false]);
    await fireEvent.click(boxes[1]!);
    expect(save.disabled).toBe(false);
    await fireEvent.click(save);

    await waitFor(() => expect(api.setAllowedModels).toHaveBeenCalledWith([ENGLISH, MULTI]));
  });

  it('says no list was saved while the server has none', async () => {
    api.overview.mockResolvedValue(overview({ allowed_models: null }));
    render(SearchSpacesSection);

    expect(await screen.findByText(/No list has been saved/)).toBeTruthy();
  });
});

describe('the runs', () => {
  it('offers Cancel only on a building move and Roll back only inside retention', async () => {
    api.listRuns.mockResolvedValue({
      runs: [
        run(3, { state: 'building', can_cancel: true }),
        run(2, { state: 'swapped', can_rollback: true, retention_ends_at: '2026-12-09T10:00:00Z' }),
        run(1),
      ],
      next_cursor: null,
    });
    render(SearchSpacesSection);

    const rows = await screen.findAllByTestId('space-run-row');
    expect(within(rows[0]!).queryByRole('button', { name: 'Cancel move' })).not.toBeNull();
    expect(within(rows[0]!).queryByRole('button', { name: 'Roll back' })).toBeNull();
    expect(within(rows[1]!).queryByRole('button', { name: 'Roll back' })).not.toBeNull();
    expect(within(rows[1]!).queryByRole('button', { name: 'Cancel move' })).toBeNull();
    expect(within(rows[2]!).queryAllByRole('button')).toHaveLength(0);
    expect(rows[1]!.textContent).toContain('Rollback is possible until');
  });

  it('confirms a rollback, sends it for that run and reloads', async () => {
    const swapped = run(2, { state: 'swapped', can_rollback: true });
    api.listRuns.mockResolvedValue({ runs: [swapped], next_cursor: null });
    api.rollbackRun.mockResolvedValue(undefined);
    render(SearchSpacesSection);

    await fireEvent.click(await screen.findByRole('button', { name: 'Roll back' }));
    expect(api.rollbackRun).not.toHaveBeenCalled();
    const buttons = await screen.findAllByRole('button', { name: 'Roll back' });
    await fireEvent.click(buttons[buttons.length - 1]!);

    await waitFor(() => expect(api.rollbackRun).toHaveBeenCalledWith(swapped.uuid));
    await waitFor(() => expect(api.overview).toHaveBeenCalledTimes(2));
  });

  it('pages with the cursor the server gave, never an offset', async () => {
    api.listRuns
      .mockResolvedValueOnce({ runs: [run(3)], next_cursor: run(3).uuid })
      .mockResolvedValueOnce({ runs: [run(1)], next_cursor: null });
    render(SearchSpacesSection);

    await fireEvent.click(await screen.findByRole('button', { name: 'Load more' }));

    await waitFor(() => expect(screen.getAllByTestId('space-run-row')).toHaveLength(2));
    expect(api.listRuns).toHaveBeenLastCalledWith(run(3).uuid);
    expect(screen.queryByRole('button', { name: 'Load more' })).toBeNull();
  });
});
