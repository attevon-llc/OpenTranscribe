/**
 * `CollectionsApi.setVisibility` is the only caller of `PATCH /collections/{uuid}/visibility`
 * (issue #1275). Pin the request shape and that the server's answer is passed through whole,
 * because `can_change_visibility` is computed there and the UI must not re-derive it.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';

const mockInstance = vi.hoisted(() => ({ patch: vi.fn(), get: vi.fn() }));

vi.mock('$lib/axios', () => ({ default: mockInstance }));

import { CollectionsApi } from './collections';

const UUID = '11111111-1111-1111-1111-111111111111';

beforeEach(() => {
  vi.clearAllMocks();
});

describe('CollectionsApi.setVisibility', () => {
  it('PATCHes the visibility route with only the mode', async () => {
    const updated = { uuid: UUID, visibility: 'restricted', can_change_visibility: true };
    mockInstance.patch.mockResolvedValue({ data: updated });

    const result = await CollectionsApi.setVisibility(UUID, 'restricted');

    expect(mockInstance.patch).toHaveBeenCalledWith(`/collections/${UUID}/visibility`, {
      visibility: 'restricted',
    });
    expect(result).toEqual(updated);
  });

  it('lets a refusal reach the caller instead of swallowing it', async () => {
    mockInstance.patch.mockRejectedValue({ response: { status: 403 } });

    await expect(CollectionsApi.setVisibility(UUID, 'organization')).rejects.toEqual({
      response: { status: 403 },
    });
  });
});

describe('CollectionsApi.list', () => {
  it('walks every keyset page of GET /collections, keeping the order', async () => {
    mockInstance.get
      .mockResolvedValueOnce({ data: { items: [{ uuid: 'a' }], limit: 1000, next_cursor: 'c2' } })
      .mockResolvedValueOnce({ data: { items: [{ uuid: 'b' }], limit: 1000, next_cursor: null } });

    const all = await CollectionsApi.list('mine');

    expect(all.map((c) => c.uuid)).toEqual(['a', 'b']);
    expect(mockInstance.get.mock.calls.map(([, o]) => o.params)).toEqual([
      { ownership: 'mine', sort: 'id', limit: 1000, cursor: undefined },
      { ownership: 'mine', sort: 'id', limit: 1000, cursor: 'c2' },
    ]);
  });

  it('defaults to own and shared collections', async () => {
    mockInstance.get.mockResolvedValue({ data: { items: [], limit: 1000, next_cursor: null } });
    await CollectionsApi.list();
    expect(mockInstance.get.mock.calls[0]?.[1].params.ownership).toBe('all');
  });

  it('asks the server for the usage order (most used first) when the picker wants it', async () => {
    mockInstance.get.mockResolvedValue({ data: { items: [], limit: 1000, next_cursor: null } });
    await CollectionsApi.list('all', 'usage');
    expect(mockInstance.get.mock.calls[0]?.[1].params.sort).toBe('usage');
  });
});
