import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/svelte';

vi.mock('$stores/app/locale', async () =>
  (await import('$testMocks/localeMocks')).keyWithOptionsLocale()
);

vi.mock('$stores/app/toast', async () => (await import('$testMocks/toastMocks')).toastStoreMock());

vi.mock('$lib/api/tags');

vi.mock('$stores/auth/auth', async () => {
  const svelteStore = await import('svelte/store');
  return {
    user: svelteStore.readable({ uuid: 'caller', email: 'caller@example.com', role: 'user' }),
  };
});

import TagManagerModal from './TagManagerModal.svelte';
import * as tagsModule from '$lib/api/tags';
import { looseApiMock } from '$testMocks/apiModuleMocks';

const tagsApi = looseApiMock(tagsModule);

const standup = {
  uuid: 'a1',
  name: 'standup',
  source: 'manual',
  usage_count: 7,
  ownership: 'mine',
  can_write: true,
};
const retro = { ...standup, uuid: 'a2', name: 'retro', usage_count: 3 };
const planning = { ...standup, uuid: 'a3', name: 'planning', usage_count: 1 };
const visible = [standup, retro, planning];
const impact = { tags: [], accessible_file_count: 1, total_file_count: 1 };

function deferred<V>() {
  let resolve!: (value: V) => void;
  const promise = new Promise<V>((res) => {
    resolve = res;
  });
  return { promise, resolve };
}

beforeEach(() => {
  vi.clearAllMocks();
  tagsApi.listTags.mockResolvedValue(visible);
  tagsApi.listTagCollisions.mockResolvedValue([]);
  tagsApi.listFilesForTag.mockResolvedValue({ files: [], total: 0 });
  tagsApi.getTagImpact.mockResolvedValue(impact);
});

const rows = () =>
  within(document.querySelector('.list-pane') as HTMLElement).queryAllByRole('option');
const rowNamed = (name: string) =>
  rows().find((row) => row.querySelector('.row-name')?.textContent === name) as HTMLElement;
const scopeSelect = () => screen.getByLabelText('tags.manager.scopeLabel') as HTMLSelectElement;
const confirmButton = () => document.querySelector('[data-testid="confirm-dialog-confirm"]');

async function mounted() {
  const view = render(TagManagerModal);
  await waitFor(() => expect(rows()).toHaveLength(3));
  return view;
}

describe('superseded responses are dropped', () => {
  it('keeps the newest list when an older load answers last', async () => {
    const slow = deferred<unknown[]>();
    tagsApi.listTags.mockImplementationOnce(() => slow.promise);
    render(TagManagerModal);
    await waitFor(() => expect(tagsApi.listTags).toHaveBeenCalledTimes(1));
    tagsApi.listTags.mockResolvedValueOnce([retro]);
    await fireEvent.change(scopeSelect(), { target: { value: 'mine' } });
    await waitFor(() => expect(rows()).toHaveLength(1));

    slow.resolve([standup, planning]);
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(rows().map((row) => row.querySelector('.row-name')?.textContent)).toEqual(['retro']);
  });

  it('discards a delete preview that a later selection change overtook', async () => {
    const slow = deferred<typeof impact>();
    tagsApi.getTagImpact.mockImplementationOnce(() => slow.promise);
    await mounted();
    await fireEvent.click(rowNamed('standup'));
    await fireEvent.click(screen.getByRole('button', { name: 'tags.manager.action.delete' }));
    await waitFor(() => expect(tagsApi.getTagImpact).toHaveBeenCalledTimes(1));

    await fireEvent.click(rowNamed('retro'));
    slow.resolve(impact);
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(confirmButton()).toBeNull();
  });
});

describe('a merge in flight', () => {
  it('marks every selected tag pending, the survivor included', async () => {
    const slow = deferred<unknown>();
    tagsApi.mergeTags.mockImplementationOnce(() => slow.promise);
    await mounted();
    await fireEvent.click(rowNamed('standup'));
    await fireEvent.click(rowNamed('retro'), { ctrlKey: true });
    await fireEvent.click(screen.getByRole('button', { name: 'tags.manager.action.merge' }));
    await waitFor(() => expect(tagsApi.getTagImpact).toHaveBeenCalled());
    const confirm = await screen.findAllByRole('button', { name: 'tags.manager.action.merge' });
    await fireEvent.click(confirm[confirm.length - 1] as HTMLElement);

    await waitFor(() => expect(tagsApi.mergeTags).toHaveBeenCalled());
    expect(rowNamed('standup')).toHaveAttribute('aria-disabled', 'true');
    expect(rowNamed('retro')).toHaveAttribute('aria-disabled', 'true');
    expect(rowNamed('planning')).toHaveAttribute('aria-disabled', 'false');
    slow.resolve({
      tag: null,
      merged: true,
      requires_confirmation: false,
      deleted_uuids: [],
      impact,
    });
  });
});

describe('the filter bar count', () => {
  it('shows no badge when the load failed', async () => {
    tagsApi.listTags.mockRejectedValue({ response: { data: { detail: 'boom' } } });
    render(TagManagerModal);
    await screen.findByRole('alert');
    expect(document.querySelector('.tag-filter-bar .tab-badge')).toBeNull();
  });
});

describe('searching', () => {
  it('offers the clear button for whitespace-only text but filters nothing', async () => {
    await mounted();
    await fireEvent.input(screen.getByLabelText('tags.manager.searchLabel'), {
      target: { value: '   ' },
    });
    expect(screen.getByRole('button', { name: 'tags.manager.clearSearch' })).toBeInTheDocument();
    expect(rows()).toHaveLength(3);
  });
});
