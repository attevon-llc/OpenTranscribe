/**
 * The per-file collections editor: create a collection and add the file in one step, add to an
 * existing one without duplicating it, remove, and report a server refusal without changing the
 * list. The list the parent holds is only updated after the server accepted the change.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';

vi.mock('$stores/locale', async () =>
  (await import('$testMocks/localeMocks')).englishLocale({ code: 'en' })
);
vi.mock('$stores/toast');
vi.mock('$lib/axios');

const list = vi.hoisted(() => vi.fn());
vi.mock('$lib/api/collections', () => ({ CollectionsApi: { list } }));

import CollectionsEditor from './CollectionsEditor.svelte';
import axiosInstance from '$lib/axios';
import { toastStore } from '$stores/toast';

const post = vi.mocked(axiosInstance.post);
const del = vi.mocked(axiosInstance.delete);
const toast = vi.mocked(toastStore);

const col = (uuid: string, name: string, media_count = 0) => ({
  uuid,
  name,
  description: '',
  media_count,
});

beforeEach(() => {
  vi.clearAllMocks();
  vi.spyOn(console, 'error').mockImplementation(() => {});
  list.mockResolvedValue([col('c1', 'Interviews', 3), col('c2', 'Podcasts', 1)]);
});

const input = () => screen.getByPlaceholderText('Add collection...') as HTMLInputElement;

describe('CollectionsEditor', () => {
  it('offers the not-yet-assigned collections as chips', async () => {
    render(CollectionsEditor, { fileId: 'f1', collections: [col('c1', 'Interviews')] });

    expect(await screen.findByRole('button', { name: 'Podcasts' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Interviews' })).toBeNull();
  });

  it('adds the file to an existing collection through its chip', async () => {
    post.mockResolvedValue({ data: {} });
    render(CollectionsEditor, { fileId: 'f1', collections: [] });

    await fireEvent.click(await screen.findByRole('button', { name: 'Podcasts' }));

    await waitFor(() =>
      expect(post).toHaveBeenCalledWith('/collections/c2/media', { media_file_ids: ['f1'] })
    );
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith('Added to "Podcasts"'));
  });

  it('creates a new collection and adds the file to it on Enter', async () => {
    post.mockResolvedValueOnce({ data: { uuid: 'c9', name: 'Lectures' } }).mockResolvedValueOnce({
      data: {},
    });
    render(CollectionsEditor, { fileId: 'f1', collections: [] });
    await screen.findByRole('button', { name: 'Podcasts' });

    await fireEvent.input(input(), { target: { value: '  Lectures ' } });
    await fireEvent.keyDown(input(), { key: 'Enter' });

    await waitFor(() => expect(post).toHaveBeenCalledTimes(2));
    expect(post).toHaveBeenNthCalledWith(1, '/collections', { name: 'Lectures' });
    expect(post).toHaveBeenNthCalledWith(2, '/collections/c9/media', { media_file_ids: ['f1'] });
    await waitFor(() =>
      expect(toast.success).toHaveBeenCalledWith('Created collection "Lectures" and added file')
    );
    await waitFor(() => expect(input().value).toBe(''));
  });

  it('typing the name of an existing collection adds to it instead of creating a duplicate', async () => {
    post.mockResolvedValue({ data: {} });
    render(CollectionsEditor, { fileId: 'f1', collections: [] });
    await screen.findByRole('button', { name: 'Podcasts' });

    await fireEvent.input(input(), { target: { value: 'podcasts' } });
    await fireEvent.keyDown(input(), { key: 'Enter' });

    await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
    expect(post).toHaveBeenCalledWith('/collections/c2/media', { media_file_ids: ['f1'] });
  });

  it('does nothing for a blank name', async () => {
    render(CollectionsEditor, { fileId: 'f1', collections: [] });
    await screen.findByRole('button', { name: 'Podcasts' });

    await fireEvent.input(input(), { target: { value: '   ' } });
    await fireEvent.keyDown(input(), { key: 'Enter' });

    expect(post).not.toHaveBeenCalled();
    expect(screen.queryByRole('button', { name: 'Add' })).toBeNull();
  });

  it('removes the file from a collection and drops the pill', async () => {
    del.mockResolvedValue({ data: {} });
    render(CollectionsEditor, { fileId: 'f1', collections: [col('c1', 'Interviews')] });

    await fireEvent.click(screen.getByTitle('Remove from collection'));

    await waitFor(() =>
      expect(del).toHaveBeenCalledWith('/collections/c1/media', {
        data: { media_file_ids: ['f1'] },
      })
    );
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith('Removed from "Interviews"'));
    await waitFor(() => expect(screen.getByText('No collections yet.')).toBeInTheDocument());
  });

  it('keeps the pill and shows the server message when the removal is refused', async () => {
    del.mockRejectedValue({ response: { status: 403, data: { detail: 'Not your collection' } } });
    render(CollectionsEditor, { fileId: 'f1', collections: [col('c1', 'Interviews')] });

    await fireEvent.click(screen.getByTitle('Remove from collection'));

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith('Not your collection'));
    expect(toast.success).not.toHaveBeenCalled();
    expect(screen.getByText('Interviews')).toBeInTheDocument();
  });

  it('reports a failed add with the fallback text and does not add the pill', async () => {
    post.mockRejectedValue(new Error(''));
    render(CollectionsEditor, { fileId: 'f1', collections: [] });

    await fireEvent.click(await screen.findByRole('button', { name: 'Podcasts' }));

    await waitFor(() => expect(toast.error).toHaveBeenCalled());
    expect(toast.success).not.toHaveBeenCalled();
    expect(screen.getByText('No collections yet.')).toBeInTheDocument();
  });

  it('tells the user when the collection list cannot be loaded because the session expired', async () => {
    list.mockRejectedValue({ response: { status: 401 } });
    render(CollectionsEditor, { fileId: 'f1', collections: [] });

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith('Unauthorized: Please log in.'));
  });
});
