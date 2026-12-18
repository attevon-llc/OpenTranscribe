import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, fireEvent, waitFor } from '@testing-library/svelte';

const get = vi.fn();
vi.mock('$lib/axios', () => ({ default: { get: (...a: unknown[]) => get(...a) } }));
vi.mock('$stores/app/locale', async () => (await import('$testMocks/localeMocks')).keyLocale());

import DidYouMean from './DidYouMean.svelte';

describe('DidYouMean', () => {
  beforeEach(() => get.mockReset());

  it('offers the correction as a link and never applies it itself', async () => {
    get.mockResolvedValue({ data: { suggestion: { text: 'zyxtrolex' } } });
    const onApply = vi.fn();
    const { getByRole } = render(DidYouMean, {
      props: { query: 'zyxtrolax', resultCount: 0 },
      events: { apply: onApply },
    } as never);
    const link = await waitFor(() => getByRole('button', { name: 'zyxtrolex' }));
    expect(onApply).not.toHaveBeenCalled();
    await fireEvent.click(link);
    expect(onApply).toHaveBeenCalledWith(expect.objectContaining({ detail: 'zyxtrolex' }));
  });

  it('does not ask when the search found enough results', async () => {
    render(DidYouMean, { props: { query: 'budget review', resultCount: 5 } });
    await Promise.resolve();
    expect(get).not.toHaveBeenCalled();
  });
});
