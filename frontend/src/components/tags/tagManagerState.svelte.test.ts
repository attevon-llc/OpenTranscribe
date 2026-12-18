import { describe, it, expect, vi, beforeEach } from 'vitest';

vi.mock('$stores/app/toast', async () => (await import('$testMocks/toastMocks')).toastStoreMock());
vi.mock('$lib/api/tags');

import * as tagsModule from '$lib/api/tags';
import { toastStore } from '$stores/app/toast';
import { looseApiMock } from '$testMocks/apiModuleMocks';
import type { TagImpact } from '$lib/types/tag';
import { TagManagerState } from './tagManagerState.svelte';

const api = looseApiMock(tagsModule);
const notify = vi.mocked(toastStore);

const A = 'a0000000-0000-4000-8000-00000000000a';
const B = 'b0000000-0000-4000-8000-00000000000b';
const C = 'c0000000-0000-4000-8000-00000000000c';

const tagRow = (uuid: string, name: string, usage_count = 1) => ({
  uuid,
  name,
  source: 'manual',
  usage_count,
  ownership: 'mine',
  can_write: true,
});
const alpha = tagRow(A, 'alpha', 5);
const bravo = tagRow(B, 'bravo', 2);
const charlie = tagRow(C, 'charlie', 1);
const impact: TagImpact = { tags: [], accessible_file_count: 2, total_file_count: 3 };
const applied = {
  tag: null,
  merged: false,
  requires_confirmation: false,
  deleted_uuids: [],
  impact,
};

const translate = (key: string, params?: Record<string, unknown>) =>
  params ? `${key} ${JSON.stringify(params)}` : key;

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

async function loaded() {
  const manager = new TagManagerState(translate);
  await manager.load();
  return manager;
}

beforeEach(() => {
  vi.clearAllMocks();
  api.listTags.mockResolvedValue([alpha, bravo, charlie]);
  api.listTagCollisions.mockResolvedValue([]);
  api.listFilesForTag.mockResolvedValue({ files: [], total: 0 });
  api.getTagImpact.mockResolvedValue(impact);
  api.deleteTags.mockResolvedValue(applied);
});

describe('loading the library', () => {
  it('requests the plain list with the scope and settles the derived view state', async () => {
    const manager = new TagManagerState(translate);
    expect(manager.loading).toBe(true);
    expect(manager.count).toBeNull();

    await manager.load();

    expect(api.listTags).toHaveBeenCalledWith({ unused: undefined, scope: 'all' });
    expect(manager.loading).toBe(false);
    expect(manager.count).toBe(3);
    expect(manager.showControls).toBe(true);
    expect(manager.libraryEmpty).toBe(false);
  });

  it('asks only for collisions in that view, and counts clusters instead of rows', async () => {
    api.listTagCollisions.mockResolvedValue([
      { normalized_name: 'x', members: [], suggestions: [], suggested_survivor_uuid: null },
    ]);
    const manager = new TagManagerState(translate);
    manager.filter = 'colliding';
    await manager.load();

    expect(api.listTagCollisions).toHaveBeenCalledTimes(1);
    expect(api.listTags).not.toHaveBeenCalled();
    expect(manager.count).toBe(1);
    expect(manager.showControls).toBe(false);
  });

  it('reports a failure with the fallback text and clears the rows', async () => {
    api.listTags.mockRejectedValue(new Error('down'));
    const manager = new TagManagerState(translate);
    await manager.load();

    expect(manager.loadError).not.toBe('');
    expect(manager.flat).toEqual([]);
    expect(manager.count).toBeNull();
  });

  it('lets only the newest of two overlapping loads change the rows', async () => {
    const slow = deferred<unknown[]>();
    api.listTags.mockImplementationOnce(() => slow.promise);
    const manager = new TagManagerState(translate);
    const first = manager.load();
    api.listTags.mockResolvedValueOnce([bravo]);
    await manager.load();

    slow.resolve([alpha, charlie]);
    await first;

    expect(manager.flat.map((row) => row.name)).toEqual(['bravo']);
    expect(manager.loading).toBe(false);
  });
});

describe('selection and previews', () => {
  it('a selection change discards a preview still being fetched', async () => {
    const slow = deferred<TagImpact>();
    api.getTagImpact.mockImplementationOnce(() => slow.promise);
    const manager = await loaded();
    manager.select({ mode: 'replace', uuids: [A] });
    const pendingPreview = manager.previewDelete();
    expect(manager.previewLoading).toBe(true);

    manager.select({ mode: 'replace', uuids: [B] });
    slow.resolve(impact);
    await pendingPreview;

    expect(manager.deletePreview).toBeNull();
    expect(manager.previewLoading).toBe(false);
  });

  it('previews a merge over every selected tag except the survivor', async () => {
    const manager = await loaded();
    manager.select({ mode: 'replace', uuids: [A, B, C] });
    await manager.previewMerge(B);

    expect(api.getTagImpact).toHaveBeenCalledWith([A, C]);
    expect(manager.mergePreview).toEqual(impact);
  });

  it('toasts the preview-failed text and keeps no preview when the request fails', async () => {
    api.getTagImpact.mockRejectedValue(new Error('x'));
    const manager = await loaded();
    manager.select({ mode: 'replace', uuids: [A] });
    await manager.previewDelete();

    expect(notify.error).toHaveBeenCalledTimes(1);
    expect(manager.deletePreview).toBeNull();
    expect(manager.previewLoading).toBe(false);
  });

  it('changing the view clears the selection and reloads', async () => {
    const manager = await loaded();
    manager.select({ mode: 'replace', uuids: [A] });
    manager.setScope('mine');

    expect(manager.selected).toEqual([]);
    await vi.waitFor(() =>
      expect(api.listTags).toHaveBeenLastCalledWith({ unused: undefined, scope: 'mine' })
    );
  });
});

