import { describe, it, expect, vi, beforeEach } from 'vitest';

const mockAxios = vi.hoisted(() => ({ get: vi.fn() }));
vi.mock('$lib/axios', () => ({ default: mockAxios }));

import { listLegalAcknowledgments } from './legal';

beforeEach(() => vi.clearAllMocks());

describe('listLegalAcknowledgments', () => {
  it('sends the page size and cursor and returns the page with its next cursor', async () => {
    mockAxios.get.mockResolvedValue({
      data: { items: [{ key: 'k' }], limit: 25, next_cursor: 'abc' },
    });

    const page = await listLegalAcknowledgments({ limit: 25, cursor: 'prev' });

    expect(mockAxios.get).toHaveBeenCalledWith('/legal/acknowledgments', {
      params: { limit: 25, cursor: 'prev' },
    });
    expect(page).toEqual({ items: [{ key: 'k' }], limit: 25, next_cursor: 'abc' });
  });

  it('leaves the cursor off the first page and tolerates an empty body', async () => {
    mockAxios.get.mockResolvedValue({ data: {} });

    const page = await listLegalAcknowledgments({ limit: 50, cursor: null });

    expect(mockAxios.get).toHaveBeenCalledWith('/legal/acknowledgments', {
      params: { limit: 50, cursor: undefined },
    });
    expect(page).toEqual({ items: [], limit: 0, next_cursor: null });
  });
});
