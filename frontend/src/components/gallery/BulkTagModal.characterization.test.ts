import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/svelte';

vi.mock('$stores/app/locale', async () =>
  (await import('$testMocks/localeMocks')).keyWithOptionsLocale()
);

const tagsApi = vi.hoisted(() => ({
  listTags: vi.fn(),
  createTag: vi.fn(),
  bulkTagFiles: vi.fn(),
  listTagsOnFiles: vi.fn(),
}));
vi.mock('$lib/api/tags', () => tagsApi);

import BulkTagModal from './BulkTagModal.svelte';

function carried(name: string, selection_size = 1) {
  return { uuid: `on-${name}`, name, can_write: true, file_count: 1, selection_size };
}

function deferred<V>() {
  let resolve!: (value: V) => void;
  const promise = new Promise<V>((res) => {
    resolve = res;
  });
  return { promise, resolve };
}

beforeEach(() => {
  vi.clearAllMocks();
  tagsApi.listTags.mockResolvedValue([]);
  tagsApi.listTagsOnFiles.mockResolvedValue([]);
  tagsApi.createTag.mockImplementation(async (name: string) => ({ uuid: 'n', name }));
  tagsApi.bulkTagFiles.mockResolvedValue([
    { file_uuid: 'f', success: true, message: '', error: null, outcome: 'added' },
  ]);
});

const chips = () => Array.from(document.querySelectorAll('.current-tags .chip'));

describe('the selection tags follow the files while open', () => {
  it('refetches when the uuids change and ignores an older answer that lands late', async () => {
    const slow = deferred<unknown[]>();
    tagsApi.listTagsOnFiles.mockImplementationOnce(() => slow.promise);
    const view = render(BulkTagModal, { props: { isOpen: true, fileUuids: ['a'] } });
    await waitFor(() => expect(tagsApi.listTagsOnFiles).toHaveBeenCalledWith(['a']));

    tagsApi.listTagsOnFiles.mockResolvedValueOnce([carried('fresh')]);
    await view.rerender({ isOpen: true, fileUuids: ['b'] });
    await waitFor(() => expect(tagsApi.listTagsOnFiles).toHaveBeenLastCalledWith(['b']));
    await waitFor(() => expect(document.body.textContent).toContain('fresh'));

    slow.resolve([carried('stale')]);
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(document.body.textContent).not.toContain('stale');
    expect(document.body.textContent).toContain('fresh');
  });

  it('does not refetch for a new array with the same content', async () => {
    const view = render(BulkTagModal, { props: { isOpen: true, fileUuids: ['a', 'b'] } });
    await waitFor(() => expect(tagsApi.listTagsOnFiles).toHaveBeenCalledTimes(1));
    await view.rerender({ isOpen: true, fileUuids: ['a', 'b'] });
    await Promise.resolve();
    expect(tagsApi.listTagsOnFiles).toHaveBeenCalledTimes(1);
  });
});

describe('closing', () => {
  it('emits close when the dialog is dismissed with Escape', async () => {
    const close = vi.fn();
    render(BulkTagModal, { props: { isOpen: true, fileUuids: ['a'], onclose: close } });
    await fireEvent.keyDown(window, { key: 'Escape' });
    expect(close).toHaveBeenCalledTimes(1);
  });
});

describe('removing a chip', () => {
  it('leaves an existing result summary in place', async () => {
    tagsApi.listTagsOnFiles.mockResolvedValue([carried('alpha')]);
    render(BulkTagModal, { props: { isOpen: true, fileUuids: ['a'] } });
    await waitFor(() => expect(chips().length).toBeGreaterThan(0));

    await fireEvent.input(screen.getByRole('combobox'), { target: { value: 'beta' } });
    await fireEvent.click(screen.getByRole('button', { name: 'gallery.bulk.tagModal.addSubmit' }));
    await screen.findByRole('status');

    tagsApi.bulkTagFiles.mockResolvedValueOnce([
      { file_uuid: 'a', success: true, message: '', error: null, outcome: 'removed' },
    ]);
    await fireEvent.click(
      screen.getByRole('button', { name: 'gallery.bulk.tagModal.removeChip {"name":"alpha"}' })
    );
    await waitFor(() => expect(tagsApi.bulkTagFiles).toHaveBeenCalledTimes(2));
    expect(screen.getByRole('status')).toBeInTheDocument();
  });

  it('does nothing while a request is already running', async () => {
    tagsApi.listTagsOnFiles.mockResolvedValue([carried('alpha')]);
    const slow = deferred<unknown[]>();
    render(BulkTagModal, { props: { isOpen: true, fileUuids: ['a'] } });
    await waitFor(() => expect(chips().length).toBeGreaterThan(0));
    tagsApi.bulkTagFiles.mockImplementationOnce(() => slow.promise);

    const remove = screen.getByRole('button', {
      name: 'gallery.bulk.tagModal.removeChip {"name":"alpha"}',
    });
    await fireEvent.click(remove);
    await waitFor(() => expect(tagsApi.bulkTagFiles).toHaveBeenCalledTimes(1));
    await fireEvent.click(remove);
    expect(tagsApi.bulkTagFiles).toHaveBeenCalledTimes(1);
    slow.resolve([{ file_uuid: 'a', success: true, message: '', error: null, outcome: 'removed' }]);
  });
});