describe('mutations', () => {
  it('runs one at a time: a second call while one is in flight does nothing', async () => {
    const slow = deferred<typeof applied>();
    api.deleteTags.mockImplementationOnce(() => slow.promise);
    const manager = await loaded();
    manager.select({ mode: 'replace', uuids: [A, B] });

    const first = manager.removeSelected();
    expect(manager.busy).toBe('delete');
    expect(manager.pending).toEqual([A, B]);
    await manager.removeSelected();
    expect(api.deleteTags).toHaveBeenCalledTimes(1);

    slow.resolve(applied);
    await first;
    expect(manager.busy).toBeNull();
    expect(manager.pending).toEqual([]);
  });

  it('on success toasts, clears the selection and reloads the list', async () => {
    const manager = await loaded();
    manager.select({ mode: 'replace', uuids: [A] });
    api.listTags.mockClear();
    await manager.removeSelected();

    expect(api.deleteTags).toHaveBeenCalledWith([A]);
    expect(notify.success).toHaveBeenCalledWith('tags.manager.toast.deleted');
    expect(manager.selected).toEqual([]);
    await vi.waitFor(() => expect(api.listTags).toHaveBeenCalledTimes(1));
  });

  it('on failure toasts the action-failed text and keeps the selection and previews', async () => {
    api.deleteTags.mockRejectedValue(new Error('no'));
    const manager = await loaded();
    manager.select({ mode: 'replace', uuids: [A] });
    await manager.previewDelete();
    await manager.removeSelected();

    expect(notify.error).toHaveBeenCalledTimes(1);
    expect(manager.selected).toEqual([A]);
    expect(manager.deletePreview).toEqual(impact);
    expect(manager.busy).toBeNull();
  });

  it('a rename that needs confirming shows its impact and applies nothing yet', async () => {
    api.renameTag.mockResolvedValue({ ...applied, requires_confirmation: true });
    const manager = await loaded();
    manager.select({ mode: 'replace', uuids: [A] });
    await manager.renameSingle('bravo', false);

    expect(api.renameTag).toHaveBeenCalledWith(A, { name: 'bravo', confirm_merge: false });
    expect(manager.renameMergeImpact).toEqual(impact);
    expect(notify.success).not.toHaveBeenCalled();
    expect(manager.selected).toEqual([A]);
  });

  it('merging sends the other selected tags as sources and ignores a lone survivor', async () => {
    api.mergeTags.mockResolvedValue({ ...applied, merged: true });
    const manager = await loaded();
    manager.select({ mode: 'replace', uuids: [A] });
    await manager.mergeInto(A);
    expect(api.mergeTags).not.toHaveBeenCalled();

    manager.select({ mode: 'replace', uuids: [A, B] });
    await manager.mergeInto(A);
    expect(api.mergeTags).toHaveBeenCalledWith(A, [B]);
  });
});

describe('creating a tag', () => {
  it('reports the existing tag when the server answers with a different name', async () => {
    api.createTag.mockResolvedValue(alpha);
    const manager = await loaded();
    manager.createText = '  Alpha ';
    await manager.create();

    expect(api.createTag).toHaveBeenCalledWith('Alpha');
    expect(notify.success).toHaveBeenCalledWith('tags.manager.create.resolved {"name":"alpha"}');
    expect(manager.createText).toBe('');
    expect(manager.selected).toEqual([A]);
  });

  it('ignores blank text', async () => {
    const manager = await loaded();
    manager.createText = '   ';
    await manager.create();
    expect(api.createTag).not.toHaveBeenCalled();
  });
});

describe('files of the selected tag', () => {
  it('drops a slow answer once the selection moved on to nothing', async () => {
    const slow = deferred<{ files: unknown[]; total: number }>();
    api.listFilesForTag.mockImplementationOnce(() => slow.promise);
    const manager = await loaded();
    const lookup = manager.loadFilesFor(manager.index[0] ?? null);
    expect(manager.filesLoading).toBe(true);

    await manager.loadFilesFor(null);
    slow.resolve({ files: [{ uuid: 'f' }], total: 1 });
    await lookup;

    expect(manager.files).toEqual([]);
    expect(manager.filesLoading).toBe(false);
  });

  it('shows no files, and no toast, when the lookup fails', async () => {
    api.listFilesForTag.mockRejectedValue(new Error('x'));
    const manager = await loaded();
    await manager.loadFilesFor(manager.index[0] ?? null);

    expect(manager.files).toEqual([]);
    expect(manager.filesLoading).toBe(false);
    expect(notify.error).not.toHaveBeenCalled();
  });
});
