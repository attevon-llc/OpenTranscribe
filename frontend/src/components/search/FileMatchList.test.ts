import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, fireEvent, waitFor } from '@testing-library/svelte';

const get = vi.fn();
vi.mock('$lib/axios', () => ({
  default: { get: (...a: unknown[]) => get(...a) },
  isRequestCancelled: () => false,
}));
vi.mock('$stores/app/locale', async () => (await import('$testMocks/localeMocks')).englishLocale());

import FileMatchList from './FileMatchList.svelte';

/** The query parameters of the `n`th request the list made. */
function paramsOf(n: number): Record<string, unknown> {
  const config = get.mock.calls.at(n)?.at(1) as { params?: Record<string, unknown> } | undefined;
  return config?.params ?? {};
}

function match(n: number) {
  return {
    snippet: `<mark>budget</mark> ${n}`,
    speaker: 'Ann',
    start_time: n * 10,
    end_time: n * 10 + 10,
    chunk_index: n,
  };
}

describe('FileMatchList', () => {
  beforeEach(() => get.mockReset());

  it('pages with the cursor the server returned, never an offset', async () => {
    get
      .mockResolvedValueOnce({
        data: { occurrences: [match(0), match(1)], total: 3, next_cursor: 'c1' },
      })
      .mockResolvedValueOnce({ data: { occurrences: [match(2)], total: 3, next_cursor: null } });
    const { getByRole, getAllByRole, queryByRole } = render(FileMatchList, {
      props: { fileUuid: 'f1', query: 'budget' },
    });

    const more = await waitFor(() => getByRole('button', { name: 'Show more (2 of 3)' }));
    await fireEvent.click(more);

    await waitFor(() => expect(getAllByRole('listitem')).toHaveLength(3));
    expect(paramsOf(0)).not.toHaveProperty('cursor');
    expect(paramsOf(1)).toMatchObject({
      cursor: 'c1',
      q: 'budget',
      file_uuid: 'f1',
    });
    expect(Object.keys(paramsOf(1))).not.toContain('page');
    expect(queryByRole('button', { name: /Show more/ })).toBeNull();
  });

  it('seeks the player to a match', async () => {
    get.mockResolvedValue({ data: { occurrences: [match(4)], total: 1, next_cursor: null } });
    const onSeek = vi.fn();
    const { getByRole } = render(FileMatchList, {
      props: { fileUuid: 'f1', query: 'budget' },
      events: { seekTo: onSeek },
    } as never);

    await fireEvent.click(await waitFor(() => getByRole('button', { name: /0:40/ })));

    expect(onSeek).toHaveBeenCalledWith(expect.objectContaining({ detail: { time: 40 } }));
  });

  it('restarts from the first page when the cursor expired', async () => {
    get
      .mockResolvedValueOnce({ data: { occurrences: [match(0)], total: 2, next_cursor: 'old' } })
      .mockRejectedValueOnce({ response: { status: 410 } })
      .mockResolvedValueOnce({
        data: { occurrences: [match(0), match(1)], total: 2, next_cursor: null },
      });
    const { getByRole, getAllByRole } = render(FileMatchList, {
      props: { fileUuid: 'f1', query: 'budget' },
    });

    await fireEvent.click(await waitFor(() => getByRole('button', { name: /Show more/ })));

    await waitFor(() => expect(getAllByRole('listitem')).toHaveLength(2));
    expect(paramsOf(2)).not.toHaveProperty('cursor');
  });
});
